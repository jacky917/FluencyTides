"""Three ways of giving a model an audio file together with a prompt, and getting structured JSON back.

把音檔連同提示詞交給模型、拿回結構化 JSON 的三種方式。

Which one is used follows from the endpoint: a ``gemini-native`` endpoint takes the audio as inline data; an
``openai`` endpoint takes it as ``input_audio`` or, for relays that accept only images, disguised as an image URL
(``audio_transport``). The three differ only in how the audio and the prompt are laid out for the provider; the
layouts are the ones the FluencyTides backend's recording evaluators used, kept as they were because the scores
depend on them.

用哪一種由端點決定：``gemini-native`` 端點以 inline data 收音檔；``openai`` 端點以 ``input_audio`` 收，或者（只收
圖片的中轉站）偽裝成圖片網址（``audio_transport``）。三者的差別只在音檔與提示詞怎麼擺給模型商；這些擺法就是
FluencyTides 後端的錄音評分器原本用的，照原樣保留，因為評分的結果和它們有關。

What this module does not do: it renders no template and knows no "score". The caller sends the finished prompt
and the JSON Schema; the answer is returned as a JSON object for the caller to validate.

這個模組不做的事：不渲染樣板，也不認識「分數」。呼叫端送來的是寫好的提示詞與 JSON Schema；回答以 JSON 物件回傳，
由呼叫端自己驗證。

A request is tried twice at most (90 seconds each, 120 seconds in all): someone is usually waiting for the
answer. An answer that cannot be used (empty, not a JSON object, a required field missing) is not asked for
again; it is reported as an upstream failure.

一個請求最多試兩次（單次 90 秒、總共 120 秒）：通常有人在等這個回答。不能用的回答（空的、不是 JSON 物件、少了必填
欄位）不會再問一次，直接回報成對方出錯。
"""

from __future__ import annotations

import abc
import base64
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, ClassVar, TypeVar

from app.audio.ffmpeg import CONVERT_TIMEOUT_SECONDS, FfmpegError, convert_to_mp3, find_ffmpeg
from app.endpoints import (
    AUDIO_TRANSPORT_IMAGE_URL,
    AUDIO_TRANSPORT_INPUT_AUDIO,
    TYPE_GEMINI_NATIVE,
    TYPE_OPENAI,
    TYPE_OPENAI_NATIVE,
    Endpoint,
)
from app.errors import FailureKind, LLMServiceError
from app.labels import build_model_label
from app.outbound import Classifier, RetryPolicy, call
from app.providers.failures import GENERATION_RETRY_ON, llm_target, unexpected_error
from app.providers.result import LLMGenerateResult
from app.providers.schema_utils import resolve_json_schema

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: One request with audio: 2 attempts, 90 seconds each, 120 seconds in all; a timeout is not retried.
#: 一個帶音檔的請求：共 2 次嘗試、單次 90 秒、總共 120 秒；逾時不重試。
AUDIO_POLICY = RetryPolicy(
    attempts=2, base_delay=1.0, attempt_timeout=90.0, deadline=120.0, retry_on=GENERATION_RETRY_ON
)

#: The temperature used when a request gives none.
#: 請求沒給時用的 temperature。
DEFAULT_TEMPERATURE = 0.3

# 音檔的種類，以及各自送給模型商時的 MIME 類型
# The kinds of audio accepted, and the MIME type each is sent with.
KIND_OGG = "ogg"
KIND_WAV = "wav"
KIND_MP3 = "mp3"
_MIME_TYPES: dict[str, str] = {KIND_OGG: "audio/ogg", KIND_WAV: "audio/wav", KIND_MP3: "audio/mpeg"}

