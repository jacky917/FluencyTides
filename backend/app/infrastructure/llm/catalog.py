"""The endpoint catalog: what the LLM service says this backend may use.

端點目錄：LLM 服務說這個後端可以用的端點。

The endpoints, their allowlists, the label rule and the default effort are defined in the LLM service's own
``.env``. The backend asks for them (``GET /v1/endpoints``) and keeps the answer in memory. Everything that needs
"which endpoints and models exist" reads this catalog: the allowlist check of route settings, the admin menus,
and the model label a client computes before it sends a request.

端點、白名單、標籤規則與預設 effort 定義在 LLM 服務自己的 ``.env``。後端向它要（``GET /v1/endpoints``），把回答
放在記憶體。所有需要知道「有哪些端點與模型」的地方都讀這份目錄：路由設定的白名單比對、管理介面的選單，以及客戶端
在送出請求之前算的模型標籤。

Reading is synchronous (:func:`current`): the route checks that need it are synchronous functions. Fetching is
a separate async step (:func:`refresh`), done at startup and again whenever the copy in memory is older than
:data:`MAX_AGE_SECONDS`. When the service cannot be reached, the last copy stays in use; with no copy at all the
catalog is "unavailable" and callers decide what that means (route settings are then used without an allowlist
check, because the service checks the allowlist again on every request).

讀取是同步的（:func:`current`）：需要它的路由檢查是同步函式。抓取是另一個非同步的步驟（:func:`refresh`），啟動時做
一次，之後只要記憶體裡的那一份超過 :data:`MAX_AGE_SECONDS` 就再抓。連不上服務時繼續用上一份；一份都沒有時目錄
就是「不可用」，由呼叫端決定那代表什麼（這時候路由設定不比對白名單就採用，因為服務在每個請求都會再把關一次）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from app.core.exceptions import LLMServiceError
from app.infrastructure.llm import service_api
from app.infrastructure.llm.endpoints import Endpoint, ModelOption

logger = logging.getLogger(__name__)

#: An endpoint of the catalog; the class lives in :mod:`app.infrastructure.llm.endpoints`.
#: 目錄裡的一個端點；類別定義在 ``app.infrastructure.llm.endpoints``。
CatalogEndpoint = Endpoint

#: How long a fetched catalog is used before it is fetched again, in seconds.
#: 抓回來的目錄用多久之後再抓一次（秒）。
MAX_AGE_SECONDS = 60.0

#: How long to wait before asking again after a failed fetch, in seconds: a service that is down must not add a
#: connection attempt to every single generation.
#: 抓取失敗之後隔多久才再問一次（秒）：服務停擺時，不該讓每一次生成都多一次連線嘗試。
RETRY_AFTER_FAILURE_SECONDS = 15.0

# 已經記過的「讀不懂的項目」，同一則只記一次 / Odd entries already logged, so each is logged once
_reported_entries: set[str] = set()


@dataclass(frozen=True)
class Catalog:
    """One answer of the LLM service's endpoint list.

    LLM 服務的端點清單的一次回答。

    Attributes:
        config_version: the service's hash of the listed content; unchanged content keeps the same value
            服務對清單內容算的雜湊；內容沒變就是同一個值
        endpoints: endpoint ID → endpoint
            端點 ID → 端點
        skipped: endpoint ID → why the service skipped it (a wrong setting on the service side)
            端點 ID → 服務跳過它的原因（服務那邊設定有誤）
    """

    config_version: str = ""
    endpoints: dict[str, CatalogEndpoint] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)

    def get(self, endpoint_id: str | None) -> CatalogEndpoint | None:
        """Return an endpoint by its ID.

        依 ID 取得端點。

        Args:
            endpoint_id: the endpoint ID; case and surrounding whitespace are ignored. ``None`` finds nothing.
                端點 ID；忽略大小寫與前後空白。``None`` 找不到任何東西。

        Returns:
            the endpoint; ``None`` when the service did not list it
            端點；服務沒有列出它時為 ``None``
        """
        return self.endpoints.get((endpoint_id or "").strip().lower())


def _report_entry(message: str) -> None:
    """Log an entry of the service's answer that the backend cannot read, once per message.

    記下服務的回答裡後端讀不懂的項目；同一則只記一次。
    """
    if message in _reported_entries:
        return
    _reported_entries.add(message)
    logger.warning("%s（契約可能不一致，這個項目已略過）", message)


def _models(raw: object, endpoint_id: str) -> tuple[ModelOption, ...]:
    """Read an allowlist from the service's answer, skipping entries that are not well formed.

    從服務的回答讀出白名單；格式不對的項目略過並記一次 WARNING。
    """
    options: list[ModelOption] = []
    for item in raw if isinstance(raw, list) else ():
        name = item.get("name") if isinstance(item, dict) else None
        raw_efforts = item.get("efforts") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip() or not isinstance(raw_efforts, (list, type(None))):
            _report_entry(f"LLM 服務回報的端點 '{endpoint_id}' 有一個模型讀不懂：{str(item)[:80]}")
            continue
        efforts = tuple(str(effort) for effort in raw_efforts or () if str(effort))
        try:
            options.append(ModelOption(name, tuple(dict.fromkeys(efforts))))
        except ValueError as error:
            _report_entry(f"LLM 服務回報的端點 '{endpoint_id}' 有一個模型讀不懂：{error}")
    return tuple(options)


def _endpoint(raw: dict[str, Any], endpoint_id: str, endpoint_type: str) -> CatalogEndpoint:
    """Build one endpoint from its entry in the service's answer.

    由服務回答裡的一個項目建立端點。

    Raises:
        TypeError: if a field has a type the contract does not allow
            若某個欄位的型別不是契約允許的
        ValueError: if a field has a value the endpoint does not accept
            若某個欄位的值端點不接受
    """
    label = raw.get("label") if isinstance(raw.get("label"), dict) else {}
    duration = raw.get("max_duration_seconds")
    return CatalogEndpoint(
        id=endpoint_id,
        type=endpoint_type,
        models=_models(raw.get("models"), endpoint_id),
        audio_models=_models(raw.get("audio_models"), endpoint_id),
        audio_transport=raw.get("audio_transport") or None,
        listed=bool(raw.get("listed", True)),
        supports_effort=bool(raw.get("supports_effort", False)),
        default_effort=(str(raw["default_effort"]).strip().lower() if raw.get("default_effort") else None),
        label_prefix=str(label.get("prefix") or ""),
        strip_model_prefix=str(label.get("strip_model_prefix") or ""),
        max_duration_seconds=float(duration) if isinstance(duration, (int, float)) and duration > 0 else None,
        ready=bool(raw.get("ready", True)),
        problem=raw.get("problem") or None,
    )


def parse_catalog(body: dict[str, Any]) -> Catalog:
    """Build a catalog from the answer of ``GET /v1/endpoints``.

    由 ``GET /v1/endpoints`` 的回答建立目錄。

    Fields the backend does not know are ignored: the contract lets the service add fields. An entry the backend
    cannot read is skipped and logged once, and when it has an ID it is added to ``skipped`` with the reason, so
    the admin page says why the endpoint is missing: one odd entry must not take the whole catalog down.

    後端不認得的欄位會被忽略：契約允許服務新增欄位。後端讀不懂的項目會被跳過並記一次 log；有 ID 的話加進
    ``skipped`` 並附上原因，管理介面才看得出這個端點為什麼不見了：一個奇怪的項目不該讓整份目錄用不了。

    Args:
        body: the JSON object the service answered
            服務回答的 JSON 物件

    Returns:
        the catalog
        目錄

    Raises:
        ValueError: if the answer is not an endpoint list at all (no ``endpoints`` list): an empty catalog would
            make every stored route look like it names an endpoint that does not exist
            若回答根本不是端點清單（沒有 ``endpoints`` 串列）：當成空的目錄的話，每一筆存起來的路由都會看起來指向
            不存在的端點
    """
    if not isinstance(body, dict) or not isinstance(body.get("endpoints"), list):
        raise ValueError(f"回答裡沒有 endpoints 串列（收到 {str(body)[:80]}）")
    endpoints: dict[str, CatalogEndpoint] = {}
    skipped: dict[str, str] = {}
    for raw in body["endpoints"]:
        if not isinstance(raw, dict):
            _report_entry(f"LLM 服務的端點清單裡有一個項目不是物件：{str(raw)[:80]}")
            continue
        endpoint_id = str(raw.get("id") or "").strip().lower()
        endpoint_type = str(raw.get("type") or "").strip().lower()
        if not endpoint_id or not endpoint_type:
            _report_entry(f"LLM 服務的端點清單裡有一個項目沒有 id 或 type：{str(raw)[:80]}")
            continue
        try:
            endpoints[endpoint_id] = _endpoint(raw, endpoint_id, endpoint_type)
        except (TypeError, ValueError, AttributeError) as error:
            reason = f"後端讀不懂 LLM 服務回報的這個端點（{type(error).__name__}: {error}）"
            _report_entry(f"端點 '{endpoint_id}'：{reason}")
            skipped[endpoint_id] = reason
    raw_skipped = body.get("skipped")
    for item in raw_skipped if isinstance(raw_skipped, list) else ():
        if isinstance(item, dict) and item.get("id"):
            skipped[str(item.get("id")).strip().lower()] = str(item.get("reason") or "")
    return Catalog(config_version=str(body.get("config_version") or ""), endpoints=endpoints, skipped=skipped)


# 記憶體裡的那一份目錄，以及它是什麼時候抓的 / The copy in memory and when it was fetched
_catalog: Catalog | None = None
_fetched_at: float | None = None
_failed_at: float | None = None
_last_error: str | None = None
_refresh_lock: asyncio.Lock | None = None
_lock_loop: asyncio.AbstractEventLoop | None = None


def current() -> Catalog | None:
    """Return the catalog in memory.

    回傳記憶體裡的目錄。

    Returns:
        the last catalog fetched; ``None`` when none was ever fetched (the catalog is then unavailable)
        最後一次抓到的目錄；從來沒有抓到過時為 ``None``（這時候目錄不可用）
    """
    return _catalog


def last_error() -> str | None:
    """Return why the last fetch failed.

    回傳最近一次抓取失敗的原因。

    Returns:
        the error message; ``None`` when the last fetch succeeded or none was tried
        錯誤訊息；最近一次成功，或還沒有抓過時為 ``None``
    """
    return _last_error


def find(endpoint_id: str | None) -> CatalogEndpoint | None:
    """Return an endpoint from the catalog in memory.

    從記憶體裡的目錄取得端點。

    Args:
        endpoint_id: the endpoint ID; case and surrounding whitespace are ignored
            端點 ID；忽略大小寫與前後空白

    Returns:
        the endpoint; ``None`` when it is not listed or the catalog is unavailable
        端點；沒有被列出，或目錄不可用時為 ``None``
    """
    return _catalog.get(endpoint_id) if _catalog is not None else None


def reset() -> None:
    """Forget the catalog in memory (for tests).

    忘掉記憶體裡的目錄（測試用）。
    """
    global _catalog, _fetched_at, _failed_at, _last_error
    _catalog = None
    _fetched_at = None
    _failed_at = None
    _last_error = None


def install(catalog: Catalog | None) -> None:
    """Put a catalog in memory as if it had just been fetched (for tests and scripts).

    把一份目錄放進記憶體，當成剛抓回來的（測試與腳本用）。

    Args:
        catalog: the catalog; ``None`` makes the catalog unavailable
            目錄；``None`` 表示目錄不可用
    """
    global _catalog, _fetched_at, _failed_at, _last_error
    _catalog = catalog
    _fetched_at = time.monotonic() if catalog is not None else None
    _failed_at = None
    _last_error = None


def _is_due() -> bool:
    """Return whether the copy in memory is old enough to fetch again, and no fetch has just failed.

    回傳記憶體裡的那一份是否舊到該重抓，而且沒有剛失敗過。
    """
    now = time.monotonic()
    if _fetched_at is not None and now - _fetched_at < MAX_AGE_SECONDS:
        return False
    return _failed_at is None or now - _failed_at >= RETRY_AFTER_FAILURE_SECONDS


def _lock() -> asyncio.Lock:
    """Return the lock that keeps two fetches from running at once, one per event loop.

    回傳避免兩個抓取同時進行的鎖；每個事件迴圈各一個。
    """
    global _refresh_lock, _lock_loop
    loop = asyncio.get_running_loop()
    if _refresh_lock is None or _lock_loop is not loop:
        _refresh_lock = asyncio.Lock()
        _lock_loop = loop
    return _refresh_lock


async def refresh(*, force: bool = False) -> Catalog | None:
    """Fetch the catalog from the LLM service when the copy in memory is missing or old.

    記憶體裡的目錄不存在或太舊時，向 LLM 服務重新抓取。

    A failed fetch never raises, and an answer that is not an endpoint list counts as a failed fetch: the previous
    copy stays in use, the reason is logged (when it differs from the previous failure's) and kept for
    :func:`last_error`, and the next attempt waits a little.

    Calls that arrive while a fetch is running wait for it and use its result instead of fetching again.

    抓取失敗不會拋出例外，回答不是端點清單也算抓取失敗：繼續用上一份，原因記進 log（和上一次失敗的原因不同時才記）
    並留給 :func:`last_error`，下一次嘗試會隔一小段時間。

    抓取進行中才進來的呼叫會等它結束、直接用它的結果，不會再抓一次。

    Args:
        force: fetch now even when the copy is fresh or a fetch has just failed (used at startup, before a
            setting is saved, and by scripts)
            就算記憶體裡的還新、或剛失敗過，也現在就抓（啟動時、存設定之前，以及腳本用）

    Returns:
        the catalog now in memory; ``None`` when none could ever be fetched
        現在記憶體裡的目錄；從來沒有抓到過時為 ``None``
    """
    global _catalog, _fetched_at, _failed_at, _last_error
    if not force and not _is_due():
        return _catalog
    seen = (_fetched_at, _failed_at)
    async with _lock():
        # 等鎖的時候別人可能剛抓完：直接用它的結果 / Someone may have fetched while this call waited for the lock.
        if (_fetched_at, _failed_at) != seen or (not force and not _is_due()):
            return _catalog
        message: str | None = None
        try:
            body = await service_api.fetch_endpoints()
            fetched = parse_catalog(body)
        except LLMServiceError as error:
            message = error.message
        except (TypeError, ValueError, AttributeError) as error:
            message = f"LLM 服務的端點清單不是契約的格式（{type(error).__name__}: {error}）"
        if message is not None:
            if message != _last_error:
                logger.warning(
                    "抓不到 LLM 服務的端點清單，%s：%s",
                    "繼續用上一份" if _catalog is not None else "目前沒有清單可用（路由設定暫時不比對白名單）",
                    message,
                )
            _failed_at = time.monotonic()
            _last_error = message
            return _catalog
        if _catalog is None or fetched.config_version != _catalog.config_version:
            logger.info(
                "LLM 服務的端點清單%s（%s）：%s",
                "已更新" if _catalog is not None else "已載入",
                fetched.config_version[:19],
                ", ".join(
                    f"{endpoint.id}[{endpoint.type}, {len(endpoint.models)} 個模型"
                    f"{f'、{len(endpoint.audio_models)} 個音訊模型' if endpoint.audio_models else ''}"
                    f"{'' if endpoint.ready else '，未就緒'}]"
                    for endpoint in sorted(fetched.endpoints.values(), key=lambda endpoint: endpoint.id)
                )
                or "（沒有端點）",
            )
            for endpoint_id, reason in sorted(fetched.skipped.items()):
                logger.warning("LLM 服務跳過了端點 '%s'：%s", endpoint_id, reason)
        _catalog = fetched
        _fetched_at = time.monotonic()
        _failed_at = None
        _last_error = None
        return _catalog
