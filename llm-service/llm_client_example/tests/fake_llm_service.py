"""A fake LLM service that answers as the contract says, for the unit tests of a calling application.

照契約回應的假 LLM 服務，給呼叫端應用的單元測試用。

It is an ``httpx.MockTransport`` handler: no socket is opened and no model is called. Copy it next to your own
tests, hand it to your client as the transport, and steer it from the test::

    service = FakeLLMService()
    client = LLMService("http://llm-service.test", "my-key", transport=httpx.MockTransport(service))
    service.fail_next("/v1/structured", 502, "LLM_QUOTA", "額度用完", kind="quota", retryable=False)

它是 ``httpx.MockTransport`` 的處理函式：不開任何連線、不呼叫任何模型。把它複製到你自己的測試旁邊，當成傳輸層交給
你的客戶端，再從測試裡控制它（見上面的例子）。

What it implements follows ``llm_service/docs/design/api_reference.md``. It does not check allowlists or keys
beyond "is there a key": the point is to give your code realistic answers and errors, not to re-implement the
service.

它實作的內容依 ``llm_service/docs/design/api_reference.md``。除了「有沒有帶 key」之外，它不檢查白名單與金鑰：目的是
給你的程式看起來像真的回答與錯誤，不是把服務重寫一遍。
"""

from __future__ import annotations

import json
from email.parser import BytesParser
from typing import Any

import httpx

#: The endpoints the fake lists by default: a relay that takes text and audio, and a command-line endpoint.
#: 假服務預設列出的端點：一個能生成文字也能聽音檔的中轉站，以及一個命令列類的端點。
DEFAULT_ENDPOINTS: list[dict[str, Any]] = [
    {
        "id": "claude-code", "type": "claude-code", "listed": True,
        "models": [{"name": "opus", "efforts": ["low", "high"]}],
        "audio_models": [], "audio_transport": None,
        "supports_effort": True, "supports_text": False, "default_effort": "high",
        "label": {"prefix": "(claude-code)", "strip_model_prefix": "claude-"},
        "max_duration_seconds": 1810, "ready": True, "problem": None,
    },
    {
        "id": "relay", "type": "openai", "listed": True,
        "models": [{"name": "m1", "efforts": []}],
        "audio_models": [{"name": "m-audio", "efforts": []}], "audio_transport": "input_audio",
        "supports_effort": False, "supports_text": True, "default_effort": None,
        "label": {"prefix": "(relay)", "strip_model_prefix": ""},
        "max_duration_seconds": 300, "ready": True, "problem": None,
    },
]


def error_response(
    status: int, code: str, message: str, *, kind: str | None = None, retryable: bool | None = None
) -> httpx.Response:
    """Build an error response in the contract's format.

    組出契約格式的錯誤回應。
    """
    body = {"error_code": code, "message": message, "kind": kind, "retryable": retryable, "details": None}
    return httpx.Response(status, json=body, headers={"X-Request-ID": "fake-request"})