# 請求的 Content-Type 與副檔名各對到哪一種音檔
# Which kind a request's Content-Type or file extension stands for.
_CONTENT_TYPES: dict[str, str] = {
    "audio/ogg": KIND_OGG,
    "application/ogg": KIND_OGG,
    "audio/opus": KIND_OGG,
    "audio/wav": KIND_WAV,
    "audio/x-wav": KIND_WAV,
    "audio/wave": KIND_WAV,
    "audio/mpeg": KIND_MP3,
    "audio/mp3": KIND_MP3,
}
_EXTENSIONS: dict[str, str] = {".ogg": KIND_OGG, ".oga": KIND_OGG, ".opus": KIND_OGG, ".wav": KIND_WAV, ".mp3": KIND_MP3}


@dataclass(frozen=True)
class AudioInput:
    """An audio file as it reaches a sender.

    交到送法手上的一段音檔。

    Attributes:
        data: the audio bytes
            音檔的位元組
        kind: ``ogg``, ``wav`` or ``mp3``
            ``ogg``、``wav`` 或 ``mp3``
        filename: the file name the caller gave, for logs
            呼叫端給的檔名，log 用
    """

    data: bytes
    kind: str
    filename: str = ""


def audio_kind(content_type: str | None, filename: str | None) -> str | None:
    """Decide what kind of audio an upload is, from its ``Content-Type`` first and its extension second.

    判斷上傳的音檔是哪一種：先看 ``Content-Type``，沒有才看副檔名。

    Args:
        content_type: the upload's ``Content-Type``, or ``None``; parameters after ``;`` are ignored
            上傳的 ``Content-Type``，或 ``None``；``;`` 之後的參數會被忽略
        filename: the upload's file name, or ``None``
            上傳的檔名，或 ``None``

    Returns:
        ``ogg``, ``wav`` or ``mp3``; ``None`` when neither says which
        ``ogg``、``wav`` 或 ``mp3``；兩者都看不出來時為 ``None``
    """
    declared = (content_type or "").split(";")[0].strip().lower()
    if declared in _CONTENT_TYPES:
        return _CONTENT_TYPES[declared]
    name = (filename or "").strip().lower()
    return next((kind for extension, kind in _EXTENSIONS.items() if name.endswith(extension)), None)


def unusable_reply(label: str, problem: str) -> LLMServiceError:
    """Return the error for an answer that cannot be used: empty, not a JSON object, or missing a field.

    回傳「回答不能用」的錯誤：空的、不是 JSON 物件，或少了欄位。

    The model answered, but with something unusable; asking again may give a usable answer, so the kind is
    ``UPSTREAM``.

    模型有回答，但內容不能用；再問一次有機會得到可以用的回答，所以類型是 ``UPSTREAM``。

    Args:
        label: the sender's name
            送法的名稱
        problem: what is wrong with the answer
            回答哪裡不對

    Returns:
        the error to raise
        要拋的錯誤
    """
    return LLMServiceError.of(FailureKind.UPSTREAM, f"{label} {problem}")


def parse_reply(label: str, content: str | None, response_schema: dict[str, object]) -> dict[str, Any]:
    """Read a model's answer as a JSON object and check that the schema's required fields are there.

    把模型的回答讀成 JSON 物件，並確認 schema 要求的欄位都在。

    Markdown code fences around the answer are removed, and anything after the first complete JSON value is
    ignored (models sometimes emit a stray closing brace).

    回答外面的 Markdown 程式碼圍欄會被去掉；第一個完整的 JSON 值之後的東西會被忽略（模型偶爾會多吐一個右括號）。

    Args:
        label: the sender's name, for the error message
            送法的名稱，錯誤訊息用
        content: the text the model answered, or ``None``
            模型回答的文字，或 ``None``
        response_schema: the JSON Schema the request asked for; only its top-level ``required`` is checked
            請求要求的 JSON Schema；只檢查最上層的 ``required``

    Returns:
        the parsed JSON object
        解析出來的 JSON 物件

    Raises:
        LLMServiceError: with kind ``UPSTREAM`` if the answer is empty, is not a JSON object, or lacks a
            required field
            若回答是空的、不是 JSON 物件，或少了必填欄位，類型為 ``UPSTREAM``
    """
    if not content:
        raise unusable_reply(label, "回傳空內容。")
    cleaned = content.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    cleaned = cleaned.strip()
    try:
        parsed, _end = json.JSONDecoder().raw_decode(cleaned)
        if not isinstance(parsed, dict):
            raise ValueError("回答不是 JSON 物件")
        required = response_schema.get("required")
        for key in required if isinstance(required, list) else ():
            if key not in parsed:
                raise ValueError(f"JSON 缺少必填欄位: {key}")
    except (json.JSONDecodeError, ValueError) as error:
        logger.error("%s 的回答格式錯誤: %s", label, content[:2000])
        raise unusable_reply(label, f"的回答格式錯誤: {error}") from error
    return parsed


