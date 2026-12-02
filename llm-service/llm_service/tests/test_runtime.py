"""併發限制、排隊與審計紀錄的測試。

Tests for the in-memory state of the running service (the concurrency
limit of each endpoint, queueing, the last success and failure) and for the
request details a CLI call writes to its audit record.
"""

import asyncio
import json
import subprocess
from unittest import mock

import pytest

from app.providers.claude_code_client import ClaudeCodeLLMClient
from app.providers.context import RequestContext, request_scope
from app.runtime import READINESS_TTL_SECONDS, RuntimeState, concurrency_of
from tests.helpers import antigravity_endpoint, claude_endpoint, gemini_endpoint, openai_endpoint

# ----------------------------------------------------------------------
# 併發上限（Concurrency limits）
# ----------------------------------------------------------------------


def test_default_concurrency_depends_on_the_endpoint_type():
    """預設：命令列類每個端點 2 個（每次呼叫是一個數百 MB 的行程），HTTP 類 8 個。"""
    assert concurrency_of(claude_endpoint()) == 2
    assert concurrency_of(antigravity_endpoint()) == 2
    assert concurrency_of(openai_endpoint()) == 8
    assert concurrency_of(gemini_endpoint()) == 8


def test_concurrency_settings_override_the_defaults(use_settings):
    """``LLMSVC_CLI_CONCURRENCY``／``LLMSVC_HTTP_CONCURRENCY`` 設成正數時取代預設；0 或負數照預設。"""
    use_settings(LLMSVC_CLI_CONCURRENCY=1, LLMSVC_HTTP_CONCURRENCY=3)
    assert (concurrency_of(claude_endpoint()), concurrency_of(openai_endpoint())) == (1, 3)

    use_settings(LLMSVC_CLI_CONCURRENCY=-4, LLMSVC_HTTP_CONCURRENCY=0)
    assert (concurrency_of(claude_endpoint()), concurrency_of(openai_endpoint())) == (2, 8)


def test_requests_over_the_limit_wait_in_line(use_settings):
    """超過上限的請求排隊等，不被拒絕；前面的結束後依序進場。"""
    use_settings(LLMSVC_CLI_CONCURRENCY=1)
    endpoint = claude_endpoint()
    order: list[str] = []

    async def scenario() -> None:
        runtime = RuntimeState()
        release = asyncio.Event()

        async def job(name: str) -> None:
            async with runtime.slot(endpoint):
                order.append(f"start {name}")
                await release.wait()
                order.append(f"end {name}")

        first = asyncio.create_task(job("a"))
        second = asyncio.create_task(job("b"))
        await asyncio.sleep(0.01)
        state = runtime.state_of(endpoint)
        assert (state.in_flight, state.queued, state.concurrency) == (1, 1, 1)
        assert order == ["start a"]

        release.set()
        await asyncio.gather(first, second)
        assert (state.in_flight, state.queued) == (0, 0)

    asyncio.run(scenario())
    assert order == ["start a", "end a", "start b", "end b"]


def test_endpoints_do_not_share_a_limit(use_settings):
    """每個端點各自一個上限：一個端點塞滿，不影響另一個。"""
    use_settings(LLMSVC_HTTP_CONCURRENCY=1)

    async def scenario() -> None:
        runtime = RuntimeState()
        async with runtime.slot(openai_endpoint("yinli")):
            async with asyncio.timeout(1):
                async with runtime.slot(openai_endpoint("or2")):
                    assert runtime.state_of(openai_endpoint("yinli")).in_flight == 1
                    assert runtime.state_of(openai_endpoint("or2")).in_flight == 1

    asyncio.run(scenario())


def test_a_failing_job_gives_its_slot_back(use_settings):
    """生成拋錯也會把位子還回去，不會卡住後面的請求。"""
    use_settings(LLMSVC_CLI_CONCURRENCY=1)
    endpoint = claude_endpoint()

    async def scenario() -> None:
        runtime = RuntimeState()
        with pytest.raises(RuntimeError):
            async with runtime.slot(endpoint):
                raise RuntimeError("boom")
        async with asyncio.timeout(1):
            async with runtime.slot(endpoint):
                assert runtime.state_of(endpoint).in_flight == 1

    asyncio.run(scenario())


def test_changed_limit_applies_once_the_endpoint_is_idle(use_settings):
    """併發上限的設定變了：端點閒下來才生效，之前的成功與失敗紀錄還在。"""
    endpoint = claude_endpoint()

    async def scenario() -> None:
        runtime = RuntimeState()
        runtime.record_failure(endpoint, "LLM_QUOTA")
        async with runtime.slot(endpoint):
            use_settings(LLMSVC_CLI_CONCURRENCY=5)
            assert runtime.state_of(endpoint).concurrency == 2
        state = runtime.state_of(endpoint)
        assert state.concurrency == 5 and state.last_failure_code == "LLM_QUOTA"

    asyncio.run(scenario())