class FakeLLMService:
    """A fake LLM service.

    一個假的 LLM 服務。

    Attributes:
        endpoints: what ``GET /v1/endpoints`` lists; change it freely
            ``GET /v1/endpoints`` 列出的端點；可以直接改
        parsed_data: the ``parsed_data`` of structured answers
            結構化回答的 ``parsed_data``
        text: the ``text`` of plain-text answers
            純文字回答的 ``text``
        text_default: the default model of text generation, or ``None``
            文字生成的預設模型，或 ``None``
        audio_default: the default model of generation with an audio file, or ``None``
            帶音檔的生成的預設模型，或 ``None``
        requests: every request received, in order
            收到的每個請求，依序
        polls_before_done: how many status polls answer ``running`` before a background request is ``done``
            背景的請求要被查幾次 ``running`` 之後才變成 ``done``
    """

    def __init__(self) -> None:
        self.endpoints: list[dict[str, Any]] = json.loads(json.dumps(DEFAULT_ENDPOINTS))
        self.parsed_data: dict[str, Any] = {"word": "ok"}
        self.text = "你好"
        self.text_default: dict[str, Any] | None = None
        self.audio_default: dict[str, Any] | None = None
        self.requests: list[httpx.Request] = []
        self.polls_before_done = 1
        self._queued: dict[str, list[Any]] = {}
        self._jobs: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # 測試怎麼控制它（How a test steers it）
    # ------------------------------------------------------------------

    def queue(self, path: str, *outcomes: Any) -> None:
        """Make the next requests to ``path`` get these outcomes: a response, or a transport exception to raise.

        讓之後打到 ``path`` 的請求依序得到這些結果：回應，或要拋的傳輸層例外。
        """
        self._queued.setdefault(path, []).extend(outcomes)

    def fail_next(
        self, path: str, status: int, code: str, message: str, *, kind: str | None = None, retryable: bool | None = None
    ) -> None:
        """Make the next request to ``path`` fail with an error in the contract's format.

        讓下一個打到 ``path`` 的請求以契約格式的錯誤失敗。
        """
        self.queue(path, error_response(status, code, message, kind=kind, retryable=retryable))

    def bodies(self, path: str) -> list[dict[str, Any]]:
        """Return the JSON bodies of the requests sent to ``path``.

        回傳打到 ``path`` 的每個請求的 JSON body。
        """
        return [json.loads(request.content) for request in self.requests if request.url.path == path and request.content]

    def paths(self) -> list[str]:
        """Return the paths of the requests received, in order.

        回傳收到的請求的路徑，依序。
        """
        return [request.url.path for request in self.requests]

    # ------------------------------------------------------------------
    # 契約的行為（What the contract says）
    # ------------------------------------------------------------------

    def _label(self, endpoint_id: str, model: str, effort: str | None) -> str:
        entry = next((item for item in self.endpoints if item["id"] == endpoint_id), None)
        prefix = entry["label"]["prefix"] if entry else f"({endpoint_id})"
        return f"{prefix}{model}" + (f"@{effort}" if effort else "")

    def _resolve(self, body: dict[str, Any]) -> tuple[str, str, str | None, str] | httpx.Response:
        """Decide which endpoint, model and effort a body asks for, as the service would."""
        if body.get("endpoint"):
            entry = next((item for item in self.endpoints if item["id"] == body["endpoint"]), None)
            if entry is None:
                return error_response(
                    502, "LLM_CONFIG", f"LLM 端點 '{body['endpoint']}' 不存在：未在 LLM 服務的 .env 定義。",
                    kind="config", retryable=False,
                )
            effort = body.get("effort") or (entry["default_effort"] if entry["supports_effort"] else None)
            return entry["id"], body["model"], effort, "request"
        if self.text_default is None:
            return error_response(
                502, "LLM_CONFIG", "請求沒有指定模型，而文字生成的預設模型還沒有設定。", kind="config", retryable=False
            )
        chosen = self.text_default
        return chosen["endpoint"], chosen["model"], chosen.get("effort"), "app_default"

    def _generation(self, path: str, body: dict[str, Any]) -> httpx.Response:
        resolved = self._resolve(body)
        if isinstance(resolved, httpx.Response):
            return resolved
        endpoint_id, model, effort, source = resolved
        entry = next((item for item in self.endpoints if item["id"] == endpoint_id), None)
        if path == "/v1/text" and entry is not None and not entry.get("supports_text"):
            return error_response(
                502, "LLM_CONFIG", f"LLM 端點 '{endpoint_id}'（{entry['type']}）還不支援純文字生成。",
                kind="config", retryable=False,
            )
        request_id = body.get("request_id") or "generated-by-service"
        answer: dict[str, Any] = {
            "request_id": request_id,
            "model_label": self._label(endpoint_id, model, effort),
            "endpoint": endpoint_id,
            "model": model,
            "effort": effort,
            "resolved_from": source,
            "attempt_count": 1,
            "duration_ms": 12,
        }
        if path == "/v1/text":
            answer["text"] = self.text
        else:
            answer["parsed_data"] = self.parsed_data
            answer["raw_content"] = json.dumps(self.parsed_data, ensure_ascii=False)
        if body.get("mode") == "async":
            job = self._jobs.setdefault(
                request_id, {"kind": "text" if path == "/v1/text" else "structured", "result": answer, "polls": 0}
            )
            status = "done" if job["polls"] >= self.polls_before_done else "running"
            accepted = {"request_id": request_id, "status": status, "status_url": f"/v1/requests/{request_id}"}
            return httpx.Response(202, json=accepted, headers={"X-Request-ID": request_id})
        return httpx.Response(200, json=answer, headers={"X-Request-ID": request_id})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        queued = self._queued.get(path)
        if queued:
            outcome = queued.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        if path == "/health":
            return httpx.Response(200, json={
                "status": "ok", "service": "llm-service", "version": "1.0.0", "contract_version": "1.0",
                "git_sha": "fake",
            })
        if not request.headers.get("authorization", "").startswith("Bearer ") or request.headers["authorization"] == "Bearer ":
            return error_response(401, "LLM_CONFIG", "LLM 服務：缺少或無效的 API key。", kind="config", retryable=False)
        if path == "/v1/endpoints":
            return httpx.Response(200, json={"config_version": "sha256:fake", "endpoints": self.endpoints, "skipped": []})
        if path == "/v1/status":
            return httpx.Response(200, json={
                "service": "llm-service", "version": "1.0.0", "contract_version": "1.0", "git_sha": "fake",
                "started_at": "2026-12-03T00:00:00+09:00", "app": "example",
                "endpoints": [
                    {"id": item["id"], "type": item["type"], "ready": item["ready"], "problem": item["problem"],
                     "in_flight": 0, "queued": 0, "concurrency": 2, "last_success_at": None,
                     "last_failure_at": None, "last_failure_code": None, "detail": {}}
                    for item in self.endpoints
                ],
            })
        if path == "/v1/defaults" and request.method == "GET":
            return httpx.Response(200, json=self._defaults())
        if path == "/v1/defaults/text" and request.method == "PUT":
            body = json.loads(request.content)
            self.text_default = {"endpoint": body["endpoint"], "model": body["model"], "effort": body.get("effort")}
            return httpx.Response(200, json=self._defaults())
        if path == "/v1/defaults/audio" and request.method == "PUT":
            body = json.loads(request.content)
            self.audio_default = {"endpoint": body["endpoint"], "model": body["model"], "effort": None}
            return httpx.Response(200, json=self._defaults())
        if path.startswith("/v1/defaults/") and request.method == "DELETE":
            self.text_default = None if path.endswith("/text") else self.text_default
            self.audio_default = None if path.endswith("/audio") else self.audio_default
            return httpx.Response(200, json=self._defaults())
        if path == "/v1/check":
            body = json.loads(request.content)
            resolved = self._resolve(body)
            if isinstance(resolved, httpx.Response):
                return resolved
            endpoint_id, model, effort, _source = resolved
            return httpx.Response(200, json={
                "ok": True, "model_label": self._label(endpoint_id, model, effort), "endpoint": endpoint_id,
                "model": model, "effort": effort, "detail": {},
            })
        if path in ("/v1/structured", "/v1/text"):
            return self._generation(path, json.loads(request.content))
        if path == "/v1/audio/structured":
            header = b"Content-Type: " + request.headers["content-type"].encode() + bytes([13, 10, 13, 10])
            parts = {
                part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                for part in BytesParser().parsebytes(header + request.content).get_payload()
            }
            body = json.loads(parts["request"])
            return self._generation("/v1/structured", {**body, "endpoint": body.get("endpoint") or "relay",
                                                       "model": body.get("model") or "m-audio"})
        if path.startswith("/v1/requests/"):
            request_id = path.rsplit("/", 1)[-1]
            job = self._jobs.get(request_id)
            if job is None:
                return error_response(404, "LLM_REJECTED", f"LLM 服務：沒有請求 '{request_id}'。", kind="rejected", retryable=False)
            job["polls"] += 1
            done = job["polls"] > self.polls_before_done
            return httpx.Response(200, json={
                "request_id": request_id, "kind": job["kind"], "status": "done" if done else "running",
                "created_at": "2026-12-03T10:00:00+09:00",
                "finished_at": "2026-12-03T10:00:30+09:00" if done else None,
                "http_status": 200 if done else None, "result": job["result"] if done else None, "error": None,
            })
        return error_response(404, "LLM_REJECTED", "LLM 服務：404 Not Found。", kind="rejected", retryable=False)

    def _slot(self, chosen: dict[str, Any] | None) -> dict[str, Any] | None:
        if chosen is None:
            return None
        return {
            **chosen, "omit_effort": False, "source": "app", "updated_at": "2026-12-03T10:00:00+09:00",
            "updated_by": "example", "problem": None,
            "model_label": self._label(chosen["endpoint"], chosen["model"], chosen.get("effort")),
        }

    def _defaults(self) -> dict[str, Any]:
        return {
            "version": 1,
            "text": self._slot(self.text_default),
            "audio": self._slot(self.audio_default),
            "problem": None,
        }
