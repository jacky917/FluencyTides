"""LLM client factory: endpoint type → client class.

LLM 客戶端工廠：端點類型 → 客戶端類別。

Takes the client class from the registry according to the type of the given endpoint and creates an instance.
A module is loaded with ``importlib`` only when selected, so third-party dependencies (jsonschema / google-genai)
do not become startup prerequisites of other providers.

依指定端點的類型從註冊表取得客戶端類別並建立實例。模組在被選中時才 ``importlib`` 載入，第三方依賴（jsonschema /
google-genai）因此不成為其他 provider 的啟動前提。

The static facts of each type ("is it a CLI", "does it take an effort") live in :mod:`app.traits`, so they can
be answered without importing any provider module. They are **checked against the class's own declarations at
load time** and raise on mismatch, so the two cannot drift.

各類型的靜態事實（「是不是 CLI」「收不收 effort」）放在 ``app.traits``，不用 import 任何 provider 模組就能回答。
它們在**載入時與類別本身的宣告核對**，不一致即拋錯，所以兩邊不會漂移。

Every client takes the same three arguments ``model`` / ``effort`` / ``endpoint``; providers that do not support
effort are rejected by :class:`~app.providers.base.BaseLLMClient` according to ``SUPPORTS_EFFORT``.

所有客戶端一律收 ``model`` / ``effort`` / ``endpoint`` 三個參數；不支援 effort 的 provider 由 ``BaseLLMClient`` 依
``SUPPORTS_EFFORT`` 拒絕。

To add a provider, add one row to ``_REGISTRY`` and one to ``app.traits.TRAITS``; wrong facts are caught at the
first resolution.

新增 provider 的作法：在 ``_REGISTRY`` 與 ``app.traits.TRAITS`` 各加一列；事實填錯會在第一次解析時被抓到。
"""

import importlib
import logging
from dataclasses import dataclass

from app.endpoints import (
    TYPE_ANTHROPIC,
    TYPE_ANTIGRAVITY,
    TYPE_CLAUDE_CODE,
    TYPE_GEMINI_NATIVE,
    TYPE_OPENAI,
    TYPE_OPENAI_NATIVE,
    get_endpoint,
    skip_reason,
)
from app.errors import FailureKind, LLMServiceError
from app.labels import normalize_provider
from app.providers.base import BaseLLMClient, EffortArg
from app.traits import TRAITS, TypeTraits

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ProviderEntry:
    """One row of the registry.

    註冊表的一列。

    Attributes:
        module: the module name under ``app.providers``
            ``app.providers`` 下的模組名
        class_name: the client class name inside that module
            該模組內的客戶端類別名
        provider_name: the class's ``PROVIDER_NAME``; differs from the endpoint type only for the
            OpenAI-compatible client
            類別的 ``PROVIDER_NAME``；只有 OpenAI 相容的客戶端和端點類型不同
    """

    module: str
    class_name: str
    provider_name: str


# 端點類型 → 註冊列。模組在被選中時才載入；靜態事實於載入時與類別核對。
# Endpoint type → registry row. A module is loaded only when selected.
_REGISTRY: dict[str, _ProviderEntry] = {
    TYPE_OPENAI: _ProviderEntry("client", "LLMClient", "openai-compatible"),
    TYPE_GEMINI_NATIVE: _ProviderEntry("gemini_native_client", "GeminiNativeLLMClient", TYPE_GEMINI_NATIVE),
    TYPE_CLAUDE_CODE: _ProviderEntry("claude_code_client", "ClaudeCodeLLMClient", TYPE_CLAUDE_CODE),
    TYPE_ANTIGRAVITY: _ProviderEntry("antigravity_client", "AntigravityLLMClient", TYPE_ANTIGRAVITY),
    TYPE_ANTHROPIC: _ProviderEntry("anthropic_client", "AnthropicLLMClient", TYPE_ANTHROPIC),
    TYPE_OPENAI_NATIVE: _ProviderEntry("openai_native_client", "OpenAINativeLLMClient", TYPE_OPENAI_NATIVE),
}


def _verify_entry(key: str, entry: _ProviderEntry, traits: TypeTraits, client_cls: object) -> None:
    """Verify at load time that the static declarations match the class, preventing drift.

    載入時核對靜態宣告與類別本身一致，防止兩處漂移。

    Tests often replace the class with ``MagicMock``; the check is skipped when it is not a real class.

    測試常以 ``MagicMock`` 替換類別；非真實類別時跳過核對。

    Raises:
        RuntimeError: if ``PROVIDER_NAME``, the accepted endpoint types, ``is_cli``, ``supports_effort`` or the
            label prefix to strip disagrees with the class
            若 ``PROVIDER_NAME``、可接受的端點類型、``is_cli``、``supports_effort`` 或標籤要去掉的前綴與類別不一致
    """
    if not isinstance(client_cls, type):
        return
    # 以 MRO 名稱判斷而不 import cli_base：核對不該把 jsonschema 拉進非 CLI 路徑
    is_cli = any(base.__name__ == "HeadlessCliLLMClient" for base in client_cls.__mro__)
    problems: list[str] = []
    if getattr(client_cls, "PROVIDER_NAME", None) != entry.provider_name:
        problems.append(f"PROVIDER_NAME={getattr(client_cls, 'PROVIDER_NAME', None)!r} ≠ {entry.provider_name!r}")
    if key not in getattr(client_cls, "ENDPOINT_TYPES", frozenset()):
        problems.append(f"ENDPOINT_TYPES 不含 {key!r}")
    if is_cli != traits.is_cli:
        problems.append(f"is_cli 宣告為 {traits.is_cli} 但類別{'是' if is_cli else '不是'} HeadlessCliLLMClient")
    if bool(getattr(client_cls, "SUPPORTS_EFFORT", False)) != traits.supports_effort:
        problems.append(
            f"supports_effort 宣告為 {traits.supports_effort} 但類別 SUPPORTS_EFFORT="
            f"{getattr(client_cls, 'SUPPORTS_EFFORT', None)}"
        )
    if bool(getattr(client_cls, "SUPPORTS_TEXT", False)) != traits.supports_text:
        problems.append(
            f"supports_text 宣告為 {traits.supports_text} 但類別 SUPPORTS_TEXT="
            f"{getattr(client_cls, 'SUPPORTS_TEXT', None)}"
        )
    if getattr(client_cls, "MODEL_LABEL_STRIP_PREFIX", "") != traits.strip_model_prefix:
        problems.append(
            f"strip_model_prefix 宣告為 {traits.strip_model_prefix!r} 但類別 MODEL_LABEL_STRIP_PREFIX="
            f"{getattr(client_cls, 'MODEL_LABEL_STRIP_PREFIX', None)!r}"
        )
    if problems:
        raise RuntimeError(f"端點類型 {key!r} 的靜態宣告與 {client_cls.__name__} 不一致: {'; '.join(problems)}")


