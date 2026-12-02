"""The HTTP layer between the backend and the LLM service.

後端與 LLM 服務之間的 HTTP 層。

The LLM service (``llm-service/`` in this repository) holds the provider keys, the SDKs and the command-line
tools; the backend only sends it "this endpoint, this model, these prompts". This module is the one place that
talks to it: it adds the API key, turns the service's error responses back into the very error classes the
backend raised when the clients ran in-process, and retries only when a request never reached the service. The
contract is ``llm-service/llm_service/docs/design/api_reference.md``.

LLM 服務（本 repo 的 ``llm-service/``）握有模型商的金鑰、SDK 與命令列工具；後端只告訴它「這個端點、這個模型、
這些提示詞」。這個模組是唯一和它往來的地方：加上 API key、把服務的錯誤回應還原成客戶端還在行程內執行時後端拋的
同一批錯誤類別，而且只在請求根本沒有送到服務時才重試。契約在
``llm-service/llm_service/docs/design/api_reference.md``。

Retries happen in one layer only. The service already retries the model provider (the network level and the
content level), so the backend resends a request only when it never arrived (refused, DNS failure, a timeout
while connecting). A request that was sent and then timed out or was cut off is never resent: the service may
still be running it, and sending it again would spend the quota twice.

重試只在一層做。服務已經會對模型商重試（網路層與內容層），所以後端只在請求沒有送到時才重送（連線被拒、DNS 失敗、
連線階段逾時）。送出之後才逾時或中斷的請求絕不重送：服務可能還在跑，重送會多花一次額度。
"""

from __future__ import annotations

import json as json_module
import logging
from collections.abc import Mapping
from typing import Any

import httpx

from app.core.config import settings
from app.core.exceptions import (
    FailureKind,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
)
from app.infrastructure.outbound import Failure, RetryPolicy, Target, call, default_message
from app.infrastructure.outbound.http import CONNECT_TIMEOUT, new_async_client
from app.infrastructure.outbound.httpx_errors import classify_httpx

logger = logging.getLogger(__name__)

#: The name of the service in logs and in the messages of errors the backend itself produces. Messages that
#: start with it are about the link to the service, not about the model provider behind it.
#: log 與後端自己產生的錯誤訊息裡的服務名稱。以它開頭的訊息說的是和服務之間的連線，不是服務後面的模型商。
SERVICE_LABEL = "LLM 服務"

#: Only a request that never reached the service is sent again: three attempts, waiting 0.5 and 1 second.
#: 只有沒有送到服務的請求才重送：共三次，等 0.5 與 1 秒。
REQUEST_POLICY = RetryPolicy(attempts=3, base_delay=0.5, retry_on=frozenset({FailureKind.UNREACHABLE}))

#: The read timeout of the quick calls (listing endpoints, a config check, status), in seconds.
#: 快的呼叫（列端點、設定檢查、狀態）的讀取逾時秒數。
QUICK_TIMEOUT = 30.0

#: Slack added to an endpoint's ``max_duration_seconds`` for the read timeout of a generation: the service makes
#: a request wait in line when the endpoint is busy, and that wait is not part of ``max_duration_seconds``.
#: 生成的讀取逾時在端點的 ``max_duration_seconds`` 之外多加的餘裕：端點忙的時候服務會讓請求排隊，排隊的時間不算
#: 在 ``max_duration_seconds`` 裡。
QUEUE_SLACK_SECONDS = 120.0

#: The read timeout of a generation with audio, in seconds. The service tries the model twice at most, 120
#: seconds in all, and may first convert the audio (60 seconds at most) and make the request wait in line.
#: 帶音檔的生成的讀取逾時秒數。服務最多試兩次、總共 120 秒，之前可能還要轉檔（最多 60 秒）與排隊。
AUDIO_GENERATION_TIMEOUT = 300.0

#: The read timeout of a generation when the endpoint's own limit is not known (the endpoint list could not be
#: fetched): long enough for a command-line endpoint's worst case.
#: 不知道端點自己的上限時（抓不到端點清單）生成的讀取逾時：足夠命令列類端點的最壞情況。
FALLBACK_GENERATION_TIMEOUT = 2900.0

_CODE_REFUSAL = "LLM_REFUSAL"
_CODE_RETRY_EXHAUSTED = "LLM_RETRY_EXHAUSTED"


def _describe_failure(failure: Failure, attempts_made: int) -> str:
    """Word a failed request to the service, saying what to check for the kinds a person can fix.

    把對服務的請求失敗寫成訊息；使用者能處理的類型附上該檢查什麼。
    """
    message = default_message(SERVICE_LABEL, failure, attempts_made)
    if failure.kind is FailureKind.UNREACHABLE:
        return f"{message}。請確認 LLM 服務已經啟動，而且 LLM_SERVICE_URL（{service_url() or '未設定'}）指向它。"
    if failure.kind is FailureKind.TIMEOUT:
        return f"{message}。LLM 服務可能還在處理這個請求，請不要立刻重送。"
    return message


