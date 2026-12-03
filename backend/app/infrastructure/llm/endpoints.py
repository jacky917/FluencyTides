"""LLM endpoints and their allowlists, as the LLM service lists them.

LLM 端點與白名單（由 LLM 服務列出）。

An **endpoint** is one callable service (a relay, a Google key, a local CLI), identified by a unique ID; the
``(prefix)`` of a card label is the endpoint ID. Each endpoint carries an allowlist of selectable "model +
effort" combinations.

Endpoints are no longer defined in the backend's ``.env``. The keys, the URLs, the command-line tools and the
allowlists all live in the LLM service (``llm-service/`` in this repository); the backend asks the service which
endpoints it may use and keeps the answer in memory (:mod:`app.infrastructure.llm.catalog`). The functions here
read that copy, so they stay synchronous: the route checks that call them are synchronous functions. The DB
still only records "which combination is currently selected" (see :mod:`app.infrastructure.llm.routing`).

What is left in the backend's ``.env`` is "the ``.env`` layer": ``LLM_PROVIDER`` names the endpoint ID and
``LLM_MODEL_NAME`` the model used when nothing is stored in the DB (:func:`env_endpoint_id`). The service must
list that endpoint and model too, because the service checks its allowlist on every request.

When the endpoint list could not be fetched yet (the service is down, or the backend started first), there is no
catalog at all: :func:`catalog_available` is ``False`` and every lookup finds nothing. Callers that would
otherwise drop a stored setting for "not being in the allowlist" check :func:`catalog_available` first and keep
the setting instead; the service is the one that decides in the end.

**端點**＝一家可呼叫的服務（一個中轉站、一把 Google 金鑰、一個本機 CLI），以唯一 ID 識別；卡片標籤的 ``(前綴)``
就是端點 ID。每個端點帶一份白名單，列出可選的「模型 + effort」組合。

端點不再定義在後端的 ``.env``。金鑰、網址、命令列工具與白名單都在 LLM 服務（本 repo 的 ``llm-service/``）；後端向
服務問自己可以用哪些端點，把回答放在記憶體（``app.infrastructure.llm.catalog``）。這裡的函式讀的就是那一份，所以
維持同步：呼叫它們的路由檢查是同步函式。DB 仍然只記「目前選了哪一組」（見 ``app.infrastructure.llm.routing``）。

後端的 ``.env`` 只剩「.env 那一層」：DB 沒有任何設定時，``LLM_PROVIDER`` 是要用的端點 ID、``LLM_MODEL_NAME`` 是
模型（``env_endpoint_id``）。服務也要列出這個端點與模型，因為服務在每個請求都會檢查自己的白名單。

還抓不到端點清單時（服務停擺，或後端比服務早起來）就完全沒有目錄：``catalog_available`` 為 ``False``，所有查詢都
找不到東西。本來會以「不在白名單」為由丟掉已儲存設定的呼叫端，要先看 ``catalog_available``，沒有目錄時改成保留
設定；最後把關的是服務。
"""

import json
import logging
from dataclasses import dataclass
from typing import Any

from app.core.config import settings
from app.infrastructure.llm.labels import build_model_label, normalize_provider

logger = logging.getLogger(__name__)

# 端點類型（由 LLM 服務決定；後端只在需要依類型分流的地方用到這些名字）
# Endpoint types. The service decides them; the backend names them only where it branches on the type.
TYPE_OPENAI = "openai"
TYPE_GEMINI_NATIVE = "gemini-native"
TYPE_CLAUDE_CODE = "claude-code"
TYPE_ANTIGRAVITY = "antigravity"
TYPE_ANTHROPIC = "anthropic"

# 聽音檔的模型在 .env 那一層預設用的端點 ID：LLM 服務要有一個叫這個名字的端點
# The endpoint ID the .env layer uses for models that listen to audio; the service must define it.
AUDIO_ENDPOINT_ID = "audio"

