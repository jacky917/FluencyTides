"""Check which endpoint, model and effort a request may use.

檢查一個請求可以用哪個端點、模型與 effort。

Every path that names a model goes through :func:`check_selection`: a generation request, the trial check
(``POST /v1/check``), and setting a default model. So "this key may use this endpoint, and this combination is
in the allowlist" is decided in one place.

所有指定模型的路徑都經過 :func:`check_selection`：生成請求、試建檢查（``POST /v1/check``）、設定預設模型。「這把
key 能用這個端點，而且這個組合在白名單內」因此只在一個地方判斷。
"""

from dataclasses import dataclass

from app.auth import AppKey
from app.endpoints import Endpoint, ModelOption, get_endpoint, skip_reason
from app.errors import FailureKind, LLMServiceError
from app.errors.api import ApiError
from app.labels import build_model_label
from app.traits import default_effort, default_effort_setting, traits_of


@dataclass(frozen=True)
class Selection:
    """A checked choice of endpoint, model and effort.

    檢查過的一組端點、模型與 effort。

    Attributes:
        endpoint: the endpoint
            端點
        model: the model name
            模型名
        effort: the effort that takes effect; ``None`` when none is sent to the model
            實際生效的 effort；不傳給模型時為 ``None``
        audio: whether the model was checked against the audio allowlist
            模型是不是對著音訊白名單檢查的
    """

    endpoint: Endpoint
    model: str
    effort: str | None
    audio: bool = False

    @property
    def model_label(self) -> str:
        """The ``(endpoint)model@effort`` label of this choice.

        這一組選擇的 ``(端點)模型@effort`` 標籤。
        """
        return build_model_label(
            self.endpoint.id,
            self.model,
            self.effort,
            strip_prefix=traits_of(self.endpoint).strip_model_prefix,
        )


def _describe(options: tuple[ModelOption, ...]) -> str:
    """Write an allowlist the way it is written in ``.env`` (``model@effort1|effort2``), for error messages.

    把白名單寫成 ``.env`` 裡的樣子（``模型@effort1|effort2``），給錯誤訊息用。
    """
    if not options:
        return "（空）"
    return "、".join(f"{o.name}@{'|'.join(o.efforts)}" if o.efforts else o.name for o in options)


def _resolve_effort(endpoint: Endpoint, option: ModelOption, effort: str | None, omit_effort: bool) -> str | None:
    """Decide the effort that takes effect, or raise when the request asks for one the allowlist does not have.

    決定實際生效的 effort；請求要的不在白名單內時拋出。
    """
    if not traits_of(endpoint).supports_effort:
        if effort:
            raise LLMServiceError.of(
                FailureKind.CONFIG, f"LLM 端點 '{endpoint.id}'（{endpoint.type}）不支援 effort，請不要帶 effort。"
            )
        return None

    allowed = "|".join(option.efforts)
    if omit_effort:
        if option.efforts:
            raise LLMServiceError.of(
                FailureKind.CONFIG,
                f"LLM 端點 '{endpoint.id}' 的模型 '{option.name}' 必須帶 effort（可用：{allowed}），"
                "不能用 omit_effort。",
            )
        return None
    if effort is not None:
        value = effort.strip().lower()
        if not option.allows(value):
            detail = f"可用：{allowed}" if option.efforts else "這個模型不使用 effort"
            raise LLMServiceError.of(
                FailureKind.CONFIG,
                f"LLM 端點 '{endpoint.id}' 的模型 '{option.name}' 不接受 effort '{effort}'（{detail}）。",
            )
        return value
    if not option.efforts:
        # 白名單寫明這個模型不使用 effort：沒給就是不傳
        # The allowlist says this model takes no effort, so giving none means sending none.
        return None
    value = default_effort(endpoint)
    if value is None or value not in option.efforts:
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"請求沒有給 effort，而 LLM 端點 '{endpoint.id}' 的預設值（{default_effort_setting(endpoint)}）"
            f"不在模型 '{option.name}' 的白名單內（可用：{allowed}）。請明確帶 effort。",
        )
    return value


def check_selection(
    app_key: AppKey,
    endpoint_id: str,
    model: str,
    *,
    effort: str | None = None,
    omit_effort: bool = False,
    audio: bool = False,
) -> Selection:
    """Check that a key may use an endpoint and that the model and effort are in its allowlist.

    檢查一把 key 能不能用某個端點，以及模型與 effort 在不在它的白名單內。

    When neither ``effort`` nor ``omit_effort`` is given, the service decides: a model the allowlist lists with
    efforts gets the endpoint's default effort, and a model listed without efforts gets none.

    ``effort`` 與 ``omit_effort`` 都沒給時由服務決定：白名單寫了 effort 的模型用端點的預設 effort，沒寫 effort 的
    模型就不傳。

    Args:
        app_key: the application's key
            應用的 key
        endpoint_id: the endpoint ID; case and surrounding whitespace are ignored
            端點 ID；忽略大小寫與前後空白
        model: the model name; surrounding whitespace is ignored
            模型名；忽略前後空白
        effort: the effort asked for, or ``None``
            請求要的 effort，或 ``None``
        omit_effort: whether the request explicitly asks to send no effort
            請求是否明確要求不傳 effort
        audio: check against the audio allowlist instead; an audio model takes no effort
            改成對著音訊白名單檢查；音訊模型不帶 effort

    Returns:
        the checked choice, with the effort that takes effect
        檢查過的選擇，帶著實際生效的 effort

    Raises:
        ApiError: with status 403 if this key may not use the endpoint
            若這把 key 不能用這個端點，狀態碼 403
        LLMServiceError: with kind ``CONFIG`` if the endpoint does not exist, or the model or effort is not in
            the allowlist
            若端點不存在，或模型、effort 不在白名單內，類型為 ``CONFIG``
    """
    key = endpoint_id.strip().lower()
    name = model.strip()
    if not app_key.may_use(key):
        raise ApiError.forbidden(f"這把 API key（{app_key.name}）不能使用 LLM 端點 '{key}'。")
    endpoint = get_endpoint(key)
    if endpoint is None:
        reason = skip_reason(key)
        detail = f"LLM_ENDPOINTS__{key.upper()} 設定有誤已被跳過——{reason}" if reason else "未在 LLM 服務的 .env 定義"
        raise LLMServiceError.of(FailureKind.CONFIG, f"LLM 端點 '{key}' 不存在：{detail}。")

    if audio:
        if endpoint.find_audio_model(name) is None:
            raise LLMServiceError.of(
                FailureKind.CONFIG,
                f"模型 '{name}' 不在 LLM 端點 '{endpoint.id}' 的音訊白名單內"
                f"（可用：{_describe(endpoint.audio_models)}）。",
            )
        return Selection(endpoint=endpoint, model=name, effort=None, audio=True)

    option = endpoint.find_model(name)
    if option is None:
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"模型 '{name}' 不在 LLM 端點 '{endpoint.id}' 的白名單內（可用：{_describe(endpoint.models)}）。",
        )
    return Selection(endpoint=endpoint, model=name, effort=_resolve_effort(endpoint, option, effort, omit_effort))
