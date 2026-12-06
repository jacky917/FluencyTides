"""TTS 測試共用的假引擎與小工具。Fakes shared by the TTS tests.

假引擎的狀態（排好的失敗、收到的呼叫）放在實例上：每個測試自己建 registry，彼此不會互相污染。
"""

import asyncio
import struct

from app.core.exceptions import FailureKind
from app.infrastructure.outbound.failure import RetryPolicy
from app.infrastructure.tts.base import TTSAudio, TTSEngine
from app.infrastructure.tts.errors import TTSEngineError
from app.infrastructure.tts.registry import TTSRegistry


def wav_bytes(samples: int = 10) -> bytes:
    """A tiny valid PCM wav (mono, 16-bit, 48 kHz)."""
    data = b"\x00\x00" * samples
    fmt = struct.pack("<HHIIHH", 1, 1, 48000, 96000, 2, 16)
    body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


class FakeEngine(TTSEngine):
    """Two Japanese voices; ``failures`` are raised in turn before succeeding; ``gate`` holds synthesis until set."""

    DEFAULT_LANGUAGES = frozenset({"JA"})
    DISPLAY_NAME = "FAKE"
    VOICES = (("maki", "弦巻マキ"), ("kou", "水奈瀬コウ"))

    def __init__(self, engine_id, settings):
        super().__init__(engine_id, settings)
        self.failures: list[BaseException] = []
        self.calls: list[tuple[str, str, str]] = []
        self.options: list[dict] = []
        self.gate: asyncio.Event | None = None

    def retry_policy(self):
        return RetryPolicy(attempts=3, base_delay=0, retry_on=frozenset({FailureKind.UNREACHABLE}), deadline=5.0)

    async def list_voices(self):
        return tuple(self.voice(voice_id, name) for voice_id, name in self.VOICES)

    async def synthesize(self, text, voice_id, language, **options):
        self.calls.append((text, voice_id, language))
        self.options.append(options)
        if self.gate is not None:
            await self.gate.wait()
        if self.failures:
            raise self.failures.pop(0)
        return TTSAudio(data=wav_bytes(), format="wav")


class DownEngine(FakeEngine):
    """An engine whose service is off."""

    async def list_voices(self):
        raise TTSEngineError("連不上語音服務（FAKE），可能沒開機", kind=FailureKind.UNREACHABLE, engine_id=self.engine_id)


def fake_registry(engines=None, defaults=None, engine_kwargs=None, **types) -> TTSRegistry:
    """A registry of fake engines; ``engines`` defaults to one ``fake`` engine with ``JA`` default ``fake:kou``."""
    engine_types = {"fake": FakeEngine, "down": DownEngine, **types}
    return TTSRegistry(
        {"fake": {}} if engines is None else engines,
        {"JA": "fake:kou"} if defaults is None else defaults,
        engine_types=engine_types,
        engine_kwargs=engine_kwargs,
    )


def unreachable() -> TTSEngineError:
    return TTSEngineError("off", kind=FailureKind.UNREACHABLE, engine_id="fake")
