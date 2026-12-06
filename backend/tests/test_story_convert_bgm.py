"""BGM 轉檔腳本的對照規則測試（不實際呼叫 ffmpeg）。

Tests for ``scripts/story/convert_bgm.py``: matching sources to codes
case-insensitively, finding ``.sli`` loop files in extra folders, and the
ffmpeg command line (no audio is converted).
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.story.convert_bgm import _sli_names, ffmpeg_command, find_sli, plan_jobs  # noqa: E402


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def test_plan_jobs_matches_codes_case_insensitively(tmp_path):
    src = tmp_path / "bgm"
    files = [_touch(src / n) for n in ("bgm01.opus", "BGM02.opus", "BGM51v.opus", "SE01.opus")]
    _touch(src / "BGM02.opus.sli")
    _touch(tmp_path / "adult" / "bgm01.opus.sli")
    jobs, extras, missing = plan_jobs(files, {"BGM01", "BGM02", "BGM51V", "BGM99"}, [tmp_path / "adult"])
    assert [(j.code, j.source.name, j.sli.name if j.sli else None) for j in jobs] == [
        ("BGM01", "bgm01.opus", "bgm01.opus.sli"),  # .sli 在另一個資料夾
        ("BGM02", "BGM02.opus", "BGM02.opus.sli"),
        ("BGM51V", "BGM51v.opus", None),  # 沒有循環點
    ]
    assert [p.name for p in extras] == ["SE01.opus"]
    assert missing == ["BGM99"]


def test_plan_jobs_rejects_two_sources_for_one_code(tmp_path):
    files = [_touch(tmp_path / "BGM02.opus"), _touch(tmp_path / "bgm02.ogg")]
    with pytest.raises(ValueError, match="BGM02"):
        plan_jobs(files, {"BGM02"}, [])


def test_find_sli_prefers_the_source_folder_and_accepts_a_bare_stem(tmp_path):
    src = _touch(tmp_path / "a" / "BGM05.ogg")
    other = _touch(tmp_path / "b" / "BGM05.ogg.sli")
    assert find_sli(src, [tmp_path / "b"]) == other
    bare = _touch(tmp_path / "a" / "BGM05.sli")
    _sli_names.cache_clear()  # 資料夾清單有快取；測試中途加了檔案
    assert find_sli(src, [tmp_path / "b"]) == bare
    assert find_sli(_touch(tmp_path / "a" / "BGM06.ogg"), [tmp_path / "missing"]) is None


def test_ffmpeg_command_keeps_the_sample_rate():
    cmd = ffmpeg_command(Path("in.opus"), Path("out.ogg"))
    assert cmd[:2] == ["ffmpeg", "-v"] and "libvorbis" in cmd and cmd[cmd.index("-q:a") + 1] == "6"
    assert "-ar" not in cmd  # 不重新取樣，.sli 的取樣點才對得上
    assert cmd[cmd.index("-f") + 1] == "ogg"  # 輸出檔名是 .ogg.part，格式要明確指定
