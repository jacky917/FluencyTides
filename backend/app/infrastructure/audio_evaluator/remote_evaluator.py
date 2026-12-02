"""The recording evaluator that lets a model listen to the audio through the LLM service.

經由 LLM 服務、讓模型直接聽音檔的錄音評分器。

The LLM service knows how to hand an audio file to each kind of endpoint (inline data for Gemini, ``input_audio``
for OpenAI, disguised as an image for relays). What stays here is everything about *scoring*: rendering the
evaluation prompt from the card's template, the three fields a score has, and turning the answer into an
``AudioEvaluationResult``.

怎麼把音檔交給各種端點（Gemini 用 inline data、OpenAI 用 ``input_audio``、中轉站偽裝成圖片）由 LLM 服務負責。留在
這裡的是所有和「評分」有關的事：用卡片的樣板渲染評分提示詞、分數的三個欄位，以及把回答變成
``AudioEvaluationResult``。

One detail depends on the endpoint: the template is rendered without Markdown for ``gemini-native`` endpoints and
with it for the others, exactly as the three in-process evaluators did. The endpoint's type comes from the
service's endpoint list.

有一個細節跟著端點變：``gemini-native`` 端點渲染樣板時不用 Markdown，其他的用——和原本行程內的三個評分器相同。
端點的類型來自服務的端點清單。
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from app.core.dependencies import get_template_engine
from app.core.exceptions import FailureKind, LLMServiceError
from app.infrastructure.audio_evaluator.base import BaseAudioEvaluator
from app.infrastructure.llm import catalog, service_api
from app.infrastructure.llm.labels import normalize_provider
from app.schemas.llm.speaking import AudioEvaluationResult

logger = logging.getLogger(__name__)

#: The endpoint type whose prompt is rendered without Markdown.
#: 渲染提示詞時不用 Markdown 的端點類型。
_TYPE_GEMINI_NATIVE = "gemini-native"

#: The JSON Schema of a score, sent to the service with every evaluation.
#: 評分結果的 JSON Schema，每次評分都送給服務。
EVALUATION_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "description": "總分 0-100"},
        "feedback": {"type": "string", "description": "AI 評語"},
        "transcript": {"type": "string", "description": "語音逐字稿"},
    },
    "required": ["score", "feedback", "transcript"],
    "additionalProperties": False,
}

#: The ``Content-Type`` sent for each file extension; anything else is sent as OGG (Telegram voice messages).
#: 各副檔名送出的 ``Content-Type``；其他一律當成 OGG（Telegram 的語音訊息）。
_CONTENT_TYPES: dict[str, str] = {".wav": "audio/wav", ".mp3": "audio/mpeg"}
_DEFAULT_CONTENT_TYPE = "audio/ogg"


class RemoteListenEvaluator(BaseAudioEvaluator):
    """A speech evaluator whose model listens to the audio, reached through the LLM service.

    模型直接聽音檔的語音評分器，經由 LLM 服務呼叫。

    Instances hold no connection and no key; building one sends nothing.

    實例不持有連線，也不持有金鑰；建立時不會送出任何東西。
    """

    def __init__(self, *, endpoint_id: str, model: str, metadata: Mapping[str, str] | None = None) -> None:
        """Remember which endpoint and model listen to the audio.

        記下由哪個端點、哪個模型聽音檔。

        Args:
            endpoint_id: the endpoint ID as the service knows it; case and surrounding whitespace are ignored
                服務認得的端點 ID；忽略大小寫與前後空白
            model: the model that listens to the audio (the ``audio_llm`` capability)
                聽音檔的模型（能力路由的 ``audio_llm``）
            metadata: labels sent with every request for the service's logs (for example the route key)
                每個請求都帶上的標記，給服務的 log 用（例如用途鍵）

        Raises:
            LLMServiceError: with kind ``CONFIG`` if the endpoint ID or the model is empty
                若端點 ID 或模型是空的，類型為 ``CONFIG``
        """
        self._endpoint_id = normalize_provider(endpoint_id)
        self._model_name = (model or "").strip()
        if not self._endpoint_id:
            raise LLMServiceError.of(FailureKind.CONFIG, "端點 ID 為空：沒有指定由 LLM 服務的哪一個端點聽音檔。")
        if not self._model_name:
            raise LLMServiceError.of(FailureKind.CONFIG, "聽音檔的模型未設定（AUDIO_MODEL_NAME）。")
        self._metadata: dict[str, str] = dict(metadata or {})

    @property
    def endpoint_id(self) -> str:
        """The endpoint that listens to the audio.

        聽音檔的端點。
        """
        return self._endpoint_id

    @property
    def model_name(self) -> str:
        """The model that listens to the audio.

        聽音檔的模型。
        """
        return self._model_name

    def _disable_markdown(self) -> bool:
        """Return whether the evaluation prompt is rendered without Markdown for this endpoint.

        回傳替這個端點渲染評分提示詞時要不要關掉 Markdown。

        ``True`` for ``gemini-native`` endpoints. When the endpoint list is unavailable the type is unknown and
        Markdown stays on, which is what most endpoint types use; the difference is cosmetic to the model.

        ``gemini-native`` 端點為 ``True``。端點清單不可用時不知道類型，維持使用 Markdown（多數端點類型的做法）；
        這個差別對模型來說只是排版。
        """
        entry = catalog.find(self._endpoint_id)
        if entry is None:
            logger.warning(
                "端點清單裡沒有 '%s'（清單不可用，或這個端點沒有被列出）；評分提示詞照使用 Markdown 的版本渲染。",
                self._endpoint_id,
            )
            return False
        return entry.type == _TYPE_GEMINI_NATIVE

    async def evaluate_audio(
        self,
        audio_data: bytes,
        audio_filename: str,
        prompt_text: str,
        context_text: str,
        reference_answers: list[str],
        target_language: str | None = None,
        template_name: str = "prompts/audio_evaluator.j2",
        reference_familiarity: list[int | None] | None = None,
    ) -> AudioEvaluationResult:
        """Evaluate the user's speech and produce a structured scoring result.

        評估使用者語音，產出結構化評分結果。

        The evaluation prompt is rendered here and sent to the LLM service together with the audio; the service
        tries the model twice at most, 120 seconds in all.

        評分提示詞在這裡渲染，連同音檔送給 LLM 服務；服務最多試兩次，總共 120 秒。

        Args:
            audio_data: the raw audio bytes
                音檔原始二進位資料
            audio_filename: the audio file name; its extension decides the declared format (``.wav``, ``.mp3``,
                anything else is OGG)
                音檔檔名；副檔名決定宣稱的格式（``.wav``、``.mp3``，其餘一律是 OGG）
            prompt_text: the card Prompt
                卡片 Prompt
            context_text: the card-front Context
                卡片正面的 Context（文脈）
            reference_answers: the reference answers
                參考範本列表
            target_language: the target language
                目標語言
            template_name: the Jinja2 template for the evaluation prompt
                評分提示詞 j2 樣板
            reference_familiarity: the familiarity of each reference answer (as in the base class)
                每句參考答案的熟識度（同 base）

        Returns:
            the structured evaluation result, with ``evaluator_label`` set to the model name
            結構化評分結果，``evaluator_label`` 設為模型名稱

        Raises:
            LLMServiceError: if the request fails, or the answer cannot be used as a score
                若請求失敗，或回答不能當成評分結果
        """
        system_prompt = get_template_engine().render(
            template_name,
            prompt_text=prompt_text,
            context_text=context_text,
            reference_answers=reference_answers,
            reference_familiarity=reference_familiarity or [],
            target_language=target_language,
            disable_markdown=self._disable_markdown(),
        )
        payload: dict[str, Any] = {
            "endpoint": self._endpoint_id,
            "model": self._model_name,
            "system_prompt": system_prompt,
            "response_schema": EVALUATION_SCHEMA,
            "request_id": str(uuid.uuid4()),
        }
        if self._metadata:
            payload["metadata"] = dict(self._metadata)
        name = audio_filename.lower()
        content_type = next(
            (value for extension, value in _CONTENT_TYPES.items() if name.endswith(extension)), _DEFAULT_CONTENT_TYPE
        )
        logger.info(
            "錄音評分請求 → LLM 服務 端點: %s，模型: %s，request_id: %s，音檔: %d bytes",
            self._endpoint_id,
            self._model_name,
            payload["request_id"],
            len(audio_data),
        )
        body = await service_api.generate_with_audio(
            payload, audio=audio_data, filename=audio_filename or "audio.ogg", content_type=content_type
        )
        parsed = body.get("parsed_data")
        try:
            if not isinstance(parsed, dict):
                raise ValueError("回答裡沒有 parsed_data")
            result = AudioEvaluationResult(**parsed)
        except (ValidationError, ValueError, TypeError) as error:
            logger.error("LLM 服務回的評分結果格式錯誤: %s", json.dumps(parsed, ensure_ascii=False)[:2000])
            raise LLMServiceError.of(
                FailureKind.UPSTREAM, f"{service_api.SERVICE_LABEL} 回的評分結果格式錯誤: {error}"
            ) from error
        result.evaluator_label = self._model_name
        return result
