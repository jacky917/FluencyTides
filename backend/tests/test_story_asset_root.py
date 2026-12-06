"""遊戲素材的根目錄（``StoryGame.vendor``、``asset_root()``、``asset_key()``）與一次性遷移腳本的判斷。

docs/wip/story_assets_vendor_layer_FEAT_2026-12-06.md D1、D5。
"""

import json

import pytest

from app.services.story.base import StoryGame
from app.services.story.registry import find_story_game, get_story_game, require_story_game
from scripts.story import migrate_relative_paths as mig


def _game(game_id: str, vendor: str = "") -> StoryGame:
    game = StoryGame()
    game.game_id, game.vendor = game_id, vendor
    return game


def test_asset_root_with_and_without_vendor():
    assert _game("G", "acme").asset_root() == "story/acme/G"
    assert _game("G", "acme").asset_key("thumbs/ab.jpg") == "story/acme/G/thumbs/ab.jpg"
    assert _game("G").asset_root() == "story/G"
    assert _game("G").asset_key("templates/quick.jpg") == "story/G/templates/quick.jpg"


@pytest.mark.parametrize("game_id", ["SabbatOfTheWitch", "SenrenBanka", "DracuRiot"])
def test_registered_games_live_under_yuzusoft(game_id):
    assert find_story_game(game_id) is get_story_game(game_id)
    assert get_story_game(game_id).asset_root() == f"story/yuzusoft/{game_id}"


def test_unregistered_game_falls_back_only_in_get_story_game():
    assert find_story_game("NoSuchGame") is None
    assert get_story_game("NoSuchGame").asset_root() == "story/NoSuchGame"
    with pytest.raises(LookupError, match="NoSuchGame 沒有遊戲適配器"):
        require_story_game("NoSuchGame")
    assert require_story_game("SenrenBanka") is get_story_game("SenrenBanka")


# ---------- 遷移腳本 ----------


def test_relative_template_strips_the_game_folder_and_skips_relative_ones():
    assert mig.relative_template("SabbatOfTheWitch", "story/SabbatOfTheWitch/templates/quick.jpg") == "templates/quick.jpg"
    # 已經是新的完整鍵（根目錄有廠商）也去掉
    assert mig.relative_template("SenrenBanka", "story/yuzusoft/SenrenBanka/templates/quick.bmp") == "templates/quick.bmp"
    assert mig.relative_template("SenrenBanka", "templates/quick.bmp") is None
    with pytest.raises(ValueError, match="不在這款遊戲的資料夾"):
        mig.relative_template("SenrenBanka", "story/SabbatOfTheWitch/templates/quick.jpg")


def test_relative_profile_dir_maps_known_tails_only():
    assert mig.relative_profile_dir("voice_dir", "yuzusoft/SabbatOfTheWitch/voice") == "voices"
    assert mig.relative_profile_dir("voice_dir", "SenrenBanka/voices") == "voices"
    assert mig.relative_profile_dir("avatar_dir", "yuzusoft\\SenrenBanka\\avatar\\") == "avatars"
    assert mig.relative_profile_dir("voice_dir", "voices") is None
    assert mig.relative_profile_dir("avatar_dir", None) is None
    with pytest.raises(ValueError, match="最後一段"):
        mig.relative_profile_dir("voice_dir", "yuzusoft/X/audio")


def test_plan_lists_changes_skips_relative_rows_and_reports_unknown_ones():
    builds = [
        {"build_id": 1, "game_id": "SabbatOfTheWitch", "template": "story/SabbatOfTheWitch/templates/quick.jpg"},
        {"build_id": 2, "game_id": "SabbatOfTheWitch", "template": "templates/quick.jpg"},
        {"build_id": 3, "game_id": "SenrenBanka", "template": None},
        {"build_id": 4, "game_id": "SenrenBanka", "template": "story/Other/templates/quick.bmp"},
    ]
    profiles = [
        {"game_id": "SabbatOfTheWitch", "voice_dir": "yuzusoft/SabbatOfTheWitch/voice", "avatar_dir": "avatars"},
        {"game_id": "SenrenBanka", "voice_dir": "SenrenBanka/odd", "avatar_dir": "SenrenBanka/avatars"},
    ]
    changes, problems = mig.plan(builds, profiles)
    assert [(c.table, c.key, c.column, c.new) for c in changes] == [
        ("story_builds", "1", "saves.template", "templates/quick.jpg"),
        ("game_profiles", "SabbatOfTheWitch", "voice_dir", "voices"),
        ("game_profiles", "SenrenBanka", "avatar_dir", "avatars"),
    ]
    assert len(problems) == 2 and "story_builds 4" in problems[0] and "SenrenBanka/odd" in problems[1]


class _Cursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def rowcount(self):
        return self.conn.rowcount

    def execute(self, sql, params):
        self.conn.log.append((" ".join(sql.split()), params))


class _Conn:
    """假的語料庫連線：記下每次 UPDATE 的 SQL 與參數。Fake connection that records each UPDATE."""

    def __init__(self, rowcount=1):
        self.log, self.rowcount = [], rowcount
        self.committed = self.rolled_back = self.closed = False

    def cursor(self):
        return _Cursor(self)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


CHANGE = mig.Change("story_builds", "1", "saves.template", "G", "story/G/templates/q.jpg", "templates/q.jpg")
PROFILE = mig.Change("game_profiles", "G", "voice_dir", "G", "yuzusoft/G/voice", "voices")