def test_success_and_failure_are_remembered_per_endpoint():
    runtime = RuntimeState()
    relay, claude = openai_endpoint("yinli"), claude_endpoint()

    async def scenario() -> None:
        runtime.record_success(relay)
        runtime.record_failure(claude, "LLM_CONFIG")

    asyncio.run(scenario())
    assert runtime.state_of(relay).last_success_at and runtime.state_of(relay).last_failure_at is None
    assert runtime.state_of(claude).last_failure_code == "LLM_CONFIG" and runtime.state_of(claude).last_success_at is None


def test_readiness_results_expire():
    """靜態檢查的結果只保留一小段時間：過期之後當成沒有。"""
    runtime = RuntimeState()
    runtime.store_readiness("key", "找不到執行檔")
    assert runtime.cached_readiness("key") == (True, "找不到執行檔")
    assert runtime.cached_readiness("other") == (False, None)

    with mock.patch("app.runtime.time.monotonic", return_value=10**9):
        runtime.store_readiness("later", None)
        assert runtime.cached_readiness("later") == (True, None)
    with mock.patch("app.runtime.time.monotonic", return_value=10**9 + READINESS_TTL_SECONDS + 1):
        assert runtime.cached_readiness("later") == (False, None)


# ----------------------------------------------------------------------
# 審計紀錄帶著請求的資訊（Audit records carry the request）
# ----------------------------------------------------------------------

# claude 的 ``--output-format json`` 信封：模型的回答在 result 欄位，是一個 JSON 字串
# The CLI's ``--output-format json`` envelope: the model's answer is a JSON string in "result".
_ENVELOPE = json.dumps(
    {
        "is_error": False,
        "result": json.dumps({"word": "海"}, ensure_ascii=False),
        "terminal_reason": "completed",
        "duration_ms": 1234,
        "num_turns": 2,
    },
    ensure_ascii=False,
)
_SCHEMA = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}


def _generate_with_audit(tmp_path, use_settings, context: RequestContext | None):
    """跑一次（假的）claude 呼叫，回傳審計目錄裡的呼叫紀錄。Run one fake claude call and return its audit records."""
    audit_dir = tmp_path / "audit"
    use_settings(LLM_CLAUDE_CODE_AUDIT_DIR=str(audit_dir))
    client = ClaudeCodeLLMClient(model="opus", endpoint=claude_endpoint())
    completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=_ENVELOPE.encode(), stderr=b"")

    async def run():
        if context is None:
            return await client.generate_structured_data("SYS", "USER", _SCHEMA)
        with request_scope(context):
            return await client.generate_structured_data("SYS", "USER", _SCHEMA)

    with mock.patch.object(subprocess, "run", return_value=completed):
        result = asyncio.run(run())
    assert result.parsed_data == {"word": "海"}
    return sorted(audit_dir.iterdir()) if audit_dir.exists() else []


def test_audit_meta_names_the_request(tmp_path, use_settings):
    """有請求時，``meta.json`` 多記請求 ID、應用與 metadata；原本的六個欄位不動。"""
    context = RequestContext(request_id="r-1", app="fluencytides", metadata={"route_key": "jp_verb_pair"})

    calls = _generate_with_audit(tmp_path, use_settings, context)

    assert len(calls) == 1
    assert {path.name for path in calls[0].iterdir()} == {"prompt.md", "answer.json", "meta.json"}
    meta = json.loads((calls[0] / "meta.json").read_text(encoding="utf-8"))
    assert list(meta)[:6] == ["model", "effort", "model_label", "attempt_count", "cli_path", "timestamp"]
    assert meta["model_label"] == "(claude-code)opus@high"
    assert (meta["request_id"], meta["app"], meta["metadata"]) == ("r-1", "fluencytides", {"route_key": "jp_verb_pair"})


def test_audit_meta_outside_a_request_keeps_the_original_fields(tmp_path, use_settings):
    """不在請求裡（腳本、測試）：``meta.json`` 只有原本的六個欄位。"""
    calls = _generate_with_audit(tmp_path, use_settings, None)

    meta = json.loads((calls[0] / "meta.json").read_text(encoding="utf-8"))
    assert list(meta) == ["model", "effort", "model_label", "attempt_count", "cli_path", "timestamp"]


def test_no_audit_for_an_application_that_turned_it_off(tmp_path, use_settings):
    """應用的 key 關掉了審計：這個請求不寫任何審計檔，生成照常。"""
    context = RequestContext(request_id="r-2", app="otherapp", audit=False)

    assert _generate_with_audit(tmp_path, use_settings, context) == []
