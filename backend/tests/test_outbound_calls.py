"""共用呼叫層 ``outbound.call`` 的測試：重試、逾時、總時限、重送安不安全、拋出的錯誤。

Tests for the shared outbound call layer.
"""

import asyncio
import logging
from unittest import mock

import pytest

from app.core.exceptions import FailureKind, LLMQuotaError, LLMServiceError, LLMServiceUnavailableError
from app.infrastructure.outbound import Failure, RetryNotice, RetryPolicy, Target, call
from app.infrastructure.outbound import calls as calls_module

LLM = Target(error=LLMServiceError, label="LLM API")


class Boom(Exception):
    """假的 SDK 例外：帶著分類器要回的失敗描述。"""

    def __init__(self, failure: Failure | None) -> None:
        super().__init__("boom")
        self.failure = failure


def classify(error: BaseException) -> Failure | None:
    return error.failure if isinstance(error, Boom) else None


def fails(kind: FailureKind, **extra) -> Boom:
    return Boom(Failure(kind, f"{kind.value} detail", **extra))


class Clock:
    """假的時鐘與等待：等待不實際睡，只把時鐘往前撥。"""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock():
    fake = Clock()
    with mock.patch.object(calls_module, "_sleep", fake.sleep), mock.patch.object(calls_module, "_now", lambda: fake.now):
        yield fake


def run(operation, **kwargs):
    kwargs.setdefault("target", LLM)
    kwargs.setdefault("action", "test")
    kwargs.setdefault("classify", classify)
    kwargs.setdefault("policy", RetryPolicy())
    return asyncio.run(call(operation, **kwargs))


def sequence(*outcomes):
    """依序回傳或拋出 ``outcomes`` 的 operation；``calls`` 記被呼叫幾次。"""
    remaining = list(outcomes)

    async def operation():
        operation.calls += 1
        outcome = remaining.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    operation.calls = 0
    return operation


# ----------------------------------------------------------------------
# 重試與不重試
# ----------------------------------------------------------------------


def test_success_needs_one_attempt(clock):
    operation = sequence("ok")
    assert run(operation) == "ok"
    assert operation.calls == 1 and clock.sleeps == []


@pytest.mark.parametrize("kind", [FailureKind.UNREACHABLE, FailureKind.TIMEOUT, FailureKind.UPSTREAM])
def test_retryable_kinds_are_retried_with_doubling_waits(clock, kind):
    operation = sequence(fails(kind), fails(kind), "ok")
    assert run(operation) == "ok"
    assert operation.calls == 3 and clock.sleeps == [1.0, 2.0]


@pytest.mark.parametrize("kind", [FailureKind.CONFIG, FailureKind.REJECTED, FailureKind.QUOTA])
def test_kinds_that_will_not_get_better_fail_at_once(clock, kind):
    operation = sequence(fails(kind), "never reached")
    with pytest.raises(LLMServiceError) as raised:
        run(operation)
    assert operation.calls == 1 and clock.sleeps == []
    assert raised.value.kind is kind and raised.value.error_code == f"LLM_{kind.upper()}"


def test_exhausting_the_attempts_raises_the_last_failure(clock):
    operation = sequence(*[fails(FailureKind.UPSTREAM, status=503)] * 3)
    with pytest.raises(LLMServiceUnavailableError) as raised:
        run(operation)
    assert operation.calls == 3
    assert raised.value.kind is FailureKind.UPSTREAM
    assert "共嘗試 3 次" in raised.value.message and "upstream detail" in raised.value.message
    assert isinstance(raised.value.__cause__, Boom)


def test_waits_are_capped(clock):
    policy = RetryPolicy(attempts=5, base_delay=4.0, max_delay=10.0)
    operation = sequence(*[fails(FailureKind.UPSTREAM)] * 4, "ok")
    assert run(operation, policy=policy) == "ok"
    assert clock.sleeps == [4.0, 8.0, 10.0, 10.0]


def test_unclassified_exceptions_propagate_unchanged(clock):
    """分類器不認得的例外是程式錯誤：原樣往外拋，不重試、不包裝。"""
    error = KeyError("bug")
    operation = sequence(error, "never reached")
    with pytest.raises(KeyError) as raised:
        run(operation)
    assert raised.value is error and operation.calls == 1


def test_retry_on_can_be_narrowed(clock):
    policy = RetryPolicy(retry_on=frozenset({FailureKind.UNREACHABLE}))
    operation = sequence(fails(FailureKind.TIMEOUT), "never reached")
    with pytest.raises(LLMServiceError) as raised:
        run(operation, policy=policy)
    assert operation.calls == 1 and raised.value.kind is FailureKind.TIMEOUT


# ----------------------------------------------------------------------
# 被限速（計畫書 §9 D2）
# ----------------------------------------------------------------------


