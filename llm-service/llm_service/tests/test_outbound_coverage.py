"""守門測試：客戶端不留沒有分類的錯誤、不自己重試，服務也不依賴 FluencyTides 後端的程式。

Guard tests: the clients raise no unclassified errors and do not retry on
their own, and the service imports nothing that exists only in the
FluencyTides backend.

這些測試用 ``ast`` 掃整個 ``app/``：規則很單純，新寫的程式放在哪個資料夾都會被檢查到，不必記得把它加進清單。
用語法樹而不是正規表示式：跨行的呼叫、註解或字串裡的同名文字都不會誤判。
"""

import ast
from collections.abc import Iterator
from pathlib import Path

from app.errors import LLMServiceError, OutboundError

SERVICE = Path(__file__).resolve().parents[1]
APP = SERVICE / "app"

#: 服務根類別：帶任何失敗類型的那一層。直接建立（不給類型）會掉到後備代碼，呼叫端分不出是哪一種失敗
ROOT_CLASSES = (LLMServiceError,)
SERVICE_ROOTS = {cls.__name__ for cls in ROOT_CLASSES}

#: 可以不給類型就建立服務根類別的地方：{檔案: 原因}
ALLOWED_WITHOUT_KIND = {
    "providers/failures.py": "unexpected_error：分類器不認得的例外，刻意沒有類型",
    "main.py": "沒有人預期的錯誤（500）：不知道是哪一種失敗，用後備代碼 LLM_SERVICE_ERROR",
    "jobs.py": "背景生成裡沒有人預期的錯誤：和 main.py 的 500 是同一件事，只是發生在背景",
}

#: 可以自己建 httpx 客戶端的地方：{檔案: 原因}。其他地方一律用 outbound.http.new_async_client
ALLOWED_OWN_HTTP_CLIENT = {
    "outbound/http.py": "共用客戶端的工廠",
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

    直接 ``LLMServiceError("…")`` 會掉到後備代碼（``LLM_SERVICE_ERROR``），呼叫端分不出是哪一種。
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


def test_the_allowed_exceptions_are_still_there():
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


def _imported_app_modules() -> Iterator[tuple[str, int, str]]:
    """列出服務裡每一個 ``app.…`` 的匯入：（檔案、行號、模組路徑）。Every ``app.…`` import in the service."""
    for folder in ("app", "scripts", "tests"):
        for path in sorted((SERVICE / folder).rglob("*.py")):
            relative = path.relative_to(SERVICE).as_posix()
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    if node.module == "app" or node.module.startswith("app."):
                        yield relative, node.lineno, node.module
                        for alias in node.names:
                            yield relative, node.lineno, f"{node.module}.{alias.name}"
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "app" or alias.name.startswith("app."):
                            yield relative, node.lineno, alias.name


def test_the_service_imports_only_its_own_app_package():
    """服務裡每一個 ``app.…`` 的匯入都指向服務自己的檔案。

    服務和 FluencyTides 後端的頂層套件都叫 ``app``。兩邊互不匯入：如果某一行匯入的模組在這個資料夾裡不存在，
    它就只能來自後端，映像建出來之後會直接 ImportError。
    """

    def exists(module: str) -> bool:
        path = SERVICE.joinpath(*module.split("."))
        return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()

    offenders = []
    for relative, line, module in _imported_app_modules():
        # ``from app.x import name`` 的 name 可能是模組，也可能是模組裡的名稱：只要 app.x 存在就算數
        parent = module.rsplit(".", 1)[0]
        if not exists(module) and not exists(parent):
            offenders.append(f"{relative}:{line}: {module}")
    assert offenders == [], "這些匯入指向服務裡不存在的模組（是不是後端的？）：\n" + "\n".join(offenders)


def test_the_service_names_no_backend_only_package():
    """服務的程式不提到後端才有的套件路徑（``app.infrastructure``、``app.core``、``app.services``）。"""
    backend_only = ("app.infrastructure", "app.core", "app.services")
    offenders = [
        f"{relative}:{line}: {module}"
        for relative, line, module in _imported_app_modules()
        if module.startswith(backend_only)
    ]
    assert offenders == []