def test_write_values_requires_the_expected_current_value():
    """寫入時條件是原值，還原時條件是遷移後的值；欄位名稱接在 SET 與 WHERE。"""
    conn = _Conn()
    mig.write_values(conn, [CHANGE, PROFILE])
    (build_sql, build_params), (profile_sql, profile_params) = conn.log
    assert build_sql.startswith("UPDATE story_builds SET config = JSON_SET(config, '$.saves.template', %s)")
    assert "JSON_UNQUOTE(JSON_EXTRACT(config, '$.saves.template')) = %s" in build_sql
    assert build_params == ("templates/q.jpg", 1, "story/G/templates/q.jpg")
    assert profile_sql == "UPDATE game_profiles SET voice_dir = %s WHERE game_id = %s AND voice_dir = %s"
    assert profile_params == ("voices", "G", "yuzusoft/G/voice")
    assert conn.committed and not conn.rolled_back

    restored = _Conn()
    mig.write_values(restored, [CHANGE, PROFILE], use_old=True)
    assert [params for _, params in restored.log] == [
        ("story/G/templates/q.jpg", 1, "templates/q.jpg"), ("yuzusoft/G/voice", "G", "voices")]


def test_write_values_rolls_back_when_a_row_does_not_match():
    """列已被刪或值被別人改過（更新 0 列）時整批回滾、不提交。"""
    conn = _Conn(rowcount=0)
    with pytest.raises(RuntimeError, match="更新了 0 列"):
        mig.write_values(conn, [CHANGE, PROFILE])
    assert conn.rolled_back and not conn.committed
    assert len(conn.log) == 1  # 第一個就失敗，後面的不再執行


def test_write_values_refuses_unknown_columns_from_a_backup():
    """備份檔是外部輸入：不認得的欄位不接進 SQL。"""
    conn = _Conn()
    bad = mig.Change("game_profiles", "G", "game_id = 'x', voice_dir", "G", "a", "b")
    with pytest.raises(RuntimeError, match="不認得的欄位"):
        mig.write_values(conn, [bad])
    assert conn.log == [] and conn.rolled_back and not conn.committed


# ---------- 命令列（main） ----------

BUILDS = [{"build_id": 1, "game_id": "SabbatOfTheWitch", "status": "retired",
           "template": "story/SabbatOfTheWitch/templates/quick.jpg"}]
PROFILES = [{"game_id": "SabbatOfTheWitch", "voice_dir": "yuzusoft/SabbatOfTheWitch/voice", "avatar_dir": "avatars"}]


@pytest.fixture
def cli(monkeypatch, tmp_path):
    """把 main() 接到假的連線與固定的資料列，回傳執行函式。Run main() against a fake connection."""
    state = {"rows": (BUILDS, PROFILES), "database": "corpus_a", "conns": []}

    def connect():
        conn = _Conn()
        state["conns"].append(conn)
        return conn

    monkeypatch.setattr(mig.corpus_db, "connect", connect)
    monkeypatch.setattr(mig.corpus_db, "database_name", lambda: state["database"])
    monkeypatch.setattr(mig, "read_rows", lambda conn: state["rows"])
    monkeypatch.chdir(tmp_path)

    def run(*argv):
        monkeypatch.setattr("sys.argv", ["migrate_relative_paths.py", *argv])
        mig.main()
        return state["conns"][-1]

    run.state = state
    return run


def test_dry_run_writes_nothing(cli, tmp_path, capsys):
    conn = cli()
    assert conn.log == [] and not conn.committed and conn.closed
    assert list(tmp_path.iterdir()) == []
    out = capsys.readouterr().out
    assert "story/SabbatOfTheWitch/templates/quick.jpg → templates/quick.jpg" in out and "乾跑" in out


def test_apply_backs_up_then_writes_and_restore_puts_values_back(cli, tmp_path):
    backup = tmp_path / "backup.json"
    conn = cli("--apply", "--backup", str(backup))
    data = json.loads(backup.read_text(encoding="utf-8"))
    assert data["database"] == "corpus_a"
    assert [(c["column"], c["old"], c["new"]) for c in data["changes"]] == [
        ("saves.template", "story/SabbatOfTheWitch/templates/quick.jpg", "templates/quick.jpg"),
        ("voice_dir", "yuzusoft/SabbatOfTheWitch/voice", "voices"),
    ]
    assert [params[0] for _, params in conn.log] == ["templates/quick.jpg", "voices"]
    assert conn.committed and conn.closed

    restored = cli("--restore", str(backup))
    assert [params for _, params in restored.log] == [
        ("story/SabbatOfTheWitch/templates/quick.jpg", 1, "templates/quick.jpg"),
        ("yuzusoft/SabbatOfTheWitch/voice", "SabbatOfTheWitch", "voices"),
    ]
    assert restored.committed


def test_apply_refuses_to_overwrite_an_existing_backup(cli, tmp_path):
    backup = tmp_path / "backup.json"
    backup.write_text("上一次的原值", encoding="utf-8")
    with pytest.raises(SystemExit, match="已經存在"):
        cli("--apply", "--backup", str(backup))
    assert backup.read_text(encoding="utf-8") == "上一次的原值"
    assert cli.state["conns"][-1].log == []


def test_apply_refuses_to_write_while_values_are_unrecognised(cli, tmp_path):
    cli.state["rows"] = (BUILDS, [{**PROFILES[0], "voice_dir": "yuzusoft/SabbatOfTheWitch/audio"}])
    backup = tmp_path / "backup.json"
    with pytest.raises(SystemExit, match="1 個值不認得"):
        cli("--apply", "--backup", str(backup))
    assert cli.state["conns"][-1].log == [] and not backup.exists()


def test_restore_refuses_a_backup_from_another_database(cli, tmp_path):
    backup = tmp_path / "backup.json"
    cli("--apply", "--backup", str(backup))
    cli.state["database"] = "corpus_b"
    with pytest.raises(SystemExit, match="corpus_a"):
        cli("--restore", str(backup))
    assert cli.state["conns"][-1].log == [] and cli.state["conns"][-1].closed
