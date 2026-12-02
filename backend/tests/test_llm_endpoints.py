"""端點與白名單的測試：後端讀的是 LLM 服務的端點清單（放在記憶體的那一份）。

Tests for ``app.infrastructure.llm.endpoints``: the backend reads the endpoint list of the LLM service from the
copy it keeps in memory. How ``.env`` is parsed into endpoints is the service's business and is tested there
(``llm-service/llm_service/tests``).
"""

from __future__ import annotations

import logging

import pytest

from app.core.config import settings
from app.infrastructure.llm import catalog, endpoints
from app.infrastructure.llm.endpoints import (
    AUDIO_ENDPOINT_ID,
    Endpoint,
    ModelOption,
    catalog_available,
    coerce_entries,
    env_endpoint_id,
    get_endpoint,
    list_audio_endpoints,
    list_endpoints,
    load_endpoints,
    parse_audio_whitelist,
    skip_reason,
    skipped_endpoints,
)
from tests.fake_llm_service import FakeLLMService, endpoint


def _install(*listed: dict, skipped: list[dict[str, str]] | None = None) -> None:
    """把一份端點清單放進端點目錄。Install an endpoint list into the catalog."""
    catalog.install(catalog.parse_catalog({"config_version": "v1", "endpoints": list(listed), "skipped": skipped or []}))


@pytest.fixture(autouse=True)
def _fresh_reports():
    endpoints._reported_problems.clear()
    yield
    endpoints._reported_problems.clear()


# ----------------------------------------------------------------------
# ModelOption / Endpoint
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "efforts"),
    [("  ", ()), ("m", ("low", "low")), ("m", ("low", ""))],
)
def test_model_option_rejects_blank_names_and_bad_efforts(name, efforts):
    with pytest.raises(ValueError):
        ModelOption(name, efforts)


def test_model_option_allows_only_its_own_efforts():
    """帶 effort 的模型必須指定其一；不帶的必須不給。"""
    with_efforts = ModelOption("opus", ("low", "high"))
    plain = ModelOption("haiku")

    assert with_efforts.allows("low") and not with_efforts.allows(None) and not with_efforts.allows("max")
    assert plain.allows(None) and plain.allows("") and not plain.allows("low")


def test_endpoint_lookups_and_allowlist():
    entry = Endpoint(
        id="x",
        type="openai",
        models=(ModelOption("m1"), ModelOption("m2", ("low",))),
        audio_models=(ModelOption("a1"),),
    )

    assert entry.find_model("m1") == ModelOption("m1") and entry.find_model("a1") is None
    assert entry.find_audio_model("a1") == ModelOption("a1") and entry.find_audio_model("m1") is None
    assert entry.allows("m1", None) and entry.allows("m2", "low")
    assert not entry.allows("m2", None) and not entry.allows("m1", "low") and not entry.allows("nope", None)


@pytest.mark.parametrize(
    ("model", "effort", "omit", "expected"),
    [
        ("opus", "LOW ", False, "low"),  # 有給就用它（正規化）
        ("opus", None, False, "high"),  # 白名單寫了 effort：用端點的預設
        ("haiku", None, False, None),  # 白名單沒寫 effort：不傳
        ("unknown", None, False, "high"),  # 不在白名單：照端點的預設（由服務把關）
        ("opus", "low", True, None),  # 明確不傳
    ],
)
def test_effective_effort_follows_the_service_rule(model, effort, omit, expected):
    entry = Endpoint(
        id="claude-code",
        type="claude-code",
        models=(ModelOption("opus", ("low", "high")), ModelOption("haiku")),
        supports_effort=True,
        default_effort="high",
    )

    assert entry.effective_effort(model, effort, omit_effort=omit) == expected


def test_effective_effort_is_none_when_the_endpoint_takes_no_effort():
    entry = Endpoint(id="yinli", type="openai", models=(ModelOption("m1"),))

    assert entry.effective_effort("m1", "high") is None


@pytest.mark.parametrize(
    ("entry", "model", "effort", "label"),
    [
        (Endpoint(id="yinli", type="openai", label_prefix="(yinli)"), "m1", None, "(yinli)m1"),
        (Endpoint(id="google", type="openai"), "gemini-3.5-flash", None, "gemini-3.5-flash"),
        (
            Endpoint(id="claude-code", type="claude-code", label_prefix="(claude-code)", strip_model_prefix="claude-"),
            "claude-opus-5",
            "high",
            "(claude-code)opus-5@high",
        ),
    ],
)
def test_label_uses_the_rule_the_service_published(entry, model, effort, label):
    assert entry.label(model, effort) == label


# ----------------------------------------------------------------------
# 讀目錄（Reading the catalog）
# ----------------------------------------------------------------------


