"""Audio evaluator factory that builds the recording evaluator from the capability routes.

Audio Evaluator 工廠模組：依能力路由建立錄音評分器。

See the capability routing plan capability_routing_FEAT_2026-10-19.md §3.2 and §8.3.

見能力路由計畫 capability_routing_FEAT_2026-10-19.md §3.2、§8.3。

Evaluators no longer read the global settings; instead they are composed of the capabilities
resolved for a route key (for example ``recording_eval.speaking_trilingual`` or the voice global ``*voice``):

| ``audio_eval`` strategy | capabilities used | evaluator |
|---|---|---|
| ``listen`` | ``audio_llm`` | :class:`RemoteListenEvaluator` (the LLM service sends the audio in the way the
  endpoint takes it) |
| ``stt_diff`` | ``stt`` | :class:`STTDiffEvaluator` |
| ``stt_llm`` | ``stt``, ``llm`` | :class:`STTLLMEvaluator` |

評分器不再讀全域 settings，而是依用途鍵（例如 ``recording_eval.speaking_trilingual`` 或
語音全域 ``*voice``）解析出的能力組成：

| ``audio_eval`` 策略 | 用到的能力 | 評分器 |
|---|---|---|
| ``listen`` | ``audio_llm`` | ``RemoteListenEvaluator``（由 LLM 服務依端點收音檔的方式送出） |
| ``stt_diff`` | ``stt`` | ``STTDiffEvaluator`` |
| ``stt_llm`` | ``stt``、``llm`` | ``STTLLMEvaluator`` |

Each capability is resolved on its own along "the key itself → its global (``*voice`` for the voice
capabilities) → .env"; while the voice global's switch is on, the key's own layer is skipped (see
:mod:`app.infrastructure.llm.routing`). Built evaluators are cached per "setting combination";
any write or delete of a setting (a change of the route cache generation) clears the whole cache.

每個能力各自沿「用途鍵本身 → 它的全域（語音能力為 ``*voice``）→ .env」解析；語音全域的開關開著時，
跳過用途鍵自己那一層（見 ``app.infrastructure.llm.routing``）。
建好的評分器依「設定組合」快取；設定一有寫入或刪除（路由快取世代改變）就整個清掉。

When no evaluator can be built (the endpoint cannot listen to audio, the model or the STT server is not set,
the strategy is invalid), :class:`~app.core.exceptions.AudioEvaluatorUnavailableError` is raised, and its
message says which capability and which layer's setting is at fault. Building the listening evaluator or the
LLM client sends nothing to the LLM service: a missing key or a model outside the service's allowlist is
reported by the service when the first recording is evaluated.

建不出評分器（端點不能聽音檔、模型或 STT 伺服器未設定、策略無效）時拋 ``AudioEvaluatorUnavailableError``，訊息
說明是哪個能力、哪一層的設定。建立聽音檔的評分器或 LLM 客戶端不會送任何東西給 LLM 服務：金鑰沒設、模型不在
服務的白名單，是在評第一段錄音時由服務回報。
"""

import logging
from dataclasses import dataclass

