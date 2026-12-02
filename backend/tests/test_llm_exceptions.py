"""``LLMServiceError`` 三個子類的測試（計畫 D5）。

Tests for the three ``LLMServiceError`` subclasses: distinct ``error_code``,
subclass relationship preserved, and the codes surfacing through the
project's global exception handler into ``ErrorResponse``.

哪一種空內容變成哪個子類別（安全拒答、版權重複、一般空內容）是模型商客戶端的事，客戶端在 LLM 服務裡，
測試也在那邊（``llm-service/llm_service/tests/test_exceptions.py``）；服務回報的錯誤還原成同一個類別，
見 ``test_llm_service_api.py`` 的契約案例。
"""

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.exceptions import (
    FluencyTidesError,
    LLMQuotaError,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
    LLMServiceUnavailableError,
)


@pytest.mark.parametrize(
    ("exc_cls", "code"),
    [
        (LLMRetryExhaustedError, "LLM_RETRY_EXHAUSTED"),
        (LLMQuotaError, "LLM_QUOTA"),
        (LLMRefusalError, "LLM_REFUSAL"),
        (LLMServiceUnavailableError, "LLM_UPSTREAM"),
    ],
)
def test_subclass_has_own_code_and_stays_a_service_error(exc_cls, code):
    exc = exc_cls("msg")
    assert exc.error_code == code
    assert isinstance(exc, LLMServiceError)  # 既有 except LLMServiceError 一律仍能捕獲
    assert exc.status_code == LLMServiceError.status_code
    assert exc.message == "msg"


def test_base_code_unchanged():
    assert LLMServiceError("x").error_code == "LLM_SERVICE_ERROR"


def test_codes_reach_error_response_through_global_handler():
    """經 main.py 的全域 handler，error_code 原樣進入 ErrorResponse。"""
    try:
        from app.main import fluencytides_error_handler
    except Exception as import_error:  # noqa: BLE001 - 環境缺依賴時跳過而非誤判
        pytest.skip(f"app.main 無法載入: {import_error}")

    app = FastAPI()
    app.add_exception_handler(FluencyTidesError, fluencytides_error_handler)

    @app.get("/boom")
    async def boom():
        raise LLMQuotaError("LLM API 回報額度 (Quota)")

    resp = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert resp.status_code == LLMQuotaError.status_code
    body = resp.json()
    assert body["error_code"] == "LLM_QUOTA"
    assert "Quota" in body["message"]