# openai 類端點送音檔的方式：OpenAI 的 input_audio，或偽裝成 image_url（只收圖片的中轉站）
# How an openai-type endpoint receives audio.
AUDIO_TRANSPORT_INPUT_AUDIO = "input_audio"
AUDIO_TRANSPORT_IMAGE_URL = "image_url"

# 與 cfg_capability_routes.provider / model / effort 欄位長度上限相容
# The length limits of the provider / model / effort columns of cfg_capability_routes.
ENDPOINT_ID_MAX_LENGTH = 32
MODEL_NAME_MAX_LENGTH = 128
EFFORT_MAX_LENGTH = 16

# 同一則設定問題只記一次
# The same configuration problem is logged only once.
_reported_problems: set[str] = set()


@dataclass(frozen=True)
class ModelOption:
    """One model in an allowlist.

    白名單中的一個模型。

    Attributes:
        name: the model name (the base name for CLI types); not empty
            模型名（CLI 類為基底名），非空
        efforts: the allowed efforts (no duplicates); empty means this model takes no effort
            允許的 effort（不重複）；空＝此模型不使用 effort
    """

    name: str
    efforts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Validate the name and the efforts.

        檢查模型名與 effort。

        Raises:
            ValueError: if ``name`` is blank, or ``efforts`` contains an empty value or a duplicate
                若 ``name`` 為空白，或 ``efforts`` 含空值或重複
        """
        if not self.name.strip():
            raise ValueError("ModelOption.name 不可為空")
        if not all(self.efforts) or len(set(self.efforts)) != len(self.efforts):
            raise ValueError(f"ModelOption.efforts 不可有空值或重複：{self.efforts!r}")

    def allows(self, effort: str | None) -> bool:
        """Return whether ``effort`` is valid for this model.

        回傳 ``effort`` 是否合法：帶 effort 的模型必須指定其一，不帶的必須為空。

        A model that takes effort must be given one of ``efforts``; a model that does not must be given ``None``
        or an empty string.

        帶 effort 的模型必須指定 ``efforts`` 之一；不帶的必須為 None 或空字串。

        Args:
            effort: the effort to check, or ``None``
                要檢查的 effort，或 None

        Returns:
            ``True`` if the effort is valid
            effort 合法時為 ``True``
        """
        if self.efforts:
            return effort in self.efforts
        return not effort


@dataclass(frozen=True)
class Endpoint:
    """One endpoint as the LLM service describes it; it carries no key and no URL.

    LLM 服務描述的一個端點；不含金鑰與網址。

    Attributes:
        id: the endpoint ID, the value requests name and the source of the label prefix
            端點 ID，請求裡指定的就是它，也是標籤前綴的來源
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
        ready: whether the endpoint passed the service's static checks (key, executable, token format)
            這個端點有沒有通過服務的靜態檢查（金鑰、執行檔、token 格式）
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
            符合的模型；不在白名單時為 None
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
            符合的模型；不在音訊白名單時為 None
        """
        return next((option for option in self.audio_models if option.name == name), None)

    def allows(self, model: str, effort: str | None) -> bool:
        """Return whether ``(model, effort)`` is in the allowlist.

        回傳 ``(model, effort)`` 是否在白名單內。

        Args:
            model: the model name
                模型名
            effort: the effort, or ``None``
                effort，或 None

        Returns:
            ``True`` if the model is listed and accepts the effort
            模型在白名單內且接受該 effort 時為 ``True``
        """
        option = self.find_model(model)
        return option is not None and option.allows(effort)

    def effective_effort(self, model: str, effort: str | None, *, omit_effort: bool = False) -> str | None:
        """Return the effort the service puts into effect for a request, by the service's own rule.

        依服務自己的規則，回傳一個請求實際會生效的 effort。

        An endpoint that takes no effort, or a request that omits it, gets none. Otherwise a given effort is used
        (stripped and lowercased). With none given, a model the allowlist lists with efforts (or a model that is
        not in the allowlist at all) gets the endpoint's default effort, and a model listed without efforts gets
        none. For a model outside the allowlist the service refuses the request; the value here is only the
        label the backend would expect.

        不收 effort 的端點，或請求明確不傳時，沒有 effort。其他情況有給 effort 就用它（去空白、小寫）。沒給時，白名單
        寫了 effort 的模型（或根本不在白名單的模型）用端點的預設 effort；沒寫 effort 的模型不傳。不在白名單的模型，
        服務會拒絕請求；這裡算出的只是後端預期的標籤。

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


