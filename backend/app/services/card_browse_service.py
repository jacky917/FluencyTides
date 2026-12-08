"""Card browsing service: list the cards of any deck straight from Anki search, without a task handler.

卡片瀏覽服務：不經過 task handler，直接以 Anki 搜尋列出任一牌組的卡片。

Part of stage A of the web version plan.

- A deck's ``deck:"…"`` search already includes its sub-decks, so selecting a parent deck shows all the cards
  under it.
- Card faces use the ``question`` / ``answer`` rendered by Anki itself (``cardsInfo``), so the web page does not
  need its own renderer for every note type. When rendering, Anki replaces ``[sound:name]`` with markers such as
  ``[anki:play:q:N]`` (the review screen draws them as play buttons separately); here the matching file name is
  recovered from the template and the marker is replaced with a button the web page can play.
- Media files live in Anki's media folder and are read with ``retrieveMediaFile``. Only a bare file name is
  accepted: AnkiConnect itself also takes the basename, so returning 400 here is defence in depth and makes the
  error explicit instead of silently renaming. The response type is limited to audio, video and common images;
  everything else is ``application/octet-stream``: the media endpoint shares the web page's origin, so serving
  ``text/html`` / ``image/svg+xml`` by extension would let a single file in the media folder run scripts in the
  web page's origin.

網頁版計畫階段 A。

- 牌組的 ``deck:"…"`` 搜尋本來就包含子牌組，選上層即可看到底下所有卡片。
- 卡面用 Anki 自己渲染的 ``question`` / ``answer``（``cardsInfo``），網頁不必為每種筆記
  類型各寫一個渲染器。Anki 渲染時會把 ``[sound:檔名]`` 換成 ``[anki:play:q:N]`` 這種標記
  （審閱畫面另外把它畫成播放鈕）；這裡依模板找回對應的檔名，換成網頁可播放的按鈕。
- 媒體檔在 Anki 媒體資料夾，以 ``retrieveMediaFile`` 讀出。只接受單一檔名：AnkiConnect
  本身也會取 basename，這裡回 400 是縱深防禦，也讓錯誤明確而不是被靜默改名。回應類型只
  允許音訊、影片與常見圖片，其他一律 ``application/octet-stream``：媒體端點與網頁同源，
  若照副檔名回 ``text/html`` / ``image/svg+xml``，媒體資料夾中的一個檔案就能在網頁的
  origin 執行腳本。
"""

import base64
import binascii
import html
import logging
import re
from pathlib import PurePosixPath

from app.core.exceptions import (
    FailureKind,
    AnkiServiceError,
    CardNotFoundError,
    InvalidAnkiSearchError,
    InvalidMediaFilenameError,
    MediaFileNotFoundError,
)
from app.infrastructure.anki.client import AnkiActionError, AnkiClient
from app.infrastructure.anki.search import deck_term, escape_search_value, note_type_term
from app.schemas.anki import AnkiCardInfo
from app.schemas.card_browse import CardPage, CardSummary, CardView
from app.services.study_status import study_status

logger = logging.getLogger(__name__)

# 牌組往下一層：跳脫後的「::」（和 deck_term 跳脫牌組名的方式一致）接萬用字元。One more deck level.
_LEVEL = r"\:\:*"


# 媒體回應允許的類型（依副檔名，不用 mimetypes：Windows 會讀登錄檔，結果隨機器而異）。
# 只列音訊、影片與不能執行腳本的圖片；SVG 可以內嵌腳本，故不列入。
# Media types served as-is; anything else becomes application/octet-stream.
_MEDIA_TYPES = {
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
    ".mp4": "video/mp4",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
}
_FALLBACK_MEDIA_TYPE = "application/octet-stream"

_AV_TAG = re.compile(r"\[anki:play:([qa]):(\d+)\]")
_SOUND = re.compile(r"\[sound:(.+?)\]")
_TEMPLATE_REF = re.compile(r"\{\{(.*?)\}\}", re.S)


