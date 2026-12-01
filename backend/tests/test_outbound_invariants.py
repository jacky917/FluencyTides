"""對外請求各型別守住的規則：錯誤的類別和類型對得上、失敗描述不自相矛盾、政策跑得了、數值不被悄悄改掉。

Tests for the invariants of the outbound types: an error's class matches its kind, a failure description does not
contradict itself, a policy can run, and the policy values are pinned (outbound_requests_unify plan §4.2–§4.4,
§4.9, §9).
"""

import gc
import math
from types import SimpleNamespace
from unittest import mock

import pytest

from app.core.exceptions import (
    AnkiServiceError,
    AudioEvaluatorUnavailableError,
    DuplicateCardError,
    FailureKind,
    LLMQuotaError,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
    LLMServiceUnavailableError,
    OutboundError,
    STTServiceError,
)
from app.infrastructure.anki.client import AnkiActionError, AnkiClient, AnkiConnectError, AnkiConnectTimeoutError
from app.infrastructure.llm import failures as llm_failures
from app.infrastructure.llm.client import LLMClient
from app.infrastructure.llm.gemini_native_client import GeminiNativeLLMClient
from app.infrastructure.outbound import Failure, RetryPolicy, Target
from app.infrastructure.outbound.failure import DEFAULT_RETRY_ON, scrub_urls
from app.infrastructure.outbound.httpx_errors import parse_retry_after
from app.infrastructure.stt import whisper_client
from app.schemas.card import ErrorResponse

ROOTS = [LLMServiceError, AnkiServiceError, AnkiConnectError, STTServiceError]
KIND_CLASSES = [
    LLMQuotaError, LLMServiceUnavailableError, AnkiConnectTimeoutError, AnkiActionError, AudioEvaluatorUnavailableError,
]
CONTENT_CLASSES = [LLMRefusalError, LLMRetryExhaustedError]

#: 代表特定類型的類別：(從哪個根類別找, 類型) → 類別。沒列的組合由根類別自己帶
SPECIFIC = {
    (LLMServiceError, FailureKind.QUOTA): LLMQuotaError,
    (LLMServiceError, FailureKind.RATE_LIMITED): LLMQuotaError,
    (LLMServiceError, FailureKind.UPSTREAM): LLMServiceUnavailableError,
    (AnkiServiceError, FailureKind.TIMEOUT): AnkiConnectTimeoutError,
    (AnkiServiceError, FailureKind.REJECTED): AnkiActionError,
    (AnkiConnectError, FailureKind.TIMEOUT): AnkiConnectTimeoutError,
    (AnkiConnectError, FailureKind.REJECTED): AnkiActionError,
}


# ----------------------------------------------------------------------
# 失敗類型
# ----------------------------------------------------------------------


def test_which_kinds_may_have_run():
    """逾時、對方出錯、送出後中斷：請求可能已經被執行。其他類型都是「沒有被執行」。"""
    assert {kind for kind in FailureKind if kind.may_have_run} == {
        FailureKind.TIMEOUT, FailureKind.OUTCOME_UNKNOWN, FailureKind.UPSTREAM,
    }


def test_errors_that_are_not_outbound_have_no_kind():
    """每個專案錯誤都讀得到 kind 與 retryable（不必 getattr）；不是對外服務的失敗時都是 None。"""
    error = DuplicateCardError("重複")
    assert error.kind is None and error.retryable is None


# ----------------------------------------------------------------------
# 錯誤的類別和類型對得上
# ----------------------------------------------------------------------


@pytest.mark.parametrize("root", ROOTS, ids=lambda cls: cls.__name__)
@pytest.mark.parametrize("kind", list(FailureKind))
def test_of_picks_the_class_that_stands_for_the_kind(root, kind):
    error = root.of(kind, "m")
    assert type(error) is SPECIFIC.get((root, kind), root)
    assert (error.kind, error.error_code, error.retryable) == (kind, f"{root.service}_{kind.upper()}", kind.retryable)
    # 用 of() 得到的類別直接建立同一個類型也行：類別和類型是一對
    assert type(error)("m", kind=kind).error_code == error.error_code