def _report(message: str, level: int = logging.ERROR) -> None:
    """Log a configuration problem only once per message.

    同一則設定問題只記一次。
    """
    if message in _reported_problems:
        return
    _reported_problems.add(message)
    logger.log(level, message)


def coerce_entries(raw: Any, *, setting_name: str) -> tuple[str, ...] | None:
    """Coerce an allowlist setting value into a tuple of strings.

    把白名單設定值（``.env`` 的 JSON 字串，或程式給的序列）轉成字串 tuple。

    The value may be a JSON string from ``.env`` or a sequence given programmatically. ``None``, a blank string,
    and JSON ``null`` all yield an empty tuple.

    設定值可以是 ``.env`` 的 JSON 字串，或程式給的序列。None、空白字串、JSON ``null`` 都得到空 tuple。

    Args:
        raw: the raw setting value
            原始設定值
        setting_name: the setting name, for error messages
            設定名（錯誤訊息用）

    Returns:
        the string tuple; ``None`` after logging an ERROR when the format is wrong
        字串 tuple；格式錯誤時記 ERROR 並回 None
    """
    value = raw
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ()
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            _report(f'{setting_name} 不是 JSON 陣列（應為 ["模型", "模型"]，用雙引號與中括號）：{text[:80]}')
            return None
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
        _report(f"{setting_name} 必須是字串陣列：{str(raw)[:80]}")
        return None
    return tuple(value)


def parse_audio_whitelist(entries: tuple[str, ...] | list[str], *, setting_name: str) -> tuple[ModelOption, ...]:
    """Parse an allowlist of models that take no effort into :class:`ModelOption` objects (duplicates kept once).

    把不帶 effort 的模型白名單解析成 ``ModelOption``（重複的只留一個）。

    Used for the Whisper allowlist (``STT_MODELS``), the one allowlist that still lives in the backend's ``.env``.
    An entry containing ``@`` (treated as carrying effort) or a name that is too long is skipped and reported.

    給 Whisper 的白名單（``STT_MODELS``）用，那是唯一還留在後端 ``.env`` 的白名單。含 ``@`` 的項目（視為帶
    effort）或過長的名稱會被跳過並記錄。

    Args:
        entries: the allowlist strings
            白名單字串
        setting_name: the setting name, for error messages
            設定名（錯誤訊息用）

    Returns:
        the models in order of first appearance
        依首次出現順序排列的模型
    """
    names: list[str] = []
    for raw in entries:
        name = str(raw).strip()
        if not name or name in names:
            continue
        if "@" in name:
            _report(f"{setting_name} 的項目 {name!r} 帶了 effort（這些模型不使用 effort），已跳過。")
            continue
        if len(name) > MODEL_NAME_MAX_LENGTH:
            _report(f"{setting_name} 的模型名超過 {MODEL_NAME_MAX_LENGTH} 字元，已跳過：{name[:40]}…")
            continue
        names.append(name)
    return tuple(ModelOption(name) for name in names)


def env_endpoint_id() -> str:
    """Return the endpoint ID of "the ``.env`` layer": the normalized ``LLM_PROVIDER``.

    回傳「.env 那一層」的端點 ID：正規化後的 ``LLM_PROVIDER``。

    Returns:
        the normalized ``LLM_PROVIDER``; may be an empty string
        正規化後的 ``LLM_PROVIDER``；可能為空字串
    """
    return normalize_provider(settings.LLM_PROVIDER)