def deck_search_term(deck: str) -> str:
    """Build a search term matching only this deck (and its sub-decks), with wildcards and colons matched literally.

    組出只比對這個牌組（含子牌組）的搜尋條件，名稱中的萬用字元與冒號照字面比對。

    ``*``, ``_`` and ``:`` in the name are escaped. Delegates to the shared
    :func:`app.infrastructure.anki.search.deck_term`.

    名稱中的 ``*``、``_``、``:`` 會被跳脫。實際交給共用的 ``app.infrastructure.anki.search.deck_term``。

    Args:
        deck: the full deck name, for example ``日本語::外語糾錯``
            牌組完整名稱，例如 ``日本語::外語糾錯``

    Returns:
        the search term, for example ``deck:"日本語\\:\\:外語糾錯"`` (the escaped ``::`` still matches sub-decks)
        搜尋條件，例如 ``deck:"日本語\\:\\:外語糾錯"``（跳脫後的 ``::`` 照常比對子牌組）
    """
    return deck_term(deck)


def depth_term(deck: str | None, depth: int) -> str | None:
    """Build a term that leaves out decks more than ``depth`` levels below ``deck``.

    排除 ``deck`` 往下超過 ``depth`` 層的牌組的條件。

    Level 1 is the deck itself: ``depth=1`` leaves out every sub-deck, ``depth=2`` keeps the direct sub-decks and
    leaves out theirs. Without a deck, level 1 is the top-level decks. The deck name is escaped as in
    :func:`deck_search_term`; the added ``::*`` levels are wildcards. Anki's deck search already includes the
    sub-decks of a match, so excluding ``X::*::*`` removes every deck two or more levels below ``X``.

    第 1 層是牌組本身：``depth=1`` 排除所有子牌組，``depth=2`` 保留直接的子牌組、排除再下一層。沒有牌組時，
    第 1 層是最上層的牌組。牌組名照 ``deck_search_term`` 跳脫，接上的 ``::*`` 是萬用字元。Anki 的牌組搜尋本來就
    包含符合者的子牌組，所以排除 ``X::*::*`` 會拿掉 ``X`` 往下兩層以上的所有牌組。

    Args:
        deck: the full deck name; ``None`` or an empty string means all decks
            牌組完整名稱；``None`` 或空字串表示全部牌組
        depth: how many levels to keep; ``0`` or less means all of them
            保留幾層；``0`` 以下表示全部

    Returns:
        the exclusion term, for example ``-deck:"日本語\\:\\:*"`` for ``depth=1``, or ``None`` when every level
        is kept
        排除條件，例如 ``depth=1`` 時為 ``-deck:"日本語\\:\\:*"``；保留全部層時為 ``None``
    """
    if depth <= 0:
        return None
    # 沒有牌組時以「*」（任一個最上層牌組）當起點，往下的層數算法相同
    base = escape_search_value(deck) if deck else "*"
    return f'-deck:"{base}{_LEVEL * depth}"'


def build_query(deck: str | None, search: str | None, note_types: list[str] | None = None, depth: int = 0) -> str:
    """Combine the deck, note type and depth terms with the user's Anki search, appended in parentheses.

    牌組、筆記類型與層數的條件，加上使用者的 Anki 搜尋語句（以括號接在後面）。

    All decks use ``deck:*``, because an empty Anki search only searches the current deck. A user search with
    unbalanced parentheses (for example ``x) OR (deck:*``) can escape the deck term; it only affects the user's own
    collection, so it is not guarded against.

    全部牌組用 ``deck:*``：Anki 的空白搜尋只會找目前牌組。使用者的語句若括號不對稱（例如
    ``x) OR (deck:*``）可以跳出牌組條件——只影響使用者自己的收藏，不另外防範。

    Args:
        deck: the full deck name; ``None`` or an empty string means all decks
            牌組完整名稱；``None`` 或空字串表示全部牌組
        search: the Anki search typed by the user; optional, and ignored when blank
            使用者輸入的 Anki 搜尋語句；可省略，空白時忽略
        note_types: only these note types; ``None`` or an empty list means any note type
            只列這些筆記類型；``None`` 或空串列表示不限
        depth: how many deck levels to include, as in :func:`depth_term`; ``0`` means all of them
            包含幾層牌組（同 ``depth_term``）；``0`` 表示全部

    Returns:
        the Anki query
        Anki 搜尋語句
    """
    terms = [deck_search_term(deck) if deck else "deck:*"]
    if (excluded := depth_term(deck, depth)) is not None:
        terms.append(excluded)
    if note_types:
        terms.append(f"({' OR '.join(note_type_term(name) for name in note_types)})")
    search = (search or "").strip()
    if search:
        terms.append(f"({search})")
    return " ".join(terms)


