"""A client for the LLM service that depends on httpx only. Copy this file into your application.

只依賴 httpx 的 LLM 服務客戶端。把這個檔案複製到你的應用裡用。

It covers every endpoint of the contract (``llm_service/docs/design/api_reference.md``; the background mode is
shown for structured generation) and the three things a caller most easily gets wrong:

- **Read timeouts.** A generation keeps the connection open until the result is back, which can take minutes.
  The read timeout of each generation is the endpoint's ``max_duration_seconds`` plus slack for queueing.
- **Retries.** Only a request that never reached the service is sent again. A timeout or a dropped connection
  after sending is not: the service may still be generating, and sending again would run the request twice.
- **Errors.** Every error of the service has the same body. It is raised as :class:`LLMServiceRequestError`
  with the code, the kind and whether it is worth retrying later; the message is the service's own.
- **Half a choice.** An endpoint without a model (or the reverse) is refused here with ``ValueError``, as the
  service would refuse it, instead of quietly falling back to the default model.

它涵蓋契約（``llm_service/docs/design/api_reference.md``）的每一個端點（背景模式以結構化生成示範），以及呼叫端
最容易做錯的三件事：

- **讀取逾時。** 生成會讓連線開著等到結果回來，可能要好幾分鐘。每次生成的讀取逾時是端點的
  ``max_duration_seconds`` 再加上排隊的餘裕。
- **重試。** 只有根本沒有送到服務的請求才重送。送出之後才逾時或中斷的不重送：服務可能還在生成，重送會讓同一個
  請求跑兩次。
- **錯誤。** 服務的每一種錯誤都是同一種 body。這裡把它拋成 :class:`LLMServiceRequestError`，帶著代碼、類型與
  「之後值不值得再試」；訊息是服務自己寫的。
- **只給一半的選擇。** 只給端點沒給模型（或反過來）時，這裡直接拋 ``ValueError``，和服務一樣拒絕，不會悄悄改用
  預設模型。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Any

import httpx

#: Seconds added to an endpoint's ``max_duration_seconds`` for the read timeout: a busy endpoint makes requests
#: wait in line, and that wait is not part of ``max_duration_seconds``.
#: 讀取逾時在端點的 ``max_duration_seconds`` 之外多加的秒數：端點忙的時候請求要排隊，排隊的時間不算在裡面。
QUEUE_SLACK_SECONDS = 120.0

#: The read timeout used when the endpoint's own limit is unknown; long enough for a command-line endpoint.
#: 不知道端點自己的上限時用的讀取逾時；足夠命令列類的端點。
FALLBACK_GENERATION_TIMEOUT = 2900.0

#: The read timeout of a generation with audio (the service gives up after two minutes).
#: 帶音檔的生成的讀取逾時（服務自己兩分鐘就會放棄）。
AUDIO_GENERATION_TIMEOUT = 300.0

#: The read timeout of the quick calls (listing endpoints, status, defaults, a config check).
#: 快的呼叫（列端點、狀態、預設模型、設定檢查）的讀取逾時。
QUICK_TIMEOUT = 30.0

#: How many times a request that never reached the service is sent in all, and the waits between the attempts.
#: 沒有送到服務的請求總共送幾次，以及兩次之間等多久。
CONNECT_ATTEMPTS = 3
CONNECT_BACKOFF_SECONDS = (0.5, 1.0)


class LLMServiceRequestError(Exception):
    """A request to the LLM service failed.

    對 LLM 服務的請求失敗了。

    Attributes:
        error_code: the service's error code (``LLM_QUOTA``, ``LLM_REFUSAL``, …), or a ``CLIENT_*`` code for a
            failure of the link itself (``CLIENT_UNREACHABLE``, ``CLIENT_TIMEOUT``, ``CLIENT_BAD_RESPONSE``)
            服務的錯誤代碼（``LLM_QUOTA``、``LLM_REFUSAL``…）；連線本身的失敗是 ``CLIENT_*``
            （``CLIENT_UNREACHABLE``、``CLIENT_TIMEOUT``、``CLIENT_BAD_RESPONSE``）
        message: the message, to show or log as it is
            訊息；原樣顯示或記錄
        kind: the failure kind (``quota``, ``timeout``, …); ``None`` for content problems
            失敗類型（``quota``、``timeout``…）；內容問題為 ``None``
        retryable: whether trying again later may succeed; ``None`` when unknown
            之後再試一次有沒有可能成功；不知道時為 ``None``
        status_code: the HTTP status code; ``None`` when no answer came back
            HTTP 狀態碼；沒有得到回答時為 ``None``
        request_id: the request ID of the failed request, when the service reported one
            失敗的那個請求的請求 ID（服務有回報時）
    """

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        kind: str | None = None,
        retryable: bool | None = None,
        status_code: int | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.kind = kind
        self.retryable = retryable
        self.status_code = status_code
        self.request_id = request_id

    @property
    def is_content_problem(self) -> bool:
        """Whether the model answered but the answer cannot be used (a refusal, empty or invalid output).

        是不是「模型有回答、但回答不能用」（拒答、空的或不合格的輸出）。

        A batch job should record the item as skipped and go on rather than stop. ``LLM_REFUSAL`` will usually
        fail the same way again; ``LLM_RETRY_EXHAUSTED`` (``retryable`` is ``True``) may pass on a later run.

        批次的工作應該把這一筆記成跳過、繼續做下一筆，不要整批停下來。``LLM_REFUSAL`` 再送多半還是一樣；
        ``LLM_RETRY_EXHAUSTED``（``retryable`` 為 ``True``）之後重跑有機會成功。
        """
        return self.error_code in ("LLM_REFUSAL", "LLM_RETRY_EXHAUSTED")


@dataclass(frozen=True)
class StructuredResult:
    """The outcome of a structured generation.

    一次結構化生成的結果。

    Attributes:
        parsed_data: the JSON object the model produced. Validate it yourself (for example with Pydantic).
            模型產生的 JSON 物件。請自己驗證（例如用 Pydantic）。
        raw_content: the model's raw text
            模型的原始文字
        model_label: the label of the model that really produced it; record this, not what you asked for
            實際生成的那個模型的標籤；要記錄的是這個，不是你要求的那個
        request_id: the request ID
            請求 ID
        raw: the whole answer of the service
            服務的完整回答
    """

    parsed_data: dict[str, Any]
    raw_content: str
    model_label: str
    request_id: str
    raw: dict[str, Any]


@dataclass(frozen=True)
class TextResult:
    """The outcome of a plain-text generation.

    一次純文字生成的結果。

    Attributes:
        text: the text the model answered
            模型回答的文字
        model_label: the label of the model that really produced it
            實際生成的那個模型的標籤
        request_id: the request ID
            請求 ID
        raw: the whole answer of the service
            服務的完整回答
    """

    text: str
    model_label: str
    request_id: str
    raw: dict[str, Any]


class LLMService:
    """An async client for the LLM service.

    LLM 服務的非同步客戶端。

    One instance can be shared by the whole application. It keeps no connection open between calls.

    整個應用可以共用一個實例。兩次呼叫之間不會留著連線。
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Remember where the service is and which key to use.

        記下服務在哪裡、用哪一把 key。

        Args:
            base_url: the service's address, for example ``http://llm-service:8100``
                服務的位址，例如 ``http://llm-service:8100``
            api_key: this application's API key (the service's ``LLMSVC_API_KEYS__<APP>__KEY``)
                這個應用的 API key（服務的 ``LLMSVC_API_KEYS__<應用>__KEY``）
            transport: a replacement transport, for tests (``httpx.MockTransport``)
                替換用的傳輸層，測試用（``httpx.MockTransport``）
        """
        self._base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._transport = transport
        self._durations: dict[str, float] = {}

    # ------------------------------------------------------------------
    # 一個請求（One request）
    # ------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        read_timeout: float = QUICK_TIMEOUT,
        json_body: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send one request and return the JSON object of a successful answer.

        發一個請求，回傳成功回答的 JSON 物件。

        Raises:
            LLMServiceRequestError: on any failure
                任何失敗
        """
        timeout = httpx.Timeout(read_timeout, connect=5.0)
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            try:
                async with httpx.AsyncClient(
                    timeout=timeout, headers=self._headers, transport=self._transport
                ) as client:
                    response = await client.request(
                        method, f"{self._base_url}{path}", json=json_body, data=data, files=files, params=params
                    )
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                # 連線沒有建立：請求一定沒送到，可以安全地重送
                # The connection was never made, so the request never arrived and can be sent again.
                if attempt < CONNECT_ATTEMPTS:
                    await asyncio.sleep(CONNECT_BACKOFF_SECONDS[attempt - 1])
                    continue
                raise LLMServiceRequestError(
                    "CLIENT_UNREACHABLE",
                    f"連不上 LLM 服務（{type(error).__name__}，已經試了 {CONNECT_ATTEMPTS} 次）。",
                    kind="unreachable",
                    retryable=True,
                ) from error
            except httpx.TimeoutException as error:
                # 送出之後才逾時：服務可能還在跑，不重送
                # A timeout after sending: the service may still be running, so this is not sent again.
                # retryable 是 None：照著它立刻重送的話，同一個請求可能跑兩次、花兩次額度
                # retryable is None: sending again at once may run the request twice and spend twice.
                raise LLMServiceRequestError(
                    "CLIENT_TIMEOUT",
                    f"等 LLM 服務的回答等到逾時（{read_timeout:g} 秒）；服務可能還在執行這個請求，請不要立刻重送。"
                    "沒辦法讓連線開這麼久的話，改用背景模式（structured_in_background）。",
                    kind="timeout",
                    retryable=None,
                ) from error
            except httpx.HTTPError as error:
                raise LLMServiceRequestError(
                    "CLIENT_BAD_RESPONSE",
                    f"和 LLM 服務的連線中斷（{type(error).__name__}）；服務可能已經執行了這個請求，請不要立刻重送。",
                    kind="upstream",
                    retryable=None,
                ) from error
            return self._read(response)
        raise AssertionError("unreachable")

    @staticmethod
    def _read(response: httpx.Response) -> dict[str, Any]:
        """Return the body of a successful answer, or raise the error the service reported.

        回傳成功回答的 body，或把服務回報的錯誤拋出。
        """
        try:
            body = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = None
        if response.is_success and isinstance(body, dict):
            return body
        if isinstance(body, dict) and isinstance(body.get("error_code"), str):
            raise LLMServiceRequestError(
                body["error_code"],
                str(body.get("message") or ""),
                kind=body.get("kind"),
                retryable=body.get("retryable"),
                status_code=response.status_code,
                request_id=response.headers.get("X-Request-ID"),
            )
        # 不是契約的格式：多半是服務前面的代理回了自己的頁面
        # Not the contract's format: usually a proxy in front of the service answered with its own page.
        raise LLMServiceRequestError(
            "CLIENT_BAD_RESPONSE",
            f"LLM 服務的回應不是契約的格式（HTTP {response.status_code}）。",
            kind="upstream",
            retryable=response.status_code >= 500,
            status_code=response.status_code,
        )

    # ------------------------------------------------------------------
    # 查詢（Queries）
    # ------------------------------------------------------------------

    async def health(self) -> dict[str, Any]:
        """Ask whether the service is alive and which build it is (no key needed).

        問服務是否活著、是哪一版（不用 key）。
        """
        return await self._request("GET", "/health", read_timeout=5.0)

    async def endpoints(self) -> dict[str, Any]:
        """List the endpoints this key may use, and remember how long each one can run.

        列出這把 key 可以用的端點，並記下每個端點最久會跑多久。

        Returns:
            ``config_version``, ``endpoints`` and ``skipped``; show ``endpoints`` whose ``listed`` is true
            ``config_version``、``endpoints`` 與 ``skipped``；``listed`` 為 true 的端點才列給使用者選
        """
        body = await self._request("GET", "/v1/endpoints")
        self._durations = {
            item["id"]: float(item["max_duration_seconds"])
            for item in body.get("endpoints", [])
            if isinstance(item.get("max_duration_seconds"), (int, float))
        }
        return body

    async def status(self) -> dict[str, Any]:
        """Return the live state of the service and its endpoints.

        回傳服務與各端點目前的狀態。
        """
        return await self._request("GET", "/v1/status")

    async def check(self, endpoint: str, model: str, *, effort: str | None = None, audio: bool = False) -> dict[str, Any]:
        """Ask whether a combination can be used, without calling the model.

        問一個組合能不能用；不會呼叫模型。

        Raises:
            LLMServiceRequestError: with code ``LLM_CONFIG`` when it cannot (the message says why)
                不能用時代碼是 ``LLM_CONFIG``（訊息說明原因）
        """
        body: dict[str, Any] = {"endpoint": endpoint, "model": model, "audio": audio, "probe": "config"}
        if effort:
            body["effort"] = effort
        return await self._request("POST", "/v1/check", json_body=body)

    # ------------------------------------------------------------------
    # 預設模型（The default model）
    # ------------------------------------------------------------------

    async def defaults(self) -> dict[str, Any]:
        """Return the default models in effect for this key.

        回傳這把 key 目前生效的預設模型。
        """
        return await self._request("GET", "/v1/defaults")

    async def set_text_default(
        self, endpoint: str, model: str, *, effort: str | None = None, service_wide: bool = False
    ) -> dict[str, Any]:
        """Set the default model of text generation, for this key or for the whole service.

        設定文字生成的預設模型：這把 key 自己的，或整個服務共用的。

        Args:
            endpoint: the endpoint ID
                端點 ID
            model: the model name
                模型名
            effort: the effort; ``None`` lets the service decide as for a request without effort
                effort；``None`` 由服務決定，和請求沒給 effort 時相同
            service_wide: set the default shared by every application (this key needs admin rights)
                設定所有應用共用的預設（這把 key 要有管理權限）
        """
        body: dict[str, Any] = {"endpoint": endpoint, "model": model}
        if effort:
            body["effort"] = effort
        params = {"scope": "service"} if service_wide else None
        return await self._request("PUT", "/v1/defaults/text", json_body=body, params=params)

    async def set_audio_default(self, endpoint: str, model: str, *, service_wide: bool = False) -> dict[str, Any]:
        """Set the default model of generation with an audio file, for this key or for the whole service.

        設定帶音檔的生成的預設模型：這把 key 自己的，或整個服務共用的。

        Args:
            endpoint: the endpoint ID
                端點 ID
            model: the model name; it must be in the endpoint's audio allowlist
                模型名；必須在端點的音訊白名單內
            service_wide: set the default shared by every application (this key needs admin rights)
                設定所有應用共用的預設（這把 key 要有管理權限）
        """
        params = {"scope": "service"} if service_wide else None
        body = {"endpoint": endpoint, "model": model}
        return await self._request("PUT", "/v1/defaults/audio", json_body=body, params=params)

    async def clear_default(self, slot: str, *, service_wide: bool = False) -> dict[str, Any]:
        """Remove a default that was set through the API (``slot`` is ``text`` or ``audio``).

        拿掉用 API 設定的預設（``slot`` 是 ``text`` 或 ``audio``）。
        """
        params = {"scope": "service"} if service_wide else None
        return await self._request("DELETE", f"/v1/defaults/{slot}", params=params)

    # ------------------------------------------------------------------
    # 生成（Generation）
    # ------------------------------------------------------------------

    def _generation_timeout(self, endpoint: str | None) -> float:
        """Return the read timeout for a generation on an endpoint.

        回傳在某個端點生成時的讀取逾時。
        """
        duration = self._durations.get(endpoint or "")
        return duration + QUEUE_SLACK_SECONDS if duration else FALLBACK_GENERATION_TIMEOUT

    @staticmethod
    def _choice(endpoint: str | None, model: str | None, effort: str | None) -> dict[str, Any]:
        """Build the part of a body that names the model; nothing at all means "use the default model".

        組出 body 裡指定模型的那一段；什麼都不給表示「用預設模型」。

        Raises:
            ValueError: if only one of ``endpoint`` and ``model`` is given, or an effort is given without a model
                (the service refuses both)
                若 ``endpoint`` 與 ``model`` 只給了一個，或沒有模型卻給了 effort（服務兩種都會拒絕）
        """
        if bool(endpoint) != bool(model):
            raise ValueError("endpoint 與 model 要一起給，或兩個都不給（都不給就用預設模型）")
        if effort and not model:
            raise ValueError("沒有指定 model 時不能給 effort：effort 跟著預設模型走")
        body: dict[str, Any] = {}
        if endpoint and model:
            body.update(endpoint=endpoint, model=model)
            if effort:
                body["effort"] = effort
        return body

    async def structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, Any],
        *,
        endpoint: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> StructuredResult:
        """Generate JSON that conforms to a schema, waiting for the result.

        生成一份符合 schema 的 JSON，等到結果回來。

        Args:
            system_prompt: the system prompt
                系統提示
            user_prompt: the user input
                使用者輸入
            response_schema: the JSON Schema of the answer (a Pydantic ``model_json_schema()`` works as it is)
                回答的 JSON Schema（Pydantic 的 ``model_json_schema()`` 可以直接用）
            endpoint: the endpoint ID; give it together with ``model``, or leave both out to use the default
                model
                端點 ID；和 ``model`` 一起給，或兩個都不給（用預設模型）
            model: the model name
                模型名
            effort: the effort, for endpoints that take one
                effort（支援的端點才有）
            metadata: labels for the service's logs
                給服務的 log 用的標記

        Returns:
            the result
            結果

        Raises:
            LLMServiceRequestError: on any failure; see ``error_code``, ``kind`` and ``retryable``
                任何失敗；見 ``error_code``、``kind`` 與 ``retryable``
            ValueError: if only one of ``endpoint`` and ``model`` is given, or ``effort`` without a model
                若 ``endpoint`` 與 ``model`` 只給了一個，或沒有模型卻給了 ``effort``
        """
        body = {
            **self._choice(endpoint, model, effort),
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "response_schema": response_schema,
            "request_id": str(uuid.uuid4()),
            "metadata": metadata or {},
        }
        answer = await self._request(
            "POST", "/v1/structured", json_body=body, read_timeout=self._generation_timeout(endpoint)
        )
        return StructuredResult(
            parsed_data=answer["parsed_data"],
            raw_content=answer["raw_content"],
            model_label=answer["model_label"],
            request_id=answer["request_id"],
            raw=answer,
        )

    async def text(
        self,
        user_prompt: str,
        *,
        system_prompt: str = "",
        endpoint: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        temperature: float | None = None,
        metadata: dict[str, str] | None = None,
    ) -> TextResult:
        """Generate plain text, waiting for the result.

        生成一段純文字，等到結果回來。

        Only endpoints whose ``supports_text`` is true take this (see :meth:`endpoints`).

        只有 ``supports_text`` 為 true 的端點可以用（見 :meth:`endpoints`）。

        Raises:
            LLMServiceRequestError: on any failure; ``LLM_CONFIG`` when the endpoint has no plain-text generation
                任何失敗；端點不支援純文字時是 ``LLM_CONFIG``
            ValueError: if only one of ``endpoint`` and ``model`` is given, or ``effort`` without a model
                若 ``endpoint`` 與 ``model`` 只給了一個，或沒有模型卻給了 ``effort``
        """
        body: dict[str, Any] = {
            **self._choice(endpoint, model, effort),
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "request_id": str(uuid.uuid4()),
            "metadata": metadata or {},
        }
        if temperature is not None:
            body["temperature"] = temperature
        answer = await self._request("POST", "/v1/text", json_body=body, read_timeout=self._generation_timeout(endpoint))
        return TextResult(
            text=answer["text"], model_label=answer["model_label"], request_id=answer["request_id"], raw=answer
        )

    async def audio_structured(
        self,
        system_prompt: str,
        response_schema: dict[str, Any],
        audio: bytes,
        *,
        filename: str = "audio.ogg",
        content_type: str = "audio/ogg",
        user_prompt: str | None = None,
        endpoint: str | None = None,
        model: str | None = None,
    ) -> StructuredResult:
        """Generate JSON about an audio file (OGG, WAV or MP3).

        就一段音檔生成 JSON（OGG、WAV 或 MP3）。

        Raises:
            LLMServiceRequestError: on any failure
                任何失敗
            ValueError: if only one of ``endpoint`` and ``model`` is given
                若 ``endpoint`` 與 ``model`` 只給了一個
        """
        request: dict[str, Any] = {
            **self._choice(endpoint, model, None),
            "system_prompt": system_prompt,
            "response_schema": response_schema,
            "request_id": str(uuid.uuid4()),
        }
        if user_prompt:
            request["user_prompt"] = user_prompt
        answer = await self._request(
            "POST",
            "/v1/audio/structured",
            data={"request": json.dumps(request, ensure_ascii=False)},
            files={"audio": (filename, audio, content_type)},
            read_timeout=AUDIO_GENERATION_TIMEOUT,
        )
        return StructuredResult(
            parsed_data=answer["parsed_data"],
            raw_content=answer["raw_content"],
            model_label=answer["model_label"],
            request_id=answer["request_id"],
            raw=answer,
        )

    # ------------------------------------------------------------------
    # 非同步模式（The async mode）
    # ------------------------------------------------------------------

    async def structured_in_background(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, Any],
        *,
        endpoint: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        request_id: str | None = None,
    ) -> str:
        """Start a structured generation in the background and return its request ID.

        在背景開始一次結構化生成，回傳它的請求 ID。

        Use this when the caller cannot keep one connection open for minutes. The request ID is made here, so
        that a lost answer to this call can be recovered by sending again with the same ID: the service does not
        run a request ID twice.

        呼叫端沒辦法讓一條連線開著好幾分鐘時用它。請求 ID 是在這裡產生的：這次呼叫的回答如果掉了，用同一個 ID
        再送一次就接得回來，服務不會把同一個請求 ID 跑兩次。

        Returns:
            the request ID to give to :meth:`wait_for_result`
            要交給 :meth:`wait_for_result` 的請求 ID

        Raises:
            LLMServiceRequestError: if the request is refused at once (a wrong choice, no room for more
                background requests)
                若請求當下就被拒絕（選擇有誤、背景的請求太多）
            ValueError: if only one of ``endpoint`` and ``model`` is given, or ``effort`` without a model
                若 ``endpoint`` 與 ``model`` 只給了一個，或沒有模型卻給了 ``effort``
        """
        request_id = request_id or str(uuid.uuid4())
        body = {
            **self._choice(endpoint, model, effort),
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "response_schema": response_schema,
            "request_id": request_id,
            "mode": "async",
        }
        await self._request("POST", "/v1/structured", json_body=body)
        return request_id

    async def wait_for_result(self, request_id: str, *, give_up_after: float = 3600.0) -> dict[str, Any]:
        """Wait for a background request to end and return the body the synchronous call would have answered.

        等一個背景的請求結束，回傳同步呼叫本來會回的 body。

        Each poll lets the service hold the answer for up to 30 seconds, so this does not spin.

        每次查詢都讓服務最多等 30 秒才回答，所以不會空轉。

        Args:
            request_id: the ID from :meth:`structured_in_background`
                ``structured_in_background`` 回傳的 ID
            give_up_after: stop waiting after this many seconds
                等超過這麼多秒就放棄

        Returns:
            the result body
            結果的 body

        Raises:
            LLMServiceRequestError: with the error the request ended with; ``LLM_REJECTED`` (404) when the
                service no longer knows the request (expired, or the service restarted); ``CLIENT_TIMEOUT``
                when ``give_up_after`` passes
                請求最後的錯誤；服務已經不認得這個請求時（過期，或服務重啟過）是 ``LLM_REJECTED``（404）；超過
                ``give_up_after`` 時是 ``CLIENT_TIMEOUT``
        """
        deadline = asyncio.get_running_loop().time() + give_up_after
        while True:
            status = await self._request(
                "GET", f"/v1/requests/{request_id}", params={"wait": 30}, read_timeout=45.0
            )
            if status["status"] == "done":
                return status["result"]
            if status["status"] == "failed":
                error = status["error"] or {}
                raise LLMServiceRequestError(
                    str(error.get("error_code") or "LLM_SERVICE_ERROR"),
                    str(error.get("message") or ""),
                    kind=error.get("kind"),
                    retryable=error.get("retryable"),
                    status_code=status.get("http_status"),
                    request_id=request_id,
                )
            if asyncio.get_running_loop().time() >= deadline:
                raise LLMServiceRequestError(
                    "CLIENT_TIMEOUT",
                    f"背景的請求 {request_id} 等了 {give_up_after:g} 秒還沒結束。",
                    kind="timeout",
                    retryable=True,
                    request_id=request_id,
                )