def json_instruction(response_schema: dict[str, object]) -> str:
    """Describe the JSON an answer must be, for providers that are only told "answer in JSON".

    描述回答必須是什麼樣的 JSON，給只會被告知「用 JSON 回答」的模型商用。

    In ``json_object`` mode the provider enforces JSON but no schema, so the prompt itself has to say which
    fields are wanted. A schema whose properties are all plain values is written as a list of fields with their
    types and descriptions; any other schema is included as it is.

    ``json_object`` 模式下模型商只強制輸出 JSON、不強制 schema，所以要由提示詞自己說清楚要哪些欄位。屬性都是單純
    值的 schema 寫成欄位清單（附型別與說明）；其他的 schema 原樣附上。

    Args:
        response_schema: the JSON Schema the request asked for (already flattened)
            請求要求的 JSON Schema（已經展平）

    Returns:
        the text to append to the system prompt, starting with two newlines
        要接在系統提示後面的文字，以兩個換行開頭
    """
    properties = response_schema.get("properties")
    plain = {"string", "integer", "number", "boolean"}
    if isinstance(properties, dict) and properties and all(
        isinstance(spec, dict) and spec.get("type") in plain for spec in properties.values()
    ):
        lines = []
        for name, spec in properties.items():
            description = str(spec.get("description") or "").strip()
            lines.append(f'  "{name}": <{spec["type"]}{f"，{description}" if description else ""}>')
        fields = ",\n".join(lines)
        return f"\n\n請務必以 JSON 格式輸出，且必須包含以下欄位：\n{{\n{fields}\n}}"
    schema_text = json.dumps(response_schema, ensure_ascii=False, indent=2)
    return f"\n\n請務必以 JSON 格式輸出，且必須符合以下 JSON Schema：\n{schema_text}"