def _summary(info: AnkiCardInfo) -> CardSummary:
    """Convert one ``cardsInfo`` entry into a list item, with fields in the note type's order.

    把 ``cardsInfo`` 的一筆轉成清單項目，欄位依筆記類型的順序。
    """
    ordered = sorted(info.fields.items(), key=lambda item: item[1].order)
    return CardSummary(
        card_id=info.cardId,
        note_id=info.note,
        deck_name=info.deckName,
        model_name=info.modelName,
        ord=info.ord,
        fields={name: field.value for name, field in ordered},
        status=study_status(info.queue),
    )


def _parse_infos(infos: list[dict[str, object]]) -> list[AnkiCardInfo]:
    """Parse ``cardsInfo``, skipping the empty objects returned for cards deleted between search and read.

    解析 ``cardsInfo``；搜尋與讀取之間被刪除的卡回傳空物件，略過。

    A malformed entry raises (500): the AnkiConnect contract has changed and should not be papered over.

    格式不對的項目會拋錯（500）：AnkiConnect 的契約變了，不應掩蓋。
    """
    parsed = [AnkiCardInfo.model_validate(info) for info in infos if info]
    if len(parsed) < len(infos):
        logger.debug("cardsInfo 中有 %d 張卡已不存在，略過。", len(infos) - len(parsed))
    return parsed


async def browse_cards(
    anki: AnkiClient,
    deck: str | None,
    search: str | None,
    page: int,
    page_size: int,
    note_types: list[str] | None = None,
    depth: int = 0,
) -> CardPage:
    """List one page of cards, newest first (card IDs are creation timestamps).

    列出一頁卡片，新到舊（卡片 ID 是建立時間戳）。

    Every call fetches all matching IDs (needed for ``total``) and reads only the requested page with
    ``cardsInfo``.

    每次呼叫都會取得所有符合的 ID（``total`` 需要），只以 ``cardsInfo`` 讀取要求的那一頁。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端
        deck: the full deck name (sub-decks included); ``None`` means all decks
            牌組完整名稱（含子牌組）；``None`` 為全部
        search: an extra Anki search
            額外的 Anki 搜尋語句
        page: the page number, starting at 1
            頁碼（1 起算）
        page_size: the number of cards per page
            每頁張數
        note_types: only these note types; ``None`` or an empty list means any note type
            只列這些筆記類型；``None`` 或空串列表示不限
        depth: how many deck levels to include (``1`` is the deck itself); ``0`` means all of them
            包含幾層牌組（``1`` 是牌組本身）；``0`` 表示全部

    Returns:
        the cards on this page and the total. ``total`` includes cards deleted after the search, so it may be
        larger than the actual count.
        這一頁的卡片與總數。``total`` 含搜尋後才被刪除的卡，可能比實際多。

    Raises:
        AnkiServiceError: if AnkiConnect is unreachable or returns another error
            若 AnkiConnect 連不上或其他錯誤
        InvalidAnkiSearchError: if Anki rejects the user's search
            若使用者的搜尋語句被 Anki 拒絕
    """
    try:
        found = await anki.find_cards(build_query(deck, search, note_types, depth))
    except AnkiActionError as error:
        # 牌組條件由程式組出、不會有語法錯誤；有使用者語句時，錯誤歸給它
        if search and search.strip():
            raise InvalidAnkiSearchError(f"Anki 拒絕這個搜尋（多半是語法錯誤）：{error.message}") from error
        raise
    card_ids = sorted(found, reverse=True)
    start = (page - 1) * page_size
    page_ids = card_ids[start : start + page_size]
    infos = _parse_infos(await anki.get_cards_info(page_ids)) if page_ids else []
    return CardPage(cards=[_summary(info) for info in infos], total=len(card_ids), page=page, page_size=page_size)


