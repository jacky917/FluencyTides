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
from app.infrastructure.llm.endpoints import ModelOption
from app.infrastructure.llm.labels import build_model_label

logger = logging.getLogger(__name__)

#: How long a fetched catalog is used before it is fetched again, in seconds.
#: 抓回來的目錄用多久之後再抓一次（秒）。
MAX_AGE_SECONDS = 60.0

#: How long to wait before asking again after a failed fetch, in seconds: a service that is down must not add a
#: connection attempt to every single generation.
#: 抓取失敗之後隔多久才再問一次（秒）：服務停擺時，不該讓每一次生成都多一次連線嘗試。
RETRY_AFTER_FAILURE_SECONDS = 15.0


@dataclass(frozen=True)
class CatalogEndpoint:
    """One endpoint as the LLM service describes it; it carries no key and no URL.

    LLM 服務描述的一個端點；不含金鑰與網址。

    Attributes:
        id: the endpoint ID, the value requests name
            端點 ID，請求裡指定的就是它
        type: the endpoint type (``openai``, ``gemini-native``, ``claude-code``, ``antigravity``, …)
            端點類型（``openai``、``gemini-native``、``claude-code``、``antigravity``…）
        models: the allowlist for text generation
            文字生成的白名單
        audio_models: the models that can listen to audio; empty when the endpoint cannot
            能聽音檔的模型；端點不能聽音檔時為空
        audio_transport: how an openai-type endpoint receives audio; ``None`` for other types
            openai 類端點送音檔的方式；其他類型為 ``None``
        listed: whether the endpoint should be offered for selection
            該不該把這個端點列為可選
        supports_effort: whether requests to this endpoint may carry an effort
            對這個端點的請求能不能帶 effort
        default_effort: the effort the service uses when a request gives none and the model takes efforts
            請求沒給 effort、而模型使用 effort 時，服務會用的值
        label_prefix: what the service puts in front of a model label for this endpoint (``(claude-code)``, or an
            empty string)
            服務在這個端點的模型標籤前面加的字串（``(claude-code)``，或空字串）
        strip_model_prefix: the model-name prefix the service removes in labels (``claude-``, or an empty string)
            服務在標籤裡從模型名去掉的前綴（``claude-``，或空字串）
        max_duration_seconds: the longest one call can run, not counting time in the queue; ``None`` when the
            service did not say
            一次呼叫最久會跑多久，不含排隊；服務沒說時為 ``None``
        ready: whether the endpoint passed the service's static checks
            這個端點有沒有通過服務的靜態檢查
        problem: why it did not pass, or ``None``
            沒通過的原因，或 ``None``
    """

    id: str
    type: str
    models: tuple[ModelOption, ...] = ()
    audio_models: tuple[ModelOption, ...] = ()
    audio_transport: str | None = None
    listed: bool = True
    supports_effort: bool = False
    default_effort: str | None = None
    label_prefix: str = ""
    strip_model_prefix: str = ""
    max_duration_seconds: float | None = None
    ready: bool = True
    problem: str | None = None

    def find_model(self, name: str) -> ModelOption | None:
        """Return the model named ``name`` in the allowlist.

        回傳白名單中名為 ``name`` 的模型。

        Args:
            name: the model name to look up
                要查找的模型名

        Returns:
            the matching model, or ``None`` if it is not in the allowlist
            符合的模型；不在白名單時為 ``None``
        """
        return next((option for option in self.models if option.name == name), None)

    def find_audio_model(self, name: str) -> ModelOption | None:
        """Return the model named ``name`` in the audio allowlist.

        回傳音訊白名單中名為 ``name`` 的模型。

        Args:
            name: the model name to look up
                要查找的模型名

        Returns:
            the matching model, or ``None`` if it is not in the audio allowlist
            符合的模型；不在音訊白名單時為 ``None``
        """
        return next((option for option in self.audio_models if option.name == name), None)

    def allows(self, model: str, effort: str | None) -> bool:
        """Return whether ``(model, effort)`` is in the allowlist.

        回傳 ``(model, effort)`` 是否在白名單內。

        Args:
            model: the model name
                模型名
            effort: the effort, or ``None``
                effort，或 ``None``

        Returns:
            ``True`` if the model is listed and accepts the effort
            模型在白名單內且接受該 effort 時為 ``True``
        """
        option = self.find_model(model)
        return option is not None and option.allows(effort)

    def effective_effort(self, model: str, effort: str | None, *, omit_effort: bool = False) -> str | None:
        """Return the effort the service puts into effect for a request, by the service's own rule.

        依服務自己的規則，回傳一個請求實際會生效的 effort。

        A given effort is used as it is. With none given, a model the allowlist lists with efforts (or a model
        that is not in the allowlist at all) gets the endpoint's default effort, and a model listed without
        efforts gets none.

        有給 effort 就用它。沒給時，白名單寫了 effort 的模型（或根本不在白名單的模型）用端點的預設 effort；沒寫
        effort 的模型不傳。

        Args:
            model: the model name
                模型名
            effort: the effort the request carries, or ``None``
                請求帶的 effort，或 ``None``
            omit_effort: whether the request explicitly sends no effort
                請求是否明確不傳 effort

        Returns:
            the effort in effect, stripped and lowercased; ``None`` when none reaches the model
            生效的 effort（去空白、小寫）；不傳給模型時為 ``None``
        """
        if omit_effort or not self.supports_effort:
            return None
        if effort:
            return effort.strip().lower()
        option = self.find_model(model)
        if option is not None and not option.efforts:
            return None
        return self.default_effort

    def label(self, model: str, effort: str | None) -> str:
        """Build the model label the service reports for a model and the effort in effect.

        組出服務對某個模型與生效的 effort 會回報的模型標籤。

        Args:
            model: the model name
                模型名
            effort: the effort in effect (see :meth:`effective_effort`), or ``None``
                生效的 effort（見 :meth:`effective_effort`），或 ``None``

        Returns:
            ``label_prefix`` + the model name without ``strip_model_prefix`` + ``@effort`` when there is one
            ``label_prefix``＋去掉 ``strip_model_prefix`` 的模型名＋（有 effort 時）``@effort``
        """
        # 前綴由服務決定（空字串表示不加）；其餘的組法和 labels.build_model_label 相同
        # The prefix is the service's decision; the rest is assembled as labels.build_model_label does.
        bare = build_model_label("", model, effort, strip_prefix=self.strip_model_prefix)
        return f"{self.label_prefix}{bare}"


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