def test_rate_limit_with_a_short_wait_is_retried_once(clock):
    operation = sequence(fails(FailureKind.RATE_LIMITED, retry_after=7.0), "ok")
    assert run(operation) == "ok"
    assert clock.sleeps == [7.0]


def test_rate_limit_is_retried_only_once(clock):
    operation = sequence(*[fails(FailureKind.RATE_LIMITED, retry_after=1.0)] * 2, "never reached")
    with pytest.raises(LLMQuotaError) as raised:
        run(operation)
    assert operation.calls == 2 and clock.sleeps == [1.0]
    assert raised.value.kind is FailureKind.RATE_LIMITED and raised.value.error_code == "LLM_RATE_LIMITED"


@pytest.mark.parametrize("retry_after", [None, 20.5], ids=["no-wait-named", "wait-too-long"])
def test_rate_limit_without_a_short_wait_fails_at_once(clock, retry_after):
    operation = sequence(fails(FailureKind.RATE_LIMITED, retry_after=retry_after), "never reached")
    with pytest.raises(LLMQuotaError):
        run(operation)
    assert operation.calls == 1 and clock.sleeps == []


def test_a_named_wait_replaces_the_backoff_for_other_kinds(clock):
    """5xx 帶 Retry-After：照對方說的等，但不超過單次等待的上限。"""
    policy = RetryPolicy(max_delay=5.0)
    operation = sequence(
        fails(FailureKind.UPSTREAM, retry_after=3.0), fails(FailureKind.UPSTREAM, retry_after=60.0), "ok"
    )
    assert run(operation, policy=policy) == "ok"
    assert clock.sleeps == [3.0, 5.0]


# ----------------------------------------------------------------------
# 單次逾時與總時限
# ----------------------------------------------------------------------


def test_attempt_timeout_counts_as_a_timeout_and_is_retried():
    attempts = []

    async def operation():
        attempts.append(1)
        if len(attempts) == 1:
            await asyncio.sleep(5)
        return "ok"

    with mock.patch.object(calls_module, "_sleep", mock.AsyncMock()):
        assert run(operation, policy=RetryPolicy(attempt_timeout=0.02)) == "ok"
    assert len(attempts) == 2


def test_attempt_timeout_on_the_last_attempt_raises_timeout():
    async def operation():
        await asyncio.sleep(5)

    with mock.patch.object(calls_module, "_sleep", mock.AsyncMock()), pytest.raises(LLMServiceError) as raised:
        run(operation, policy=RetryPolicy(attempts=2, attempt_timeout=0.02))
    assert raised.value.kind is FailureKind.TIMEOUT and raised.value.error_code == "LLM_TIMEOUT"
    assert "0.02 秒內沒有回應" in raised.value.message


def test_a_timeout_the_operation_raises_itself_goes_to_the_classifier():
    """operation 自己拋的 TimeoutError（SDK 或 socket 的）不是這一層的時限：交給分類器，認不得就原樣往外拋。"""

    async def operation():
        raise TimeoutError("socket timed out")

    with pytest.raises(TimeoutError, match="socket timed out"):
        run(operation, policy=RetryPolicy(attempt_timeout=5))


def test_deadline_stops_retrying_when_the_next_wait_would_pass_it(clock):
    policy = RetryPolicy(attempts=5, base_delay=4.0, deadline=10.0)

    async def operation():
        clock.now += 1.0  # 每次嘗試花 1 秒
        raise fails(FailureKind.UPSTREAM)

    with pytest.raises(LLMServiceUnavailableError):
        run(operation, policy=policy)
    # 第 1 次後 1 秒，等 4 秒；第 2 次後 6 秒，再等 8 秒會超過 10 秒：停
    assert clock.sleeps == [4.0]


def test_attempt_timeout_is_what_is_left_of_the_deadline(clock):
    policy = RetryPolicy(attempt_timeout=120.0, deadline=300.0)
    clock.now = 250.0
    assert calls_module._attempt_timeout(policy, started=0.0) == 50.0
    assert calls_module._attempt_timeout(policy, started=200.0) == 120.0
    assert calls_module._attempt_timeout(RetryPolicy(attempt_timeout=None, deadline=300.0), started=0.0) == 50.0
    assert calls_module._attempt_timeout(RetryPolicy(attempt_timeout=30.0), started=0.0) == 30.0


# ----------------------------------------------------------------------
# 重送安不安全（計畫書 §4.6）
# ----------------------------------------------------------------------


@pytest.mark.parametrize("kind", [FailureKind.TIMEOUT, FailureKind.UPSTREAM])
def test_unsafe_action_that_may_have_run_is_not_resent(clock, kind):
    operation = sequence(fails(kind, may_have_run=True, status=502), "never reached")
    with pytest.raises(LLMServiceError) as raised:
        run(operation, safe_to_resend=False)
    assert operation.calls == 1 and clock.sleeps == []
    assert raised.value.kind is FailureKind.OUTCOME_UNKNOWN
    assert raised.value.error_code == "LLM_OUTCOME_UNKNOWN" and raised.value.retryable is False
    assert "不確定有沒有執行" in raised.value.message