def resolve_client_class(endpoint_type: str) -> type[BaseLLMClient]:
    """Resolve the client class for an endpoint type without instantiating it.

    依端點類型取得客戶端類別（不實例化）。

    Args:
        endpoint_type: the endpoint type; case and surrounding whitespace are ignored
            端點類型；忽略大小寫與前後空白

    Returns:
        the matching client class
        對應的客戶端類別

    Raises:
        LLMServiceError: with kind ``CONFIG`` if no client is registered for the type
            若這個類型沒有註冊客戶端，類型為 ``CONFIG``
        RuntimeError: if the static declarations disagree with the class (a development-time error)
            若靜態宣告與類別不一致（開發期錯誤）
    """
    key = normalize_provider(endpoint_type)
    entry = _REGISTRY.get(key)
    if entry is None:
        raise LLMServiceError.of(FailureKind.CONFIG, f"LLM 服務還不支援 {key or '（空）'} 類的端點。")
    module = importlib.import_module(f"app.providers.{entry.module}")
    client_cls = getattr(module, entry.class_name)
    _verify_entry(key, entry, TRAITS[key], client_cls)
    return client_cls


def is_cli_provider(endpoint_type: str | None) -> bool:
    """Return whether the endpoint type runs a command-line tool.

    回傳這個端點類型是不是跑命令列工具。

    A pure lookup that never imports provider modules, so it works even when their dependencies are missing.

    純查表，不 import 任何 provider 模組，因此依賴缺失時仍可運作。

    Args:
        endpoint_type: the endpoint type; case and surrounding whitespace are ignored
            端點類型；忽略大小寫與前後空白

    Returns:
        ``True`` if the type is registered and is a CLI
        這個類型有註冊而且是 CLI 型時為 ``True``
    """
    key = normalize_provider(endpoint_type)
    return key in _REGISTRY and TRAITS[key].is_cli


def providers_supporting_effort() -> list[str]:
    """Return the endpoint types that accept an ``effort`` (a pure lookup, for error messages).

    回傳接受 ``effort`` 的端點類型清單（純查表，供錯誤訊息用）。

    Returns:
        the endpoint types in registration order
        依註冊順序排列的端點類型
    """
    return [key for key in _REGISTRY if TRAITS[key].supports_effort]


def create_llm_client(*, endpoint: str, model: str, effort: EffortArg = None) -> BaseLLMClient:
    """Create the client for an endpoint, a model and an effort.

    依端點、模型與 effort 建立客戶端。

    Nothing is sent to a provider here; construction only checks what can be checked locally (the key, the
    executable, the effort value, the token format).

    這裡不會送任何東西給模型商；建構時只檢查在本機查得出來的事（金鑰、執行檔、effort 的值、token 的格式）。

    Args:
        endpoint: the endpoint ID (see :mod:`app.endpoints`)
            端點 ID（見 ``app.endpoints``）
        model: the model name
            模型名
        effort: the thinking depth; ``None`` keeps the endpoint's configured default, ``OMIT_EFFORT`` means not
            sending one. Giving a value to an unsupported provider raises.
            思考深度；None 沿用該端點設定的預設，``OMIT_EFFORT`` 表示不傳。不支援的 provider 給值即拋錯。

    Returns:
        the matching client
        對應的客戶端

    Raises:
        LLMServiceError: if the endpoint does not exist (undefined, or skipped because of a wrong setting) or the
            client fails to initialize (for example the API key is unset, the effort value is invalid or
            unsupported, the CLI executable is not found)
            若端點不存在（未定義，或設定有誤已被跳過），或客戶端初始化失敗（如 API 金鑰未設、effort 值非法或不受
            支援、找不到 CLI 執行檔）
    """
    found = get_endpoint(endpoint)
    if found is None:
        reason = skip_reason(endpoint)
        detail = (
            f"LLM_ENDPOINTS__{endpoint.strip().upper()} 設定有誤已被跳過——{reason}"
            if reason
            else "未在 LLM 服務的 .env 定義"
        )
        raise LLMServiceError.of(FailureKind.CONFIG, f"LLM 端點 '{endpoint}' 不存在：{detail}。")
    client_cls = resolve_client_class(found.type)
    logger.debug(
        "LLM 端點 = %s（%s），使用 %s。",
        found.id,
        found.type,
        # getattr 而非直取 __name__：測試以 MagicMock 替換類別時沒有此屬性
        getattr(client_cls, "__name__", repr(client_cls)),
    )
    return client_cls(model=model, effort=effort, endpoint=found)
