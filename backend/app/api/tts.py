"""AI voice (TTS) diagnostics router: every configured engine, whether it works, and its voices.

AI 語音（TTS）的診斷路由：每個設定好的引擎、它能不能用，以及它的角色。

Reading a card position aloud is under ``/handlers/{handler}/notes/{note_id}/tts``; this router only answers "which
engines are configured, which are in use, which can be reached, and why not". Authentication is the same as the other
APIs.

朗讀卡片位置在 ``/handlers/{handler}/notes/{note_id}/tts``；這個路由只回答「設定了哪些引擎、哪些在用、哪些連得到、
不行的原因」。認證與其他 API 相同。
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.auth import verify_api_key
from app.infrastructure.tts.registry import get_registry

router = APIRouter(prefix="/tts", tags=["TTS"], dependencies=[Depends(verify_api_key)])


class TTSEngineStatusOut(BaseModel):
    """One configured engine.

    一組設定好的引擎。
    """

    id: str
    type: str = Field(description="引擎類型（模組名）；決定不了時是空字串")
    available: bool = Field(description="引擎有沒有建立成功（設定正確、沒有停用）")
    reason: str = Field(description="沒有建立的原因；建立成功時是空字串")
    voices_error: str = Field(description="建立成功、但這次取不到角色清單的原因（例如服務沒開）；取得到時是空字串")
    error_code: str = Field(description="取不到角色清單時的錯誤代碼（例如 TTS_UNREACHABLE）；取得到時是空字串")


class TTSCatalogVoiceOut(BaseModel):
    """One voice of an enabled engine, with the languages it reads.

    啟用引擎的一個角色，以及它能念的語言。
    """

    id: str = Field(description="完整的角色 ID：<引擎 ID>:<角色 ID>")
    name: str
    languages: list[str]


class TTSStatusResponse(BaseModel):
    """The response of ``GET /tts/voices``.

    ``GET /tts/voices`` 的回應。
    """

    engines: list[TTSEngineStatusOut]
    voices: list[TTSCatalogVoiceOut]


@router.get("/voices", response_model=TTSStatusResponse, summary="AI 語音的引擎狀態與角色")
async def tts_status() -> dict[str, object]:
    """Return every configured engine, whether it is in use and reachable, and the voices of the reachable ones.

    回傳每個設定好的引擎、它有沒有在用、連不連得到，以及連得到的引擎的角色。

    A failure to list one engine's voices is reported on that engine instead of failing the request, so the other
    engines and the reason are still visible while a service is off.

    某個引擎取不到角色清單時，寫在那個引擎上，不讓整個請求失敗；服務沒開時仍看得到其他引擎與原因。

    Returns:
        the engines and the voices
        引擎與角色
    """
    registry = get_registry()
    voices, failures = await registry.voices_with_failures()
    return {
        "engines": [
            {
                "id": status.engine_id,
                "type": status.engine_type,
                "available": status.available,
                "reason": status.reason or "",
                "voices_error": failures[status.engine_id].message if status.engine_id in failures else "",
                "error_code": failures[status.engine_id].error_code if status.engine_id in failures else "",
            }
            for status in registry.statuses
        ],
        "voices": [{"id": v.full_id, "name": v.name, "languages": sorted(v.languages)} for v in voices],
    }