def test_unsafe_action_that_never_arrived_is_resent(clock):
    """連不上＝請求沒送到：就算動作重送不安全也可以再送。"""
    operation = sequence(fails(FailureKind.UNREACHABLE), "ok")
    assert run(operation, safe_to_resend=False) == "ok"
    assert operation.calls == 2


def test_safe_action_that_may_have_run_is_resent(clock):
    operation = sequence(fails(FailureKind.UPSTREAM, may_have_run=True), "ok")
    assert run(operation, safe_to_resend=True) == "ok"


# ----------------------------------------------------------------------
# 訊息、進度回報、log
# ----------------------------------------------------------------------


def test_target_can_word_its_own_messages(clock):
    """訊息會被別處比對的服務自己決定措辭（生成腳本比對 LLM 訊息的子字串）。"""
    target = Target(
        error=LLMServiceError, label="LLM API",
        describe=lambda failure, attempts: f"額度（Quota）{failure.status}：{failure.detail}／{attempts}",
    )
    with pytest.raises(LLMQuotaError) as raised:
        run(sequence(fails(FailureKind.QUOTA, status=429)), target=target)
    assert raised.value.message == "額度（Quota）429：quota detail／1"


def test_on_retry_is_told_before_each_wait(clock):
    notices: list[RetryNotice] = []

    async def on_retry(notice: RetryNotice) -> None:
        notices.append(notice)

    run(sequence(fails(FailureKind.UPSTREAM), fails(FailureKind.TIMEOUT), "ok"), on_retry=on_retry)
    assert [(n.attempt, n.attempts, n.failure.kind, n.delay) for n in notices] == [
        (1, 3, FailureKind.UPSTREAM, 1.0),
        (2, 3, FailureKind.TIMEOUT, 2.0),
    ]


def test_a_failing_on_retry_does_not_fail_the_call(clock):
    async def on_retry(notice: RetryNotice) -> None:
        raise RuntimeError("cannot edit the status message")

    assert run(sequence(fails(FailureKind.UPSTREAM), "ok"), on_retry=on_retry) == "ok"


def test_log_lines(clock, caplog):
    """每次失敗一行、欄位固定；放棄記 ERROR，額度與限速記 WARNING；重試後成功記一行 INFO。"""
    caplog.set_level(logging.INFO, logger=calls_module.logger.name)
    run(sequence(fails(FailureKind.UPSTREAM, status=503), "ok"), action="chat.completions")
    with pytest.raises(LLMServiceError):
        run(sequence(fails(FailureKind.CONFIG, status=401)), action="chat.completions")
    with pytest.raises(LLMQuotaError):
        run(sequence(fails(FailureKind.QUOTA, status=429)), action="chat.completions")

    lines = [(record.levelname, record.getMessage()) for record in caplog.records]
    assert lines == [
        ("WARNING", "對外請求失敗 service=LLM API action=chat.completions attempt=1/3 kind=upstream status=503 "
                    "detail=upstream detail wait=1.0s"),
        ("INFO", "對外請求在第 2 次嘗試成功 service=LLM API action=chat.completions"),
        ("ERROR", "對外請求失敗 service=LLM API action=chat.completions attempt=1/3 kind=config status=401 "
                  "detail=config detail 放棄 chain=Boom"),
        ("WARNING", "對外請求失敗 service=LLM API action=chat.completions attempt=1/3 kind=quota status=429 "
                    "detail=quota detail 放棄 chain=Boom"),
    ]


def test_the_final_log_line_names_the_whole_cause_chain(caplog):
    """放棄的那一行列出整條原因鏈的類別名：detail 只寫最外層，真正的原因（例如 SDK 包住的 httpx 例外）在裡面。"""
    caplog.set_level(logging.ERROR, logger=calls_module.logger.name)
    wrapped = fails(FailureKind.CONFIG, status=401)
    wrapped.__cause__ = ConnectionResetError("reset")
    wrapped.__cause__.__context__ = OSError("socket")
    with pytest.raises(LLMServiceError):
        run(sequence(wrapped))

    [line] = [record.getMessage() for record in caplog.records]
    assert line.endswith(" 放棄 chain=Boom<ConnectionResetError<OSError")


def test_cancellation_is_not_swallowed():
    """取消不是失敗：不分類、不重試。"""

    async def scenario():
        started = asyncio.Event()

        async def operation():
            started.set()
            await asyncio.sleep(5)

        task = asyncio.create_task(call(operation, target=LLM, action="t", classify=classify, policy=RetryPolicy()))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# 政策本身
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"attempts": 0},
        {"base_delay": -1},
        {"attempt_timeout": 0},
        {"deadline": -5},
        {"retry_on": frozenset({FailureKind.OUTCOME_UNKNOWN})},
    ],
)
def test_policy_rejects_values_that_cannot_run(kwargs):
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)
