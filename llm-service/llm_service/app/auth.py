"""API keys of the applications that call this service.

呼叫這個服務的各應用的 API key。

Each application has one key (``LLMSVC_API_KEYS__<APP>__KEY``) and its own list of endpoints it may use
(``..__ENDPOINTS``: ``*`` or a JSON array of endpoint IDs). This service holds every provider key and the
subscription tokens of the CLIs, so a request without a valid key is always turned down, and a key with no
``ENDPOINTS`` may use none.

每個應用一把 key（``LLMSVC_API_KEYS__<應用>__KEY``），各自有可以用的端點清單（``..__ENDPOINTS``：``*`` 或端點 ID 的
JSON 陣列）。這個服務握有所有模型商的金鑰與 CLI 的訂閱 token，所以沒有帶合格 key 的請求一律拒絕，沒寫
``ENDPOINTS`` 的 key 什麼端點都不能用。

A wrong entry only skips that key and logs an ERROR (once), the same way a wrong endpoint is handled.

寫錯的項目只跳過那一把 key 並記 ERROR（只記一次），和端點寫錯時的處理相同。
"""

import hmac
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import SecretStr

from app.config import settings
from app.errors.api import ApiError

logger = logging.getLogger(__name__)

# ENDPOINTS 的這個值表示「所有端點」
# This value of ENDPOINTS means every endpoint.
ALL_ENDPOINTS = "*"

_NAME_PATTERN = re.compile(r"(?!.*__)[a-z0-9_]{1,32}")
_KNOWN_FIELDS = frozenset({"key", "endpoints", "audit", "admin"})
_TRUE_WORDS = frozenset({"true", "1", "yes", "on"})
_FALSE_WORDS = frozenset({"false", "0", "no", "off"})

_reported_problems: set[str] = set()


@dataclass(frozen=True)
class AppKey:
    """One application's API key and what it may do.

    一個應用的 API key，以及它可以做的事。

    Attributes:
        name: the application name (the ``<APP>`` part of the setting, lowercased); it appears in logs, audit
            records and ``updated_by``
            應用的名字（設定名裡的 ``<應用>``，轉成小寫）；出現在 log、審計紀錄與 ``updated_by``
        key: the key the application sends as ``Authorization: Bearer <key>``
            應用以 ``Authorization: Bearer <key>`` 送來的 key
        endpoints: the endpoint IDs this key may use; ``None`` means every endpoint
            這把 key 可以用的端點 ID；``None`` 表示所有端點
        audit: whether CLI calls made with this key are written to the audit directory
            用這把 key 發出的 CLI 呼叫要不要寫進審計目錄
        admin: whether this key may change the default model shared by the whole service
            這把 key 能不能改整個服務共用的預設模型
    """

    name: str
    key: SecretStr = field(repr=False)
    endpoints: frozenset[str] | None = None
    audit: bool = True
    admin: bool = False

    def may_use(self, endpoint_id: str) -> bool:
        """Return whether this key may use the endpoint.

        回傳這把 key 能不能用這個端點。

        Args:
            endpoint_id: the endpoint ID (already normalized)
                端點 ID（已正規化）

        Returns:
            ``True`` if the endpoint is in this key's list, or the list is "every endpoint"
            端點在這把 key 的清單裡，或清單是「所有端點」時為 ``True``
        """
        return self.endpoints is None or endpoint_id in self.endpoints


def _report(message: str, level: int = logging.ERROR) -> None:
    """Log a configuration problem only once per message.

    同一則設定問題只記一次。
    """
    if message in _reported_problems:
        return
    _reported_problems.add(message)
    logger.log(level, message)


def _parse_bool(raw: Any, *, default: bool) -> bool | None:
    """Parse a ``true`` / ``false`` setting value; ``None`` when it cannot be read.

    解析 ``true`` / ``false`` 之類的設定值；讀不懂時回 ``None``。
    """
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    word = str(raw).strip().lower()
    if not word:
        return default
    if word in _TRUE_WORDS:
        return True
    if word in _FALSE_WORDS:
        return False
    return None


def _parse_endpoints(raw: Any, *, prefix: str) -> frozenset[str] | None | str:
    """Parse ``ENDPOINTS`` into a set of endpoint IDs, ``None`` for every endpoint, or a reason it is wrong.

    把 ``ENDPOINTS`` 解析成端點 ID 的集合；所有端點時為 ``None``；寫錯時回傳原因。
    """
    value = raw
    if isinstance(value, str):
        text = value.strip()
        if text == ALL_ENDPOINTS:
            return None
        if not text:
            value = None
        else:
            try:
                value = json.loads(text)
            except json.JSONDecodeError:
                return f'ENDPOINTS 不是 * 也不是 JSON 陣列（應為 * 或 ["端點", "端點"]）：{text[:80]}'
    if value is None:
        _report(f"{prefix}__ENDPOINTS 未設定，這把 key 不能使用任何端點（要開放全部請寫 *）。", logging.WARNING)
        return frozenset()
    if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
        return f"ENDPOINTS 必須是 * 或字串陣列：{str(raw)[:80]}"
    return frozenset(item.strip().lower() for item in value if item.strip())


