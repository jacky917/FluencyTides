"""Single assembly point for model labels, and the single rule that normalises endpoint IDs and types.

模型標籤的唯一組裝點，以及端點 ID 與類型的唯一正規化規則。

Every answer of this service reports the label of the model it really used, in the format
``(endpoint)model@effort``; calling applications store it as they like (FluencyTides writes it to Anki tags and
to its generation records):

- when the endpoint ID is ``google``, ``openai``, or empty, no prefix is added (keeping the bare model name the
  callers' historical data uses)
- every other endpoint is prefixed with ``(endpoint ID)``
- when ``effort`` is not empty, ``@effort`` is appended (stripped and lowercased, matching the value the
  allowlist check accepts)
- ``strip_prefix`` can remove a redundant model-name prefix (for example ``claude-opus-5`` → ``opus-5``,
  because the prefix already says claude-code)

這個服務的每個回答都回報實際用到的模型標籤，格式 ``(端點)模型@effort``；呼叫端自己決定怎麼存（FluencyTides 寫進
Anki tag 與生成紀錄）：

- 端點 ID 為 ``google`` / ``openai`` / 空 時不加前綴（沿用呼叫端歷史資料的裸模型名）
- 其餘端點冠 ``(端點 ID)``
- ``effort`` 非空時追加 ``@effort``（去空白、小寫——與白名單檢查接受的值一致）
- ``strip_prefix`` 可去掉模型名的冗餘前綴（如 ``claude-opus-5`` → ``opus-5``，因為前綴已寫明 claude-code）

The rule lives in one place because, before it did, two copies that disagreed mislabelled real records.

這條規則只放在一個地方，因為以前有兩份不一致的寫法，誤標過真實的紀錄。

This module depends only on the standard library. :mod:`app.endpoints` and :mod:`app.factory` both take
:func:`normalize_provider` from here, so the endpoint type used to pick a client and the one read from
``.env`` come from the same rule.

本模組只依賴標準庫。``app.endpoints`` 與 ``app.factory`` 都從這裡取 ``normalize_provider``，挑客戶端用的端點
類型與從 ``.env`` 讀到的類型因此出自同一條規則。
"""

# 不冠 provider 前綴的服務商：歷史資料以裸模型名記錄，保持相容
# Providers whose labels stay as the bare model name for compatibility.
NO_PREFIX_PROVIDERS: frozenset[str] = frozenset({"google", "openai", ""})


def normalize_provider(value: str | None) -> str:
    """Normalize a provider value by stripping whitespace and lowercasing it.

    正規化 provider 值（去空白、小寫）。

    Args:
        value: the raw provider value; ``None`` is treated as empty
            原始 provider 值；``None`` 視為空字串

    Returns:
        the normalized provider; an empty string for ``None`` or blank input
        正規化後的 provider；``None`` 或空白輸入時為空字串
    """
    return (value or "").strip().lower()


def build_model_label(
    provider: str | None,
    model: str,
    effort: str | None = None,
    *,
    strip_prefix: str = "",
) -> str:
    """Build the ``(provider)model@effort`` label.

    組出 ``(provider)model@effort`` 格式的標籤。

    Args:
        provider: the endpoint ID; case- and surrounding-whitespace-insensitive
            端點 ID；大小寫與前後空白不敏感
        model: the model name
            模型名
        effort: the effort level; ``None`` or empty means the provider has no such notion. Case- and
            whitespace-insensitive.
            推理力度；``None`` / 空表示該 provider 無此概念。大小寫與空白不敏感。
        strip_prefix: the prefix to strip from the model name (for example ``"claude-"``)
            要從模型名去掉的前綴（如 ``"claude-"``）

    Returns:
        the label string
        標籤字串
    """
    normalized = normalize_provider(provider)
    display_model = model.removeprefix(strip_prefix) if strip_prefix else model
    label = display_model if normalized in NO_PREFIX_PROVIDERS else f"({normalized}){display_model}"
    normalized_effort = (effort or "").strip().lower()
    if normalized_effort:
        label = f"{label}@{normalized_effort}"
    return label