@pytest.mark.parametrize("root", ROOTS, ids=lambda cls: cls.__name__)
@pytest.mark.parametrize("kind", list(FailureKind))
def test_a_root_class_refuses_a_kind_that_belongs_to_a_subclass(root, kind):
    """``LLMServiceError("…", kind=QUOTA)`` 會得到「代碼是 LLM_QUOTA、類別卻不是 LLMQuotaError」的錯誤：不准。"""
    if (root, kind) in SPECIFIC:
        with pytest.raises(ValueError, match=SPECIFIC[(root, kind)].__name__):
            root("m", kind=kind)
    else:
        assert root("m", kind=kind).kind is kind


@pytest.mark.parametrize("cls", KIND_CLASSES, ids=lambda cls: cls.__name__)
@pytest.mark.parametrize("kind", list(FailureKind))
def test_a_kind_class_only_carries_its_own_kinds(cls, kind):
    if kind in cls.kinds:
        assert cls("m", kind=kind).kind is kind
        assert cls.of(kind, "m").kind is kind
    else:
        with pytest.raises(ValueError, match="不代表"):
            cls("m", kind=kind)
        with pytest.raises(ValueError):
            cls.of(kind, "m")


@pytest.mark.parametrize("cls", CONTENT_CLASSES, ids=lambda cls: cls.__name__)
@pytest.mark.parametrize("kind", list(FailureKind))
def test_a_content_class_never_carries_a_kind(cls, kind):
    """內容問題（拒答、輸出不能用）是請求成功之後的事：沒有失敗類型。"""
    with pytest.raises(ValueError, match="內容問題"):
        cls("m", kind=kind)
    with pytest.raises(ValueError):
        cls.of(kind, "m")
    assert cls("m").kind is None and cls("m").retryable is cls.content_retryable


def test_rewrap_keeps_the_kind_and_the_class_that_stands_for_it():
    timeout = AnkiServiceError.rewrap(AnkiConnectError.of(FailureKind.TIMEOUT, "原本"), "補了脈絡: 原本")
    assert type(timeout) is AnkiConnectTimeoutError
    assert (timeout.error_code, timeout.message) == ("ANKI_TIMEOUT", "補了脈絡: 原本")

    unknown = AnkiServiceError.rewrap(AnkiConnectError.of(FailureKind.OUTCOME_UNKNOWN, "原本"), "補了脈絡")
    assert type(unknown) is AnkiServiceError
    assert (unknown.error_code, unknown.retryable) == ("ANKI_OUTCOME_UNKNOWN", False)

    # 原本的錯誤沒有分類：補完脈絡還是沒有分類，不會憑空多一個類型
    plain = AnkiServiceError.rewrap(AnkiConnectError("原本"), "補了脈絡")
    assert (plain.kind, plain.error_code) == (None, "ANKI_SERVICE_ERROR")


def test_class_declarations_are_checked_when_the_class_is_defined():
    """宣告寫錯在定義類別時就報錯，不必等到有人拋出它。用測試專用的服務，不碰真的類別樹。"""

    class Root(OutboundError):
        service = "TESTONLY"

    class Quota(Root):
        kinds = frozenset({FailureKind.QUOTA})
        default_kind = FailureKind.QUOTA

    assert type(Root.of(FailureKind.QUOTA, "m")) is Quota

    with pytest.raises(TypeError, match="default_kind 要在 kinds 裡"):
        class WrongDefault(Root):  # noqa: F841
            kinds = frozenset({FailureKind.CONFIG})
            default_kind = FailureKind.TIMEOUT

    with pytest.raises(TypeError, match="內容類別"):
        class ContentWithKind(Root):  # noqa: F841
            content_retryable = False
            kinds = frozenset({FailureKind.REJECTED})

    with pytest.raises(TypeError, match="都宣告了"):
        class AnotherQuota(Root):  # noqa: F841
            kinds = frozenset({FailureKind.QUOTA, FailureKind.UPSTREAM})

    # 定義失敗的類別不留在類別樹裡，of() 的結果不受影響
    gc.collect()
    assert type(Root.of(FailureKind.QUOTA, "m")) is Quota
    assert type(Root.of(FailureKind.UPSTREAM, "m")) is Root


# ----------------------------------------------------------------------
# Failure、RetryPolicy、Target
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind",
    [kind for kind in FailureKind if not kind.may_have_run],
    ids=lambda kind: kind.value,
)
def test_a_failure_that_never_ran_cannot_be_marked_as_possibly_run(kind):
    assert Failure(kind, "d").may_have_run is False
    with pytest.raises(ValueError, match="沒有被執行"):
        Failure(kind, "d", may_have_run=True)


