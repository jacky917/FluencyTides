"""端點目錄：LLM 服務說後端可以用的端點。

Tests for the endpoint catalog the backend fetches from the LLM service:
reading the service's answer, the effort and label rules the backend
mirrors, and when the copy in memory is fetched again.
"""

import asyncio
import logging
from unittest import mock

import httpx
import pytest

from app.infrastructure.llm import catalog
from app.infrastructure.llm.catalog import Catalog, CatalogEndpoint, parse_catalog
from app.infrastructure.llm.endpoints import ModelOption
from app.infrastructure.llm.labels import build_model_label
from tests.fake_llm_service import DEFAULT_ENDPOINTS, FakeLLMService


@pytest.fixture
def service():
    with FakeLLMService().installed() as fake:
        yield fake


def _catalog() -> Catalog:
    return parse_catalog({"config_version": "sha256:x", "endpoints": DEFAULT_ENDPOINTS, "skipped": []})


# ----------------------------------------------------------------------
# 讀服務的回答（Reading the service's answer）
# ----------------------------------------------------------------------


def test_parse_reads_every_field_the_backend_uses():
    claude = _catalog().get("claude-code")

    assert claude == CatalogEndpoint(
        id="claude-code",
        type="claude-code",
        models=(ModelOption("opus", ("low", "high")), ModelOption("haiku")),
        audio_models=(),
        audio_transport=None,
        listed=True,
        supports_effort=True,
        default_effort="high",
        label_prefix="(claude-code)",
        strip_model_prefix="claude-",
        max_duration_seconds=1810.0,
        ready=True,
        problem=None,
    )
    relay = _catalog().get(" YINLI ")
    assert relay is not None and relay.audio_transport == "input_audio"
    assert relay.find_audio_model("m-audio") == ModelOption("m-audio") and relay.find_audio_model("m1") is None
    assert _catalog().get("missing") is None and _catalog().get(None) is None


def test_parse_tolerates_new_fields_and_odd_entries():
    """契約允許服務新增欄位；一個奇怪的項目不該讓整份目錄用不了。"""
    parsed = parse_catalog({
        "config_version": "sha256:y",
        "new_top_level_field": True,
        "endpoints": [
            {"id": "Relay", "type": "OpenAI", "models": [{"name": "m", "efforts": [], "context": 8000}], "color": "x"},
            {"id": "", "type": "openai"},
            {"type": "openai"},
            "not-an-object",
            {"id": "odd", "type": "openai", "models": [{"efforts": ["low"]}, {"name": " "}, "m", {"name": "ok"}],
             "max_duration_seconds": "soon"},
        ],
        "skipped": [{"id": "Broken", "reason": "API_KEY 未設定"}, {"reason": "no id"}, "x"],
    })

    assert set(parsed.endpoints) == {"relay", "odd"}
    assert parsed.endpoints["relay"].models == (ModelOption("m"),)
    assert parsed.endpoints["relay"].listed is True and parsed.endpoints["relay"].ready is True
    assert parsed.endpoints["odd"].models == (ModelOption("ok"),)
    assert parsed.endpoints["odd"].max_duration_seconds is None
    assert parsed.skipped == {"broken": "API_KEY 未設定"}


def test_empty_answer_is_an_empty_catalog():
    assert parse_catalog({}) == Catalog()


# ----------------------------------------------------------------------
# effort 與標籤（Effort and labels）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("endpoint_id", "model", "effort", "omit", "expected"),
    [
        ("claude-code", "opus", " LOW ", False, "low"),
        ("claude-code", "opus", None, False, "high"),
        ("claude-code", "haiku", None, False, None),
        ("claude-code", "opus", None, True, None),
        ("claude-code", "not-listed", None, False, "high"),
        ("yinli", "m1", None, False, None),
        ("yinli", "m1", "high", False, None),
    ],
)
def test_effective_effort_follows_the_services_rule(endpoint_id, model, effort, omit, expected):
    """沒給 effort：寫了 effort 的模型用端點的預設，沒寫的不傳；不支援 effort 的端點一律沒有。"""
    endpoint = _catalog().get(endpoint_id)

    assert endpoint.effective_effort(model, effort, omit_effort=omit) == expected


