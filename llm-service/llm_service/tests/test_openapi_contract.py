"""契約文件與實作一致的測試。

Tests that keep the published contract in step with the application: the
committed ``openapi.json`` equals what the application generates, every
route answers errors in the contract's format, and the written reference
mentions every route.
"""

import json
from pathlib import Path

from scripts.export_openapi import OPENAPI_PATH, render_openapi

_DOCS = Path(__file__).resolve().parent.parent / "docs" / "design"
_METHODS = ("get", "put", "post", "delete", "patch")


def _operations(document: dict) -> list[tuple[str, str, dict]]:
    """列出文件裡的每個（方法、路徑、操作）。List every operation of the document."""
    return [
        (method, path, operation)
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if method in _METHODS
    ]


def test_committed_openapi_matches_the_application():
    """提交的 ``openapi.json`` 和應用產生的一致；不一致時重跑 ``python scripts/export_openapi.py``。"""
    assert OPENAPI_PATH.read_text(encoding="utf-8") == render_openapi(), (
        "docs/design/openapi.json 和實作對不上，請執行：python scripts/export_openapi.py"
    )


def test_every_authenticated_route_documents_the_error_format():
    """除了 /health，每個路由都宣告 401／403／422／502，而且都用契約的錯誤格式。"""
    document = json.loads(render_openapi())

    for method, path, operation in _operations(document):
        if path == "/health":
            continue
        for status in ("401", "403", "422", "502"):
            response = operation["responses"].get(status)
            assert response is not None, f"{method.upper()} {path} 沒有宣告 {status}"
            schema = response["content"]["application/json"]["schema"]
            assert schema == {"$ref": "#/components/schemas/ErrorResponse"}, f"{method.upper()} {path} {status}"


def test_every_route_has_a_summary_and_a_description():
    """每個路由都有給呼叫端看的摘要與說明。"""
    document = json.loads(render_openapi())

    for method, path, operation in _operations(document):
        assert operation.get("summary"), f"{method.upper()} {path} 沒有摘要"
        assert operation.get("description"), f"{method.upper()} {path} 沒有說明"


def test_reference_mentions_every_route():
    """契約文件提到每一個路由（``方法 路徑``）。"""
    reference = (_DOCS / "api_reference.md").read_text(encoding="utf-8")
    document = json.loads(render_openapi())

    for method, path, _operation in _operations(document):
        assert f"{method.upper()} {path}" in reference, f"api_reference.md 沒有提到 {method.upper()} {path}"