def _app_key(raw_name: str, raw: Any) -> AppKey | None:
    """Turn one set of ``LLMSVC_API_KEYS__<APP>__*`` into a key; ``None`` after logging when it is wrong.

    把一組 ``LLMSVC_API_KEYS__<應用>__*`` 轉成 key；寫錯時記 ERROR 並回 ``None``。
    """
    name = raw_name.strip().lower()
    prefix = f"LLMSVC_API_KEYS__{raw_name.strip().upper()}"

    def skip(reason: str) -> None:
        _report(f"{prefix}：{reason}，已跳過這把 key。")

    if not _NAME_PATTERN.fullmatch(name):
        return skip(f"應用名 '{raw_name}' 不合規（只能用小寫英數字與單一 _、長度 ≤ 32）")
    if not isinstance(raw, dict):
        return skip("結構錯誤（應為 LLMSVC_API_KEYS__<應用>__KEY / ENDPOINTS / AUDIT / ADMIN）")
    values = {str(key).strip().lower(): value for key, value in raw.items()}
    for unknown in sorted(set(values) - _KNOWN_FIELDS):
        _report(
            f"{prefix}__{unknown.upper()} 不是已知欄位（可用：KEY / ENDPOINTS / AUDIT / ADMIN），已忽略。",
            logging.WARNING,
        )

    # 巢狀的環境變數會被當成 JSON 解析：純數字的 key 會變成數字，所以一律轉回字串
    # Nested environment values are parsed as JSON, so an all-digit key arrives as a number.
    key = "" if values.get("key") is None else str(values["key"]).strip()
    if not key:
        return skip("KEY 未設定")
    endpoints = _parse_endpoints(values.get("endpoints"), prefix=prefix)
    if isinstance(endpoints, str):
        return skip(endpoints)
    flags: dict[str, bool] = {}
    for flag, default in (("audit", True), ("admin", False)):
        parsed = _parse_bool(values.get(flag), default=default)
        if parsed is None:
            return skip(f"{flag.upper()}={values.get(flag)!r} 無法辨識（請用 true / false）")
        flags[flag] = parsed
    return AppKey(name=name, key=SecretStr(key), endpoints=endpoints, audit=flags["audit"], admin=flags["admin"])


def load_app_keys() -> dict[str, AppKey]:
    """Build every application key from the current settings.

    依目前設定組出所有應用的 key。

    Settings are re-read on every call. A key whose value another application already uses is skipped: the
    service could not tell the two applications apart.

    每次呼叫重新讀設定。值和另一個應用相同的 key 會被跳過：服務分不出是哪一個應用。

    Returns:
        application name → key; may be empty
        應用名 → key；可能是空的
    """
    raw = settings.LLMSVC_API_KEYS
    if not isinstance(raw, dict):
        _report(
            f"LLMSVC_API_KEYS 不應直接設值（目前為 {str(raw)[:40]!r}），請改用 LLMSVC_API_KEYS__<應用>__<欄位>；"
            "所有 key 都被忽略。",
        )
        return {}
    keys: dict[str, AppKey] = {}
    seen: dict[str, str] = {}
    for raw_name, entry in raw.items():
        app_key = _app_key(str(raw_name), entry)
        if app_key is None:
            continue
        value = app_key.key.get_secret_value()
        if value in seen:
            _report(f"LLMSVC_API_KEYS__{app_key.name.upper()}__KEY 和 '{seen[value]}' 的 key 相同，已跳過這把 key。")
            continue
        seen[value] = app_key.name
        keys[app_key.name] = app_key
    return keys


def authenticate(authorization: str | None) -> AppKey:
    """Return the application whose key the ``Authorization`` header carries.

    回傳 ``Authorization`` 標頭帶的是哪個應用的 key。

    Args:
        authorization: the raw header value (``Bearer <key>``), or ``None`` when the header is absent
            標頭的原始值（``Bearer <key>``）；沒有這個標頭時為 ``None``

    Returns:
        the matching application key
        對應的應用 key

    Raises:
        ApiError: with status 401 if the header is absent or malformed, the key matches no application, or the
            service has no key configured at all
            若沒有這個標頭或格式不對、key 對不上任何應用，或服務根本沒有設定任何 key，狀態碼 401
    """
    keys = load_app_keys()
    if not keys:
        raise ApiError.unauthorized(
            "LLM 服務沒有設定任何 API key（LLMSVC_API_KEYS__<應用>__KEY），所有請求都會被拒絕。"
        )
    scheme, _, token = (authorization or "").strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise ApiError.unauthorized("LLM 服務需要 API key：請帶 Authorization: Bearer <key>。")
    matched: AppKey | None = None
    for app_key in keys.values():
        # 每一把都比過，不提早結束，比對時間就不會透露是第幾把對上的
        # Compare against every key so timing does not reveal which one matched.
        if hmac.compare_digest(app_key.key.get_secret_value().encode(), token.encode()):
            matched = app_key
    if matched is None:
        raise ApiError.unauthorized("LLM 服務的 API key 不正確（請確認呼叫端的 key 與服務的 LLMSVC_API_KEYS 一致）。")
    return matched