def _models(raw: object) -> tuple[ModelOption, ...]:
    """Read an allowlist from the service's answer, skipping entries that are not well formed.

    從服務的回答讀出白名單；格式不對的項目略過。
    """
    options: list[ModelOption] = []
    for item in raw if isinstance(raw, list) else ():
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip():
            continue
        efforts = tuple(str(effort) for effort in item.get("efforts") or () if str(effort))
        try:
            options.append(ModelOption(name, tuple(dict.fromkeys(efforts))))
        except ValueError:
            continue
    return tuple(options)


def parse_catalog(body: dict[str, Any]) -> Catalog:
    """Build a catalog from the answer of ``GET /v1/endpoints``.

    由 ``GET /v1/endpoints`` 的回答建立目錄。

    Fields the backend does not know are ignored, and an entry without an ID or a type is skipped: the contract
    lets the service add fields, and one odd entry must not take the whole catalog down.

    後端不認得的欄位會被忽略，沒有 ID 或類型的項目會被跳過：契約允許服務新增欄位，而一個奇怪的項目不該讓整份目錄
    用不了。

    Args:
        body: the JSON object the service answered
            服務回答的 JSON 物件

    Returns:
        the catalog
        目錄
    """
    endpoints: dict[str, CatalogEndpoint] = {}
    for raw in body.get("endpoints") or ():
        if not isinstance(raw, dict):
            continue
        endpoint_id = str(raw.get("id") or "").strip().lower()
        endpoint_type = str(raw.get("type") or "").strip().lower()
        if not endpoint_id or not endpoint_type:
            continue
        label = raw.get("label") if isinstance(raw.get("label"), dict) else {}
        duration = raw.get("max_duration_seconds")
        endpoints[endpoint_id] = CatalogEndpoint(
            id=endpoint_id,
            type=endpoint_type,
            models=_models(raw.get("models")),
            audio_models=_models(raw.get("audio_models")),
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
    skipped = {
        str(item.get("id")).strip().lower(): str(item.get("reason") or "")
        for item in body.get("skipped") or ()
        if isinstance(item, dict) and item.get("id")
    }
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

    A failed fetch never raises: the previous copy stays in use, the reason is logged (once per distinct reason)
    and kept for :func:`last_error`, and the next attempt waits a little.

    抓取失敗不會拋出例外：繼續用上一份，原因記進 log（同一個原因只記一次）並留給 :func:`last_error`，下一次嘗試
    會隔一小段時間。

    Args:
        force: fetch now even when the copy is fresh or a fetch has just failed (used before a setting is saved
            and when an admin page opens)
            就算記憶體裡的還新、或剛失敗過，也現在就抓（存設定之前、開啟管理頁面時用）

    Returns:
        the catalog now in memory; ``None`` when none could ever be fetched
        現在記憶體裡的目錄；從來沒有抓到過時為 ``None``
    """
    global _catalog, _fetched_at, _failed_at, _last_error
    now = time.monotonic()
    if not force:
        if _fetched_at is not None and now - _fetched_at < MAX_AGE_SECONDS:
            return _catalog
        if _failed_at is not None and now - _failed_at < RETRY_AFTER_FAILURE_SECONDS:
            return _catalog
    async with _lock():
        try:
            body = await service_api.fetch_endpoints()
        except LLMServiceError as error:
            if error.message != _last_error:
                logger.warning(
                    "抓不到 LLM 服務的端點清單，%s：%s",
                    "繼續用上一份" if _catalog is not None else "目前沒有清單可用（路由設定暫時不比對白名單）",
                    error.message,
                )
            _failed_at = time.monotonic()
            _last_error = error.message
            return _catalog
        fetched = parse_catalog(body)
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
