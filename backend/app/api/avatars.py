"""The built-in speaker avatars of speaking cards (card_face_deep_links plan B3).

口說卡的內建說話者頭像（card_face_deep_links 計畫書 B3）。

"Built-in" means the avatar directory, without the photos TG users saved there as custom avatars: those stay
selectable on TG only (their names carry the sender's chat ID; ``avatar_service.web_avatars``).

「內建」指頭像目錄，但不含 TG 使用者存在那裡的自訂照片：那些只在 TG 能選（檔名帶傳送者的 chat ID；
``avatar_service.web_avatars``）。

- ``GET /api/v1/avatars``: the avatars to choose from when adding an audio clip, the same list TG shows
- ``GET /api/v1/avatars/{filename}``: one avatar image (for the web picker)

The chosen file name goes into the ``avatar`` parameter of the ``add_audio`` action, which copies the image into
Anki's media (``avatar_service.store_avatar``). A custom avatar is uploaded with ``POST /media`` instead.
Authentication is the same as the other APIs (``verify_api_key``).

- ``GET /api/v1/avatars``             加音檔時可選的頭像，和 TG 顯示的同一份清單
- ``GET /api/v1/avatars/{filename}``  一個頭像的圖檔（網頁的選擇器用）

選好的檔名填進 ``add_audio`` 動作的 ``avatar`` 參數，由動作把圖檔複製進 Anki 的媒體（``avatar_service.store_avatar``）。
自訂頭像改用 ``POST /media`` 上傳。認證與其他 API 相同（``verify_api_key``）。
"""

from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from app.core.auth import verify_api_key
from app.core.exceptions import MediaFileNotFoundError
from app.schemas.card import ErrorResponse
from app.schemas.notes import AvatarOut
from app.services import avatar_service
from app.services.card_browse_service import media_type_for

router = APIRouter(prefix="/avatars", tags=["Avatars"], dependencies=[Depends(verify_api_key)])


@router.get("", response_model=list[AvatarOut], summary="列出內建頭像")
async def list_avatars() -> list[dict[str, str]]:
    """Return the built-in avatars, sorted by file name.

    回傳內建頭像，依檔名排序。

    Returns:
        ``[{"filename", "speaker"}]``
        ``[{"filename", "speaker"}]``
    """
    return [{"filename": name, "speaker": avatar_service.speaker_of(name)} for name in avatar_service.web_avatars()]


@router.get(
    "/{filename}",
    summary="讀取一個內建頭像",
    response_class=Response,
    responses={
        200: {"content": {"image/jpeg": {}, "image/png": {}}, "description": "圖檔"},
        404: {"model": ErrorResponse, "description": "沒有這個頭像"},
    },
)
async def read_avatar(filename: str) -> Response:
    """Return one built-in avatar image.

    回傳一個內建頭像的圖檔。

    Only names in the web list are served (``web_avatars``: no TG photos), so a name can never reach outside the
    avatar directory. Like
    ``/anki-media``, the response carries ``nosniff`` and ``CSP: sandbox``.

    只給網頁清單上的名稱（``web_avatars``：不含 TG 照片），名稱不可能指到頭像目錄外面。和 ``/anki-media`` 一樣帶 ``nosniff`` 與 ``CSP: sandbox``。

    Args:
        filename: the avatar file name
            頭像檔名

    Returns:
        the image with its media type and the security and cache headers
        圖檔，帶媒體類型以及安全與快取標頭

    Raises:
        MediaFileNotFoundError: if there is no such avatar
            若沒有這個頭像
    """
    path = avatar_service.avatar_path(filename) if filename in avatar_service.web_avatars() else None
    if path is None:
        raise MediaFileNotFoundError(f"沒有這個頭像：{filename}")
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        # 列清單到讀檔之間被刪掉
        raise MediaFileNotFoundError(f"沒有這個頭像：{filename}") from None
    headers = {
        "Cache-Control": "private, max-age=3600",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}",
    }
    return Response(content=content, media_type=media_type_for(filename), headers=headers)
