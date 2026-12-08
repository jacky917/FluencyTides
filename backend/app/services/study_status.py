"""The study status of a card, read from its Anki queue.

由 Anki 的 queue 判斷卡片的學習狀態。

Shared by the relation graph, the topic tree and the card list, so the three show the same status for the same
card (``docs/wip/outline_shared_component_FEAT_2026-12-08.md`` D8).

關聯圖譜、主題樹與卡片清單共用，同一張卡在三處顯示的狀態一致
（``docs/wip/outline_shared_component_FEAT_2026-12-08.md`` D8）。

A queue that is missing or not an integer means the AnkiConnect contract has changed. The status is then
unknown (``None``, shown without a dot) and a warning is logged, instead of passing the card off as new.

queue 缺少或不是整數，代表 AnkiConnect 的契約變了：學習狀態為未知（``None``，畫面上不畫色點）並記
warning，不把它當成新卡掩蓋過去。
"""

import logging
from typing import Literal

logger = logging.getLogger(__name__)

#: A card's study status; ``"suspended"`` also covers buried cards.
#: 卡片的學習狀態；``"suspended"`` 也包含擱置的卡。
StudyStatus = Literal["new", "learning", "review", "suspended"]


def study_status(queue: object) -> StudyStatus | None:
    """Return the study status of a card in the given Anki queue.

    回傳位於指定 Anki queue 的卡片的學習狀態。

    Anki's queues: ``0`` new, ``1`` learning or relearning, ``2`` review, ``3`` day learning (learning or
    relearning with a step of a day or more), ``4`` preview, negative values suspended (``-1``) or buried
    (``-2``, ``-3``).

    Anki 的 queue：``0`` 新卡、``1`` 學習中或重新學習中、``2`` 複習、``3`` 跨日學習（間隔一天以上的學習或
    重新學習）、``4`` 預覽，負數為暫停（``-1``）或擱置（``-2``、``-3``）。

    Args:
        queue: the ``queue`` of AnkiConnect ``cardsInfo``
            AnkiConnect ``cardsInfo`` 的 ``queue``

    Returns:
        ``"learning"`` for queues 1 and 3, ``"review"`` for 2, ``"suspended"`` for negative queues,
        ``"new"`` for other integers, or ``None`` (with a warning logged) when ``queue`` is not an integer
        queue 1、3 為 ``"learning"``，2 為 ``"review"``，負數為 ``"suspended"``，其他整數為 ``"new"``；
        ``queue`` 不是整數時為 ``None``（並記 warning）
    """
    # A bool is an int too, but it is not a queue. bool 也是 int，但不是 queue。
    if not isinstance(queue, int) or isinstance(queue, bool):
        logger.warning("cardsInfo 的 queue 不是整數（%r），學習狀態未知；AnkiConnect 的回傳格式可能變了", queue)
        return None
    if queue in (1, 3):
        return "learning"
    if queue == 2:
        return "review"
    if queue < 0:
        return "suspended"
    return "new"


def status_by_note(cards_info: list[dict[str, object]]) -> dict[int, StudyStatus | None]:
    """Return the study status of each note's card in a ``cardsInfo`` result.

    回傳 ``cardsInfo`` 結果中每則筆記那張卡的學習狀態。

    Args:
        cards_info: the result of AnkiConnect ``cardsInfo``; entries without ``note`` (cards deleted between search
            and read) are skipped, and a later card of the same note wins
            AnkiConnect ``cardsInfo`` 的結果；沒有 ``note`` 的項目（搜尋與讀取之間被刪的卡）略過，
            同一則筆記以後面的卡為準

    Returns:
        the note ID mapped to its card's status (``None`` when unknown, see :func:`study_status`)
        筆記 ID → 卡片的學習狀態（未知時為 ``None``，見 ``study_status``）
    """
    statuses: dict[int, StudyStatus | None] = {}
    for card in cards_info:
        note_id = card.get("note")
        if isinstance(note_id, int):
            statuses[note_id] = study_status(card.get("queue"))
    return statuses
