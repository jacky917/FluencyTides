"""契約的錯誤回應案例（服務這一邊）。

Tests that every case in ``docs/design/error_cases.json`` is what the
service really answers for that error. The FluencyTides backend reads the
same file and checks the other direction (the answer becomes that error
again), so the wire format is pinned by one set of cases on both sides.
"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import errors
from app.errors import FailureKind, LLMServiceError
from app.errors.api import ApiError
from app.main import create_app

_CASES_FILE = Path(__file__).resolve().parent.parent / "docs" / "design" / "error_cases.json"
_DOCUMENT = json.loads(_CASES_FILE.read_text(encoding="utf-8"))
_CASES = _DOCUMENT["cases"]


def _build(case: dict) -> LLMServiceError:
    """依案例的類別、類型與訊息建立錯誤。Build the error a case describes."""
    error_class = getattr(errors, case["error"]["class"])
    kind = case["error"]["kind"]
    message = case["body"]["message"]
    return error_class.of(FailureKind(kind), message) if kind is not None else error_class(message)


@pytest.fixture(scope="module")
def client() -> TestClient:
    """加一條依案例名稱拋出對應錯誤的路由。A route that raises the error of the named case."""
    app = create_app()
    by_name = {case["name"]: case for case in _CASES}

    @app.get("/raise/{name}")
    async def raise_case(name: str):
        case = by_name[name]
        error = _build(case)
        if case["status"] != 502:
            raise ApiError(case["status"], error)
        raise error

    return TestClient(app)


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_service_answers_the_case(client, case):
    """這個錯誤經服務的錯誤處理，得到的狀態碼與 body 和案例完全相同。"""
    response = client.get(f"/raise/{case['name']}")

    assert response.status_code == case["status"]
    assert response.json() == case["body"]


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_case_is_consistent_with_the_error_classes(case):
    """案例本身沒有寫錯：類別和類型對得上（``of()`` 挑到的就是寫的那個類別），代碼與能不能再試照規則來。"""
    error = _build(case)
    body = case["body"]

    assert type(error).__name__ == case["error"]["class"]
    assert error.error_code == body["error_code"]
    assert (error.kind.value if error.kind else None) == body["kind"] == case["error"]["kind"]
    assert error.retryable is body["retryable"]
    if error.kind is not None:
        assert body["error_code"] == f"LLM_{error.kind.upper()}"


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_case_message_keeps_the_strings_callers_match(case):
    """訊息裡有呼叫端的生成腳本會比對的字串，也沒有不該出現的字串。"""
    message = case["body"]["message"]

    for fragment in case["must_contain"]:
        assert fragment in message
    for fragment in case["must_not_contain"]:
        assert fragment not in message


def test_cases_cover_every_kind_and_every_content_code():
    """八種失敗類型、兩種內容問題與沒有分類的失敗都有案例。"""
    kinds = {case["body"]["kind"] for case in _CASES}
    codes = {case["body"]["error_code"] for case in _CASES}

    assert kinds == {kind.value for kind in FailureKind} | {None}
    assert {"LLM_REFUSAL", "LLM_RETRY_EXHAUSTED", "LLM_SERVICE_ERROR"} <= codes
    assert {case["status"] for case in _CASES} == {401, 403, 422, 502, 503}


def test_skip_marker_matches_the_error_classes():
    """跳句的識別字串和錯誤類別的說明一致（生成腳本比對的就是它）。"""
    marker = _DOCUMENT["skip_marker"]

    assert marker == "LLM API 在所有重試後仍回傳空內容"
    assert marker in (errors.LLMRetryExhaustedError.__doc__ or "")
