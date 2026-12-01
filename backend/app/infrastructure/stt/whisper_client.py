"""Self-hosted Whisper (Speaches / faster-whisper) transcription client.

自架 Whisper (Speaches / faster-whisper) 轉錄客戶端。

Calls the LAN-hosted Speaches service through the OpenAI-compatible
/v1/audio/transcriptions endpoint to turn Telegram voice messages
(.ogg) into plain-text transcripts.

透過 OpenAI 相容的 /v1/audio/transcriptions 端點呼叫區網內的
Speaches 服務，將 Telegram 語音 (.ogg) 轉為純文字逐字稿。

Design decisions:
- The language parameter must be passed explicitly: testing showed that
  auto-detection misidentifies languages (Japanese detected as Korean at
  0.29 confidence), so this class owns the locale → ISO 639-1 mapping
  (§2.4).
- Server, key and model are passed in by the caller (the ``stt``
  capability route, see ``audio_evaluator/factory.py``); when a setting
  changes, the factory builds a new client.
- No automatic model download: a 3-5 minute download on the production
  path would blow the Telegram handler timeout; a missing model is a 404
  from the server, raised as STTServiceError (``STT_CONFIG``) whose message
  says how to install it by hand.

設計決策：
- 語言參數必須明確傳入：實測顯示自動偵測會誤判（日文被判為韓文、
  信心度 0.29），故由本類負責 locale → ISO 639-1 映射（§2.4）。
- 伺服器、金鑰與模型由呼叫端傳入（能力路由的 ``stt``，見
  ``audio_evaluator/factory.py``）；設定變更時由工廠建立新的客戶端。
- 不做模型自動下載：生產路徑上 3-5 分鐘的下載會撞爆 TG handler
  超時；模型缺失時伺服器回 404，包成 STTServiceError（``STT_CONFIG``），訊息說明怎麼手動安裝。
"""

import logging

from openai import AsyncOpenAI

from app.core.exceptions import FailureKind, STTServiceError
from app.infrastructure.llm.openai_errors import classify_openai
from app.infrastructure.outbound import Failure, RetryPolicy, Target, call, default_message

logger = logging.getLogger(__name__)

# 單次 STT 請求的上限秒數（區網服務較快，取 60s；各 LLM evaluator 慣例為 90s）。含重試的總時限見 _STT_POLICY
# The limit of one STT request (the LAN service is fast; evaluators use 90s). _STT_POLICY holds the deadline
# for all attempts together.
_STT_TIMEOUT_SECONDS = 60.0

# 一次轉錄請求：共 2 次嘗試、單次 60 秒、總共 90 秒（outbound_requests_unify 計畫書 §4.9）
# One transcription request: 2 attempts, 60 seconds each, 90 seconds in all.
_STT_POLICY = RetryPolicy(attempts=2, base_delay=0.5, attempt_timeout=_STT_TIMEOUT_SECONDS, deadline=90.0)