def template_sounds(template: str, fields: dict[str, str]) -> list[str]:
    """List the ``[sound:name]`` files of the fields a template references, in the order the fields appear.

    依模板中欄位出現的順序，列出其中的 ``[sound:檔名]``，即 Anki 標記序號對應的檔案。

    This is the order Anki numbers its ``[anki:play]`` markers. Limitation: fields hidden by conditional sections
    (``{{#X}}``) and speech produced by ``{{tts}}`` also make Anki's numbering differ from this list; when they do
    not match, the caller shows "audio file not found". ``{{FrontSide}}`` is not counted (the back face's markers
    cover only the back's own part; the front's markers stay ``q``).

    即 Anki 標記序號的順序。限制：條件區塊（``{{#X}}``）隱藏的欄位、``{{tts}}`` 產生的語音也會讓 Anki 的序號與
    這裡不同；對不上時呼叫端會顯示「找不到音檔」。``{{FrontSide}}`` 不計（背面標記只算背面
    自己的部分，正面的標記仍是 ``q``）。

    Args:
        template: the front or back template
            正面或背面模板
        fields: field name → raw value
            欄位名 → 原始值

    Returns:
        the file names in order
        依序的檔名
    """
    sounds: list[str] = []
    for match in _TEMPLATE_REF.finditer(template):
        spec = match.group(1).strip()
        if not spec or spec[0] in "#^/!" or spec.startswith("tts "):
            continue
        name = spec.rsplit(":", 1)[-1].strip()  # 去掉 furigana: 等過濾器
        if name == "FrontSide":
            continue
        sounds.extend(_SOUND.findall(fields.get(name, "")))
    return sounds


def _play_button(filename: str) -> str:
    """Return a play button; the script the web page injects into the iframe plays the file on click.

    回傳一個播放鈕；網頁注入 iframe 的腳本負責點擊後播放。
    """
    name = html.escape(filename, quote=True)
    return f'<button type="button" class="replay-button soundLink" data-anki-sound="{name}" title="{name}">▶</button>'


_MISSING_SOUND = '<span class="replay-button-missing" title="找不到這個播放標記對應的音檔">🔇</span>'


def replace_av_tags(face_html: str, question_sounds: list[str], answer_sounds: list[str]) -> str:
    """Replace ``[anki:play:q|a:N]`` with play buttons, or an "audio not found" marker when the index has no file.

    把 ``[anki:play:q|a:N]`` 換成播放鈕；序號對不到檔案時換成「找不到音檔」。

    Args:
        face_html: the rendered card face
            Anki 渲染好的卡面
        question_sounds: the file names for ``q`` markers, from ``template_sounds``
            ``q`` 標記對應的檔名（``template_sounds`` 的結果）
        answer_sounds: the file names for ``a`` markers, from ``template_sounds``
            ``a`` 標記對應的檔名（``template_sounds`` 的結果）

    Returns:
        the card face with every marker replaced
        所有標記都換掉後的卡面
    """

    def replace(match: re.Match[str]) -> str:
        sounds = question_sounds if match.group(1) == "q" else answer_sounds
        index = int(match.group(2))
        return _play_button(sounds[index]) if index < len(sounds) else _MISSING_SOUND

    return _AV_TAG.sub(replace, face_html)


async def _resolve_av_tags(anki: AnkiClient, info: AnkiCardInfo) -> tuple[str, str]:
    """Resolve play markers via the note type's templates, skipping the extra query when there are none.

    正反面中有播放標記時，讀模板找回檔名並換成播放鈕；沒有標記就不多查一次。
    """
    if not (_AV_TAG.search(info.question) or _AV_TAG.search(info.answer)):
        return info.question, info.answer
    templates = list((await anki.get_model_templates(info.modelName)).values())
    # 克漏字類型只有一個模板，ord 是克漏字編號
    template = templates[info.ord] if info.ord < len(templates) else templates[0]
    fields = {name: field.value for name, field in info.fields.items()}
    question_sounds = template_sounds(template.get("Front", ""), fields)
    answer_sounds = template_sounds(template.get("Back", ""), fields)
    return (
        replace_av_tags(info.question, question_sounds, answer_sounds),
        replace_av_tags(info.answer, question_sounds, answer_sounds),
    )


