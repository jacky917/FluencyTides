"""Abstract intermediate layer for headless-CLI LLM providers (plan D3).

Headless CLI 型 LLM provider 的抽象中間層（計畫 D3）。

The fixed flow shared by every provider that "drives a local CLI through subprocess for structured generation"
(Claude Code's ``claude -p`` and Antigravity's ``agy``, the latter through stream-json stdin rather than
``-p``) lives here, organized as a template method:

- ``generate_structured_data``: the repair-retry loop with error feedback; transient failures (such as the
  service being unavailable) back off between attempts, and exhaustion is reported as "service unavailable"
  rather than "empty content"
- ``_invoke_cli``: ``asyncio.to_thread`` + ``subprocess.run``, UTF-8 decoding, timeout
- ``_validate_payload``: fence cleanup → ``json.loads`` → dict check → ``jsonschema`` re-validation
- CLI path / working directory / audit directory resolution, and writing audit records

The parts that truly differ between CLIs are hooks supplied by subclasses: the command line
(``_build_command``), the subprocess environment (``_build_env``), the stdin content (``_build_stdin``), and
envelope parsing with failure triage (``_extract_result``).

An implementation constraint that must not change (2026-08-27 plan D5): ``_invoke_cli`` must use
``asyncio.to_thread`` + synchronous ``subprocess.run``, never ``create_subprocess_exec``; the latter raises
``NotImplementedError`` under the Windows selector event loop (used by most scripts in this project).

所有「以 subprocess 驅動本機 CLI 做結構化生成」的 provider（Claude Code 的
``claude -p``、Antigravity 的 ``agy``——後者經 stream-json stdin，不用 ``-p``）
共用的固定流程都在這裡，以 template method 組織：

- ``generate_structured_data``：帶錯誤回饋的修復重試迴圈；暫時性失敗（服務端
  不可用之類）在兩次嘗試之間退避，耗盡時以「服務不可用」而非「空內容」回報
- ``_invoke_cli``：``asyncio.to_thread`` + ``subprocess.run``、UTF-8 解碼、超時
- ``_validate_payload``：fence 清理 → ``json.loads`` → dict 檢查 → ``jsonschema`` 複核
- CLI 路徑 / 工作目錄 / 審計目錄解析、審計落盤

CLI 之間真正不同的部分做成 hook，由子類提供：命令列（``_build_command``）、
subprocess 環境（``_build_env``）、stdin 內容（``_build_stdin``）、信封解析與
失敗分流（``_extract_result``）。

不可改的實作約束（2026-08-27 計畫 D5）：``_invoke_cli`` 必須用
``asyncio.to_thread`` + 同步 ``subprocess.run``，不可改 ``create_subprocess_exec``
——後者在 Windows 的 selector event loop（本專案多數腳本採用）下拋
``NotImplementedError``。
"""

import abc
import asyncio
import json
import logging
import os
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import ClassVar

import jsonschema

from app.errors import FailureKind, LLMRetryExhaustedError, LLMServiceError, LLMServiceUnavailableError
from app.providers.base import OMIT_EFFORT, BaseLLMClient, EffortArg
from app.providers.context import current_request
from app.endpoints import Endpoint
from app.providers.schema_utils import resolve_json_schema, strip_markdown_fences
from app.providers.result import LLMGenerateResult

logger = logging.getLogger(__name__)

# 服務的根目錄（app/ 的上一層），用於解析設定中的相對路徑
# The service root (the parent of app/), used to resolve relative paths from settings.
_SERVICE_DIR = Path(__file__).resolve().parents[2]


class _RetryableCliError(Exception):
    """A failure that a retry (including a repair with feedback) can rescue.

    代表可透過重試（含帶回饋修復）挽救的失敗。

    Attributes:
        feedback: the repair note appended to the prompt; ``None`` means resend as is
            附回 prompt 的修復說明；None 表示原樣重送
        transient: whether the failure is transient (service unavailable, CLI exiting midway), unrelated to the
            output content. When ``True``, back off before retrying, and on exhaustion do not report "empty
            content", which would make the generation scripts record an infrastructure fault as a content problem.
            是否為暫時性失敗（服務端不可用、CLI 中途結束），與輸出內容
            無關。為 True 時重試前先退避，且耗盡後不以「空內容」回報——那會讓
            生成腳本把基礎設施故障記成內容問題。
    """

    def __init__(
        self, message: str, feedback: str | None = None, *, transient: bool = False
    ) -> None:
        super().__init__(message)
        self.feedback = feedback
        self.transient = transient


