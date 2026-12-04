"""Finding the engine modules, building the enabled engines and merging their voices.

找出引擎模組、建立啟用的引擎，並合併它們的角色。

Configuration (plan §4.1):

- ``TTS_ENGINES__<ID>__<FIELD>``: one group per engine. The ID is case-insensitive and becomes lowercase. ``TYPE``
  defaults to the ID, so ``TTS_ENGINES__VOICEPEAK__BASE_URL=…`` uses ``engines/voicepeak.py``.
- ``TTS_DEFAULT_VOICES__<LANG>=<engine ID>:<voice ID>[,…]``: the starred voices of a language, in order; the first
  is the default (pre-selected). Starred voices are listed after the others.

A group whose type has no module, whose module fails to import, whose settings do not validate or whose engine fails
to build is not enabled; the reason is logged when the registry is built and reported by
:attr:`TTSRegistry.statuses`, and every other engine keeps working.

設定方式（計畫書 §4.1）：

- ``TTS_ENGINES__<ID>__<欄位>``：每個引擎一組。ID 不分大小寫，會轉成小寫。``TYPE`` 預設等於 ID，所以
  ``TTS_ENGINES__VOICEPEAK__BASE_URL=…`` 會用 ``engines/voicepeak.py``。
- ``TTS_DEFAULT_VOICES__<語言>=<引擎 ID>:<角色 ID>[,…]``：某個語言標星號的角色，依序排列；第一個是預設（預先選好）。
  標星號的角色排在其他角色後面。

類型找不到模組、模組 import 失敗、設定驗證不過或引擎建立失敗的那一組不會啟用；原因在建立 registry 時記 log，並由
``TTSRegistry.statuses`` 回報，其他引擎照常運作。
"""