class BaseAudioSender(abc.ABC):
    """One way of sending a prompt and an audio file to an endpoint.

    把提示詞與音檔送給某個端點的一種方式。

    Attributes:
        LABEL: the sender's name in logs and error messages
            這個送法在 log 與錯誤訊息裡的名稱
    """

    LABEL: ClassVar[str] = ""

    def __init__(self, *, endpoint: Endpoint, model: str) -> None:
        """Take the endpoint and the model; nothing is sent to the provider.

        收下端點與模型；不會送任何東西給模型商。

        Args:
            endpoint: the endpoint, source of the key (and the URL)
                端點，金鑰（與網址）的來源
            model: the model that listens to the audio
                聽音檔的模型

        Raises:
            LLMServiceError: with kind ``CONFIG`` if the key or the model is not set
                若金鑰或模型沒有設定，類型為 ``CONFIG``
        """
        self._endpoint = endpoint
        self._model_name = (model or "").strip()
        self._api_key = endpoint.api_key.get_secret_value() if endpoint.api_key else ""
        if not self._api_key:
            raise LLMServiceError.of(
                FailureKind.CONFIG, f"{endpoint.api_key_setting} 未設定，無法初始化 {self.LABEL}。"
            )
        if not self._model_name:
            raise LLMServiceError.of(FailureKind.CONFIG, f"聽音檔的模型未設定，無法初始化 {self.LABEL}。")

    @property
    def model_label(self) -> str:
        """The ``(endpoint)model`` label of this sender; audio models take no effort.

        這個送法的 ``(端點)模型`` 標籤；音訊模型不帶 effort。
        """
        return build_model_label(self._endpoint.id, self._model_name)

    @abc.abstractmethod
    async def _ask(
        self,
        system_prompt: str,
        user_prompt: str | None,
        response_schema: dict[str, object],
        audio: AudioInput,
        temperature: float,
    ) -> str | None:
        """Send the request in this sender's layout and return the text the model answered.

        以這個送法的擺法送出請求，回傳模型回答的文字。
        """

    async def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str | None,
        response_schema: dict[str, object],
        audio: AudioInput,
        temperature: float = DEFAULT_TEMPERATURE,
    ) -> LLMGenerateResult:
        """Ask the model about an audio file and return its answer as a JSON object.

        就一段音檔詢問模型，把回答當成 JSON 物件回傳。

        Args:
            system_prompt: the instructions for the model, passed as they are
                給模型的指示，原樣傳遞
            user_prompt: an optional user message that goes with the audio; ``None`` uses this sender's own
                wording
                搭配音檔的使用者訊息（選填）；``None`` 用這個送法自己的說法
            response_schema: the JSON Schema of the answer; ``$defs`` / ``$ref`` are flattened here
                回答的 JSON Schema；``$defs``／``$ref`` 在這裡展平
            audio: the audio file
                音檔
            temperature: the sampling temperature
                取樣的 temperature

        Returns:
            the result; ``attempt_count`` is always 1 (an unusable answer is not asked for again)
            結果；``attempt_count`` 一律是 1（不能用的回答不會再問一次）

        Raises:
            LLMServiceError: if the audio cannot be prepared, the request fails for good, or the answer cannot be
                used
                若音檔準備不了、請求最終失敗，或回答不能用
        """
        schema = resolve_json_schema(response_schema)
        logger.info(
            "帶音檔的結構化生成請求 -> model: %s，音檔: %s（%d bytes）",
            self.model_label,
            audio.kind,
            len(audio.data),
        )
        content = await self._ask(system_prompt, user_prompt, schema, audio, temperature)
        parsed = parse_reply(self.LABEL, content, schema)
        return LLMGenerateResult(
            raw_content=content or "", parsed_data=parsed, model_name=self.model_label, attempt_count=1
        )

    async def _send(self, operation: Callable[[], Awaitable[T]], classify: Classifier) -> T:
        """Send one request through the shared call layer; every failure leaves as an ``LLMServiceError``.

        經共用呼叫層送出一個請求；任何失敗都以 ``LLMServiceError`` 族拋出。
        """
        try:
            return await call(
                operation,
                target=llm_target(self.LABEL),
                action=f"audio model={self._model_name}",
                classify=classify,
                policy=AUDIO_POLICY,
            )
        except LLMServiceError:
            raise
        except Exception as error:  # noqa: BLE001 - 契約：任何失敗一律以 LLMServiceError 族拋出
            logger.exception("%s 呼叫發生非預期錯誤 (model=%s)", self.LABEL, self._model_name)
            raise unexpected_error(self.LABEL, error) from error


