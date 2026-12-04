"""守門測試：對外服務的客戶端不留沒有分類的錯誤，也不自己重試（outbound_requests_unify 計畫書 §4.1、§6）。

Guard tests: outbound clients raise no unclassified errors and do not retry on their own.

這些測試用 ``ast`` 掃整個 ``app/``：規則很單純，新寫的程式放在哪個資料夾都會被檢查到，不必記得把它加進清單。
用語法樹而不是正規表示式：跨行的呼叫、註解或字串裡的同名文字都不會誤判。
"""

import ast
import re
from collections.abc import Iterator
from pathlib import Path

from app.core.exceptions import AnkiServiceError, FailureKind, LLMServiceError, OutboundError, STTServiceError
from app.infrastructure.anki.client import AnkiConnectError
from app.infrastructure.anki.resend import KNOWN_ACTIONS, safe_to_resend, unknown_actions
from app.infrastructure.tts.errors import TTSEngineError

BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"

#: 服務根類別：帶任何失敗類型的那一層。直接建立（不給類型）會掉到後備代碼，呼叫端分不出是哪一種失敗。
#: AnkiConnectError 是客戶端自己的那一層（繼承 AnkiServiceError 的服務前綴），一樣帶任何類型
ROOT_CLASSES = (LLMServiceError, AnkiServiceError, AnkiConnectError, STTServiceError, TTSEngineError)
SERVICE_ROOTS = {cls.__name__ for cls in ROOT_CLASSES}

#: 可以不給類型就建立服務根類別的地方：{檔案: 原因}
ALLOWED_WITHOUT_KIND = {
    "infrastructure/llm/service_api.py": "error_from_response：LLM 服務回報的就是沒有分類的失敗，照樣還原成沒有類型",
}

#: 可以自己建 httpx 客戶端的地方：{檔案: 原因}。其他地方一律用 outbound.http.new_async_client
ALLOWED_OWN_HTTP_CLIENT = {
    "infrastructure/outbound/http.py": "共用客戶端的工廠",
    "bot/alerts.py": "當機告警要在其他元件都壞掉時也能送出，不依賴共用呼叫層（計畫書 §9 D6：P7 再處理）",
}


def _trees() -> Iterator[tuple[str, ast.AST]]:
    for path in sorted(APP.rglob("*.py")):
        yield path.relative_to(APP).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def _calls() -> Iterator[tuple[str, ast.Call]]:
    for relative, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                yield relative, node


def _called_name(call: ast.Call) -> str | None:
    """被呼叫的名稱：``Name(...)`` 的 Name，或 ``x.attr(...)`` 的 attr。"""
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


#: 模型商的 SDK：只有 LLM 服務（llm-service/）可以用。openai 例外：自架 Whisper 走 OpenAI 相容 API
#: The model providers' SDKs belong to the LLM service. ``openai`` stays: the self-hosted Whisper speaks its API.
PROVIDER_SDKS = ("google.genai", "google.generativeai", "anthropic", "jsonschema")


def test_the_backend_imports_no_model_provider_sdk():
    """後端不 import 模型商的 SDK：金鑰、SDK 與命令列工具都在 LLM 服務，後端只經 HTTP 呼叫它。"""
    offenders = []
    for relative, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if any(name == sdk or name.startswith(sdk + ".") for sdk in PROVIDER_SDKS):
                    offenders.append(f"{relative}:{node.lineno} import {name}")
    assert offenders == [], "模型商的 SDK 只能在 llm-service/ 使用：\n" + "\n".join(offenders)