def test_without_a_catalog_every_lookup_finds_nothing():
    """抓不到端點清單：查詢都找不到東西，而且 catalog_available 說得出這不是「沒有端點」。"""
    assert not catalog_available()
    assert load_endpoints() == {} and skipped_endpoints() == {}
    assert get_endpoint("yinli") is None and get_endpoint() is None
    assert list_endpoints() == [] and list_audio_endpoints() == []
    assert skip_reason("yinli") is None


def test_lookups_read_the_installed_catalog(monkeypatch):
    _install(
        endpoint("yinli", "openai", ("m1", "m2"), audio_models=("m-audio",), audio_transport="input_audio"),
        endpoint("claude-code", "claude-code", ("opus@low|high",)),
        skipped=[{"id": "broken", "reason": "TYPE 不合法"}],
    )
    monkeypatch.setattr(settings, "LLM_PROVIDER", " Claude-Code ")

    assert catalog_available()
    assert sorted(load_endpoints()) == ["claude-code", "yinli"]
    assert get_endpoint(" YINLI ").models == (ModelOption("m1"), ModelOption("m2"))
    assert get_endpoint("nope") is None
    assert env_endpoint_id() == "claude-code" and get_endpoint().id == "claude-code"
    assert skipped_endpoints() == {"broken": "TYPE 不合法"} and skip_reason(" Broken ") == "TYPE 不合法"


def test_selectable_endpoints_are_listed_ones_with_a_non_empty_allowlist():
    """可選的端點：服務列為可選、而且該種白名單非空；依 ID 排序。"""
    _install(
        endpoint("zeta", "openai", ("m1",)),
        endpoint("alpha", "openai", ("m1",), audio_models=("a1",)),
        endpoint("audio-only", "gemini-native", (), audio_models=("a1",)),
        endpoint("hidden", "openai", ("m1",), audio_models=("a1",), listed=False),
        endpoint("empty", "openai", ()),
    )

    assert [item.id for item in list_endpoints()] == ["alpha", "zeta"]
    assert [item.id for item in list_audio_endpoints()] == ["alpha", "audio-only"]


def test_lookups_follow_a_refetched_catalog():
    """服務改了端點清單：下一次抓取之後，查詢看到的就是新的那一份。"""
    import asyncio

    service = FakeLLMService([endpoint("yinli", "openai", ("m1",))])
    with service.installed():
        asyncio.run(catalog.refresh(force=True))
        assert get_endpoint("yinli").allows("m1", None) and not get_endpoint("yinli").allows("m9", None)

        service.endpoints = [endpoint("yinli", "openai", ("m9",))]
        service.config_version = "sha256:fake-2"
        asyncio.run(catalog.refresh(force=True))

        assert get_endpoint("yinli").allows("m9", None) and not get_endpoint("yinli").allows("m1", None)


def test_the_audio_endpoint_id_is_a_plain_endpoint_of_the_service():
    """.env 那一層聽音檔用的端點 ID 是 audio：它只是服務裡一個叫這個名字的端點。"""
    _install(endpoint(AUDIO_ENDPOINT_ID, "gemini-native", ("gemini-2.5-flash",), audio_models=("gemini-2.5-flash",)))

    assert get_endpoint(AUDIO_ENDPOINT_ID).find_audio_model("gemini-2.5-flash") is not None


# ----------------------------------------------------------------------
# STT 白名單（仍在後端 .env）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ()),
        ("", ()),
        ("   ", ()),
        ("null", ()),
        ('["a", "b"]', ("a", "b")),
        (["a", "b"], ("a", "b")),
        (("a",), ("a",)),
    ],
)
def test_coerce_entries_accepts_json_strings_and_sequences(raw, expected):
    assert coerce_entries(raw, setting_name="STT_MODELS") == expected


@pytest.mark.parametrize("raw", ["a, b", '{"a": 1}', '["a", 1]', 5])
def test_coerce_entries_reports_a_bad_format_once(raw, caplog):
    with caplog.at_level(logging.ERROR, logger="app.infrastructure.llm.endpoints"):
        assert coerce_entries(raw, setting_name="STT_MODELS") is None
        assert coerce_entries(raw, setting_name="STT_MODELS") is None

    assert len([record for record in caplog.records if "STT_MODELS" in record.message]) == 1


def test_parse_audio_whitelist_skips_efforts_long_names_and_duplicates(caplog):
    with caplog.at_level(logging.ERROR, logger="app.infrastructure.llm.endpoints"):
        options = parse_audio_whitelist(
            [" large-v3 ", "large-v3", "small@low", "x" * 200, "", "medium"], setting_name="STT_MODELS"
        )

    assert options == (ModelOption("large-v3"), ModelOption("medium"))
    assert any("帶了 effort" in record.message for record in caplog.records)
    assert any("超過" in record.message for record in caplog.records)
