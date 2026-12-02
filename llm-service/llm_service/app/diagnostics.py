"""Probes that tell whether an endpoint can really work: the CLI's version, the account, a real request.

確認一個端點是不是真的能用的探測：CLI 的版本、帳號、一次真的請求。

Carried over from the diagnostics of the FluencyTides backend. A probe never raises for what it finds: it reports
"what is broken" in its result, because diagnostics must keep working when the environment is broken.

從 FluencyTides 後端的診斷搬過來。探測不會因為它發現的問題而拋出例外：它把「壞在哪」寫在結果裡，因為環境壞掉
的時候診斷仍然要能用。

Only :func:`probe_auth` sends a request to a model provider (and so uses quota); the rest runs local commands
that make no model request.

只有 :func:`probe_auth` 會送請求給模型商（因此會花額度）；其餘只跑不發模型請求的本機指令。
"""

import asyncio
import json
import logging
import subprocess
from typing import Any

from app.config import settings
from app.endpoints import TYPE_CLAUDE_CODE
from app.errors import ServiceBaseError
from app.providers.base import BaseLLMClient

logger = logging.getLogger(__name__)

# probe=auth 送出的最小請求
# The minimal request probe=auth sends.
_AUTH_SYSTEM_PROMPT = "You are a connectivity check. Reply with the requested JSON only."
_AUTH_USER_PROMPT = 'Return {"ok": true}.'
_AUTH_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


def _decode(data: bytes | None) -> str:
    """Decode subprocess output for a message.

    把子程序的輸出解碼成訊息用的文字。
    """
    return (data or b"").decode("utf-8", errors="replace").strip()


def _env_of(client: BaseLLMClient) -> dict[str, str] | None:
    """Return the environment the client runs its CLI with, when it has one.

    回傳客戶端跑 CLI 時用的環境（有的話）。

    Probes use the client's own environment: the antigravity one disables the CLI's auto-update, and the claude
    one carries the injected token.

    探測用客戶端自己的環境：antigravity 的會關掉 CLI 的自動更新，claude 的帶著注入的 token。
    """
    build_env = getattr(client, "_build_env", None)
    return build_env() if callable(build_env) else None


def describe_cli(client: BaseLLMClient) -> dict[str, Any]:
    """Describe a CLI client without running anything: its executable, effort and token settings.

    不執行任何東西，描述一個 CLI 客戶端：執行檔、effort 與 token 的設定。

    The token itself is never included, only whether one is set and whether its format looks right.

    不含 token 本身，只有「有沒有設定」與「格式看起來對不對」。

    Args:
        client: the client; a client that is not a CLI type yields an empty dict
            客戶端；不是 CLI 型的客戶端得到空字典

    Returns:
        ``cli_path`` and ``effort``; for claude-code also ``oauth_token_configured``, ``oauth_token_format_ok``
        and ``oauth_token_format_error``
        ``cli_path`` 與 ``effort``；claude-code 另有 ``oauth_token_configured``、``oauth_token_format_ok`` 與
        ``oauth_token_format_error``
    """
    cli_path = getattr(client, "cli_path", None)
    if not cli_path:
        return {}
    info: dict[str, Any] = {"cli_path": cli_path, "effort": client.effort}
    if client.endpoint.type != TYPE_CLAUDE_CODE:
        return info

    token = (settings.LLM_CLAUDE_CODE_OAUTH_TOKEN or "").strip()
    # token 格式的靜態檢查：setup-token 的輸出應為連續字串，內含空白是複製時被斷行切開
    # A static check of the token format: whitespace inside means it was cut by a line break when copied.
    format_ok: bool | None = None
    format_error: str | None = None
    if token:
        if any(character.isspace() for character in token):
            format_ok, format_error = False, "token 內含空白字元（疑為複製 setup-token 輸出時被斷行切開）"
        elif not token.startswith("sk-ant-"):
            format_ok, format_error = False, "token 前綴非 sk-ant-（疑為貼錯內容）"
        else:
            format_ok = True
    info["oauth_token_configured"] = bool(token)
    info["oauth_token_format_ok"] = format_ok
    info["oauth_token_format_error"] = format_error
    return info


async def probe_cli_version(client: BaseLLMClient) -> dict[str, str]:
    """Run ``<cli> --version`` and report the version, or why it could not be read.

    執行 ``<cli> --version``，回報版本或讀不到的原因。

    This proves the executable exists and can run; it makes no model request.

    這證明執行檔存在而且跑得起來；不會發模型請求。

    Args:
        client: a CLI client; a client that is not a CLI type yields an empty dict
            CLI 型的客戶端；不是 CLI 型的客戶端得到空字典

    Returns:
        ``{"cli_version": …}`` on success, ``{"cli_version_error": …}`` otherwise
        成功時是 ``{"cli_version": …}``，否則是 ``{"cli_version_error": …}``
    """
    cli_path = getattr(client, "cli_path", None)
    if not cli_path:
        return {}
    env = _env_of(client)

    def run() -> subprocess.CompletedProcess[bytes]:
        return subprocess.run([cli_path, "--version"], capture_output=True, timeout=15, env=env)

    try:
        completed = await asyncio.to_thread(run)
    except Exception as error:  # noqa: BLE001 - 診斷必須帶病回報
        return {"cli_version_error": f"{type(error).__name__}: {error}"[:300]}
    output = _decode(completed.stdout)
    if completed.returncode == 0 and output:
        return {"cli_version": output}
    detail = _decode(completed.stderr) or output or "（無輸出）"
    return {"cli_version_error": f"exit={completed.returncode}: {detail}"[:300]}