_TARGET = Target(error=LLMServiceError, label=SERVICE_LABEL, describe=_describe_failure)


def service_url() -> str:
    """Return the base URL of the LLM service from the settings, without a trailing slash.

    回傳設定裡 LLM 服務的網址，結尾不帶斜線。

    Returns:
        ``LLM_SERVICE_URL`` stripped; an empty string when it is not set
        去掉空白的 ``LLM_SERVICE_URL``；沒有設定時為空字串
    """
    return (settings.LLM_SERVICE_URL or "").strip().rstrip("/")


def error_from_response(body: Mapping[str, Any]) -> LLMServiceError:
    """Rebuild the error the service reported, as the class the backend raised for it in-process.

    把服務回報的錯誤還原成後端在行程內執行時拋的同一個類別。

    ``error_code``, ``kind`` and ``message`` decide the class: a failure with a kind is built with
    ``LLMServiceError.of`` (which picks ``LLMQuotaError`` for quota and rate limiting,
    ``LLMServiceUnavailableError`` for an upstream failure); the two content problems have a class each and no
    kind. The message is taken as it is: the generation scripts match substrings of it.

    ``error_code``、``kind``、``message`` 決定類別：有類型的失敗以 ``LLMServiceError.of`` 建立（額度與限速會挑到
    ``LLMQuotaError``，對方出錯會挑到 ``LLMServiceUnavailableError``）；兩種內容問題各有自己的類別、沒有類型。
    訊息原樣採用：生成腳本會比對其中的子字串。

    Args:
        body: the JSON body of an error response in the contract's format
            契約格式的錯誤回應的 JSON body

    Returns:
        the error to raise; an unclassified ``LLMServiceError`` when the body names no kind the backend knows
        要拋出的錯誤；body 沒有後端認得的類型時是沒有分類的 ``LLMServiceError``
    """
    code = str(body.get("error_code") or "")
    message = str(body.get("message") or "LLM 服務回報了沒有訊息的錯誤。")
    if code == _CODE_REFUSAL:
        return LLMRefusalError(message)
    if code == _CODE_RETRY_EXHAUSTED:
        return LLMRetryExhaustedError(message)
    kind = body.get("kind")
    if kind:
        try:
            return LLMServiceError.of(FailureKind(kind), message)
        except ValueError:
            # 服務比後端新、回了後端不認得的類型：當成沒有分類的失敗，訊息照舊
            # The service is newer and named a kind this backend does not know.
            logger.error("LLM 服務回報了後端不認得的失敗類型 %r（error_code=%s）。", kind, code)
    return LLMServiceError(message)


def _is_contract_error(body: object) -> bool:
    """Return whether a JSON body is an error response in the contract's format.

    回傳一個 JSON body 是不是契約格式的錯誤回應。
    """
    return isinstance(body, dict) and isinstance(body.get("error_code"), str) and isinstance(body.get("message"), str)


def _read_response(response: httpx.Response, action: str) -> dict[str, Any]:
    """Return the JSON object of a successful response, or raise the error the response stands for.

    回傳成功回應的 JSON 物件；否則拋出這個回應代表的錯誤。

    Raises:
        LLMServiceError: the error the service reported, or one the backend words itself when the body is not in
            the contract's format (a proxy's error page, a crash)
            服務回報的錯誤；body 不是契約格式時（代理的錯誤頁、服務崩潰）是後端自己寫的錯誤
    """
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.is_success:
        if isinstance(body, dict) and not _is_contract_error(body):
            return body
        raise LLMServiceError.of(
            FailureKind.UPSTREAM,
            f"{SERVICE_LABEL} 的回應不是契約的格式（{action}，HTTP {response.status_code}）。",
        )
    if _is_contract_error(body):
        raise error_from_response(body)
    if response.status_code in (401, 403):
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"{SERVICE_LABEL} 拒絕了這個請求（HTTP {response.status_code}）。"
            "請確認 LLM_SERVICE_API_KEY 和 LLM 服務的 LLMSVC_API_KEYS 一致。",
        )
    raise LLMServiceError.of(
        FailureKind.UPSTREAM,
        f"{SERVICE_LABEL} 的回應不是契約的格式（{action}，HTTP {response.status_code}）；"
        "可能是中間的代理回的錯誤頁，或 LLM 服務本身出錯，詳見 LLM 服務的 log。",
    )