def test_the_backend_runs_no_model_command_line_tool():
    """後端的 LLM 層不啟動子行程：模型的命令列工具（claude、agy）由 LLM 服務執行。"""
    offenders = []
    for relative, tree in _trees():
        if not relative.startswith(("infrastructure/llm/", "infrastructure/audio_evaluator/")):
            continue
        for node in ast.walk(tree):
            names = (
                [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            if any(name.split(".")[0] in ("subprocess", "shutil") for name in names):
                offenders.append(f"{relative}:{node.lineno}")
    assert offenders == [], "LLM 層不該啟動子行程（命令列工具在 llm-service/）：\n" + "\n".join(offenders)


def test_the_roots_listed_here_are_the_service_roots():
    """清單要跟著類別走：多了一個服務（自己宣告了新的 ``service`` 前綴）卻沒加進來，這個測試會提醒。"""

    def subclasses(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from subclasses(sub)

    declares_a_service = {
        cls.__name__
        for cls in subclasses(OutboundError)
        # 只看 app 裡定義的類別：其他測試會定義測試專用的錯誤類別
        if cls.__module__.startswith("app.") and "service" in cls.__dict__
    }
    assert declares_a_service <= SERVICE_ROOTS, "新的服務根類別要加進 ROOT_CLASSES"
    for cls in ROOT_CLASSES:
        assert cls.service and not cls.kinds and cls.content_retryable is None, cls.__name__


def test_service_errors_are_built_with_a_kind():
    """服務根類別一律帶著類型建立：``.of(kind, …)``、``.rewrap(原錯誤, …)``，或建構式的 ``kind=``。

    直接 ``XxxServiceError("…")`` 會掉到後備代碼（``LLM_SERVICE_ERROR``），呼叫端分不出是哪一種。
    """
    offenders = [
        f"{relative}:{call.lineno}: {call.func.id}(…)"
        for relative, call in _calls()
        if isinstance(call.func, ast.Name)
        and call.func.id in SERVICE_ROOTS
        and not any(keyword.arg == "kind" for keyword in call.keywords)
        and relative not in ALLOWED_WITHOUT_KIND
    ]
    assert offenders == [], "這些錯誤沒有失敗類型，請改用 .of(FailureKind.X, …) 或 .rewrap(…)：\n" + "\n".join(offenders)


def test_the_allowed_exception_is_still_there():
    """允許清單裡的檔案真的還有那個例外；沒有了就該把它從清單拿掉。"""
    plain = {
        relative
        for relative, call in _calls()
        if isinstance(call.func, ast.Name)
        and call.func.id in SERVICE_ROOTS
        and not any(keyword.arg == "kind" for keyword in call.keywords)
    }
    assert plain == set(ALLOWED_WITHOUT_KIND)


def test_openai_clients_turn_the_sdk_retries_off():
    """每個建 OpenAI SDK 客戶端的地方都要 ``max_retries=0``：重試只在共用呼叫層做，否則會疊成 3 × 3 次。"""
    built = [(relative, call) for relative, call in _calls() if _called_name(call) in ("AsyncOpenAI", "OpenAI")]
    assert built, "應該找得到建立 AsyncOpenAI 的地方"

    def retries_off(call: ast.Call) -> bool:
        values = [keyword.value for keyword in call.keywords if keyword.arg == "max_retries"]
        return len(values) == 1 and isinstance(values[0], ast.Constant) and values[0].value == 0

    offenders = [f"{relative}:{call.lineno}" for relative, call in built if not retries_off(call)]
    assert offenders == [], "這些 OpenAI 客戶端沒有關掉 SDK 自己的重試（max_retries=0）：\n" + "\n".join(offenders)


def test_httpx_clients_come_from_the_shared_factory():
    """httpx 客戶端只在共用工廠建立：那裡關掉了傳輸層的重試、設了短的連線逾時與連線數上限。"""
    names = ("AsyncClient", "Client", "AsyncHTTPTransport", "HTTPTransport")
    own = {
        relative
        for relative, call in _calls()
        if isinstance(call.func, ast.Attribute)
        and call.func.attr in names
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "httpx"
    }
    assert own == set(ALLOWED_OWN_HTTP_CLIENT), "自己建 httpx 客戶端的檔案和允許清單不一致"


def _anki_actions_in_app() -> set[tuple[str, int, str]]:
    """app 裡寫死的 AnkiConnect 動作名：``_invoke("名稱", …)``，以及 ``multi`` 子動作的 ``{"action": "名稱", …}``。"""
    found: set[tuple[str, int, str]] = set()
    for relative, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _called_name(node) == "_invoke" and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    found.add((relative, node.lineno, first.value))
            if isinstance(node, ast.Dict):
                keys = {key.value for key in node.keys if isinstance(key, ast.Constant)}
                # multi 的子動作只有 action（和可有可無的 params、version）；其他帶 "action" 的字典不是送給 Anki 的
                if "action" in keys and keys <= {"action", "params", "version"}:
                    value = node.values[[isinstance(k, ast.Constant) and k.value == "action" for k in node.keys].index(True)]
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        found.add((relative, node.lineno, value.value))
    return found


def test_every_anki_action_in_the_app_is_in_the_resend_table():
    """app 送給 AnkiConnect 的每個動作都要列在重送表裡（含服務層用 ``multi`` 送的子動作）。

    沒列的動作會被當成不能重送：讀取類的請求中斷後不再重試，還改走不重用連線的客戶端，等於默默變慢、變脆弱。
    """
    actions = _anki_actions_in_app()
    assert len(actions) > 50, "應該找得到客戶端的幾十個動作"
    assert any(relative.startswith("services/") for relative, _, _ in actions), "應該找得到服務層 multi 的子動作"
    missing = sorted(f"{relative}:{line}: {name}" for relative, line, name in actions if name not in KNOWN_ACTIONS)
    assert missing == [], "這些動作沒有列在 app/infrastructure/anki/resend.py：\n" + "\n".join(missing)


def test_the_dashboards_batched_reads_can_be_resent():
    """儀表板用 ``multi`` 一次送好幾個讀取：每個子動作都要算可重送，中斷時整批才會重試。"""
    source = (APP / "services" / "dashboard_service.py").read_text(encoding="utf-8")
    sub_actions = sorted(set(re.findall(r'\{"action": "(\w+)"', source)))
    assert len(sub_actions) >= 6
    batch = {"actions": [{"action": name} for name in sub_actions]}
    assert unknown_actions("multi", batch) == []
    assert safe_to_resend("multi", batch) is True


def test_failure_kinds_match_the_frontend():
    """前端的 ``FailureKind`` 型別和後端的列舉要一一對應：前端不認得的類型會被當成沒有類型。"""
    source = (BACKEND.parent / "frontend" / "src" / "types" / "api.ts").read_text(encoding="utf-8")
    declaration = re.search(r"export type FailureKind =(.*?);", source, re.S)
    assert declaration, "frontend/src/types/api.ts 應該有 FailureKind 型別"
    assert set(re.findall(r"'(\w+)'", declaration[1])) == {kind.value for kind in FailureKind}


def test_may_have_run_matches_the_frontend():
    """「請求有沒有可能已經被執行」前後端各有一份：前端用它決定寫入失敗的標題，兩邊要一致。"""
    source = (BACKEND.parent / "frontend" / "src" / "lib" / "apiError.ts").read_text(encoding="utf-8")
    table = dict(re.findall(r"^  (\w+): \{ advice: .*, mayHaveRun: (true|false) \},$", source, re.M))
    assert table == {kind.value: str(kind.may_have_run).lower() for kind in FailureKind}