from app.core.config import settings
from app.core.exceptions import AudioEvaluatorUnavailableError, LLMServiceError, STTServiceError
from app.infrastructure.audio_evaluator.base import BaseAudioEvaluator
from app.infrastructure.audio_evaluator.remote_evaluator import RemoteListenEvaluator
from app.infrastructure.llm import routing
from app.infrastructure.llm.capabilities import (
    CAPABILITY_AUDIO_EVAL,
    CAPABILITY_AUDIO_LLM,
    CAPABILITY_LLM,
    CAPABILITY_STT,
    STRATEGIES,
    STRATEGY_CAPABILITIES,
    STRATEGY_LISTEN,
    STRATEGY_STT_DIFF,
    STT_WHISPER,
)
from app.infrastructure.llm.endpoints import catalog_available, get_endpoint
from app.infrastructure.llm.routing import ResolvedRoute, source_label
from app.infrastructure.stt.whisper_client import WhisperClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EvaluatorPlan:
    """The evaluator composition of one route key: the strategy and its resolved capabilities.

    一個用途鍵的評分器組成：策略與它用到的各能力的解析結果。

    Attributes:
        route_key: the route key
            用途鍵
        strategy: the resolved ``audio_eval`` route
            ``audio_eval`` 的解析結果
        routes: each capability the strategy uses → its resolved route
            策略用到的能力 → 解析結果
    """

    route_key: str
    strategy: ResolvedRoute
    routes: dict[str, ResolvedRoute]

    @property
    def strategy_name(self) -> str:
        """The strategy name.

        策略名。
        """
        return self.strategy.provider

    @property
    def cache_key(self) -> tuple[object, ...]:
        """The cache key: the route key, the strategy, and each capability's effective (provider, model, effort).

        快取鍵：用途鍵、策略，與各能力生效的 (provider, 模型, effort)。

        The route key is part of it because every request of an evaluator carries its route key as a label for
        the LLM service's logs. Each capability also records whether its choice comes from the ``.env`` layer;
        it is ``(capability, None)`` when no choice is in effect.

        用途鍵也算在內，因為評分器的每個請求都帶著自己的用途鍵，給 LLM 服務的 log 當標記。每個能力另記錄選擇
        是否來自 ``.env`` 層；沒有生效的選擇時為 ``(capability, None)``。
        """
        parts: list[object] = [self.route_key, self.strategy_name]
        for capability in sorted(self.routes):
            resolved = self.routes[capability]
            choice = resolved.effective_choice
            parts.append(
                (capability, choice.endpoint, choice.model, choice.effort, resolved.choice is None)
                if choice is not None
                else (capability, None)
            )
        return tuple(parts)


async def plan_for(route_key: str) -> EvaluatorPlan:
    """Resolve the strategy of a route key and the capabilities the strategy uses.

    解析用途鍵的策略，以及策略用到的能力。

    When the strategy is invalid (this can only happen on the ``.env`` layer, because DB layers not
    on the whitelist are skipped), no other capability is resolved, and :func:`build_evaluator`
    reports the error.

    策略無效時（只會發生在 ``.env`` 那一層：DB 層不在白名單會被跳過）不解析其他能力，
    交給 ``build_evaluator`` 報錯。

    Args:
        route_key: the route key, for example ``recording_eval.speaking_trilingual``
            用途鍵，例如 ``recording_eval.speaking_trilingual``

    Returns:
        the strategy and capabilities, all resolved from the same snapshot of stored settings
        策略與各能力，全部由同一份已儲存設定的快照解析
    """
    # 所有能力由同一份快照解析：讀取期間有寫入時，不會把新策略配上舊模型
    snapshot, read_ok = await routing.stored_choices()
    strategy = routing.resolve_with(route_key, snapshot, read_ok, CAPABILITY_AUDIO_EVAL)
    capabilities = STRATEGY_CAPABILITIES.get(strategy.provider, ())
    routes = {
        capability: routing.resolve_with(route_key, snapshot, read_ok, capability) for capability in capabilities
    }
    return EvaluatorPlan(route_key, strategy, routes)


def _where(resolved: ResolvedRoute) -> str:
    """Describe where a setting came from, like "recording_eval.speaking_trilingual's audio_llm (source: voice global)".

    產生「recording_eval.speaking_trilingual 的 audio_llm（來源：全域（語音））」這樣的說明。
    """
    return f"'{resolved.route_key}' 的 {resolved.capability}（來源：{source_label(resolved)}）"


def _unavailable(resolved: ResolvedRoute, reason: str) -> AudioEvaluatorUnavailableError:
    return AudioEvaluatorUnavailableError(
        f"錄音評分器無法建立：{_where(resolved)} 設定為 {resolved.provider} / {resolved.model or '（無）'}，"
        f"{reason}；可用 /setconfig 或網頁的工具設定修改。"
    )


