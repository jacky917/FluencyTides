"""打開（或關掉）一款遊戲上線版本的 BGM 播放：``story_builds.config.bgm_audio``。

Turn BGM playback of a game's active build on (or off): ``story_builds.config.bgm_audio``.

計畫書 docs/wip/story_bgm_playback_FEAT_2026-12-06.md D7。``bgm_audio`` 和 ``capabilities.bgm`` 是同一個開關；
打開後網頁會請求 ``bgm/<代號>``，所以**音檔要先放到素材資料夾**（本機與正式機）再打開。只改這一個鍵，
``graph``、``stats``、``source_hash`` 都不動，也不必重新擷取。

語料庫是本機與正式站共用的，改了兩邊同時生效。預設乾跑，只列出目前的值；``--apply`` 才寫入，寫入時
要求值和這次執行剛讀到的一樣（讀完之後被別人改過就不寫）。關掉用 ``--off``。

The corpus is shared by the local and production sites, so a change takes
effect on both. Upload the audio files before turning playback on. Dry run by
default; ``--apply`` writes, requiring the value to be unchanged since it was
read; ``--off`` turns playback off.

用法 / Usage::

    python backend/scripts/story/set_bgm_audio.py SabbatOfTheWitch
    python backend/scripts/story/set_bgm_audio.py SabbatOfTheWitch --apply
    python backend/scripts/story/set_bgm_audio.py SabbatOfTheWitch --off --apply
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.story.common import corpus_db  # noqa: E402


def read_active(conn, game_id: str) -> tuple[int, bool | None] | None:
    """上線版本的 ``build_id`` 與目前的 ``bgm_audio``。The active build and its current value.

    Args:
        conn: 語料庫連線（DictCursor）。The corpus connection.
        game_id: 遊戲代號。The game id.

    Returns:
        tuple[int, bool | None] | None: ``(build_id, bgm_audio)``，設定沒有這個鍵或值是 JSON null 時值為
            ``None``；沒有上線版本時為 ``None``。The build and value (``None`` when unset or null), or ``None``.

    Raises:
        SystemExit: 值不是 true、false 或 null（例：字串 ``"true"``），要人工檢查。When the value is not a JSON
            boolean or null.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT build_id, JSON_EXTRACT(config, '$.bgm_audio') AS v FROM story_builds "
                    "WHERE game_id = %s AND status = 'active'", (game_id,))
        row = cur.fetchone()
    if row is None:
        return None
    raw = row["v"]
    raw = raw.decode() if isinstance(raw, bytes) else raw
    values = {None: None, "null": None, "true": True, "false": False}
    if raw not in values:
        raise SystemExit(f"{game_id} 上線版本的 bgm_audio 是無法辨識的值 {raw!r}，請手動檢查設定")
    return int(row["build_id"]), values[raw]


def write_value(conn, build_id: int, value: bool, expected: bool | None) -> None:
    """寫入 ``bgm_audio``，要求目前的值仍是 ``expected``。Write the value if unchanged.

    Args:
        conn: 語料庫連線（不能是 autocommit）。The corpus connection.
        build_id: 版本。The build.
        value: 新的值。The new value.
        expected: 讀到的值（``None`` 表示沒有這個鍵，或值是 JSON null）。The value read before.

    Raises:
        RuntimeError: 更新的列數不是 1（版本不再上線，或值已被改過）；這時回滾。
            When not exactly one row is updated; the change is rolled back.
    """
    # 沒有這個鍵時 JSON_EXTRACT 回 SQL NULL；值是 JSON null 時不是 SQL NULL，要看 JSON_TYPE
    cond = ("(JSON_EXTRACT(config, '$.bgm_audio') IS NULL OR JSON_TYPE(JSON_EXTRACT(config, '$.bgm_audio')) = 'NULL')"
            if expected is None else f"JSON_EXTRACT(config, '$.bgm_audio') = {'true' if expected else 'false'}")
    try:
        with conn.cursor() as cur:
            cur.execute(f"UPDATE story_builds SET config = JSON_SET(config, '$.bgm_audio', {'true' if value else 'false'}) "  # noqa: S608
                        f"WHERE build_id = %s AND status = 'active' AND {cond}", (build_id,))
            if cur.rowcount != 1:
                raise RuntimeError(f"版本 {build_id} 更新了 {cur.rowcount} 列，預期 1 列（不再上線，或值已被改過）")
    except Exception:
        conn.rollback()
        raise
    conn.commit()


def main() -> None:
    """執行命令列。Run the command line."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="打開或關掉上線版本的 BGM 播放（config.bgm_audio）")
    ap.add_argument("game_id", help="遊戲代號，例 SabbatOfTheWitch")
    ap.add_argument("--off", action="store_true", help="關掉（預設是打開）")
    ap.add_argument("--apply", action="store_true", help="真的寫入（預設只列出）")
    args = ap.parse_args()

    print(f"語料庫：{corpus_db.database_name()}")
    conn = corpus_db.connect()
    try:
        found = read_active(conn, args.game_id)
        if found is None:
            raise SystemExit(f"{args.game_id} 沒有上線版本")
        build_id, current = found
        target = not args.off
        print(f"{args.game_id} 上線版本 {build_id}：bgm_audio = {current} → {target}")
        if current is target:
            print("已經是這個值，不用改")
            return
        if not args.apply:
            print("乾跑：沒有寫入。確認音檔已放好後加 --apply")
            return
        write_value(conn, build_id, target, current)
        print("已寫入（本機與正式站同時生效）")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