@pytest.mark.parametrize(
    ("endpoint_id", "model", "effort", "expected"),
    [
        ("google", "gemini-3.5-flash", None, "gemini-3.5-flash"),
        ("yinli", "m1", None, "(yinli)m1"),
        ("claude-code", "claude-opus-5", "medium", "(claude-code)opus-5@medium"),
        ("claude-code", "opus", "high", "(claude-code)opus@high"),
        ("claude-code", "haiku", None, "(claude-code)haiku"),
        ("antigravity", "gemini-x", "high", "(antigravity)gemini-x@high"),
        ("audio", "gemini-3.5-flash", None, "(audio)gemini-3.5-flash"),
    ],
)
def test_label_matches_the_label_rule(endpoint_id, model, effort, expected):
    """由目錄算出的標籤和既有的標籤規則逐字相同（卡片與生成紀錄上已經是這些字串）。"""
    endpoint = _catalog().get(endpoint_id)

    assert endpoint.label(model, effort) == expected
    assert expected == build_model_label(endpoint_id, model, effort, strip_prefix=endpoint.strip_model_prefix)


def test_allows_checks_model_and_effort():
    claude = _catalog().get("claude-code")

    assert claude.allows("opus", "low") and not claude.allows("opus", "max") and not claude.allows("opus", None)
    assert claude.allows("haiku", None) and not claude.allows("haiku", "low")
    assert not claude.allows("sonnet", None)


# ----------------------------------------------------------------------
# 抓取與保留（Fetching and keeping）
# ----------------------------------------------------------------------


def test_catalog_is_unavailable_until_fetched(service):
    assert catalog.current() is None and catalog.find("yinli") is None

    fetched = asyncio.run(catalog.refresh())

    assert fetched is catalog.current() and fetched.config_version == "sha256:fake-1"
    assert catalog.find("yinli").label("m1", None) == "(yinli)m1"
    assert service.requests[0].headers["authorization"] == "Bearer backend-key"


def test_fresh_copy_is_not_fetched_again(service):
    """記憶體裡的還新：不再問服務；過期或 ``force`` 才重抓。"""
    asyncio.run(catalog.refresh())
    asyncio.run(catalog.refresh())
    assert len(service.requests) == 1

    asyncio.run(catalog.refresh(force=True))
    assert len(service.requests) == 2

    with mock.patch.object(catalog.time, "monotonic", return_value=catalog.time.monotonic() + catalog.MAX_AGE_SECONDS + 1):
        asyncio.run(catalog.refresh())
    assert len(service.requests) == 3


def test_changed_content_replaces_the_copy(service, caplog):
    asyncio.run(catalog.refresh())
    service.endpoints = [endpoint for endpoint in service.endpoints if endpoint["id"] != "yinli"]
    service.skipped = [{"id": "yinli", "reason": "API_KEY 未設定"}]
    service.config_version = "sha256:fake-2"

    with caplog.at_level(logging.INFO, logger=catalog.__name__):
        asyncio.run(catalog.refresh(force=True))

    assert catalog.find("yinli") is None and catalog.current().skipped == {"yinli": "API_KEY 未設定"}
    assert "端點清單已更新" in caplog.text and "LLM 服務跳過了端點 'yinli'" in caplog.text


def test_failed_fetch_keeps_the_previous_copy(service, caplog):
    """抓不到（服務停擺）：繼續用上一份，不拋例外；原因留著給診斷看。"""
    asyncio.run(catalog.refresh())
    service.queue("/v1/endpoints", *[httpx.ConnectError("refused")] * 3)

    with mock.patch("asyncio.sleep", new=mock.AsyncMock()), caplog.at_level(logging.WARNING, logger=catalog.__name__):
        kept = asyncio.run(catalog.refresh(force=True))

    assert kept is catalog.current() and catalog.find("yinli") is not None
    assert "LLM 服務 連不上" in catalog.last_error()
    assert "繼續用上一份" in caplog.text


def test_failed_first_fetch_leaves_the_catalog_unavailable(service, caplog):
    """一份都沒抓到過：目錄不可用（``None``）；短時間內不重複嘗試，之後服務回來就抓得到。"""
    service.queue("/v1/endpoints", *[httpx.ConnectError("refused")] * 3)

    with mock.patch("asyncio.sleep", new=mock.AsyncMock()), caplog.at_level(logging.WARNING, logger=catalog.__name__):
        assert asyncio.run(catalog.refresh()) is None
        assert asyncio.run(catalog.refresh()) is None

    assert len(service.requests) == 3
    assert caplog.text.count("目前沒有清單可用") == 1

    later = catalog.time.monotonic() + catalog.RETRY_AFTER_FAILURE_SECONDS + 1
    with mock.patch.object(catalog.time, "monotonic", return_value=later):
        assert asyncio.run(catalog.refresh()) is not None
    assert catalog.last_error() is None


def test_install_and_reset_are_for_tests():
    try:
        catalog.install(_catalog())
        assert catalog.find("claude-code").default_effort == "high"
        catalog.install(None)
        assert catalog.current() is None
    finally:
        catalog.reset()