def build_listen_evaluator(endpoint_id: str, model: str, *, route_key: str | None = None) -> BaseAudioEvaluator:
    """Build an evaluator whose model listens to the audio directly, for the given endpoint.

    依端點建立「直接聽音檔」的評分器。

    The evaluator sends each recording to the LLM service, which knows how the endpoint takes audio. When the
    service's endpoint list is unavailable, the evaluator is built without checking the endpoint; the service
    then decides on the first request.

    評分器把每段錄音交給 LLM 服務，端點怎麼收音檔由服務處理。服務的端點清單不可用時，不檢查端點就建立評分器，
    由服務在第一個請求決定。

    Args:
        endpoint_id: the endpoint ID
            端點 ID
        model: the audio model (the ``audio_llm`` capability)
            聽音檔的模型（能力路由的 ``audio_llm``）
        route_key: the route key, sent with every request as a label for the service's logs; ``None`` sends none
            用途鍵，跟著每個請求送出，給服務的 log 當標記；``None`` 表示不送

    Returns:
        the evaluator
        評分器

    Raises:
        AudioEvaluatorUnavailableError: if the service's endpoint list does not have the endpoint, or the
            endpoint cannot listen to audio
            若服務的端點清單裡沒有這個端點，或端點不能聽音檔
        LLMServiceError: with kind ``CONFIG`` if the endpoint ID or the model is empty
            若端點 ID 或模型是空的，類型為 ``CONFIG``
    """
    if catalog_available():
        endpoint = get_endpoint(endpoint_id)
        if endpoint is None:
            raise AudioEvaluatorUnavailableError(f"端點 '{endpoint_id}' 不存在（LLM 服務的端點清單裡沒有它）")
        if not endpoint.audio_models:
            raise AudioEvaluatorUnavailableError(f"端點 '{endpoint_id}'（{endpoint.type}）不能聽音檔")
    return RemoteListenEvaluator(
        endpoint_id=endpoint_id,
        model=model,
        metadata={"route_key": route_key} if route_key else None,
    )


def build_whisper(provider: str, model: str) -> WhisperClient:
    """Build the speech-to-text client.

    建立語音轉文字客戶端。

    The server URL and key come from ``STT_SERVER_URL`` and ``STT_API_KEY``.

    伺服器網址與金鑰取自 ``STT_SERVER_URL`` 與 ``STT_API_KEY``。

    Args:
        provider: the ``stt`` provider; only whisper is supported
            ``stt`` 的 provider，只支援 whisper
        model: the Whisper model
            Whisper 模型

    Returns:
        the Whisper client
        Whisper 客戶端

    Raises:
        AudioEvaluatorUnavailableError: if ``provider`` is not whisper
            若 ``provider`` 不是 whisper
        STTServiceError: if ``STT_SERVER_URL`` or the model is not set
            若 ``STT_SERVER_URL`` 或模型未設定
    """
    if provider != STT_WHISPER:
        raise AudioEvaluatorUnavailableError(f"語音轉文字只支援 '{STT_WHISPER}'，不是 '{provider}'")
    return WhisperClient(server_url=settings.STT_SERVER_URL, model=model, api_key=settings.STT_API_KEY)


def _build_part(resolved: ResolvedRoute) -> object:
    """Build the tool for one capability, explaining which setting failed if it cannot be built.

    建立一個能力的工具（聽音檔的評分器、Whisper 或 LLM 客戶端），失敗時說明是哪個設定。

    Args:
        resolved: the resolved route of the capability
            該能力的解析結果

    Returns:
        the listening evaluator, the Whisper client, or the LLM client
        聽音檔的評分器、Whisper 或 LLM 客戶端

    Raises:
        AudioEvaluatorUnavailableError: if the tool cannot be built
            若建不出來
    """
    try:
        if resolved.capability == CAPABILITY_AUDIO_LLM:
            return build_listen_evaluator(resolved.provider, resolved.model, route_key=resolved.route_key)
        if resolved.capability == CAPABILITY_STT:
            return build_whisper(resolved.provider, resolved.model)
        if resolved.capability == CAPABILITY_LLM:
            return routing.client_from(resolved)
    except AudioEvaluatorUnavailableError as error:
        raise _unavailable(resolved, error.message) from error
    except (LLMServiceError, STTServiceError) as error:
        raise _unavailable(resolved, error.message) from error
    raise ValueError(f"評分器用不到能力 {resolved.capability!r}")


