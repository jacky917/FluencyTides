"""The speaker avatars of speaking cards: the built-in list and storing an avatar into Anki's media.

口說卡的說話者頭像：內建清單，以及把頭像存進 Anki 媒體。

Shared by the TG audio-upload flow and the web (card_face_deep_links plan B3). Avatars live in
``app/assets/avatars``; TG's custom photos are saved there too, so they show up in the list for later reuse. A
card only stores the avatar's file name, so the file must also be in Anki's media folder for the card to show it:
:func:`store_avatar` copies it there when an audio entry is written. A web upload used as a custom avatar goes
through the staging area and ``media_commit`` instead, like any other web upload.

TG 的上傳語音流程與網頁共用（card_face_deep_links 計畫書 B3）。頭像放在 ``app/assets/avatars``；TG 的自訂照片
也存在這裡，之後會出現在清單上，可以重複使用。卡片只存頭像的檔名，檔案也要在 Anki 的媒體資料夾，卡面才顯示得
出來：寫入一筆音檔時由 ``store_avatar`` 複製過去。網頁上傳的自訂頭像則和其他網頁上傳一樣，走暫存區與
``media_commit``。
"""

from __future__ import annotations

import base64
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from app.schemas.anki import AnkiStoreMediaParams
from app.services.media_names import MEDIA_FILE_NAME_PATTERN

if TYPE_CHECKING:
    from app.infrastructure.anki.client import AnkiClient

logger = logging.getLogger(__name__)

#: The avatar directory (independent of the working directory).
#: 頭像目錄（不受工作目錄影響）。
AVATARS_DIR = Path(__file__).resolve().parent.parent / "assets" / "avatars"

#: The image extensions that count as avatars.
#: 算作頭像的圖片副檔名。
AVATAR_SUFFIXES = (".jpg", ".jpeg", ".png")

_AVATAR_NAME = re.compile(MEDIA_FILE_NAME_PATTERN)


def system_avatars() -> list[str]:
    """Return the avatar file names, sorted by name.

    回傳頭像的檔名，依名稱排序。

    TG buttons refer to avatars by index, so a fixed order prevents picking the wrong one. Only .jpg, .jpeg and
    .png files whose name a card can hold (``MEDIA_FILE_NAME_PATTERN``: no spaces or brackets) count, so every avatar
    listed can actually be chosen; others are left out with a warning. A missing directory gives an empty list.

    TG 的按鈕以序號對應，排序固定才不會選錯。只算 .jpg、.jpeg、.png，而且檔名卡片存得下的（``MEDIA_FILE_NAME_PATTERN``：
    不能有空白、括號）：列出來的每一個都選得了；其他的不列並記 warning。目錄不存在時回傳空串列。

    Returns:
        the file names
        檔名
    """
    if not AVATARS_DIR.exists():
        logger.warning("頭像目錄不存在：%s", AVATARS_DIR)
        return []
    names = []
    for file in AVATARS_DIR.iterdir():
        if not (file.is_file() and file.suffix.lower() in AVATAR_SUFFIXES):
            continue
        if _AVATAR_NAME.fullmatch(file.name):
            names.append(file.name)
        else:
            logger.warning("頭像 %s 的檔名卡片存不下（只能有文字、數字、. _ -），不列出；請改名", file.name)
    return sorted(names)


#: The file names :func:`save_custom_avatar` gives TG photos (they carry the sender's chat ID).
#: ``save_custom_avatar`` 給 TG 照片的檔名（帶傳送者的 chat ID）。
_TG_PHOTO = re.compile(r"avatar_-?[0-9]+_[0-9]{8}_[0-9]{6}\.jpg")


def web_avatars() -> list[str]:
    """Return the avatars the web may list and use: the built-in ones, without TG users' photos.

    回傳網頁能列出、能使用的頭像：內建的那些，不含 TG 使用者的照片。

    TG photos stay usable on TG (they are in :func:`system_avatars`), but the web does not show them: their names
    carry the sender's chat ID, and they are someone's personal photos.

    TG 的照片在 TG 照樣能選（在 ``system_avatars`` 裡），網頁不顯示：檔名帶傳送者的 chat ID，而且是個人照片。

    Returns:
        the file names, sorted
        檔名，已排序
    """
    return [name for name in system_avatars() if not _TG_PHOTO.fullmatch(name)]


def avatar_path(filename: str) -> Path | None:
    """Return the path of an avatar in the list, or ``None`` for any other name (including paths).

    回傳清單上那個頭像的路徑；其他名稱（含路徑）為 ``None``。

    Only names in :func:`system_avatars` are accepted, so a name can never point outside the directory.

    只接受 ``system_avatars`` 裡的名稱，名稱不可能指到目錄外面。

    Args:
        filename: the avatar file name
            頭像檔名

    Returns:
        the path, or ``None``
        路徑；不在清單上時為 ``None``
    """
    return AVATARS_DIR / filename if filename in system_avatars() else None


def speaker_of(filename: str) -> str:
    """Return the default speaker name of an avatar: its file name without the extension.

    回傳頭像預設的說話者名稱：去掉副檔名的檔名。

    Args:
        filename: the avatar file name
            頭像檔名

    Returns:
        the speaker name
        說話者名稱
    """
    return Path(filename).stem


async def store_avatar(anki_client: AnkiClient, filename: str) -> bool:
    """Copy an avatar from the list into Anki's media folder, so a card using it can show it.

    把清單上的頭像複製進 Anki 的媒體資料夾，用到它的卡片才顯示得出來。

    Storing the same avatar again overwrites it with the same content. A name not in the list (blank, a web
    upload already committed, or a file only in Anki) is left alone.

    重複存同一個頭像會以相同內容覆蓋。不在清單上的名稱（空白、已經存進去的網頁上傳、只在 Anki 裡的檔案）不處理。

    Args:
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        filename: the avatar file name
            頭像檔名

    Returns:
        ``True`` if the avatar was stored
        有存進去時為 ``True``

    Raises:
        AnkiConnectError: if storing fails
            若存檔失敗
        OSError: if the file cannot be read
            若讀不到檔案
    """
    path = avatar_path(filename) if filename else None
    if path is None:
        return False
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    await anki_client.store_media_file(AnkiStoreMediaParams(filename=filename, data=data))
    return True


async def save_custom_avatar(anki_client: AnkiClient, data: bytes, owner: int) -> str:
    """Save a photo sent on TG as a new avatar: into the avatar directory and Anki's media folder.

    把 TG 傳來的照片存成新的頭像：存進頭像目錄與 Anki 的媒體資料夾。

    It joins the list, so it can be picked again later.

    它會加進清單，之後可以再選。

    Args:
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        data: the JPEG bytes
            JPEG 內容
        owner: the TG chat ID, used in the file name
            TG 的 chat ID，用在檔名裡

    Returns:
        the new file name
        新的檔名

    Raises:
        AnkiConnectError: if storing into Anki fails (the local file stays)
            若存進 Anki 失敗（本地檔案留著）
        OSError: if the file cannot be written
            若寫不了檔案
    """
    filename = f"avatar_{owner}_{datetime.now(tz=timezone.utc).strftime('%Y%m%d_%H%M%S')}.jpg"
    AVATARS_DIR.mkdir(parents=True, exist_ok=True)
    (AVATARS_DIR / filename).write_bytes(data)
    encoded = base64.b64encode(data).decode("ascii")
    await anki_client.store_media_file(AnkiStoreMediaParams(filename=filename, data=encoded))
    return filename