class GeminiAudioSender(BaseAudioSender):
    """Send audio to Gemini as inline data through the google-genai SDK.

    經 google-genai SDK，以 inline data 把音檔送給 Gemini。

    The prompt is the first part of the content, not a system instruction; an optional user message follows it
    in the same part.

    提示詞放在內容的第一段，不是 system instruction；有使用者訊息的話接在同一段後面。
    """

    LABEL: ClassVar[str] = "Gemini Native Audio"

    def __init__(self, *, endpoint: Endpoint, model: str) -> None:
        """Create the google-genai client with the endpoint's key.

        以端點的金鑰建立 google-genai 客戶端。

        Args:
            endpoint: a ``gemini-native`` endpoint
                ``gemini-native`` 類的端點
            model: the model that listens to the audio
                聽音檔的模型

        Raises:
            LLMServiceError: with kind ``CONFIG`` if the key or the model is not set, or the SDK client cannot be
                created
                若金鑰或模型沒有設定，或 SDK 的客戶端建不出來，類型為 ``CONFIG``
        """
        super().__init__(endpoint=endpoint, model=model)
        # 在這裡才匯入：只有這個送法需要 google-genai
        # Imported here: only this sender needs google-genai.
        from app.providers.official_api import gemini_client

        try:
            # 位址固定為 Gemini API，不受主機環境變數影響（見 official_api）
            # Bound to the Gemini API whatever the host's environment says (see app.providers.official_api).
            self._client = gemini_client(self._api_key)
        except Exception as error:  # noqa: BLE001 - 建構失敗一律以 LLMServiceError 拋出
            raise LLMServiceError.of(
                FailureKind.CONFIG, f"無法初始化 {self.LABEL}: {type(error).__name__}: {error!r}"
            ) from error

    async def _ask(
        self,
        system_prompt: str,
        user_prompt: str | None,
        response_schema: dict[str, object],
        audio: AudioInput,
        temperature: float,
    ) -> str | None:
        from google.genai import types

        from app.providers.genai_errors import classify_genai

        prompt = f"{system_prompt}\n\n{user_prompt}" if user_prompt else system_prompt
        contents: list[Any] = [
            prompt,
            types.Part.from_bytes(data=audio.data, mime_type=_MIME_TYPES[audio.kind]),
        ]
        config = types.GenerateContentConfig(
            temperature=temperature,
            response_mime_type="application/json",
            response_json_schema=response_schema,
        )
        response = await self._send(
            lambda: self._client.aio.models.generate_content(model=self._model_name, contents=contents, config=config),
            classify_genai,
        )
        return response.text


class _OpenAICompatibleAudioSender(BaseAudioSender):
    """The part shared by the two senders that use the OpenAI SDK.

    用 OpenAI SDK 的兩種送法共用的部分。
    """

    def __init__(self, *, endpoint: Endpoint, model: str) -> None:
        """Create the OpenAI client with the endpoint's key and URL.

        以端點的金鑰與網址建立 OpenAI 客戶端。

        Args:
            endpoint: an ``openai`` endpoint
                ``openai`` 類的端點
            model: the model that listens to the audio
                聽音檔的模型

        Raises:
            LLMServiceError: with kind ``CONFIG`` if the key or the model is not set
                若金鑰或模型沒有設定，類型為 ``CONFIG``
        """
        super().__init__(endpoint=endpoint, model=model)
        from openai import AsyncOpenAI

        # SDK 自己的重試關掉：只有共用呼叫層可以重試
        # The SDK does not retry by itself here: only the shared call layer retries.
        self._client = AsyncOpenAI(api_key=self._api_key, base_url=endpoint.base_url, max_retries=0)

    async def _complete(
        self,
        system_prompt: str,
        user_content: list[dict[str, object]],
        response_format: dict[str, object],
        temperature: float,
    ) -> str | None:
        """Send one chat completion and return the text of its first choice.

        送出一次 chat completion，回傳第一個選項的文字。
        """
        from app.providers.openai_errors import classify_openai

        response = await self._send(
            lambda: self._client.chat.completions.create(
                model=self._model_name,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                response_format=response_format,
                temperature=temperature,
            ),
            classify_openai,
        )
        message = response.choices[0].message if response.choices else None
        return message.content if message else None