import asyncio
import importlib
import logging
import pkgutil
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.core.config import settings
from app.infrastructure.tts import engines as engines_package
from app.infrastructure.tts.base import LANGUAGES, EngineSettings, Language, TTSEngine, TTSVoice, VoiceRef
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
        engine_type: the engine type (module name); blank when it could not be decided
            引擎類型（模組名）；決定不了時是空字串
        reason: why it is not in use; ``None`` when it is
            沒有在用的原因；在用時為 ``None``
        disabled: ``True`` when it was turned off on purpose (``ENABLED=false``), not broken
            刻意停用（``ENABLED=false``）而不是壞掉時為 ``True``
    """

    engine_id: str
    engine_type: str
    reason: str | None = None
    disabled: bool = False

    @property
    def available(self) -> bool:
        """Whether the engine was built and is in use.

        引擎是否建立成功、正在使用。
        """
        return self.reason is None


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
    """Return a nested setting as a dict, or an empty one (with an ERROR) when it was set directly.

    把巢狀設定當字典回傳；被直接設值時記 ERROR 並回傳空字典。
    """
    if isinstance(raw, dict):
        return raw
    if raw not in (None, "", {}):
        logger.error(
            "%s 不應直接設值（目前為 %r），請改用 %s__<ID>__<欄位>；整組被忽略", setting, str(raw)[:40], setting
        )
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
        """Build the engines and parse the default voices from raw settings; never raises.

        依原始設定建立引擎、解析預設角色；不會拋出例外。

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
            if any(status.engine_id == engine_id for status in self._statuses):
                status = EngineStatus(engine_id, "", f"ID {engine_id} 重複（ID 不分大小寫）；只用第一組")
            else:
                status = self._build(engine_id, raw_group, engine_types, broken_types, engine_kwargs.get(engine_id, {}))
            self._statuses.append(status)
            if status.disabled:
                logger.info("TTS 引擎 %s（%s）已停用（ENABLED=false）", engine_id, status.engine_type)
            elif not status.available:
                logger.error("TTS 引擎 %s（%s）未啟用：%s", engine_id, status.engine_type, status.reason)
        self._default_voices = self._parse_default_voices(raw_default_voices)
        self._warned_defaults: set[Language] = set()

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
            return EngineStatus(engine_id, "", "ID 只能用英文小寫字母開頭，接英數、底線或連字號（最多 32 字）")
        if not isinstance(raw_group, dict):
            return EngineStatus(engine_id, "", f"要寫成 TTS_ENGINES__{engine_id.upper()}__<欄位>")
        fields = {str(key).strip().upper(): value for key, value in raw_group.items()}
        engine_type = str(fields.get("TYPE") or engine_id).strip().lower()
        if engine_type in broken_types:
            return EngineStatus(engine_id, engine_type, broken_types[engine_type])
        engine_class = engine_types.get(engine_type)
        if engine_class is None:
            known = ", ".join(sorted(engine_types)) or "（沒有）"
            return EngineStatus(engine_id, engine_type, f"沒有 {engine_type} 這種引擎（可用的：{known}）")
        try:
            engine_settings: EngineSettings = engine_class.SETTINGS.model_validate(fields)
        except ValidationError as error:
            problems = "；".join(
                f"{'.'.join(str(part) for part in item['loc']) or '設定'}：{item['msg']}" for item in error.errors()
            )
            return EngineStatus(engine_id, engine_type, f"設定有誤：{problems}")
        if not engine_settings.ENABLED:
            return EngineStatus(engine_id, engine_type, "ENABLED=false，已停用", disabled=True)
        try:
            self._engines[engine_id] = engine_class(engine_id, engine_settings, **kwargs)
        except Exception as error:
            logger.exception("TTS 引擎 %s（%s）建立失敗", engine_id, engine_type)
            return EngineStatus(engine_id, engine_type, f"建立失敗：{type(error).__name__}: {error}")
        return EngineStatus(engine_id, engine_type)

    @staticmethod
    def _parse_default_voices(raw: Any) -> dict[Language, tuple[VoiceRef, ...]]:
        """Parse ``TTS_DEFAULT_VOICES`` (a comma-separated list per language); bad entries are logged and skipped.

        解析 ``TTS_DEFAULT_VOICES``（每個語言一串逗號分隔的角色）；格式錯的項目記 log 後略過。
        """
        defaults: dict[Language, tuple[VoiceRef, ...]] = {}
        for raw_lang, raw_value in _as_dict(raw, "TTS_DEFAULT_VOICES").items():
            lang = str(raw_lang).strip().upper()
            if lang not in LANGUAGES:
                logger.error("TTS_DEFAULT_VOICES__%s：不認得的語言碼，只能是 %s；略過", raw_lang, sorted(LANGUAGES))
                continue
            refs: list[VoiceRef] = []
            for item in str(raw_value).split(","):
                if not item.strip():
                    continue
                try:
                    ref = VoiceRef.parse(item)
                except ValueError as error:
                    logger.error("TTS_DEFAULT_VOICES__%s：%s；略過這一個", lang, error)
                    continue
                if ref not in refs:
                    refs.append(ref)
            if refs:
                defaults[lang] = tuple(refs)  # type: ignore[index]
        return defaults

    @property
    def statuses(self) -> list[EngineStatus]:
        """Every configured engine and whether it is in use.

        每組設定好的引擎，以及它有沒有在用。
        """
        return list(self._statuses)

    def misconfigured(self) -> list[EngineStatus]:
        """Return the engines that are configured but broken (not the ones turned off on purpose).

        回傳有設定、但壞掉的引擎（不含刻意停用的）。
        """
        return [status for status in self._statuses if not status.available and not status.disabled]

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

    def languages(self) -> frozenset[Language]:
        """Return the languages at least one enabled engine may read.

        回傳至少有一個啟用引擎能念的語言。
        """
        return frozenset().union(*(engine.languages for engine in self._engines.values()))

    async def voices_with_failures(
        self, language: Language | None = None
    ) -> tuple[list[TTSVoice], dict[str, TTSEngineError]]:
        """Return the voices of every enabled engine, and the failure of each engine that could not list them.

        回傳所有啟用引擎的角色，以及每個取不到角色清單的引擎的失敗。

        Engines that cannot read ``language`` are not asked. The default voice of ``language`` comes first.

        不能念 ``language`` 的引擎不會被問。``language`` 的預設角色排第一。

        Args:
            language: a language code, or ``None`` for every voice
                語言碼；``None`` 代表全部角色

        Returns:
            the voices, and the failures by engine ID
            角色，以及依引擎 ID 排列的失敗

        Raises:
            Exception: anything an engine raises other than ``TTSEngineError`` (a programming error) propagates
                引擎拋出 ``TTSEngineError`` 以外的例外（程式錯誤）時原樣往外拋
        """
        asked = [engine for engine in self._engines.values() if language is None or language in engine.languages]
        results = await asyncio.gather(*(engine.list_voices() for engine in asked), return_exceptions=True)
        voices: list[TTSVoice] = []
        failures: dict[str, TTSEngineError] = {}
        for engine, result in zip(asked, results, strict=True):
            if isinstance(result, TTSEngineError):
                logger.warning("TTS 引擎 %s 取不到角色清單（%s）：%s", engine.engine_id, result.kind, result.message)
                failures[engine.engine_id] = result
            elif isinstance(result, BaseException):
                raise result
            else:
                voices.extend(voice for voice in result if language is None or language in voice.languages)
        if language is not None:
            starred = self.starred_voice_ids(language, voices)
            # Unstarred voices first (in the engines' order), then the starred ones in the configured order.
            # 沒標星號的在前（照引擎給的順序），標星號的在後（照設定的順序）。
            voices.sort(key=lambda voice: starred.index(voice.full_id) if voice.full_id in starred else -1)
        return voices, failures

    async def voices(self, language: Language | None = None) -> list[TTSVoice]:
        """Return the voices of every enabled engine, optionally only those reading ``language``.

        回傳所有啟用引擎的角色；給了 ``language`` 時只回傳能念它的角色。

        An engine whose list cannot be fetched is skipped. When no voice was collected and at least one engine failed,
        the first failure is raised, so "the service is off" is not mistaken for "no voice reads this language". For a
        ``language``, the unstarred voices come first and the starred ones last (see :meth:`starred_voice_ids`).

        取不到清單的引擎會被略過。一個角色都沒收集到、又至少有一個引擎失敗時，拋出第一個失敗，避免把「服務沒開」誤當成
        「沒有角色能念這個語言」。給了 ``language`` 時，沒標星號的角色在前、標星號的在後（見 ``starred_voice_ids``）。

        Args:
            language: a language code, or ``None`` for every voice
                語言碼；``None`` 代表全部角色

        Returns:
            the voices; empty when no enabled engine reads ``language``
            角色；沒有啟用引擎能念 ``language`` 時是空串列

        Raises:
            TTSEngineError: if no voice was collected and an engine failed to list its voices
                若一個角色都沒收集到，而且有引擎取不到角色清單
        """
        voices, failures = await self.voices_with_failures(language)
        if not voices and failures:
            raise next(iter(failures.values()))
        return voices

    def starred_voice_ids(self, language: Language, voices: Sequence[TTSVoice]) -> list[str]:
        """Return the starred voices of ``language`` among ``voices``, in the configured order.

        回傳 ``voices`` 之中 ``language`` 標星號的角色，照設定的順序。

        The voices named in ``TTS_DEFAULT_VOICES__<LANG>`` that are in ``voices`` (the engine ID is case-insensitive,
        the voice ID is not). Only configured voices are starred, so the result does not depend on the order of
        ``voices``; naming voices that are not listed is logged once per language.

        ``TTS_DEFAULT_VOICES__<語言>`` 寫的角色之中在 ``voices`` 裡的那些（引擎 ID 不分大小寫，角色 ID 要完全相同）。
        只有設定裡寫的角色才標星號，所以結果和 ``voices`` 的順序無關；寫了清單上沒有的角色時，每個語言只記一次 log。

        Args:
            language: the language code
                語言碼
            voices: the voices to choose from
                可以選的角色

        Returns:
            the full voice IDs in the configured order; empty when none is configured or listed
            完整的角色 ID，照設定的順序；沒有設定或都不在清單上時是空的
        """
        readable = [voice for voice in voices if language in voice.languages]
        configured = self._default_voices.get(language, ())
        listed = {voice.ref for voice in readable}
        starred = [str(ref) for ref in configured if ref in listed]
        missing = [str(ref) for ref in configured if ref not in listed]
        if missing and readable and language not in self._warned_defaults:
            self._warned_defaults.add(language)
            logger.warning("TTS_DEFAULT_VOICES__%s 裡的 %s 不在可用的角色裡，略過", language, "、".join(missing))
        return starred

    def default_voice_id(self, language: Language, voices: Sequence[TTSVoice]) -> str | None:
        """Return the default (pre-selected) voice of ``language`` among ``voices``.

        回傳 ``voices`` 之中 ``language`` 的預設（預先選好的）角色。

        The first starred voice; with no starred voice, the first voice reading ``language`` in the given order.

        第一個標星號的角色；沒有星號角色時，照傳入的順序取第一個能念 ``language`` 的角色。

        Args:
            language: the language code
                語言碼
            voices: the voices to choose from
                可以選的角色

        Returns:
            the full voice ID, or ``None`` when no voice reads ``language``
            完整的角色 ID；沒有角色能念 ``language`` 時為 ``None``
        """
        starred = self.starred_voice_ids(language, voices)
        if starred:
            return starred[0]
        return next((voice.full_id for voice in voices if language in voice.languages), None)

    async def find_voice(self, full_id: str) -> TTSVoice | None:
        """Return the voice with this full ID, or ``None``.

        回傳這個完整 ID 的角色；沒有就回傳 ``None``。

        Args:
            full_id: ``<engine ID>:<voice ID>``
                ``<引擎 ID>:<角色 ID>``

        Returns:
            the voice, or ``None`` when the ID is malformed, the engine is not enabled or has no such voice
            角色；ID 格式不對、引擎沒有啟用或沒有這個角色時為 ``None``

        Raises:
            TTSEngineError: if the engine cannot list its voices
                若引擎取不到角色清單
        """
        try:
            ref = VoiceRef.parse(full_id)
        except ValueError:
            return None
        engine = self.engine(ref.engine_id)
        if engine is None:
            return None
        return next((voice for voice in await engine.list_voices() if voice.ref == ref), None)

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
