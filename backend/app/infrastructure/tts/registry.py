"""Finding the engine modules, building the enabled engines and merging their voices.

找出引擎模組、建立啟用的引擎，並合併它們的角色。

Configuration (plan §4.1):

- ``TTS_ENGINES__<ID>__<FIELD>``: one group per engine. The ID is case-insensitive and becomes lowercase. ``TYPE``
  defaults to the ID, so ``TTS_ENGINES__VOICEPEAK__BASE_URL=…`` uses ``engines/voicepeak.py``.
- ``TTS_DEFAULT_VOICES__<LANG>=<engine ID>:<voice ID>``: the voice listed first for a language.

A group whose type has no module, whose module fails to import, or whose settings do not validate is not enabled; the
reason is logged once and reported by :meth:`TTSRegistry.statuses`, and every other engine keeps working.

設定方式（計畫書 §4.1）：

- ``TTS_ENGINES__<ID>__<欄位>``：每個引擎一組。ID 不分大小寫，會轉成小寫。``TYPE`` 預設等於 ID，所以
  ``TTS_ENGINES__VOICEPEAK__BASE_URL=…`` 會用 ``engines/voicepeak.py``。
- ``TTS_DEFAULT_VOICES__<語言>=<引擎 ID>:<角色 ID>``：某個語言排在第一個的角色。

類型找不到模組、模組 import 失敗，或設定驗證不過的那一組不會啟用；原因記一次 log，並由
``TTSRegistry.statuses`` 回報，其他引擎照常運作。
"""

import asyncio
import importlib
import logging
import pkgutil
import re
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.core.config import settings
from app.infrastructure.tts import engines as engines_package
from app.infrastructure.tts.base import EngineSettings, TTSEngine, TTSVoice
from app.infrastructure.tts.errors import TTSEngineError

logger = logging.getLogger(__name__)

_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


@dataclass(frozen=True)
class EngineStatus:
    """Whether one configured engine is in use, and why not.

    一組設定好的引擎有沒有在用，沒有的話為什麼。

    Attributes:
        engine_id: the ID in ``TTS_ENGINES`` (lowercase)
            在 ``TTS_ENGINES`` 裡的 ID（小寫）
        engine_type: the engine type (module name)
            引擎類型（模組名）
        available: whether the engine was built
            引擎是否建立成功
        reason: why it is not available; blank when it is
            不可用的原因；可用時是空字串
    """

    engine_id: str
    engine_type: str
    available: bool
    reason: str = ""


def discover_engine_types() -> tuple[dict[str, type[TTSEngine]], dict[str, str]]:
    """Import every module under ``engines/`` and collect its ``ENGINE`` class.

    import ``engines/`` 底下的每個模組，收集它的 ``ENGINE`` 類別。

    Returns:
        the engine classes by type, and the reason for each module that could not be used
        依類型排列的引擎類別，以及每個不能用的模組的原因
    """
    found: dict[str, type[TTSEngine]] = {}
    broken: dict[str, str] = {}
    for module_info in pkgutil.iter_modules(engines_package.__path__):
        name = module_info.name
        if name.startswith("_"):
            continue
        try:
            module = importlib.import_module(f"{engines_package.__name__}.{name}")
        except Exception as error:
            logger.exception("TTS 引擎模組 %s 載入失敗", name)
            broken[name] = f"模組載入失敗：{type(error).__name__}: {error}"
            continue
        engine = getattr(module, "ENGINE", None)
        if not (isinstance(engine, type) and issubclass(engine, TTSEngine)):
            logger.error("TTS 引擎模組 %s 沒有定義 ENGINE（TTSEngine 的子類別）", name)
            broken[name] = "模組沒有定義 ENGINE（TTSEngine 的子類別）"
            continue
        found[name] = engine
    return found, broken


def _as_dict(raw: Any, setting: str) -> dict[str, Any]:
    """Return a nested setting as a dict, or an empty one (with a WARNING) when it was set directly.

    把巢狀設定當字典回傳；被直接設值時記 WARNING 並回傳空字典。
    """
    if isinstance(raw, dict):
        return raw
    if raw not in (None, "", {}):
        logger.warning("%s 不應直接設值（目前為 %r），請改用 %s__<ID>__<欄位>；整組被忽略", setting, str(raw)[:40], setting)
    return {}