def test_outcome_unknown_only_comes_from_a_failure_that_may_have_run():
    with pytest.raises(ValueError, match="as_outcome_unknown"):
        Failure(FailureKind.OUTCOME_UNKNOWN, "d")

    upstream = Failure(FailureKind.UPSTREAM, "d", status=503, retry_after=5.0, may_have_run=True)
    unknown = upstream.as_outcome_unknown()
    # 類型改掉、不再帶要等的秒數（不會重送，等也沒有意義）；其他照舊
    assert unknown == Failure(FailureKind.OUTCOME_UNKNOWN, "d", status=503, retry_after=None, may_have_run=True)

    with pytest.raises(ValueError):
        Failure(FailureKind.UNREACHABLE, "d").as_outcome_unknown()


@pytest.mark.parametrize("retry_after", [math.nan, math.inf, -math.inf, -1.0])
def test_a_wait_must_be_a_finite_non_negative_number(retry_after):
    """等待秒數會直接拿去 sleep、拿去和上限比：NaN 比什麼都是 False，會繞過上限。"""
    with pytest.raises(ValueError, match="retry_after"):
        Failure(FailureKind.RATE_LIMITED, "d", retry_after=retry_after)
    assert Failure(FailureKind.RATE_LIMITED, "d", retry_after=0.0).retry_after == 0.0


def test_backoff_retries_are_limited_to_kinds_they_can_help():
    assert DEFAULT_RETRY_ON == {FailureKind.UNREACHABLE, FailureKind.TIMEOUT, FailureKind.UPSTREAM}
    assert RetryPolicy().retry_on == DEFAULT_RETRY_ON
    assert RetryPolicy(retry_on=frozenset()).retry_on == frozenset()
    for kind in set(FailureKind) - DEFAULT_RETRY_ON:
        with pytest.raises(ValueError, match="retry_on"):
            RetryPolicy(retry_on=frozenset({FailureKind.UPSTREAM, kind}))


@pytest.mark.parametrize(
    "fields",
    [
        {"attempts": 0}, {"base_delay": -1.0}, {"max_delay": -1.0}, {"max_retry_after": -1.0},
        {"attempt_timeout": 0.0}, {"deadline": 0.0}, {"deadline": -5.0},
    ],
    ids=str,
)
def test_a_policy_that_cannot_run_is_rejected(fields):
    with pytest.raises(ValueError):
        RetryPolicy(**fields)


@pytest.mark.parametrize(
    "error",
    [OutboundError, LLMQuotaError, AnkiActionError, LLMRefusalError, AudioEvaluatorUnavailableError],
    ids=lambda cls: cls.__name__,
)
def test_a_target_needs_a_class_that_can_carry_every_kind(error):
    """呼叫層會對 target 的類別呼叫 ``of(任何類型)``：只代表某幾種類型的類別、內容類別、沒有服務前綴的類別都不行。"""
    with pytest.raises(ValueError, match="服務根類別"):
        Target(error=error, label="x")


@pytest.mark.parametrize("error", ROOTS, ids=lambda cls: cls.__name__)
def test_every_service_root_can_be_a_target(error):
    assert Target(error=error, label="x").error is error


# ----------------------------------------------------------------------
# 訊息裡不留機密、標頭裡的怪值不變成等待
# ----------------------------------------------------------------------


def test_scrub_urls_drops_credentials_before_the_host():
    assert scrub_urls("GET https://user:s3cr3t@relay.test/v1/chat?key=abc failed") == "GET https://relay.test/… failed"
    assert scrub_urls("http://token@anki.test:8765 refused") == "http://anki.test:8765 refused"
    assert "s3cr3t" not in scrub_urls("https://a:s3cr3t@h.test")


@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-inf", "Infinity"])
def test_a_retry_after_that_is_not_a_finite_number_is_ignored(value):
    assert parse_retry_after(value) is None


# ----------------------------------------------------------------------
# 政策的數值（計畫書 §9 的決定；改這些數字要回頭改計畫書）
# ----------------------------------------------------------------------


