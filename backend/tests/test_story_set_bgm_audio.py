"""BGM 開關腳本的讀值與寫入條件測試（假連線，不碰語料庫）。

Tests for ``scripts/story/set_bgm_audio.py``: how the stored JSON value is
read, and that the write is guarded by the value that was read (including a
JSON ``null``), with a rollback when no row matches.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.story.set_bgm_audio import read_active, write_value  # noqa: E402


class _Cursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = conn.rowcount

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params):
        self.conn.sql.append(sql)

    def fetchone(self):
        return self.conn.row


class _Conn:
    def __init__(self, row=None, rowcount=1):
        self.row, self.rowcount = row, rowcount
        self.sql: list[str] = []
        self.committed = self.rolled_back = False

    def cursor(self):
        return _Cursor(self)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


@pytest.mark.parametrize(("raw", "expected"), [
    (None, None), ("null", None), ("true", True), ("false", False), (b"true", True),
])
def test_read_active_maps_json_values(raw, expected):
    assert read_active(_Conn({"build_id": 2, "v": raw}), "G") == (2, expected)


def test_read_active_without_an_active_build():
    assert read_active(_Conn(None), "G") is None


@pytest.mark.parametrize("raw", ['"true"', "1", "0"])
def test_read_active_rejects_unknown_values(raw):
    with pytest.raises(SystemExit, match="手動檢查"):
        read_active(_Conn({"build_id": 2, "v": raw}), "G")


def test_write_value_guards_unset_or_json_null():
    conn = _Conn()
    write_value(conn, 2, True, None)
    sql = conn.sql[0]
    assert "IS NULL" in sql and "JSON_TYPE" in sql and "= 'NULL'" in sql
    assert "JSON_SET(config, '$.bgm_audio', true)" in sql and conn.committed


def test_write_value_guards_the_boolean_read():
    conn = _Conn()
    write_value(conn, 2, False, True)
    assert "JSON_EXTRACT(config, '$.bgm_audio') = true" in conn.sql[0] and conn.committed


def test_write_value_rolls_back_when_the_value_changed():
    conn = _Conn(rowcount=0)
    with pytest.raises(RuntimeError, match="預期 1 列"):
        write_value(conn, 2, True, False)
    assert conn.rolled_back and not conn.committed
