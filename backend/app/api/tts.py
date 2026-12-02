"""AI voice (TTS) diagnostics router: every configured engine and its voices.

AI 語音（TTS）的診斷路由：每個設定好的引擎與它的角色。

Reading a card position aloud is under ``/handlers/{handler}/notes/{note_id}/tts``; this router only answers "which
engines are configured, which are in use, and why not". Authentication is the same as the other APIs.

朗讀卡片位置在 ``/handlers/{handler}/notes/{note_id}/tts``；這個路由只回答「設定了哪些引擎、哪些在用、沒在用的原因」。
認證與其他 API 相同。
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.auth import verify_api_key
from app.infrastructure.tts.errors import TTSEngineError
from app.infrastructure.tts.registry import get_registry

router = APIRouter(prefix="/tts", tags=["TTS"], dependencies=[Depends(verify_api_key)])


class EngineStatusOut(BaseModel):
    """One configured engine.

    一組設定好的引擎。
    """

    id: str
    type: str
    available: bool
    reason: str = Field(description="沒有啟用的原因；啟用時是空字串")


class VoiceOut(BaseModel):
    """One voice of an enabled engine.

    啟用引擎的一個角色。
    """

    id: str = Field(description="完整的角色 ID：<引擎 ID>:<角色 ID>")
    name: str
    languages: list[str]


class TTSStatusResponse(BaseModel):
    """The response of ``GET /tts/voices``.

    ``GET /tts/voices`` 的回應。
    """

    engines: list[EngineStatusOut]
    voices: list[VoiceOut]
    voices_error: str = Field(description="取不到角色清單時的原因（例如服務沒開）；取得到時是空字串")


@router.get("/voices", response_model=TTSStatusResponse, summary="AI 語音的引擎狀態與角色")
async def tts_status() -> dict[str, object]:
    """Return every configured engine, whether it is in use, and the voices of the enabled ones.

    回傳每個設定好的引擎、它有沒有在用，以及啟用引擎的角色。

    A failure to list the voices is reported in ``voices_error`` instead of failing the request, so the engine list
    is still visible while the service is off.

    取不到角色清單時寫在 ``voices_error``，不讓整個請求失敗，服務沒開時仍看得到引擎清單。

    Returns:
        the engines, the voices and the reason the voices could not be listed
        引擎、角色，以及取不到角色清單的原因
    """
    registry = get_registry()
    try:
        voices = await registry.voices()
        error = ""
    except TTSEngineError as exc:
        voices, error = [], exc.message
    return {
        "engines": [
            {"id": s.engine_id, "type": s.engine_type, "available": s.available, "reason": s.reason}
            for s in registry.statuses
        ],
        "voices": [{"id": v.full_id, "name": v.name, "languages": sorted(v.languages)} for v in voices],
        "voices_error": error,
    }