class OpenAIInputAudioSender(_OpenAICompatibleAudioSender):
    """Send audio as OpenAI's ``input_audio``, with a strict ``json_schema`` response format.

    以 OpenAI 的 ``input_audio`` 送音檔，回應格式是 strict 的 ``json_schema``。
    """

    LABEL: ClassVar[str] = "OpenAI Audio"

    #: The user message used when the request gives none.
    #: 請求沒給使用者訊息時用的那一句。
    DEFAULT_USER_PROMPT: ClassVar[str] = "請評估以下語音回覆："

    async def _ask(
        self,
        system_prompt: str,
        user_prompt: str | None,
        response_schema: dict[str, object],
        audio: AudioInput,
        temperature: float,
    ) -> str | None:
        user_content: list[dict[str, object]] = [
            {"type": "text", "text": user_prompt or self.DEFAULT_USER_PROMPT},
            {
                "type": "input_audio",
                "input_audio": {"data": base64.b64encode(audio.data).decode("utf-8"), "format": audio.kind},
            },
        ]
        response_format: dict[str, object] = {
            "type": "json_schema",
            "json_schema": {"name": "audio_evaluation", "schema": response_schema, "strict": True},
        }
        return await self._complete(system_prompt, user_content, response_format, temperature)


class OpenAIImageUrlAudioSender(_OpenAICompatibleAudioSender):
    """Send audio disguised as an image URL, for relays that accept only images.

    把音檔偽裝成圖片網址送出，給只收圖片的中轉站用。

    OGG audio is converted to MP3 with FFmpeg first. The response format is ``json_object``, which enforces JSON
    but no schema, so the wanted fields are described at the end of the system prompt.

    OGG 音檔先用 FFmpeg 轉成 MP3。回應格式是 ``json_object``：只強制輸出 JSON、不強制 schema，所以把要的欄位寫在
    系統提示的最後。
    """

    LABEL: ClassVar[str] = "Proxy Audio"

    #: The user message used when the request gives none.
    #: 請求沒給使用者訊息時用的那一句。
    DEFAULT_USER_PROMPT: ClassVar[str] = "請評估附帶的語音回覆："

    def __init__(self, *, endpoint: Endpoint, model: str) -> None:
        """Create the client, and check that FFmpeg is installed.

        建立客戶端，並確認有裝 FFmpeg。

        Args:
            endpoint: an ``openai`` endpoint whose ``audio_transport`` is ``image_url``
                ``audio_transport`` 是 ``image_url`` 的 ``openai`` 類端點
            model: the model that listens to the audio
                聽音檔的模型

        Raises:
            LLMServiceError: with kind ``CONFIG`` if the key or the model is not set, or FFmpeg cannot be found
                若金鑰或模型沒有設定，或找不到 FFmpeg，類型為 ``CONFIG``
        """
        super().__init__(endpoint=endpoint, model=model)
        if find_ffmpeg() is None:
            raise LLMServiceError.of(
                FailureKind.CONFIG, "伺服器無法啟動 FFmpeg，沒辦法把音訊轉成中轉站收的格式。"
            )

    async def _prepare(self, audio: AudioInput) -> tuple[bytes, str]:
        """Return the bytes to send and the MIME type to claim for them.

        回傳要送的位元組，以及要宣稱的 MIME 類型。

        Raises:
            LLMServiceError: with kind ``CONFIG`` if FFmpeg cannot be started; ``TIMEOUT`` if the conversion runs
                too long; ``REJECTED`` if this audio cannot be converted
                若 FFmpeg 啟動不了，類型為 ``CONFIG``；轉檔太久為 ``TIMEOUT``；這段音檔轉不了為 ``REJECTED``
        """
        if audio.kind == KIND_WAV:
            return audio.data, "audio/wav"
        if audio.kind == KIND_MP3:
            return audio.data, "audio/mp3"
        try:
            return await convert_to_mp3(audio.data), "audio/mp3"
        except (FfmpegError, FileNotFoundError) as error:
            logger.error("%s 轉檔失敗: %s", self.LABEL, error)
            # FFmpeg 沒裝或啟動不了是伺服器的設定問題，重錄沒有用；轉太久是逾時；其他情況是這段音檔轉不成中轉站收的格式。
            # TimeoutError 是 OSError 的子類別，要先分出來，否則逾時會被當成「啟動不了」
            # FFmpeg missing or failing to start is a server setting; running too long is a timeout (TimeoutError is
            # a subclass of OSError, so it is told apart first); otherwise this audio cannot be converted.
            cause = error.__cause__
            if isinstance(cause, TimeoutError):
                raise LLMServiceError.of(
                    FailureKind.TIMEOUT,
                    f"音訊轉檔超過 {CONVERT_TIMEOUT_SECONDS:g} 秒，已中止；音檔可能太長，請錄短一點再試。",
                ) from error
            if isinstance(error, FileNotFoundError) or isinstance(cause, OSError):
                raise LLMServiceError.of(
                    FailureKind.CONFIG, "伺服器無法啟動 FFmpeg，沒辦法把音訊轉成中轉站收的格式。"
                ) from error
            raise LLMServiceError.of(FailureKind.REJECTED, "音訊格式轉換失敗，無法發送給中轉站。") from error

    async def _ask(
        self,
        system_prompt: str,
        user_prompt: str | None,
        response_schema: dict[str, object],
        audio: AudioInput,
        temperature: float,
    ) -> str | None:
        data, mime_type = await self._prepare(audio)
        user_content: list[dict[str, object]] = [
            {"type": "text", "text": user_prompt or self.DEFAULT_USER_PROMPT},
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime_type};base64,{base64.b64encode(data).decode('utf-8')}"},
            },
        ]
        return await self._complete(
            system_prompt + json_instruction(response_schema), user_content, {"type": "json_object"}, temperature
        )