def test_llm_text_generation_policy():
    """D3：單次請求 120 秒、一次生成總共 300 秒；3 次嘗試、1 秒起跳。兩個文字客戶端相同。"""
    expected = RetryPolicy(attempts=3, base_delay=1.0, attempt_timeout=120.0, deadline=300.0)
    assert LLMClient.REQUEST_POLICY == expected
    gemini = GeminiNativeLLMClient
    assert RetryPolicy(
        attempts=gemini.TRANSIENT_MAX_RETRIES,
        base_delay=gemini.TRANSIENT_BASE_DELAY_SECONDS,
        attempt_timeout=gemini.REQUEST_TIMEOUT_SECONDS,
        deadline=gemini.REQUEST_DEADLINE_SECONDS,
    ) == expected


def test_whisper_policy():
    assert whisper_client._STT_POLICY == RetryPolicy(attempts=2, base_delay=0.5, attempt_timeout=60.0, deadline=90.0)


def test_anki_policy_never_retries_a_timeout():
    """Anki 逾時多半是卡在對話框：再送只會再等滿一輪。單次逾時由每個請求自己帶，所以政策不設時限。"""
    policy = AnkiClient.REQUEST_POLICY
    assert (policy.attempts, policy.base_delay) == (3, 0.5)
    assert policy.retry_on == {FailureKind.UNREACHABLE, FailureKind.UPSTREAM}
    assert (policy.attempt_timeout, policy.deadline) == (None, None)


def test_a_rate_limit_is_only_waited_out_up_to_twenty_seconds():
    """D2：被限速時，對方指定的等待不超過 20 秒才等。每個服務都一樣。"""
    policies = [LLMClient.REQUEST_POLICY, whisper_client._STT_POLICY, AnkiClient.REQUEST_POLICY, RetryPolicy()]
    assert {policy.max_retry_after for policy in policies} == {20.0}


# ----------------------------------------------------------------------
# 一次生成的總時限（D3）：內容層重試不會讓總時限變成好幾倍
# ----------------------------------------------------------------------


def _at(now: float):
    """把 llm.failures 看到的時鐘固定在 ``now``（只換那個模組的 time，不動全域的）。"""
    return mock.patch.object(llm_failures, "time", SimpleNamespace(monotonic=lambda: now))


def test_a_policy_without_a_deadline_is_returned_unchanged():
    policy = RetryPolicy(deadline=None)
    with _at(10_000.0):
        assert llm_failures.policy_for_rest_of(policy, 0.0, "LLM API") is policy


def test_later_requests_get_what_is_left_of_the_deadline():
    policy = RetryPolicy(attempts=3, attempt_timeout=120.0, deadline=300.0)
    with _at(130.0):
        rest = llm_failures.policy_for_rest_of(policy, 100.0, "LLM API")
    assert rest.deadline == 270.0
    assert (rest.attempts, rest.attempt_timeout, rest.retry_on) == (3, 120.0, policy.retry_on)


@pytest.mark.parametrize("now", [400.0, 400.5, 9_999.0], ids=["just-over", "over", "long-over"])
def test_no_request_is_sent_once_the_deadline_has_passed(now):
    policy = RetryPolicy(deadline=300.0)
    with _at(now), pytest.raises(LLMServiceError) as raised:
        llm_failures.policy_for_rest_of(policy, 100.0, "Gemini API")
    error = raised.value
    assert (error.error_code, error.retryable) == ("LLM_TIMEOUT", True)
    assert "Gemini API" in error.message and "300 秒" in error.message
    # 生成腳本比對的兩個字串都不能出現：這不是額度問題，也不是內容問題
    assert "Quota" not in error.message and "LLM API 在所有重試後仍回傳空內容" not in error.message


# ----------------------------------------------------------------------
# 錯誤回應
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "kind", "retryable"),
    [
        (LLMServiceError.of(FailureKind.CONFIG, "m"), "config", False),
        (STTServiceError.of(FailureKind.UNREACHABLE, "m"), "unreachable", True),
        (LLMRefusalError("m"), None, False),
        (LLMServiceError("m"), None, None),
        (DuplicateCardError("m"), None, None),
    ],
    ids=["config", "unreachable", "content", "unclassified", "business"],
)
def test_error_response_is_built_from_the_error(error, kind, retryable):
    body = ErrorResponse.from_error(error).model_dump(mode="json")
    assert (body["error_code"], body["message"]) == (error.error_code, error.message)
    assert (body["kind"], body["retryable"]) == (kind, retryable)