class TTSRegistry:
    """The enabled engines and the merged voice catalog.

    啟用的引擎與合併後的角色目錄。

    Building it sends no request; voices are fetched on demand.

    建立時不送出任何請求；角色在需要時才取。
    """

    def __init__(
        self,
        raw_engines: Any,
        raw_default_voices: Any,
        *,
        engine_types: dict[str, type[TTSEngine]] | None = None,
        broken_types: dict[str, str] | None = None,
        engine_kwargs: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """Build the engines from raw settings.

        依原始設定建立引擎。

        Args:
            raw_engines: the value of ``TTS_ENGINES``
                ``TTS_ENGINES`` 的值
            raw_default_voices: the value of ``TTS_DEFAULT_VOICES``
                ``TTS_DEFAULT_VOICES`` 的值
            engine_types: the engine classes by type; ``None`` means discover ``engines/``
                依類型排列的引擎類別；``None`` 代表掃 ``engines/``
            broken_types: types whose module could not be used, with the reason (used with ``engine_types``)
                模組不能用的類型與原因（和 ``engine_types`` 一起用）
            engine_kwargs: extra keyword arguments for an engine's constructor, by engine ID (tests)
                依引擎 ID 給建構子的額外關鍵字參數（測試用）
        """
        if engine_types is None:
            engine_types, broken_types = discover_engine_types()
        broken_types = broken_types or {}
        engine_kwargs = engine_kwargs or {}
        self._engines: dict[str, TTSEngine] = {}
        self._statuses: list[EngineStatus] = []
        for raw_id, raw_group in _as_dict(raw_engines, "TTS_ENGINES").items():
            engine_id = str(raw_id).strip().lower()
            status = self._build(engine_id, raw_group, engine_types, broken_types, engine_kwargs.get(engine_id, {}))
            self._statuses.append(status)
            if not status.available:
                logger.error("TTS 引擎 %s（%s）未啟用：%s", engine_id, status.engine_type, status.reason)
        self._default_voices = {
            str(lang).strip().upper(): str(value).strip()
            for lang, value in _as_dict(raw_default_voices, "TTS_DEFAULT_VOICES").items()
        }

    def _build(
        self,
        engine_id: str,
        raw_group: Any,
        engine_types: dict[str, type[TTSEngine]],
        broken_types: dict[str, str],
        kwargs: dict[str, Any],
    ) -> EngineStatus:
        """Validate one group of settings and build its engine.

        驗證一組設定並建立它的引擎。
        """
        if not _ID_PATTERN.match(engine_id):
            return EngineStatus(engine_id, "", False, "ID 只能用英文小寫字母開頭，接英數、底線或連字號（最多 32 字）")
        if not isinstance(raw_group, dict):
            return EngineStatus(engine_id, "", False, f"要寫成 TTS_ENGINES__{engine_id.upper()}__<欄位>")
        fields = {str(key).strip().upper(): value for key, value in raw_group.items()}
        engine_type = str(fields.get("TYPE") or engine_id).strip().lower()
        if engine_type in broken_types:
            return EngineStatus(engine_id, engine_type, False, broken_types[engine_type])
        engine_class = engine_types.get(engine_type)
        if engine_class is None:
            known = ", ".join(sorted(engine_types)) or "（沒有）"
            return EngineStatus(engine_id, engine_type, False, f"沒有 {engine_type} 這種引擎（可用的：{known}）")
        try:
            engine_settings: EngineSettings = engine_class.SETTINGS.model_validate(fields)
        except ValidationError as error:
            problems = "；".join(
                f"{'.'.join(str(part) for part in item['loc']) or '設定'}：{item['msg']}" for item in error.errors()
            )
            return EngineStatus(engine_id, engine_type, False, f"設定有誤：{problems}")
        if not engine_settings.ENABLED:
            return EngineStatus(engine_id, engine_type, False, "ENABLED=false，已停用")
        self._engines[engine_id] = engine_class(engine_id, engine_settings, **kwargs)
        return EngineStatus(engine_id, engine_type, True)

    @property
    def statuses(self) -> list[EngineStatus]:
        """Every configured engine and whether it is in use.

        每組設定好的引擎，以及它有沒有在用。
        """
        return list(self._statuses)

    def engine(self, engine_id: str) -> TTSEngine | None:
        """Return the enabled engine with this ID, or ``None``.

        回傳這個 ID 的啟用引擎；沒有就回傳 ``None``。

        Args:
            engine_id: the ID (any case)
                引擎 ID（大小寫不拘）

        Returns:
            the engine, or ``None`` when there is no enabled engine with this ID
            引擎；沒有這個 ID 的啟用引擎時為 ``None``
        """
        return self._engines.get(engine_id.strip().lower())

    def languages(self) -> frozenset[str]:
        """Return the languages at least one enabled engine may read.

        回傳至少有一個啟用引擎能念的語言。
        """
        return frozenset().union(*(engine.languages for engine in self._engines.values()))

    async def voices(self, language: str | None = None) -> list[TTSVoice]:
        """Return the voices of every enabled engine, optionally only those reading ``language``.

        回傳所有啟用引擎的角色；給了 ``language`` 時只回傳能念它的角色。

        Engines that cannot read ``language`` are not asked. An engine whose list cannot be fetched is skipped with a
        WARNING; if every asked engine fails, the first failure is raised, so "the service is off" is not mistaken for
        "no voice reads this language". The default voice of ``language`` comes first.

        不能念 ``language`` 的引擎不會被問。取不到清單的引擎記 WARNING 後跳過；被問的引擎全部失敗時拋出第一個失敗，
        避免把「服務沒開」誤當成「沒有角色能念這個語言」。``language`` 的預設角色排第一。

        Args:
            language: a language code (``ZH``/``JA``/``EN``), or ``None`` for every voice
                語言碼（``ZH``／``JA``／``EN``）；``None`` 代表全部角色

        Returns:
            the voices; empty when no enabled engine reads ``language``
            角色；沒有啟用引擎能念 ``language`` 時是空串列

        Raises:
            TTSEngineError: if every engine asked fails to list its voices
                若被問的引擎全部取不到角色清單
        """
        wanted = language.upper() if language else None
        asked = [engine for engine in self._engines.values() if wanted is None or wanted in engine.languages]
        if not asked:
            return []
        results = await asyncio.gather(*(engine.list_voices() for engine in asked), return_exceptions=True)
        voices: list[TTSVoice] = []
        failures: list[TTSEngineError] = []
        for engine, result in zip(asked, results, strict=True):
            if isinstance(result, TTSEngineError):
                logger.warning("TTS 引擎 %s 取不到角色清單：%s", engine.engine_id, result.message)
                failures.append(result)
            elif isinstance(result, BaseException):
                raise result
            else:
                voices.extend(voice for voice in result if wanted is None or wanted in voice.languages)
        if not voices and failures:
            raise failures[0]
        if wanted is not None:
            default = self.default_voice_id(wanted, voices)
            voices.sort(key=lambda voice: voice.full_id != default)
        return voices

    def default_voice_id(self, language: str, voices: list[TTSVoice]) -> str | None:
        """Return the default voice of ``language`` among ``voices``.

        回傳 ``voices`` 之中 ``language`` 的預設角色。

        ``TTS_DEFAULT_VOICES__<LANG>`` wins when it names one of ``voices``; otherwise the first voice reading
        ``language``.

        ``TTS_DEFAULT_VOICES__<語言>`` 指到 ``voices`` 裡的某個角色時用它；否則用第一個能念 ``language`` 的角色。

        Args:
            language: the language code
                語言碼
            voices: the voices to choose from
                可以選的角色

        Returns:
            the full voice ID, or ``None`` when no voice reads ``language``
            完整的角色 ID；沒有角色能念 ``language`` 時為 ``None``
        """
        language = language.upper()
        readable = [voice.full_id for voice in voices if language in voice.languages]
        configured = self._default_voices.get(language, "").lower()
        if configured in readable:
            return configured
        if configured:
            logger.warning("TTS_DEFAULT_VOICES__%s=%s 不在可用的角色裡，改用第一個角色", language, configured)
        return readable[0] if readable else None

    async def find_voice(self, full_id: str) -> TTSVoice | None:
        """Return the voice with this full ID, or ``None``.

        回傳這個完整 ID 的角色；沒有就回傳 ``None``。

        Args:
            full_id: ``<engine ID>:<voice ID>``
                ``<引擎 ID>:<角色 ID>``

        Returns:
            the voice, or ``None`` when the engine is not enabled or has no such voice
            角色；引擎沒有啟用或沒有這個角色時為 ``None``

        Raises:
            TTSEngineError: if the engine cannot list its voices
                若引擎取不到角色清單
        """
        engine_id, _, voice_id = full_id.strip().partition(":")
        engine = self.engine(engine_id)
        if engine is None or not voice_id:
            return None
        return next((voice for voice in await engine.list_voices() if voice.voice_id == voice_id), None)

    async def aclose(self) -> None:
        """Close every engine.

        關閉所有引擎。
        """
        for engine in self._engines.values():
            try:
                await engine.aclose()
            except Exception:
                logger.warning("關閉 TTS 引擎 %s 失敗", engine.engine_id, exc_info=True)


_registry: TTSRegistry | None = None


def get_registry() -> TTSRegistry:
    """Return the process-wide registry, built from the settings on first use.

    回傳整個行程共用的 registry，第一次使用時依設定建立。
    """
    global _registry
    if _registry is None:
        _registry = TTSRegistry(settings.TTS_ENGINES, settings.TTS_DEFAULT_VOICES)
    return _registry


async def close_registry() -> None:
    """Close the process-wide registry if it was built, so the next use builds a new one.

    關閉整個行程共用的 registry（有建立過的話），下次使用時會重新建立。
    """
    global _registry
    if _registry is not None:
        await _registry.aclose()
        _registry = None