def build_audio_sender(endpoint: Endpoint, model: str) -> BaseAudioSender:
    """Build the sender for an endpoint; nothing is sent to the provider.

    依端點建立送法；不會送任何東西給模型商。

    Args:
        endpoint: the endpoint
            端點
        model: the model that listens to the audio
            聽音檔的模型

    Returns:
        the inline-data sender for a ``gemini-native`` endpoint; the ``input_audio`` sender for an
        ``openai-native`` endpoint; for an ``openai`` endpoint, the image-URL sender when ``audio_transport`` is
        ``image_url``, otherwise the ``input_audio`` sender
        ``gemini-native`` 端點是 inline data 的送法；``openai-native`` 端點是 ``input_audio`` 的送法；``openai``
        端點在 ``audio_transport`` 是 ``image_url`` 時是偽裝成圖片的送法，否則是 ``input_audio`` 的送法

    Raises:
        LLMServiceError: with kind ``CONFIG`` if the endpoint's type cannot take audio, or the sender cannot be
            built (a missing key, FFmpeg not installed)
            若這個端點的類型不能收音檔，或送法建不出來（金鑰沒設、沒裝 FFmpeg），類型為 ``CONFIG``
    """
    if endpoint.type == TYPE_GEMINI_NATIVE:
        return GeminiAudioSender(endpoint=endpoint, model=model)
    if endpoint.type == TYPE_OPENAI_NATIVE:
        # OpenAI 官方：送法固定是 input_audio；端點沒有網址，SDK 用官方的位址
        # OpenAI itself: always input_audio; the endpoint has no URL, so the SDK uses the official address.
        return OpenAIInputAudioSender(endpoint=endpoint, model=model)
    if endpoint.type == TYPE_OPENAI:
        if endpoint.audio_transport == AUDIO_TRANSPORT_IMAGE_URL:
            return OpenAIImageUrlAudioSender(endpoint=endpoint, model=model)
        if endpoint.audio_transport in (AUDIO_TRANSPORT_INPUT_AUDIO, None):
            return OpenAIInputAudioSender(endpoint=endpoint, model=model)
    raise LLMServiceError.of(
        FailureKind.CONFIG, f"LLM 端點 '{endpoint.id}'（{endpoint.type}）不能聽音檔。"
    )