def build_evaluator(plan: EvaluatorPlan) -> BaseAudioEvaluator:
    """Build the evaluator for an evaluator composition, without caching.

    依評分器組成建立評分器（不快取）。

    Args:
        plan: the evaluator composition from :func:`plan_for`
            ``plan_for`` 產生的評分器組成

    Returns:
        a new evaluator for the plan's strategy
        依組成的策略新建的評分器

    Raises:
        AudioEvaluatorUnavailableError: if the strategy is invalid, or a capability the strategy
            uses cannot be built
            若策略無效，或策略用到的某個能力建不出工具
    """
    strategy = plan.strategy_name
    if strategy not in STRATEGIES:
        raise AudioEvaluatorUnavailableError(
            f"錄音評分器無法建立：{_where(plan.strategy)} 的策略 '{strategy}' 無效"
            f"（可用：{' / '.join(STRATEGIES)}；.env 的 AUDIO_EVALUATOR_PROVIDER 可用 "
            "gemini_native / openai / proxy / stt_diff / stt_llm）；可用 /setconfig 或網頁的工具設定改設策略。"
        )
    if strategy == STRATEGY_LISTEN:
        evaluator = _build_part(plan.routes[CAPABILITY_AUDIO_LLM])
        assert isinstance(evaluator, BaseAudioEvaluator)
        return evaluator

    whisper = _build_part(plan.routes[CAPABILITY_STT])
    assert isinstance(whisper, WhisperClient)
    if strategy == STRATEGY_STT_DIFF:
        from app.infrastructure.audio_evaluator.stt_diff_evaluator import STTDiffEvaluator

        return STTDiffEvaluator(whisper)

    from app.infrastructure.audio_evaluator.stt_llm_evaluator import STTLLMEvaluator
    from app.infrastructure.llm.base import BaseLLMClient

    llm = _build_part(plan.routes[CAPABILITY_LLM])
    assert isinstance(llm, BaseLLMClient)
    return STTLLMEvaluator(whisper, llm)


# 設定組合 → 評分器；路由快取世代改變（有寫入或刪除）時整個清掉
_evaluators: dict[tuple[object, ...], BaseAudioEvaluator] = {}
_evaluators_generation: int | None = None


def clear_cache() -> None:
    """Drop every cached evaluator (used by tests or when settings change).

    清掉已建立的評分器（測試或設定改變時用）。
    """
    global _evaluators_generation
    _evaluators.clear()
    _evaluators_generation = None


async def evaluator_for(route_key: str) -> tuple[BaseAudioEvaluator, EvaluatorPlan]:
    """Get the evaluator for a route key's current settings, cached per setting combination.

    依用途鍵目前的設定取得評分器（依設定組合快取）。

    Args:
        route_key: the route key (for example ``recording_eval.speaking_trilingual``, or the voice
            global ``*voice``)
            用途鍵（例如 ``recording_eval.speaking_trilingual``，或語音全域 ``*voice``）

    Returns:
        ``(evaluator, evaluator composition)``
        ``(評分器, 評分器組成)``

    Raises:
        AudioEvaluatorUnavailableError: if no evaluator can be built (the message says which setting)
            若建不出評分器（訊息說明是哪個設定）
    """
    global _evaluators_generation
    generation = routing.cache_generation()
    if generation != _evaluators_generation:
        _evaluators.clear()
        _evaluators_generation = generation
    plan = await plan_for(route_key)
    evaluator = _evaluators.get(plan.cache_key)
    if evaluator is None:
        evaluator = build_evaluator(plan)
        _evaluators[plan.cache_key] = evaluator
        logger.info(
            "錄音評分器已建立：%s → %s（%s）",
            route_key, plan.strategy_name, type(evaluator).__name__,
        )
    return evaluator, plan