async def probe_account(client: BaseLLMClient) -> dict[str, Any]:
    """Report the signed-in account's subscription plan (``claude auth status --json``).

    回報登入帳號的訂閱方案（``claude auth status --json``）。

    Only non-identifying fields are kept (whether signed in, subscription type, auth method, API provider); the
    e-mail and organization the CLI also returns are always dropped. With an injected token the CLI reports no
    plan at all, and ``logged_in`` then only means "a token is set"; proving that the token really authenticates
    needs :func:`probe_auth`.

    只留不會識別身分的欄位（是否登入、訂閱型別、認證方式、API 供應方）；CLI 同時回傳的 e-mail 與組織一律丟掉。
    以注入的 token 認證時，CLI 完全不回報方案，這時 ``logged_in`` 只代表「token 有設定」；要證明 token 真的能通過
    認證，要用 :func:`probe_auth`。

    Args:
        client: the client
            客戶端

    Returns:
        ``{"status": "ok", "logged_in", "subscription_type", "auth_method", "api_provider"}``; ``{"status":
        "unknown", "detail"}`` when the probe fails; ``{"status": "unsupported", "detail"}`` for every type other
        than claude-code
        ``{"status": "ok", "logged_in", "subscription_type", "auth_method", "api_provider"}``；探測不到時是
        ``{"status": "unknown", "detail"}``；claude-code 以外的類型是 ``{"status": "unsupported", "detail"}``
    """
    cli_path = getattr(client, "cli_path", None)
    if client.endpoint.type != TYPE_CLAUDE_CODE or not cli_path:
        return {"status": "unsupported", "detail": f"{client.endpoint.type} 類端點沒有帳號探測"}
    env = _env_of(client)

    def run() -> subprocess.CompletedProcess[bytes]:
        return subprocess.run([cli_path, "auth", "status", "--json"], capture_output=True, timeout=20, env=env)

    try:
        completed = await asyncio.to_thread(run)
    except Exception as error:  # noqa: BLE001 - 診斷必須帶病回報
        return {"status": "unknown", "detail": f"{type(error).__name__}: {error}"[:300]}
    stdout = _decode(completed.stdout)
    if completed.returncode != 0:
        detail = _decode(completed.stderr) or stdout or "（無輸出）"
        return {"status": "unknown", "detail": f"exit={completed.returncode}: {detail[:300]}"}
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return {
            "status": "unknown",
            "detail": f"輸出非 JSON（CLI 版本可能不支援 auth status --json）：{stdout[:120]}",
        }
    if not isinstance(payload, dict):
        return {"status": "unknown", "detail": "輸出 JSON 不是物件"}
    return {
        "status": "ok",
        "logged_in": bool(payload.get("loggedIn")),
        "subscription_type": payload.get("subscriptionType"),
        "auth_method": payload.get("authMethod"),
        "api_provider": payload.get("apiProvider"),
    }


async def probe_auth(client: BaseLLMClient) -> dict[str, str]:
    """Send one minimal real request with the client to prove it can authenticate. **This uses quota.**

    用客戶端送一個最小的真實請求，證明它真的能通過認證。**這會花額度。**

    A version probe only proves the executable runs, and a key that is set may still be refused; only a real
    request shows that. The request goes through the client's normal generation path, to the very model the
    caller named.

    版本探測只能證明執行檔跑得起來，有設定的金鑰也可能被拒絕；只有真的打一次才知道。這個請求走客戶端平常的生成
    路徑，打的就是呼叫端指定的那個模型。

    Args:
        client: the client to test
            要測試的客戶端

    Returns:
        ``{"status": "ok", "detail"}`` when the request succeeded; ``{"status": "failed", "detail",
        "error_code"}`` otherwise
        請求成功時是 ``{"status": "ok", "detail"}``；否則是 ``{"status": "failed", "detail", "error_code"}``
    """
    try:
        result = await client.generate_structured_data(_AUTH_SYSTEM_PROMPT, _AUTH_USER_PROMPT, _AUTH_SCHEMA)
    except ServiceBaseError as error:
        return {"status": "failed", "detail": error.message[:500], "error_code": error.error_code}
    except Exception as error:  # noqa: BLE001 - 診斷必須帶病回報
        logger.exception("認證探測遇到未預期的錯誤")
        detail = f"{type(error).__name__}: {error}"[:300]
        return {"status": "failed", "detail": detail, "error_code": "LLM_SERVICE_ERROR"}
    return {"status": "ok", "detail": f"最小請求成功（{result.model_name}，第 {result.attempt_count} 次嘗試）"}