async def request(
    method: str,
    path: str,
    *,
    action: str,
    read_timeout: float = QUICK_TIMEOUT,
    json: Mapping[str, Any] | None = None,
    data: Mapping[str, str] | None = None,
    files: Mapping[str, tuple[str, bytes, str]] | None = None,
) -> dict[str, Any]:
    """Send one request to the LLM service and return the JSON object of its answer.

    對 LLM 服務發一個請求，回傳它回答的 JSON 物件。

    A request that never reached the service is sent again, up to three attempts. Everything else ends the call:
    an error the service reported is raised as the class it stands for, and a timeout or a broken connection
    after sending is raised without resending.

    沒有送到服務的請求會重送，最多三次。其他情況都直接結束：服務回報的錯誤以它代表的類別拋出；送出之後才逾時或
    中斷則不重送、直接拋出。

    Args:
        method: the HTTP method
            HTTP 方法
        path: the path under the service's base URL, starting with ``/``
            服務網址底下的路徑，以 ``/`` 開頭
        action: what is being done, for logs and error messages
            在做什麼，log 與錯誤訊息用
        read_timeout: how long to wait for the answer, in seconds; for a generation, the endpoint's
            ``max_duration_seconds`` plus :data:`QUEUE_SLACK_SECONDS`
            等回答的秒數；生成時是端點的 ``max_duration_seconds`` 加上 :data:`QUEUE_SLACK_SECONDS`
        json: the JSON body, or ``None``
            JSON body，或 ``None``
        data: form fields of a multipart request, or ``None``
            multipart 請求的表單欄位，或 ``None``
        files: file parts of a multipart request as ``name → (filename, content, content type)``, or ``None``
            multipart 請求的檔案部分，``名稱 → (檔名, 內容, 內容類型)``，或 ``None``

    Returns:
        the JSON object of a successful answer
        成功回答的 JSON 物件

    Raises:
        LLMServiceError: if ``LLM_SERVICE_URL`` is not set (kind ``CONFIG``), the service cannot be reached
            (``UNREACHABLE``), does not answer in time (``TIMEOUT``), answers something that is not the
            contract's format (``UPSTREAM``), or reports an error of its own (the class it stands for)
            若 ``LLM_SERVICE_URL`` 沒有設定（類型 ``CONFIG``）、連不上服務（``UNREACHABLE``）、等不到回答
            （``TIMEOUT``）、回答不是契約的格式（``UPSTREAM``），或服務自己回報了錯誤（它代表的那個類別）
    """
    base_url = service_url()
    if not base_url:
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            "LLM_SERVICE_URL 未設定：後端不知道 LLM 服務在哪裡（例如 http://llm-service:8100）。",
        )
    headers = {"Authorization": f"Bearer {(settings.LLM_SERVICE_API_KEY or '').strip()}"}

    async def send() -> dict[str, Any]:
        # 每個請求用自己的客戶端：同一個網路內建立連線只要幾毫秒，而共用的客戶端會綁在建立它的事件迴圈上
        # （腳本與測試會開好幾個迴圈）
        # A client per request: connecting inside one network takes milliseconds, and a shared client would be
        # bound to the event loop that created it.
        async with new_async_client(timeout=read_timeout, connect_timeout=CONNECT_TIMEOUT, headers=headers) as client:
            response = await client.request(method, f"{base_url}{path}", json=json, data=data, files=files)
        return _read_response(response, action)

    return await call(send, target=_TARGET, action=action, classify=classify_httpx, policy=REQUEST_POLICY)


def generation_timeout(max_duration_seconds: float | None) -> float:
    """Return the read timeout for a generation on an endpoint.

    回傳在某個端點上生成時的讀取逾時。

    Args:
        max_duration_seconds: the endpoint's ``max_duration_seconds`` from the service; ``None`` when unknown
            服務回報的這個端點的 ``max_duration_seconds``；不知道時為 ``None``

    Returns:
        the endpoint's limit plus slack for queueing, or a long fallback when the limit is unknown
        端點的上限加上排隊的餘裕；不知道上限時是一個夠長的後備值
    """
    if max_duration_seconds is None or max_duration_seconds <= 0:
        return FALLBACK_GENERATION_TIMEOUT
    return float(max_duration_seconds) + QUEUE_SLACK_SECONDS


async def fetch_endpoints() -> dict[str, Any]:
    """Fetch the endpoints this backend's key may use (``GET /v1/endpoints``).

    取得這個後端的 key 可以用的端點（``GET /v1/endpoints``）。

    Returns:
        ``config_version``, ``endpoints`` and ``skipped`` as the service answers them
        服務回答的 ``config_version``、``endpoints`` 與 ``skipped``

    Raises:
        LLMServiceError: see :func:`request`
            見 :func:`request`
    """
    return await request("GET", "/v1/endpoints", action="列出端點")