class WhisperClient:
    """An async transcription client for the self-hosted Speaches (faster-whisper) service.

    自架 Speaches (faster-whisper) 的非同步轉錄客戶端。

    Attributes:
        _client: the OpenAI-compatible async client instance
            OpenAI 相容的非同步客戶端實例
        _server_url: the Speaches server URL
            Speaches 服務網址
        _model_name: the Whisper model name
            Whisper 模型名
    """

    def __init__(self, *, server_url: str | None, model: str, api_key: str = "no-key") -> None:
        """Initialize the WhisperClient.

        初始化 WhisperClient。

        Args:
            server_url: the Speaches server URL (``STT_SERVER_URL``)
                Speaches 服務網址（``STT_SERVER_URL``）
            model: the Whisper model name (the ``stt`` capability)
                Whisper 模型名（能力路由的 ``stt``）
            api_key: the service key (``STT_API_KEY``; self-hosted services usually do not check it);
                an empty value is replaced with ``"no-key"``
                服務的金鑰（``STT_API_KEY``，自架服務通常不檢查）；空值會換成 ``"no-key"``

        Raises:
            STTServiceError: if the server URL or the model is not set
                若服務網址或模型未設定
        """
        if not server_url:
            raise STTServiceError.of(
                FailureKind.CONFIG,
                "STT_SERVER_URL 未設定，無法初始化 WhisperClient。"
            )
        if not model:
            raise STTServiceError.of(
                FailureKind.CONFIG, "Whisper 模型未設定（STT_MODEL_NAME），無法初始化 WhisperClient。"
            )
        # SDK 自己的重試關掉：只有共用呼叫層可以重試
        # The SDK does not retry by itself here: only the shared call layer retries.
        self._client = AsyncOpenAI(api_key=api_key or "no-key", base_url=server_url, max_retries=0)
        self._server_url = server_url
        self._model_name = model
        logger.info("WhisperClient 初始化完成: %s（%s）", server_url, model)

    @property
    def model_name(self) -> str:
        """The Whisper model name.

        Whisper 模型名。
        """
        return self._model_name

    def _describe_failure(self, failure: Failure, attempts_made: int) -> str:
        """Word a failed transcription request, adding what to check for the kinds a person can fix.

        把失敗的轉錄請求寫成訊息；使用者能處理的類型附上該檢查什麼。

        Args:
            failure: the final failure
                最後一次失敗
            attempts_made: how many attempts were made
                一共試了幾次

        Returns:
            the error message
            錯誤訊息
        """
        message = default_message("STT 服務", failure, attempts_made)
        if failure.kind in (FailureKind.UNREACHABLE, FailureKind.TIMEOUT):
            return f"{message}。請確認 Speaches 服務狀態（{self._server_url}）。"
        if failure.kind is FailureKind.CONFIG:
            if failure.status == 404:
                # 模型沒裝時服務回 404；不做自動下載（見模組說明），所以告訴使用者怎麼手動安裝
                # A missing model is a 404; there is no automatic download, so say how to install it by hand.
                return (
                    f"{message}。請確認模型 '{self._model_name}' 已安裝"
                    f"（POST {self._server_url}/models/{self._model_name}）。"
                )
            # 金鑰、權限、網址：和模型有沒有裝無關
            # A key, a permission or the URL: nothing to do with whether the model is installed.
            return f"{message}。請檢查 STT_SERVER_URL 與 STT 的金鑰設定。"
        return message

    @staticmethod
    def to_whisper_language(target_language: str | None) -> str | None:
        """Map a BCP-47 locale to Whisper's ISO 639-1 language code.

        將 BCP-47 locale 映射為 Whisper 的 ISO 639-1 語言代碼。

        The locale is lowercased and the part before the first ``-`` is used.

        locale 轉成小寫後取第一個 ``-`` 之前的部分。

        Args:
            target_language: the card's target-language locale (for example ``'ja-JP'``);
                ``'other'``, an empty string or ``None`` means unspecified
                卡片的目標語言 locale（如 ``'ja-JP'``）；``'other'``、空字串或 ``None`` 代表不指定

        Returns:
            the ISO 639-1 code (for example ``'ja'``); ``None`` when it cannot be decided (Whisper
            then auto-detects)
            ISO 639-1 代碼（如 ``'ja'``）；無法判定時回傳 ``None``（Whisper 將自動偵測）
        """
        if not target_language:
            return None
        lang = target_language.strip().lower()
        if not lang or lang == "other":
            return None
        return lang.split("-")[0]

    async def transcribe(
        self,
        audio_data: bytes,
        audio_filename: str,
        target_language: str | None = None,
    ) -> str:
        """Transcribe an audio file into a plain-text transcript.

        將音檔轉錄為純文字逐字稿。

        The call times out after 60 seconds.

        呼叫 60 秒逾時。

        Args:
            audio_data: the raw audio bytes (.ogg and so on)
                音檔原始二進位資料（.ogg 等）
            audio_filename: the audio file name (lets the server infer the format)
                音檔檔名（供服務端判斷格式）
            target_language: the target-language locale, mapped to ISO 639-1 before sending; falls
                back to auto-detection for ``None``/``'other'``
                目標語言 locale，將映射為 ISO 639-1 傳入；``None``/``'other'`` 時回退自動偵測

        Returns:
            the transcribed text; an empty string when the service returns no text
            轉錄出的逐字稿文字；服務沒有回傳文字時為空字串

        Raises:
            STTServiceError: if the connection fails, the call times out, or the service returns an
                error
                若連線失敗、逾時或服務回傳錯誤
        """
        language = self.to_whisper_language(target_language)
        model_name = self._model_name

        kwargs: dict[str, object] = {
            "model": model_name,
            "file": (audio_filename, audio_data),
            "response_format": "json",
        }
        if language:
            kwargs["language"] = language

        transcript = await call(
            lambda: self._client.audio.transcriptions.create(**kwargs),  # type: ignore[arg-type]
            target=Target(error=STTServiceError, label="STT 服務", describe=self._describe_failure),
            action=f"audio.transcriptions model={model_name}",
            classify=classify_openai,
            policy=_STT_POLICY,
        )

        text = getattr(transcript, "text", "") or ""
        logger.info(
            "STT 轉錄完成 (lang=%s, model=%s, %d chars)",
            language or "auto", model_name, len(text),
        )
        return text
