"""The study status of a card, read from its Anki queue.

由 Anki 的 queue 判斷卡片的學習狀態。

Shared by the relation graph, the topic tree and the card list, so the three show the same status for the same
card (``docs/wip/outline_shared_component_FEAT_2026-12-08.md`` D5).

關聯圖譜、主題樹與卡片清單共用，同一張卡在三處顯示的狀態一致
（``docs/wip/outline_shared_component_FEAT_2026-12-08.md`` D5）。
"""

from typing import Literal

#: A card's study status.
#: 卡片的學習狀態。
StudyStatus = Literal["new", "learning", "review", "suspended"]


def study_status(queue: object) -> StudyStatus:
    """Return the study status of a card in the given Anki queue.

    回傳位於指定 Anki queue 的卡片的學習狀態。

    Anki's queues: ``0`` new, ``1`` learning, ``2`` review, ``3`` relearning (day learning), negative values
    suspended or buried.

    Anki 的 queue：``0`` 新卡、``1`` 學習中、``2`` 複習、``3`` 重新學習（跨日學習），負數為暫停或擱置。

    Args:
        queue: the ``queue`` of AnkiConnect ``cardsInfo``; anything that is not an integer counts as new
            AnkiConnect ``cardsInfo`` 的 ``queue``；不是整數時當作新卡

    Returns:
        ``"learning"`` for queues 1 and 3, ``"review"`` for 2, ``"suspended"`` for negative queues, otherwise
        ``"new"``
        queue 1、3 為 ``"learning"``，2 為 ``"review"``，負數為 ``"suspended"``，其餘為 ``"new"``
    """
    # A bool is an int too, but it is not a queue. bool 也是 int，但不是 queue。
    if not isinstance(queue, int) or isinstance(queue, bool):
        return "new"
    if queue in (1, 3):
        return "learning"
    if queue == 2:
        return "review"
    if queue < 0:
        return "suspended"
    return "new"


def status_by_note(cards_info: list[dict[str, object]]) -> dict[int, StudyStatus]:
    """Return the study status of each note's card in a ``cardsInfo`` result.

    回傳 ``cardsInfo`` 結果中每則筆記那張卡的學習狀態。

    Args:
        cards_info: the result of AnkiConnect ``cardsInfo``; entries without ``note`` (cards deleted between search
            and read) are skipped, and a later card of the same note wins
            AnkiConnect ``cardsInfo`` 的結果；沒有 ``note`` 的項目（搜尋與讀取之間被刪的卡）略過，
            同一則筆記以後面的卡為準

    Returns:
        the note ID mapped to its card's status
        筆記 ID → 卡片的學習狀態
    """
    statuses: dict[int, StudyStatus] = {}
    for card in cards_info:
        note_id = card.get("note")
        if isinstance(note_id, int):
            statuses[note_id] = study_status(card.get("queue"))
    return statuses