async def fetch_status() -> dict[str, Any]:
    """Fetch the state of the service and its endpoints (``GET /v1/status``).

    取得服務與各端點的狀態（``GET /v1/status``）。

    Returns:
        the service's answer
        服務的回答

    Raises:
        LLMServiceError: see :func:`request`
            見 :func:`request`
    """
    return await request("GET", "/v1/status", action="查詢狀態")


async def fetch_health() -> dict[str, Any]:
    """Ask the service whether it is alive and which build it is (``GET /health``).

    問服務是否活著、是哪一版（``GET /health``）。

    Returns:
        the service's answer, including ``git_sha``
        服務的回答，含 ``git_sha``

    Raises:
        LLMServiceError: see :func:`request`
            見 :func:`request`
    """
    return await request("GET", "/health", action="健康檢查", read_timeout=5.0)


async def check(
    *,
    endpoint: str,
    model: str,
    effort: str | None = None,
    omit_effort: bool = False,
    audio: bool = False,
    probe: str = "config",
) -> dict[str, Any]:
    """Ask the service whether a combination of endpoint, model and effort can be used (``POST /v1/check``).

    問服務某個端點、模型與 effort 的組合能不能用（``POST /v1/check``）。

    Args:
        endpoint: the endpoint ID
            端點 ID
        model: the model name
            模型名
        effort: the effort, or ``None``
            effort，或 ``None``
        omit_effort: whether to explicitly send no effort
            是否明確不傳 effort
        audio: check the audio allowlist instead of the text one
            改成檢查音訊白名單
        probe: ``config`` for the static checks only, ``auth`` to also send one minimal real request (uses quota)
            ``config`` 只做靜態檢查；``auth`` 另外送一個最小的真實請求（會花額度）

    Returns:
        the service's answer when the static checks pass
        靜態檢查通過時服務的回答

    Raises:
        LLMServiceError: with kind ``CONFIG`` if a static check fails; otherwise see :func:`request`
            若靜態檢查沒通過，類型為 ``CONFIG``；其他見 :func:`request`
    """
    payload: dict[str, Any] = {"endpoint": endpoint, "model": model, "audio": audio, "probe": probe}
    if omit_effort:
        payload["omit_effort"] = True
    elif effort:
        payload["effort"] = effort
    read_timeout = FALLBACK_GENERATION_TIMEOUT if probe == "auth" else QUICK_TIMEOUT
    return await request("POST", "/v1/check", action="試建檢查", json=payload, read_timeout=read_timeout)


async def generate_structured(payload: Mapping[str, Any], *, read_timeout: float) -> dict[str, Any]:
    """Generate structured JSON (``POST /v1/structured``).

    生成結構化 JSON（``POST /v1/structured``）。

    Args:
        payload: the request body as the contract defines it
            契約定義的請求 body
        read_timeout: how long to wait for the answer, in seconds (see :func:`generation_timeout`)
            等回答的秒數（見 :func:`generation_timeout`）

    Returns:
        the service's answer
        服務的回答

    Raises:
        LLMServiceError: the error the service reported, or see :func:`request`
            服務回報的錯誤；其他見 :func:`request`
    """
    return await request("POST", "/v1/structured", action="結構化生成", json=payload, read_timeout=read_timeout)


async def generate_with_audio(
    payload: Mapping[str, Any],
    *,
    audio: bytes,
    filename: str,
    content_type: str,
    read_timeout: float = AUDIO_GENERATION_TIMEOUT,
) -> dict[str, Any]:
    """Generate structured JSON about an audio file (``POST /v1/audio/structured``).

    就一段音檔生成結構化 JSON（``POST /v1/audio/structured``）。

    The request is multipart: the ``request`` part is the JSON document, the ``audio`` part the file itself.

    請求是 multipart：``request`` 部分是那份 JSON，``audio`` 部分是音檔本體。

    Args:
        payload: the ``request`` part as the contract defines it
            契約定義的 ``request`` 部分
        audio: the audio bytes
            音檔的位元組
        filename: the audio file name
            音檔檔名
        content_type: the audio's ``Content-Type`` (``audio/ogg``, ``audio/wav`` or ``audio/mpeg``)
            音檔的 ``Content-Type``（``audio/ogg``、``audio/wav`` 或 ``audio/mpeg``）
        read_timeout: how long to wait for the answer, in seconds
            等回答的秒數

    Returns:
        the service's answer
        服務的回答

    Raises:
        LLMServiceError: the error the service reported, or see :func:`request`
            服務回報的錯誤；其他見 :func:`request`
    """
    return await request(
        "POST",
        "/v1/audio/structured",
        action="帶音檔的生成",
        data={"request": json_module.dumps(payload, ensure_ascii=False)},
        files={"audio": (filename, audio, content_type)},
        read_timeout=read_timeout,
    )