@dataclass(frozen=True)
class CliRuntime:
    """Runtime parameters a subclass assembles from its own ``LLM_<PROVIDER>_*`` settings.

    子類從自己的 ``LLM_<PROVIDER>_*`` 設定組出的執行參數。

    Attributes:
        cli_path_setting: the configured binary path; an empty string means auto-probe
            設定的執行檔路徑；空字串＝自動探測
        workdir_setting: the configured working directory; an empty string means the default
            設定的工作目錄；空字串＝預設
        timeout_seconds: the timeout of a single call in seconds
            單次呼叫超時秒數
        audit_dir_setting: the audit directory; an empty string disables auditing
            審計目錄；空字串＝關閉
        effort_setting: the effort from the settings (used when there is no override)
            設定檔中的 effort（無覆寫時使用）
    """

    cli_path_setting: str
    workdir_setting: str
    timeout_seconds: float
    audit_dir_setting: str
    effort_setting: str


class HeadlessCliLLMClient(BaseLLMClient):
    """Abstract client that drives a headless CLI through subprocess.

    subprocess 驅動 headless CLI 的抽象客戶端。

    Attributes:
        BINARY_NAME: the executable name (without extension), used for the PATH probe
            執行檔名（不含副檔名），用於 PATH 探測
        DISPLAY_NAME: the human-readable name for error messages
            錯誤訊息用的人類可讀名稱
        SETTINGS_PREFIX: the provider's settings prefix (for error messages), for example ``LLM_CLAUDE_CODE``
            該 provider 的設定前綴（錯誤訊息用），例如 ``LLM_CLAUDE_CODE``
        VALID_EFFORTS: the effort allowlist this CLI accepts
            該 CLI 接受的 effort 白名單
        SCRUBBED_ENV_VARS: the variables always removed from the subprocess environment
            一律從 subprocess 環境剔除的變數
        INSTALL_HINT: the install guidance appended to the error message when probing fails
            探測失敗時附在錯誤訊息的安裝指引
        MAX_RETRIES: the total number of attempts (including the first)
            總嘗試次數（含第一次）
        TRANSIENT_BACKOFF_SECONDS: the seconds to wait after a transient failure before the next attempt, picked by
            the failure's ordinal (beyond the end, the last value)
            暫時性失敗後、下一次嘗試前的等待秒數，依
            第幾次失敗取值（超出取最後一個）
    """

    SUPPORTS_EFFORT: ClassVar[bool] = True

    BINARY_NAME: ClassVar[str] = ""
    DISPLAY_NAME: ClassVar[str] = "CLI"
    SETTINGS_PREFIX: ClassVar[str] = "LLM_CLI"
    VALID_EFFORTS: ClassVar[frozenset[str]] = frozenset()
    SCRUBBED_ENV_VARS: ClassVar[tuple[str, ...]] = ()
    INSTALL_HINT: ClassVar[str] = ""
    MAX_RETRIES: ClassVar[int] = 2
    TRANSIENT_BACKOFF_SECONDS: ClassVar[tuple[float, ...]] = (10.0, 30.0)

    # 經白名單驗證的 effort；None 僅出現在明確要求不傳（OMIT_EFFORT）時，
    # 此時命令列省略 --effort，由 CLI 用自己的預設
    _effort: str | None

    def __init__(
        self,
        *,
        model: str,
        effort: EffortArg = None,
        endpoint: Endpoint,
    ) -> None:
        """Validate effort and credentials, then resolve the CLI path and directories.

        驗證 effort 與憑證、解析 CLI 路徑與目錄。

        Check order: endpoint type → effort allowlist → credentials (subclass hook) → model name (base) → CLI path.
        This is not quite the same as before the hierarchy, when the CLI path was checked before the model name; the
        first error message shown differs only when "the model name is empty and the CLI cannot be found" both hold.
        The working directory is created if needed.

        檢查順序：端點類型 → effort 白名單 → 憑證（子類 hook）→ 模型名（基底）→ CLI 路徑。
        與層級化前不完全相同——層級化前 CLI 路徑在模型名之前檢查；只在「模型名
        為空且找不到 CLI」同時成立時，最先看到的錯誤訊息不同。必要時會建立工作目錄。

        Args:
            model: the model name
                模型名
            effort: the thinking depth; ``None`` uses the settings file, :data:`OMIT_EFFORT` sends none
                思考深度；None 沿用設定檔，``OMIT_EFFORT`` 不傳
            endpoint: the built-in CLI endpoint (affects only the label prefix)
                內建 CLI 端點（只影響標籤前綴）

        Raises:
            LLMServiceError: if the endpoint type mismatches, effort is not an allowlisted value, the credentials are
                invalid, the model name is empty, or the executable cannot be found
                若端點類型不符、effort 非白名單值、憑證不合格、模型名為空，或找不到執行檔
        """
        self._check_endpoint_type(endpoint)
        runtime = self._runtime()
        validated_effort = self._validate_effort(effort, runtime.effort_setting)
        self._check_credentials()
        super().__init__(model=model, effort=effort, endpoint=endpoint)
        self._effort = validated_effort
        self._cli_path = self._resolve_cli_path(runtime.cli_path_setting)
        self._workdir = self._resolve_workdir(runtime.workdir_setting)
        self._audit_dir = self._resolve_audit_dir(runtime.audit_dir_setting)

    # ------------------------------------------------------------------
    # 公開屬性（Public attributes）
    # ------------------------------------------------------------------

    @property
    def cli_path(self) -> str:
        """The resolved path of the executable.

        已解析的執行檔路徑。

        It is absolute unless ``*_CLI_PATH`` was configured as a relative path, which is returned as given.

        除非 ``*_CLI_PATH`` 設成相對路徑（此時原樣回傳），否則為絕對路徑。
        """
        return self._cli_path

    @classmethod
    def default_effort(cls) -> str | None:
        """Return the effort used when no override is given.

        回傳未帶覆寫時的 effort。

        It comes from the same ``CliRuntime`` that ``__init__`` validates, so there is one source and script-side
        labels cannot diverge. The raw setting is returned without validation or normalization.

        來源與 ``__init__`` 驗證的是同一個 ``CliRuntime``，只有一個來源，腳本端的標籤因此不會分歧。
        回傳原始設定值，不驗證也不正規化。

        Returns:
            the effort from the settings
            設定檔中的 effort
        """
        return cls._runtime().effort_setting

    # ------------------------------------------------------------------
    # 子類 hook（Subclass hooks）
    # ------------------------------------------------------------------

    @classmethod
    @abc.abstractmethod
    def _runtime(cls) -> CliRuntime:
        """Assemble the runtime parameters from the provider's own ``LLM_<PROVIDER>_*`` settings.

        從該 provider 自己的 ``LLM_<PROVIDER>_*`` 設定組出執行參數。

        This is the only way the base obtains provider-specific settings.

        這是基底唯一取得 provider 專屬設定的途徑。
        """

    @abc.abstractmethod
    def _build_command(self, system_prompt: str, schema_text: str) -> list[str]:
        """Assemble the CLI command-line arguments.

        組裝 CLI 命令列參數。
        """

    @abc.abstractmethod
    def _extract_result(self, stdout_text: str, stderr_text: str) -> str:
        """Extract the raw text of the model's answer from the CLI output, and triage the failure forms.

        從 CLI 輸出取出模型回答的原始文字，並分流失敗形態。

        Raises:
            LLMServiceError: on a fatal failure that must not be retried (authentication, settings, quota)
                不可重試的致命失敗（認證、設定、額度）
            _RetryableCliError: on a retryable failure
                可重試的失敗
        """

    def _check_credentials(self) -> None:
        """Check the credential format at construction time; no check by default.

        建構期的憑證格式檢查；預設不檢查。

        Runs after the effort allowlist and before the model name / CLI path probes.

        在 effort 白名單之後、模型名與 CLI 路徑探測之前執行。

        Raises:
            LLMServiceError: if the subclass judges the credentials invalid
                子類判定憑證不合格時
        """

    def _build_env(self) -> dict[str, str]:
        """Copy the current environment and remove ``SCRUBBED_ENV_VARS``.

        複製當前環境並剔除 ``SCRUBBED_ENV_VARS``。
        """
        env = os.environ.copy()
        for name in self.SCRUBBED_ENV_VARS:
            env.pop(name, None)
        return env

    def _build_stdin(self, system_prompt: str, user_prompt: str) -> str:
        """Compose the content sent through stdin; by default only the user prompt.

        組出經 stdin 送入的內容；預設只送 user prompt。

        The system prompt travels as a flag by default. CLIs without a system-prompt flag override this to fold
        both together.

        系統提示預設以旗標傳遞；沒有系統提示旗標的 CLI 覆寫此方法，把兩者合併。
        """
        return user_prompt

    def _extra_cli_candidates(self) -> list[Path]:
        """Return extra candidate paths tried after the PATH probe fails (none by default).

        PATH 探測失敗後的額外候選路徑（預設無）。
        """
        return []

    # ------------------------------------------------------------------
    # 初始化輔助（Initialization helpers）
    # ------------------------------------------------------------------

    def _validate_effort(self, override: EffortArg, setting_value: str) -> str | None:
        """Validate effort against the allowlist, always intercepting it before it is sent.

        以白名單驗證 effort，一律在送出前攔截。

        When ``override`` is :data:`OMIT_EFFORT`, return ``None`` (the command line omits ``--effort``).

        ``override`` 為 ``OMIT_EFFORT`` 時回 None（命令列省略 ``--effort``）。

        In practice claude silently falls back to the default effort on an invalid value without reporting an error;
        agy's behavior is unverified and is intercepted up front as well. The error message keeps claude's
        pre-hierarchy wording (plan D10: messages of existing raise points stay unchanged), in which the sentence
        "the CLI silently falls back" is an unverified assumption for agy.

        claude 實測對非法值會靜默回退到預設力度而不報錯；agy 的行為未驗證，
        同樣前置攔截。錯誤訊息沿用層級化前 claude 的原文（計畫 D10：既有拋錯點
        的訊息不變），其中「CLI 會靜默回退」一句對 agy 屬未驗證的推定。

        Returns:
            the validated effort, stripped and lowercased; ``None`` for ``OMIT_EFFORT``
            驗證後的 effort（去空白、小寫）；``OMIT_EFFORT`` 時為 None

        Raises:
            LLMServiceError: if the value is not in ``VALID_EFFORTS``
                若值不在 ``VALID_EFFORTS`` 內
        """
        if override is OMIT_EFFORT:
            return None
        source = override if override is not None else setting_value
        origin = "effort 覆寫參數" if override is not None else f"{self.SETTINGS_PREFIX}_EFFORT"
        value = (source or "").strip().lower()
        if value not in self.VALID_EFFORTS:
            raise LLMServiceError.of(
                FailureKind.CONFIG,
                f"{origin} 值 '{source}' 無效。"
                f"可用值：{', '.join(sorted(self.VALID_EFFORTS))}。"
                "（注意：CLI 對非法值會靜默回退到預設力度而不報錯，"
                "故必須在此攔截。）"
            )
        return value

    def _default_cli_candidates(self) -> list[Path]:
        """Return the standard native-install path, a single candidate per platform.

        原生安裝的標準路徑，依平台只回一個候選。

        Windows accepts only ``.exe``: the pre-hierarchy probe order is ``~/.local/bin/<name>.exe`` → PATH, and no
        extension-less candidate may be inserted before PATH (it would pick up a leftover shim).

        Windows 只認 ``.exe``：層級化前的探測順序是 ``~/.local/bin/<name>.exe``
        → PATH，不可在 PATH 之前多插一個無副檔名的候選（會撿到殘留的 shim）。
        """
        local_bin = Path.home() / ".local" / "bin"
        binary = f"{self.BINARY_NAME}.exe" if os.name == "nt" else self.BINARY_NAME
        return [local_bin / binary]

    def _resolve_cli_path(self, configured: str) -> str:
        """Probe for the executable in order: setting → native install path → PATH → subclass extra candidates.

        依序探測執行檔：設定值 → 原生安裝路徑 → PATH → 子類額外候選。

        A non-empty setting is used as is and must point to an existing file; no fallback probing happens then.

        設定值非空時原樣使用，且必須指向存在的檔案；此時不再往下探測。

        Raises:
            LLMServiceError: if the configured file does not exist, or every probe fails
                若設定的檔案不存在，或全部探測失敗
        """
        configured = (configured or "").strip()
        if configured:
            if not Path(configured).is_file():
                raise LLMServiceError.of(
                    FailureKind.CONFIG,
                    f"{self.SETTINGS_PREFIX}_CLI_PATH 指向的檔案不存在: {configured}"
                )
            return configured

        for candidate in self._default_cli_candidates():
            if candidate.is_file():
                return str(candidate)

        on_path = shutil.which(self.BINARY_NAME)
        if on_path:
            return on_path

        for candidate in self._extra_cli_candidates():
            if candidate.is_file():
                return str(candidate)

        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"找不到 {self.BINARY_NAME} 執行檔。{self.INSTALL_HINT}",
        )

    def _resolve_workdir(self, configured: str) -> str:
        """Return (creating it if needed) the dedicated empty directory the CLI runs in.

        取得（必要時建立）CLI 執行用的專用空目錄。

        Using an empty directory as cwd makes sure no project context is loaded by accident. A relative path is
        resolved against the service root.

        以空目錄作為 cwd，確保不會意外載入專案脈絡。相對路徑以服務的根目錄為基準。
        """
        configured = (configured or "").strip()
        default_name = f".{self.PROVIDER_NAME.replace('-', '_')}_workdir"
        workdir = Path(configured) if configured else _SERVICE_DIR / default_name
        if not workdir.is_absolute():
            workdir = _SERVICE_DIR / workdir
        workdir.mkdir(parents=True, exist_ok=True)
        return str(workdir)

    @staticmethod
    def _resolve_audit_dir(configured: str) -> Path | None:
        """Return the audit directory; an empty setting means auditing is disabled.

        取得審計目錄；設定為空字串時代表關閉審計。

        A relative path is resolved against the service root; the directory is not created here.

        相對路徑以服務的根目錄為基準；此處不建立目錄。
        """
        configured = (configured or "").strip()
        if not configured:
            return None
        audit_dir = Path(configured)
        if not audit_dir.is_absolute():
            audit_dir = _SERVICE_DIR / audit_dir
        return audit_dir

    # ------------------------------------------------------------------
    # 公開介面（Public API）—— template method
    # ------------------------------------------------------------------

    async def generate_structured_data(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, object],
        *,
        cache_system_prompt: bool = False,
    ) -> LLMGenerateResult:
        """Invoke the CLI and obtain JSON data that conforms to ``response_schema``.

        呼叫 CLI 並取得符合 ``response_schema`` 的 JSON 資料。

        Three lines of defence: the CLI's own schema enforcement, this method's ``jsonschema`` re-validation, and
        the caller's handler validating business semantics with a Pydantic model. When validation fails, the reason
        is appended to the prompt for a repair retry.

        三道防線：CLI 自身的 schema 強制、本方法以 ``jsonschema`` 複核、
        呼叫端 handler 再以 Pydantic 模型驗證業務語義。驗證失敗時把原因附回
        prompt 做修復重試。

        Args:
            system_prompt: the system prompt
                系統提示
            user_prompt: the user input
                使用者輸入
            response_schema: the JSON Schema definition dict
                JSON Schema 定義字典
            cache_system_prompt: ignored; this provider has no explicit prompt caching
                不理會；這個模型商沒有明確的提示快取

        Returns:
            an ``LLMGenerateResult`` instance
            ``LLMGenerateResult`` 實例

        Raises:
            LLMRetryExhaustedError: if no compliant JSON is obtained after every attempt (the last one being a
                content problem)
                若所有嘗試後仍無合規 JSON（最後一次為內容問題）
            LLMServiceError: on a fatal failure or a timeout
                致命失敗或超時
            LLMServiceUnavailableError: if the last attempt is still a transient failure (service unavailable)
                若最後一次仍是暫時性失敗（服務不可用）
        """
        logger.info(
            "LLM 結構化生成請求 -> model: %s, user_prompt 長度: %d 字元",
            self.model_label,
            len(user_prompt),
        )

        # CLI 普遍不支援 $defs/$ref，送出前必須展平
        resolved_schema = resolve_json_schema(response_schema)
        schema_text = json.dumps(resolved_schema, ensure_ascii=False)

        current_prompt = user_prompt
        last_message = ""
        last_transient = False

        for attempt in range(1, self.MAX_RETRIES + 1):
            stdin_text = self._build_stdin(system_prompt, current_prompt)
            stdout_text, stderr_text = await self._invoke_cli(
                system_prompt, stdin_text, schema_text
            )

            try:
                raw_content = self._extract_result(stdout_text, stderr_text)
                parsed_data = self._validate_payload(raw_content, resolved_schema)
            except _RetryableCliError as retryable:
                last_message = str(retryable)
                last_transient = retryable.transient
                # 暫時性失敗與內容問題分開措辭：日後 grep log 統計時不混在一起
                logger.warning(
                    "%s %s (第 %d/%d 次): %s",
                    self.DISPLAY_NAME,
                    "暫時性失敗" if retryable.transient else "結構化輸出未通過驗證",
                    attempt,
                    self.MAX_RETRIES,
                    last_message,
                )
                if attempt < self.MAX_RETRIES and retryable.feedback:
                    # 帶錯誤回饋的修復重試：把驗證失敗原因附回 prompt
                    current_prompt = (
                        f"{user_prompt}\n\n"
                        f"【上次輸出未通過驗證】\n{retryable.feedback}\n"
                        "請修正後重新輸出完整且合規的 JSON。"
                    )
                backoff = self.TRANSIENT_BACKOFF_SECONDS
                if attempt < self.MAX_RETRIES and retryable.transient and backoff:
                    delay = backoff[min(attempt, len(backoff)) - 1]
                    logger.info("%s 暫時性失敗，%s 秒後重試。", self.DISPLAY_NAME, delay)
                    await self._sleep(delay)
                continue

            logger.info(
                "LLM 結構化輸出成功 -> 第 %d 次嘗試, 回傳 %d 個欄位",
                attempt,
                len(parsed_data),
            )
            self._write_audit(system_prompt, current_prompt, raw_content, attempt)
            return LLMGenerateResult(
                raw_content=raw_content,
                parsed_data=parsed_data,
                model_name=self.model_label,
                attempt_count=attempt,
            )

        if last_transient:
            # 刻意不含「仍回傳空內容」：那是內容問題的跳句識別字串，基礎設施故障
            # 不該被記成內容失敗
            raise LLMServiceUnavailableError(
                f"{self.DISPLAY_NAME} 服務在 {self.MAX_RETRIES} 次嘗試後仍不可用。"
                f"最後一次原因: {last_message}"
            )
        # 訊息刻意包含分級表識別字串：生成腳本據此走「記錄失敗並跳過此句」路徑
        raise LLMRetryExhaustedError(
            f"LLM API 在所有重試後仍回傳空內容（{self.DISPLAY_NAME}）。最後一次原因: {last_message}"
        )

    # ------------------------------------------------------------------
    # 內部實作（Internals）
    # ------------------------------------------------------------------

    async def _sleep(self, seconds: float) -> None:
        """Wait between transient failures.

        暫時性失敗之間的等待。

        It is a separate method so tests can replace it locally without patching asyncio globally.

        獨立成方法讓測試能局部替換，不必全域竄改 asyncio。
        """
        await asyncio.sleep(seconds)

    async def _invoke_cli(
        self, system_prompt: str, stdin_text: str, schema_text: str
    ) -> tuple[str, str]:
        """Actually run the CLI and return its stdout / stderr.

        實際執行 CLI 並取回 stdout / stderr。

        Returns:
            ``(stdout, stderr)``, decoded as UTF-8 with invalid bytes replaced
            ``(stdout, stderr)``，以 UTF-8 解碼，無效位元組以替代字元取代

        Raises:
            LLMServiceError: if execution times out or the process cannot be started
                執行超時或無法啟動進程時
        """
        command = self._build_command(system_prompt, schema_text)
        # 每次呼叫才讀設定（不在建構時快取）：測試或執行期改了 settings，下一次呼叫即生效
        # （與層級化前一致）
        timeout = self._runtime().timeout_seconds

        def _run() -> subprocess.CompletedProcess[bytes]:
            return subprocess.run(
                command,
                input=stdin_text.encode("utf-8"),
                capture_output=True,
                cwd=self._workdir,
                env=self._build_env(),
                timeout=timeout,
            )

        try:
            completed = await asyncio.to_thread(_run)
        except subprocess.TimeoutExpired as timeout_error:
            logger.error("%s 執行超時（%s 秒）。", self.DISPLAY_NAME, timeout)
            raise LLMServiceError.of(
                FailureKind.TIMEOUT,
                f"{self.DISPLAY_NAME} 執行超時（{timeout} 秒）。"
            ) from timeout_error
        except OSError as os_error:
            logger.error("無法啟動 %s: %s", self.DISPLAY_NAME, os_error)
            raise LLMServiceError.of(
                FailureKind.CONFIG,
                f"無法啟動 {self.DISPLAY_NAME} ({self._cli_path}): {os_error}"
            ) from os_error

        # 一律顯式以 UTF-8 解碼，不依賴系統編碼（Windows cp950 會產生亂碼）
        return (
            completed.stdout.decode("utf-8", errors="replace"),
            completed.stderr.decode("utf-8", errors="replace"),
        )

    @staticmethod
    def _validate_payload(
        raw_content: str, resolved_schema: dict[str, object]
    ) -> dict[str, object]:
        """Validate the raw output: fence cleanup → ``json.loads`` → dict check → ``jsonschema`` re-validation.

        fence 清理 → ``json.loads`` → dict 檢查 → ``jsonschema`` 複核。

        Returns:
            the parsed JSON object
            解析後的 JSON 物件

        Raises:
            _RetryableCliError: if any step fails (with repair feedback)
                任一步驟失敗（附修復回饋）
        """
        cleaned = strip_markdown_fences(raw_content)

        try:
            parsed_data = json.loads(cleaned)
        except json.JSONDecodeError as decode_error:
            raise _RetryableCliError(
                f"輸出非有效 JSON: {decode_error}",
                feedback=f"輸出不是有效的 JSON：{decode_error}",
            ) from decode_error

        if not isinstance(parsed_data, dict):
            raise _RetryableCliError(
                "輸出的 JSON 頂層不是物件。",
                feedback="輸出的 JSON 頂層必須是物件（object）。",
            )

        try:
            jsonschema.validate(instance=parsed_data, schema=resolved_schema)
        except jsonschema.ValidationError as validation_error:
            location = "/".join(str(part) for part in validation_error.absolute_path) or "(root)"
            raise _RetryableCliError(
                f"輸出未通過 schema 複核於 {location}: {validation_error.message}",
                feedback=f"欄位 `{location}` 不符 schema：{validation_error.message}",
            ) from validation_error

        return parsed_data

    def _write_audit(
        self, system_prompt: str, user_prompt: str, raw_content: str, attempt: int
    ) -> None:
        """Write this call's prompt and output to the audit directory; a failure only logs a warning.

        將本次呼叫的 prompt 與輸出寫入審計目錄；失敗只記警告。

        Audit failures never interrupt generation. Nothing is written when auditing is disabled, or when the
        request being served belongs to an application whose key turns auditing off. ``meta.json`` also names the
        request (its ID, the application, the caller's metadata) when there is one.

        審計失敗不會中斷生成。審計關閉時不寫入任何東西；正在處理的請求所屬的應用關掉了審計時也不寫。有請求時，
        ``meta.json`` 另外記下它是哪個請求（ID、應用、呼叫端給的 metadata）。
        """
        if self._audit_dir is None:
            return
        request = current_request()
        if request is not None and not request.audit:
            return

        try:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            call_dir = self._audit_dir / f"{stamp}_{uuid.uuid4().hex[:8]}"
            call_dir.mkdir(parents=True, exist_ok=True)

            (call_dir / "prompt.md").write_text(
                f"# System Prompt\n\n{system_prompt}\n\n# User Prompt\n\n{user_prompt}\n",
                encoding="utf-8",
            )
            (call_dir / "answer.json").write_text(raw_content, encoding="utf-8")
            meta: dict[str, object] = {
                # 這六個欄位與 FluencyTides 後端的審計紀錄相同；請求的資訊只往後加，不動既有欄位
                # The first six fields match the backend's audit records; request details are only appended.
                "model": self._model_name,
                "effort": self._effort,
                "model_label": self.model_label,
                "attempt_count": attempt,
                "cli_path": self._cli_path,
                "timestamp": stamp,
            }
            if request is not None:
                meta["request_id"] = request.request_id
                meta["app"] = request.app
                meta["metadata"] = dict(request.metadata)
            (call_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as audit_error:  # noqa: BLE001 - 審計失敗不得中斷生成
            logger.warning("寫入 LLM 審計紀錄失敗（不影響生成）: %s", audit_error)
