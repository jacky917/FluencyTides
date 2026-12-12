"""Tests for the study status read from an Anki queue (``study_status``).

由 Anki queue 判斷學習狀態（``study_status``）的測試。
"""

import logging

import pytest

from app.services.study_status import status_by_note, study_status


@pytest.mark.parametrize(
    ("queue", "expected"),
    [
        (0, "new"),
        (1, "learning"),
        (3, "learning"),
        (2, "review"),
        (-1, "suspended"),
        (-3, "suspended"),
        (4, "new"),  # preview 等其他整數 queue 當作新卡
    ],
)
def test_study_status_by_queue(queue, expected):
    assert study_status(queue) == expected


@pytest.mark.parametrize("queue", [None, "2", True, 1.0])
def test_study_status_is_unknown_and_logged_when_the_queue_is_not_an_integer(queue, caplog):
    """queue 不是整數＝AnkiConnect 契約變了：狀態未知，記 warning，不當成新卡。"""
    with caplog.at_level(logging.WARNING, logger="app.services.study_status"):
        assert study_status(queue) is None
    assert "queue 不是整數" in caplog.text


def test_status_by_note_skips_entries_without_a_note():
    """搜尋後被刪的卡（空物件）沒有 note，略過；沒有 queue 的狀態未知。"""
    infos = [{"note": 1, "queue": 2}, {}, {"note": 2}, {"note": 3, "queue": -1}]
    assert status_by_note(infos) == {1: "review", 2: None, 3: "suspended"}