def catalog_available() -> bool:
    """Return whether the endpoint list of the LLM service is in memory.

    回傳記憶體裡有沒有 LLM 服務的端點清單。

    Returns:
        ``False`` when it could never be fetched; lookups then find nothing, which does not mean the endpoints do
        not exist
        從來沒有抓到過時為 ``False``；這時查詢都找不到東西，但那不代表端點不存在
    """
    from app.infrastructure.llm import catalog

    return catalog.current() is not None


def load_endpoints() -> dict[str, Endpoint]:
    """Return every endpoint the LLM service lists for this backend.

    回傳 LLM 服務替這個後端列出的所有端點。

    Returns:
        endpoint ID → endpoint; empty when the catalog is unavailable
        端點 ID → 端點；目錄不可用時為空
    """
    from app.infrastructure.llm import catalog

    current = catalog.current()
    return dict(current.endpoints) if current is not None else {}


def skipped_endpoints() -> dict[str, str]:
    """Return every endpoint the LLM service skipped because its settings are wrong, with the reason.

    回傳 LLM 服務因為設定有誤而跳過的端點與原因（診斷端點用）。

    Returns:
        endpoint ID → skip reason; empty when the catalog is unavailable
        端點 ID → 跳過原因；目錄不可用時為空
    """
    from app.infrastructure.llm import catalog

    current = catalog.current()
    return dict(current.skipped) if current is not None else {}


def skip_reason(endpoint_id: str) -> str | None:
    """Return why the LLM service skipped an endpoint.

    回傳 LLM 服務跳過某個端點的原因。

    Args:
        endpoint_id: the endpoint ID; case and surrounding whitespace are ignored
            端點 ID；忽略大小寫與前後空白

    Returns:
        the reason; ``None`` when it was not skipped (or the catalog is unavailable)
        原因；沒被跳過（或目錄不可用）時為 None
    """
    return skipped_endpoints().get(endpoint_id.strip().lower())


def get_endpoint(endpoint_id: str | None = None) -> Endpoint | None:
    """Get an endpoint; ``None`` gets the endpoint of "the ``.env`` layer".

    取得端點；None 取「.env 那一層」的端點。

    Args:
        endpoint_id: the endpoint ID (case and surrounding whitespace are ignored), or ``None`` for the
            ``.env`` layer
            端點 ID（忽略大小寫與前後空白），或 None 取「.env 那一層」

    Returns:
        the endpoint; ``None`` when the service does not list it, or the catalog is unavailable
        端點；服務沒有列出它，或目錄不可用時為 None
    """
    key = env_endpoint_id() if endpoint_id is None else endpoint_id.strip().lower()
    return load_endpoints().get(key)


def list_endpoints() -> list[Endpoint]:
    """Return the endpoints selectable in the admin UI (listed, non-empty allowlist), sorted by ID.

    回傳可在管理介面選擇的端點（白名單非空），依 ID 排序。

    Returns:
        the selectable endpoints; may be empty
        可選擇的端點；可能為空
    """
    return sorted(
        (endpoint for endpoint in load_endpoints().values() if endpoint.listed and endpoint.models),
        key=lambda endpoint: endpoint.id,
    )


def list_audio_endpoints() -> list[Endpoint]:
    """Return the endpoints selectable for listening to audio (non-empty audio allowlist), sorted by ID.

    回傳可選來聽音檔的端點（音訊白名單非空），依 ID 排序。

    Returns:
        the selectable endpoints; may be empty
        可選擇的端點；可能為空
    """
    return sorted(
        (endpoint for endpoint in load_endpoints().values() if endpoint.listed and endpoint.audio_models),
        key=lambda endpoint: endpoint.id,
    )
