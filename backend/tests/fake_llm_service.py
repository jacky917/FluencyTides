"""照契約回應的假 LLM 服務，給後端的測試用。

A fake LLM service that answers as the contract says
(``llm-service/llm_service/docs/design/api_reference.md``), for the backend's
tests. It is an ``httpx.MockTransport`` handler: no socket is opened, and
no model is ever called.

用法 / Usage::

    service = FakeLLMService()
    with service.installed():
        ...  # 後端經 service_api 發出的請求都到這個假服務

每個請求都記在 ``service.requests``；要讓下一個請求回錯誤或拋傳輸例外，用 ``service.queue(path, …)``。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from email.parser import BytesParser
from contextlib import contextmanager
from typing import Any
from unittest import mock

import httpx

from app.core.config import settings
from app.infrastructure.llm import catalog, service_api

#: 假服務預設列出的端點：一個中轉站、google（標籤不加前綴）、一個能聽音檔的 gemini-native、兩個命令列類
DEFAULT_ENDPOINTS: list[dict[str, Any]] = [
    {
        "id": "antigravity",
        "type": "antigravity",
        "listed": True,
        "models": [{"name": "gemini-x", "efforts": ["low", "high"]}],
        "audio_models": [],
        "audio_transport": None,
        "supports_effort": True,
        "supports_text": False,
        "default_effort": "high",
        "label": {"prefix": "(antigravity)", "strip_model_prefix": ""},
        "max_duration_seconds": 2740,
        "ready": True,
        "problem": None,
    },
    {
        "id": "audio",
        "type": "gemini-native",
        "listed": True,
        "models": [{"name": "gemini-3.5-flash", "efforts": []}, {"name": "gemini-2.5-flash", "efforts": []}],
        "audio_models": [{"name": "gemini-3.5-flash", "efforts": []}],
        "audio_transport": None,
        "supports_effort": False,
        "supports_text": True,
        "default_effort": None,
        "label": {"prefix": "(audio)", "strip_model_prefix": ""},
        "max_duration_seconds": 300,
        "ready": True,
        "problem": None,
    },
    {
        "id": "claude-code",
        "type": "claude-code",
        "listed": True,
        "models": [{"name": "opus", "efforts": ["low", "high"]}, {"name": "haiku", "efforts": []}],
        "audio_models": [],
        "audio_transport": None,
        "supports_effort": True,
        "supports_text": False,
        "default_effort": "high",
        "label": {"prefix": "(claude-code)", "strip_model_prefix": "claude-"},
        "max_duration_seconds": 1810,
        "ready": True,
        "problem": None,
    },
    {
        "id": "google",
        "type": "openai",
        "listed": True,
        "models": [{"name": "gemini-3.5-flash", "efforts": []}],
        "audio_models": [],
        "audio_transport": None,
        "supports_effort": False,
        "supports_text": True,
        "default_effort": None,
        "label": {"prefix": "", "strip_model_prefix": ""},
        "max_duration_seconds": 300,
        "ready": True,
        "problem": None,
    },
    {
        "id": "yinli",
        "type": "openai",
        "listed": True,
        "models": [{"name": "m1", "efforts": []}],
        "audio_models": [{"name": "m-audio", "efforts": []}],
        "audio_transport": "input_audio",
        "supports_effort": False,
        "supports_text": True,
        "default_effort": None,
        "label": {"prefix": "(yinli)", "strip_model_prefix": ""},
        "max_duration_seconds": 300,
        "ready": True,
        "problem": None,
    },
]


#: 收 effort 的端點類型（服務的 ``app.traits.TRAITS`` 裡 ``supports_effort`` 為真的那些）
#: The endpoint types that take an effort, as the service's traits table says.
EFFORT_TYPES = frozenset({"claude-code", "antigravity", "anthropic", "openai-native"})

#: 命令列類的端點類型：不開放純文字生成
#: The CLI endpoint types, which have no plain-text generation.
CLI_TYPES = frozenset({"claude-code", "antigravity"})

_UNSET: Any = object()


def endpoint(
    endpoint_id: str,
    endpoint_type: str = "openai",
    models: tuple[str, ...] = (),
    *,
    audio_models: tuple[str, ...] = (),
    audio_transport: str | None = None,
    default_effort: str | None = _UNSET,
    listed: bool = True,
    ready: bool = True,
    problem: str | None = None,
) -> dict[str, Any]:
    """組出一個端點在 ``GET /v1/endpoints`` 裡的樣子。Build one endpoint as ``GET /v1/endpoints`` lists it.

    ``models`` 的每一項是 ``"模型"`` 或 ``"模型@effort1|effort2"``，和服務 ``.env`` 白名單的寫法相同。標籤規則、
    是否收 effort、是否開放純文字與最長執行時間依端點類型給和真的服務相同的值。``default_effort`` 沒給時，命令列類
    用 ``high``，其他類型沒有預設（``anthropic``、``openai-native`` 的預設是每個端點自己設的）。
    Each item of ``models`` is ``"model"`` or ``"model@effort1|effort2"``, as in the service's ``.env``. When
    ``default_effort`` is not given, CLI types default to ``high`` and the others have none.
    """

    def option(entry: str) -> dict[str, Any]:
        name, _, efforts = entry.partition("@")
        return {"name": name, "efforts": [effort for effort in efforts.split("|") if effort]}

    cli = endpoint_type in CLI_TYPES
    supports_effort = endpoint_type in EFFORT_TYPES
    if default_effort is _UNSET:
        default_effort = "high" if cli else None
    return {
        "id": endpoint_id,
        "type": endpoint_type,
        "listed": listed,
        "models": [option(entry) for entry in models],
        "audio_models": [{"name": name, "efforts": []} for name in audio_models],
        "audio_transport": audio_transport,
        "supports_effort": supports_effort,
        "supports_text": not cli,
        "default_effort": default_effort if supports_effort else None,
        "label": {
            "prefix": "" if endpoint_id in ("google", "openai") else f"({endpoint_id})",
            "strip_model_prefix": "claude-" if endpoint_type == "claude-code" else "",
        },
        "max_duration_seconds": {"claude-code": 1810, "antigravity": 2740}.get(endpoint_type, 300),
        "ready": ready,
        "problem": problem,
    }


#: 測試常用的白名單：google（.env 那一層）＋中轉站 yinli（m1, m2）＋ claude-code（opus@low|high、sonnet@high、haiku）
#: The allowlist most tests use.
WHITELIST_ENDPOINTS: list[dict[str, Any]] = [
    endpoint("claude-code", "claude-code", ("opus@low|high", "sonnet@high", "haiku")),
    endpoint("google", "openai", ("gemini-3.5-flash",)),
    endpoint("yinli", "openai", ("m1", "m2")),
]


def error_body(code: str, message: str, kind: str | None, retryable: bool | None) -> dict[str, Any]:
    """組出契約格式的錯誤 body。Build an error body in the contract's format."""
    return {"error_code": code, "message": message, "kind": kind, "retryable": retryable, "details": None}