async def get_card(anki: AnkiClient, card_id: int) -> CardView:
    """Read one card with the faces Anki rendered (play markers turned into play buttons).

    讀一張卡與 Anki 渲染好的正反面（播放標記換成播放鈕）。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端
        card_id: the card ID
            卡片 ID

    Returns:
        the card and its faces
        卡片與卡面

    Raises:
        AnkiServiceError: on AnkiConnect errors
            若 AnkiConnect 錯誤
        CardNotFoundError: if the card does not exist in Anki
            若 Anki 中沒有這張卡
    """
    infos = _parse_infos(await anki.get_cards_info([card_id]))
    if not infos:
        raise CardNotFoundError(f"Anki 裡找不到卡片 {card_id}（可能已刪除或尚未同步）。")
    info = infos[0]
    question, answer = await _resolve_av_tags(anki, info)
    return CardView(**_summary(info).model_dump(), question=question, answer=answer)


def validate_media_filename(filename: str) -> str:
    """Accept only a bare file name within the media folder.

    只接受媒體資料夾中的單一檔名。

    Args:
        filename: the file name
            檔名

    Returns:
        the same file name
        原檔名

    Raises:
        InvalidMediaFilenameError: if the name is empty, contains a path separator or NUL, or is ``.`` / ``..``
            若為空字串、含路徑分隔符號或 NUL、或為 ``.`` / ``..``
    """
    if not filename or filename in {".", ".."} or any(char in filename for char in "/\\\0"):
        raise InvalidMediaFilenameError(f"不是有效的媒體檔名：{filename!r}")
    return filename


def media_type_for(filename: str) -> str:
    """Return the response type for a media file, decided by its extension.

    依副檔名決定回應類型。

    Anything not on the allow list (unknown or scriptable types) is ``application/octet-stream``. The extension is
    compared case-insensitively.

    不在允許清單的（未知或可執行腳本的類型）一律 ``application/octet-stream``。副檔名不分大小寫。

    Args:
        filename: the file name
            檔名

    Returns:
        the MIME type
        MIME 類型
    """
    return _MEDIA_TYPES.get(PurePosixPath(filename).suffix.lower(), _FALLBACK_MEDIA_TYPE)


async def read_media(anki: AnkiClient, filename: str) -> tuple[bytes, str]:
    """Read a file from Anki's media folder.

    從 Anki 媒體資料夾讀出一個檔案。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端
        filename: a bare file name
            單一檔名

    Returns:
        ``(content, response type)``; for the type see :func:`media_type_for`. The content may be empty (a 0-byte
        file).
        ``(內容, 回應類型)``；類型見 ``media_type_for``。內容可以是空的（0 位元組的檔案）。

    Raises:
        AnkiServiceError: on AnkiConnect errors, or if the returned content is not base64
            若 AnkiConnect 錯誤，或回傳的內容不是 base64
        InvalidMediaFilenameError: if the file name is not valid
            若檔名不合格
        MediaFileNotFoundError: if the file does not exist (AnkiConnect returns ``False``)
            若檔案不存在（AnkiConnect 回傳 ``False``）
    """
    validate_media_filename(filename)
    encoded = await anki.retrieve_media_file(filename)
    if encoded is False:
        raise MediaFileNotFoundError(f"Anki 媒體資料夾中沒有 {filename}。")
    try:
        content = base64.b64decode(str(encoded), validate=True)
    except (binascii.Error, ValueError) as error:
        logger.error("AnkiConnect 回傳的媒體檔不是有效的 base64：%s（長度 %d）：%s", filename, len(str(encoded)), error)
        raise AnkiServiceError.of(
            FailureKind.UPSTREAM, f"讀取媒體檔 {filename} 失敗：AnkiConnect 回傳的內容無法解碼。"
        ) from error
    return content, media_type_for(filename)
