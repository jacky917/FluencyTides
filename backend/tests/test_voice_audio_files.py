"""Uploading audio files (mp3, m4a …) as well as voice messages.

除了語音訊息，也能上傳音檔（mp3、m4a 等）。

The upload of the more menu (the ``add_audio`` state) takes audio files sent as music or as a file; recording
evaluation keeps taking voice messages only. The stored file keeps the audio's suffix.

「⋯」選單的上傳（``add_audio`` 狀態）收以音樂或檔案傳的音檔；錄音評分照舊只收語音訊息。存下的檔案保留音檔的副檔名。
"""

import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest

from app.bot.handlers import voice


def message(voice_file=None, audio=None, document=None):
    msg = mock.MagicMock()
    msg.voice, msg.audio, msg.document = voice_file, audio, document
    msg.chat.id = 42
    msg.reply = mock.AsyncMock()
    return msg


def media(name, mime, file_id="f1"):
    return SimpleNamespace(file_id=file_id, file_name=name, mime_type=mime)


@pytest.mark.parametrize(
    ("msg", "expected"),
    [
        (message(voice_file=SimpleNamespace(file_id="v1")), ("v1", ".ogg")),
        (message(audio=media("Song.MP3", "audio/mpeg")), ("f1", ".mp3")),
        (message(document=media("clip.m4a", "application/octet-stream")), ("f1", ".m4a")),
        (message(document=media(None, "audio/mpeg")), ("f1", ".mp3")),
        (message(document=media("notes.pdf", "application/pdf")), None),
        (message(audio=media("track.xyz", "audio/x-unknown")), None),
    ],
)
def test_the_audio_and_its_suffix_are_read(msg, expected):
    assert voice._incoming_audio(msg) == expected


def handle_file(msg, state):
    states = mock.MagicMock()
    states.get_state.return_value = state
    with mock.patch.object(voice, "process_voice_handler", mock.AsyncMock()) as store:
        asyncio.run(voice.process_audio_file_handler(msg, mock.MagicMock(), mock.MagicMock(), states))
    return store


def test_an_mp3_while_waiting_for_an_upload_is_stored():
    msg = message(audio=media("a.mp3", "audio/mpeg"))
    store = handle_file(msg, SimpleNamespace(action="add_audio"))
    store.assert_awaited_once()
    msg.reply.assert_not_awaited()


def test_recording_evaluation_takes_voice_messages_only():
    msg = message(audio=media("a.mp3", "audio/mpeg"))
    store = handle_file(msg, SimpleNamespace(action="recording"))
    store.assert_not_awaited()
    assert "語音訊息" in msg.reply.await_args.args[0]


def test_a_file_that_is_not_audio_is_refused_and_the_wait_kept():
    msg = message(document=media("notes.pdf", "application/pdf"))
    store = handle_file(msg, SimpleNamespace(action="add_audio"))
    store.assert_not_awaited()
    assert "mp3" in msg.reply.await_args.args[0]


def test_a_file_without_a_waiting_upload_points_back_to_the_more_button():
    msg = message(audio=media("a.mp3", "audio/mpeg"))
    store = handle_file(msg, None)
    store.assert_not_awaited()
    assert "「⋯」" in msg.reply.await_args.args[0]