def error_response(status: int, code: str, message: str, kind: str | None, retryable: bool | None) -> httpx.Response:
    """組出契約格式的錯誤回應。Build an error response in the contract's format."""
    return httpx.Response(status, json=error_body(code, message, kind, retryable))


class FakeLLMService:
    """一個照契約回應的假 LLM 服務。A fake LLM service that follows the contract.

    Attributes:
        endpoints: ``GET /v1/endpoints`` 列出的端點（可以直接改）
        skipped: ``GET /v1/endpoints`` 的 ``skipped``
        parsed_data: ``POST /v1/structured`` 回的 ``parsed_data``
        audio_parsed_data: ``POST /v1/audio/structured`` 回的 ``parsed_data``
        requests: 收到的每個請求，依序
        timeouts: 每個請求的 httpx 逾時設定，依序
    """

    def __init__(self, endpoints: list[dict[str, Any]] | None = None) -> None:
        self.endpoints: list[dict[str, Any]] = json.loads(json.dumps(endpoints or DEFAULT_ENDPOINTS))
        self.skipped: list[dict[str, str]] = []
        self.config_version = "sha256:fake-1"
        self.parsed_data: dict[str, Any] = {"word": "ok"}
        self.audio_parsed_data: Any = {"score": 80, "feedback": "不錯", "transcript": "hello"}
        self.git_sha = "fake-sha"
        #: ``POST /v1/check`` 回的 ``detail``（命令列端點的探測結果）
        self.check_detail: dict[str, Any] = {}
        self.requests: list[httpx.Request] = []
        self.timeouts: list[dict[str, Any]] = []
        self._queued: dict[str, list[Any]] = {}

    # ------------------------------------------------------------------
    # 測試怎麼控制它（How a test drives it）
    # ------------------------------------------------------------------

    def queue(self, path: str, *outcomes: Any) -> None:
        """讓之後打到 ``path`` 的請求依序得到這些結果：回應，或要拋的傳輸例外。用完之後回到預設行為。"""
        self._queued.setdefault(path, []).extend(outcomes)

    def publish(self) -> None:
        """把目前的端點清單放進後端的端點目錄，當成剛抓回來的。Put the current endpoints into the backend's catalog."""
        catalog.install(
            catalog.parse_catalog(
                {"config_version": self.config_version, "endpoints": self.endpoints, "skipped": self.skipped}
            )
        )

    def paths(self) -> list[str]:
        """收到的請求的路徑，依序。The paths of the requests received, in order."""
        return [request.url.path for request in self.requests]

    def bodies(self, path: str) -> list[dict[str, Any]]:
        """打到 ``path`` 的每個請求的 JSON body。The JSON bodies of the requests to a path."""
        return [json.loads(request.content) for request in self.requests if request.url.path == path]

    @staticmethod
    def multipart(request: httpx.Request) -> dict[str, dict[str, Any]]:
        """把 multipart 請求拆成各部分：``名稱 → {"content", "filename", "content_type"}``。Split a multipart request."""
        # 補上標頭，讓標準庫的郵件解析器把 body 當成一封 multipart 訊息來拆
        # Prepend the header so the standard library's parser reads the body as one multipart message.
        header = b"Content-Type: " + request.headers["content-type"].encode() + bytes([13, 10, 13, 10])
        message = BytesParser().parsebytes(header + request.content)
        parts: dict[str, dict[str, Any]] = {}
        for part in message.get_payload():
            name = part.get_param("name", header="content-disposition")
            parts[name] = {
                "content": part.get_payload(decode=True),
                "filename": part.get_filename(),
                "content_type": part.get_content_type(),
            }
        return parts

    def audio_requests(self) -> list[dict[str, Any]]:
        """每個帶音檔的請求：``request`` 部分（解析過的 JSON）與 ``audio`` 部分。The audio requests received."""
        found = []
        for request in self.requests:
            if request.url.path == "/v1/audio/structured":
                parts = self.multipart(request)
                found.append({"request": json.loads(parts["request"]["content"]), "audio": parts["audio"]})
        return found

    @contextmanager
    def installed(self, *, url: str = "http://llm-service.test", api_key: str = "backend-key") -> Iterator[FakeLLMService]:
        """把後端對 LLM 服務的請求導到這個假服務，並設好服務的網址與 key。"""

        def client_factory(*, timeout: float, connect_timeout: float, headers: dict[str, str] | None = None, **_: Any):
            return httpx.AsyncClient(
                transport=httpx.MockTransport(self),
                headers=headers,
                timeout=httpx.Timeout(timeout, connect=connect_timeout),
            )

        with mock.patch.object(service_api, "new_async_client", client_factory), \
             mock.patch.multiple(settings, LLM_SERVICE_URL=url, LLM_SERVICE_API_KEY=api_key):
            catalog.reset()
            try:
                yield self
            finally:
                catalog.reset()

    # ------------------------------------------------------------------
    # 契約的行為（What the contract says）
    # ------------------------------------------------------------------

    def _endpoint(self, endpoint_id: str) -> dict[str, Any] | None:
        return next((endpoint for endpoint in self.endpoints if endpoint["id"] == endpoint_id), None)

    @staticmethod
    def _config_error(message: str) -> httpx.Response:
        return error_response(502, "LLM_CONFIG", message, "config", False)

    def _select(self, body: dict[str, Any], *, audio: bool = False) -> tuple[dict[str, Any], str | None] | httpx.Response:
        """照服務的規則檢查請求選的端點、模型與 effort（同 ``app.selection.check_selection``）。

        Check the endpoint, model and effort of a request by the service's rule. Returns the endpoint and the
        effort in effect, or the ``LLM_CONFIG`` response the service would give. The shared cases in
        ``llm-service/llm_service/docs/design/selection_cases.json`` keep this in step with the service.
        """
        endpoint_id = str(body.get("endpoint") or "").strip().lower()
        model = str(body.get("model") or "").strip()
        endpoint = self._endpoint(endpoint_id)
        if endpoint is None:
            return self._config_error(f"LLM 端點 '{endpoint_id}' 不存在：未在 LLM 服務的 .env 定義。")
        listed = endpoint["audio_models"] if audio else endpoint["models"]
        option = next((m for m in listed if m["name"] == model), None)
        if option is None:
            return self._config_error(
                f"模型 '{model}' 不在 LLM 端點 '{endpoint['id']}' 的{'音訊' if audio else ''}白名單內。"
            )
        if audio:
            return endpoint, None
        effort = body.get("effort")
        if not endpoint["supports_effort"]:
            if effort:
                return self._config_error(f"LLM 端點 '{endpoint['id']}'（{endpoint['type']}）不支援 effort，請不要帶 effort。")
            return endpoint, None
        allowed = option["efforts"]
        if body.get("omit_effort"):
            if allowed:
                return self._config_error(f"LLM 端點 '{endpoint['id']}' 的模型 '{model}' 必須帶 effort，不能用 omit_effort。")
            return endpoint, None
        if effort is not None:
            value = str(effort).strip().lower()
            if value not in allowed:
                return self._config_error(f"LLM 端點 '{endpoint['id']}' 的模型 '{model}' 不接受 effort '{effort}'。")
            return endpoint, value
        if not allowed:
            return endpoint, None
        if endpoint["default_effort"] not in allowed:
            return self._config_error(
                f"請求沒有給 effort，而 LLM 端點 '{endpoint['id']}' 的預設值不在模型 '{model}' 的白名單內。"
            )
        return endpoint, endpoint["default_effort"]

    def label(self, endpoint_id: str, model: str, effort: str | None) -> str:
        """服務對這個組合會回報的模型標籤。The label the service reports for a combination."""
        endpoint = self._endpoint(endpoint_id)
        prefix = endpoint["label"]["prefix"] if endpoint else f"({endpoint_id})"
        strip = endpoint["label"]["strip_model_prefix"] if endpoint else ""
        bare = model.removeprefix(strip) if strip else model
        return f"{prefix}{bare}" + (f"@{effort}" if effort else "")

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.timeouts.append(request.extensions.get("timeout", {}))
        path = request.url.path
        queued = self._queued.get(path)
        if queued:
            outcome = queued.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        if path == "/health":
            return httpx.Response(200, json={
                "status": "ok", "service": "llm-service", "version": "1.0.0",
                "contract_version": "1.0", "git_sha": self.git_sha,
            })
        if path == "/v1/endpoints":
            return httpx.Response(200, json={
                "config_version": self.config_version, "endpoints": self.endpoints, "skipped": self.skipped,
            })
        if path == "/v1/status":
            return httpx.Response(200, json={
                "service": "llm-service", "version": "1.0.0", "contract_version": "1.0", "git_sha": self.git_sha,
                "started_at": "2026-12-03T00:00:00+09:00", "app": "fluencytides",
                "endpoints": [
                    {
                        "id": endpoint["id"], "type": endpoint["type"], "ready": endpoint["ready"],
                        "problem": endpoint["problem"], "in_flight": 0, "queued": 0, "concurrency": 2,
                        "last_success_at": None, "last_failure_at": None, "last_failure_code": None, "detail": {},
                    }
                    for endpoint in self.endpoints
                ],
            })
        if path == "/v1/audio/structured":
            body = json.loads(self.multipart(request)["request"]["content"])
            selected = self._select(body, audio=True)
            if isinstance(selected, httpx.Response):
                return selected
            endpoint, _ = selected
            return httpx.Response(200, json={
                "request_id": body.get("request_id") or "generated",
                "parsed_data": self.audio_parsed_data,
                "raw_content": json.dumps(self.audio_parsed_data, ensure_ascii=False),
                "model_label": self.label(endpoint["id"], body["model"], None),
                "endpoint": endpoint["id"],
                "model": body["model"],
                "effort": None,
                "resolved_from": "request",
                "attempt_count": 1,
                "duration_ms": 34,
            })
        if path in ("/v1/structured", "/v1/check"):
            body = json.loads(request.content)
            # 兩條路都照服務的規則檢查白名單與 effort；試建檢查另外看端點能不能用（ready）
            # Both paths check the allowlist and effort as the service does; the trial check also checks readiness.
            selected = self._select(body, audio=path == "/v1/check" and bool(body.get("audio")))
            if isinstance(selected, httpx.Response):
                return selected
            endpoint, effort = selected
            body["model"] = body["model"].strip()
            label = self.label(endpoint["id"], body["model"], effort)
            if path == "/v1/check":
                if not endpoint["ready"]:
                    return error_response(502, "LLM_CONFIG", endpoint["problem"] or "端點還不能用。", "config", False)
                return httpx.Response(200, json={
                    "ok": True, "model_label": label, "endpoint": endpoint["id"], "model": body["model"],
                    "effort": effort, "detail": self.check_detail,
                })
            return httpx.Response(200, json={
                "request_id": body.get("request_id") or "generated",
                "parsed_data": self.parsed_data,
                "raw_content": json.dumps(self.parsed_data, ensure_ascii=False),
                "model_label": label,
                "endpoint": endpoint["id"],
                "model": body["model"],
                "effort": effort,
                "resolved_from": "request",
                "attempt_count": 1,
                "duration_ms": 12,
            }, headers={"X-Request-ID": body.get("request_id") or "generated"})
        return error_response(404, "LLM_REJECTED", "LLM 服務：404 Not Found。", "rejected", False)
