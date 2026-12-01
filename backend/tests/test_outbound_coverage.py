"""守門測試：對外服務的客戶端不留沒有分類的錯誤，也不自己重試（outbound_requests_unify 計畫書 §4.1、§6）。

Guard tests: outbound clients raise no unclassified errors and do not retry on their own.

這些測試掃原始碼。規則很單純，所以用掃的：新寫的客戶端只要放在被掃的資料夾裡，就自動受到檢查。
"""

import re
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"

#: 已經接上共用呼叫層的資料夾，與它們拋的服務錯誤類別
CLASSIFIED: list[tuple[str, str]] = [
    ("infrastructure/llm", "LLMServiceError"),
    ("infrastructure/audio_evaluator", "LLMServiceError"),
    ("infrastructure/stt", "STTServiceError"),
    ("infrastructure/anki", "AnkiConnectError"),
    ("services", "AnkiConnectError"),
    ("services", "AnkiServiceError"),
]

#: 可以直接建立服務錯誤（不經 ``.of()``）的地方：(檔案, 原因)
ALLOWED_PLAIN = {
    "infrastructure/llm/failures.py": "unexpected_error：分類器不認得的例外，刻意沒有類型",
}


def _python_files(folder: str) -> list[Path]:
    return sorted((APP / folder).rglob("*.py"))


@pytest.mark.parametrize(("folder", "error"), CLASSIFIED)
def test_service_errors_are_raised_with_a_kind(folder, error):
    """服務錯誤一律帶著類型：用 ``.of(kind, …)`` 建立，或補脈絡時以 ``kind=`` 沿用原本錯誤的類型。

    直接 ``raise XxxServiceError("…")`` 會掉到後備代碼，呼叫端分不出是哪一種。
    """
    plain = re.compile(rf"\b{error}\((?!\s*\))")
    offenders = []
    for path in _python_files(folder):
        relative = path.relative_to(APP).as_posix()
        if relative in ALLOWED_PLAIN:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if plain.search(code) and "class " not in code and "kind=" not in code:
                offenders.append(f"{relative}:{number}: {line.strip()}")
    assert offenders == [], "這些地方的錯誤沒有失敗類型，請改用 .of(FailureKind.X, …) 或 kind=：\n" + "\n".join(offenders)


@pytest.mark.parametrize(("folder", "_error"), CLASSIFIED)
def test_openai_clients_turn_the_sdk_retries_off(folder, _error):
    """每個建 AsyncOpenAI 的地方都要 ``max_retries=0``：重試只在共用呼叫層做。"""
    offenders = []
    for path in _python_files(folder):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"AsyncOpenAI\(", text):
            call = text[match.start(): text.index(")", match.end()) + 1]
            # 建構式的參數可能跨行、裡面有註解：往後多看一段
            window = text[match.start(): match.start() + 600]
            if "max_retries=0" not in window.split("\n\n", 1)[0] and "max_retries=0" not in call:
                number = text.count("\n", 0, match.start()) + 1
                offenders.append(f"{path.relative_to(APP).as_posix()}:{number}")
    assert offenders == [], "這些 AsyncOpenAI 沒有關掉 SDK 自己的重試：\n" + "\n".join(offenders)
