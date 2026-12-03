"""契約的模型選擇案例（服務這一邊）。

Tests that every case in ``docs/design/selection_cases.json`` is what the
service's own rule (:func:`app.selection.check_selection`) decides. The
FluencyTides backend reads the same file and checks its fake service and
the label it predicts against the same cases, so the two sides cannot drift
apart without a test failing.
"""

import json
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.auth import AppKey
from app.catalog import describe_endpoint
from app.config import LLMEndpointSettings
from app.endpoints import get_endpoint
from app.errors import FailureKind, LLMServiceError
from app.selection import check_selection

_CASES_FILE = Path(__file__).resolve().parent.parent / "docs" / "design" / "selection_cases.json"
_DOCUMENT = json.loads(_CASES_FILE.read_text(encoding="utf-8"))
_KEY = AppKey(name="cases", key=SecretStr("k"))


@pytest.fixture(autouse=True)
def _endpoints(use_settings):
    """照案例檔定義端點：命令列類走內建設定，其他走 ``LLM_ENDPOINTS``。Define the endpoints of the cases file."""
    custom: dict[str, LLMEndpointSettings] = {}
    cli: dict[str, object] = {}
    for definition in _DOCUMENT["endpoints"]:
        if definition["type"] == "claude-code":
            cli.update(LLM_CLAUDE_CODE_MODELS=tuple(definition["models"]), LLM_CLAUDE_CODE_EFFORT=definition["effort"])
            continue
        custom[definition["id"]] = LLMEndpointSettings(
            type=definition["type"],
            base_url="https://relay.example/v1" if definition["type"] == "openai" else None,
            api_key=SecretStr("k"),
            models=tuple(definition["models"]),
            effort=definition["effort"],
            max_tokens=16000 if definition["type"] == "anthropic" else None,
        )
    use_settings(LLM_ENDPOINTS=custom, **cli)


def test_every_endpoint_of_the_cases_file_is_defined():
    """案例檔的每個端點都真的建得起來（不然案例測到的是「端點不存在」）。"""
    for definition in _DOCUMENT["endpoints"]:
        endpoint = get_endpoint(definition["id"])
        assert endpoint is not None, definition["id"]
        assert describe_endpoint(endpoint).default_effort == definition["effort"]


@pytest.mark.parametrize("case", _DOCUMENT["cases"], ids=lambda case: case["name"])
def test_the_service_decides_as_the_case_says(case):
    expected = case["expect"]
    choose = lambda: check_selection(  # noqa: E731
        _KEY, case["endpoint"], case["model"], effort=case["effort"], omit_effort=case["omit_effort"]
    )

    if "error_code" in expected:
        with pytest.raises(LLMServiceError) as raised:
            choose()
        assert raised.value.kind is FailureKind.CONFIG and expected["error_code"] == "LLM_CONFIG"
        return
    selection = choose()
    assert (selection.effort, selection.model_label) == (expected["effort"], expected["model_label"])
