"""一次性遷移：語料庫裡的素材路徑改成相對於遊戲素材根目錄。

One-off migration: store asset paths relative to each game's asset root.

計畫書 docs/wip/story_assets_vendor_layer_FEAT_2026-12-06.md D2、D5。素材的根目錄（``story/<廠商>/<遊戲代號>``）
改由遊戲適配器的 ``asset_root()`` 決定，資料庫只存根目錄底下的部分：

- ``story_builds.config`` 的 ``saves.template``：``story/SabbatOfTheWitch/templates/quick.jpg`` → ``templates/quick.jpg``
  （去掉開頭的 ``story/<遊戲代號>/``；已經是適配器根目錄開頭的也去掉）。退役的版本一起改。
  ``graph``、``stats``、``source_hash`` 都不動。
- ``game_profiles`` 的 ``voice_dir``／``avatar_dir``：``yuzusoft/<遊戲代號>/voice``、``<遊戲代號>/voices`` 這類完整路徑
  → ``voices``／``avatars``。最後一段不是 voice(s)／avatar(s) 的值不認得，只列出、不改。

已經是相對值的跳過，所以可以重跑。預設乾跑，只列出每個值改前改後的樣子；``--apply`` 才寫入，寫入前把
要改的值存成 JSON（``--backup``），``--restore <檔案>`` 依備份改回原值。有不認得的值時 ``--apply`` 不寫入、
以錯誤結束，先處理那些值再跑。每次更新都帶「目前的值必須是預期的值」的條件（寫入時是原值，還原時是遷移後
的值），對不上就整批回滾；還原時備份檔的語料庫名稱也必須和目前連線的相同。

Dry run by default; ``--apply`` writes after saving a JSON backup of the
values to change, and ``--restore <file>`` puts those values back. Values
that are already relative are skipped, so re-running is safe. ``--apply``
refuses to write while any value is unrecognised. Every update requires the
current value to be the expected one (the old value when applying, the
migrated value when restoring) and rolls the whole batch back otherwise; a
restore also requires the backup's database to be the connected one.

用法 / Usage::

    python backend/scripts/story/migrate_relative_paths.py
    python backend/scripts/story/migrate_relative_paths.py --apply --backup build/migrate_relative_paths_backup.json
    python backend/scripts/story/migrate_relative_paths.py --restore build/migrate_relative_paths_backup.json
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.story.common import corpus_db  # noqa: E402

from app.services.story.registry import find_story_game  # noqa: E402

#: ``game_profiles`` 的欄位 → 遷移後的值，以及原值最後一段可以是哪些名稱。Column → new value and accepted tails.
PROFILE_TARGETS: dict[str, tuple[str, tuple[str, ...]]] = {
    "voice_dir": ("voices", ("voice", "voices")),
    "avatar_dir": ("avatars", ("avatar", "avatars")),
}


@dataclass(frozen=True)
class Change:
    """一個要改的值。One value to change.

    Attributes:
        table: ``story_builds`` 或 ``game_profiles``。The table.
        key: 列的鍵（``build_id`` 或 ``game_id``）。The row key.
        column: 欄位（``saves.template`` 表示 ``config`` 裡的那一項）。The column.
        game_id: 遊戲代號。The game id.
        old: 改前的值。The old value.
        new: 改後的值。The new value.
    """

    table: str
    key: str
    column: str
    game_id: str
    old: str
    new: str


def relative_template(game_id: str, template: str) -> str | None:
    """把完整的樣板物件鍵改成相對鍵；已經是相對鍵時回傳 ``None``。

    Turn a full template object key into one relative to the game's root; ``None`` if it already is.

    Args:
        game_id: 遊戲代號。The game id.
        template: ``saves.template`` 的值。The stored template key.

    Returns:
        str | None: 相對鍵（例 ``templates/quick.jpg``）；不用改時為 ``None``。The relative key, or ``None``.

    Raises:
        ValueError: 以 ``story/`` 開頭、但不是這款遊戲的根目錄。When it starts with ``story/`` but not with
            this game's root.
    """
    if not template.startswith("story/"):
        return None
    prefixes = [f"story/{game_id}/"]
    game = find_story_game(game_id)
    if game is not None:
        prefixes.insert(0, f"{game.asset_root()}/")
    for prefix in prefixes:
        if template.startswith(prefix) and len(template) > len(prefix):
            return template[len(prefix):]
    raise ValueError(f"{game_id} 的存檔樣板 {template!r} 不在這款遊戲的資料夾底下，不知道怎麼改")


def relative_profile_dir(column: str, value: str | None) -> str | None:
    """把 ``game_profiles`` 的完整資料夾改成相對值；不用改（空值或已經是目標值）時回傳 ``None``。

    Turn a full ``game_profiles`` folder into the relative value; ``None`` when nothing changes.

    Args:
        column: ``voice_dir`` 或 ``avatar_dir``。The column.
        value: 目前的值。The stored value.

    Returns:
        str | None: ``voices``／``avatars``；空值或已經是目標值時為 ``None``。The new value, or ``None``.

    Raises:
        ValueError: 最後一段不是認得的名稱（例如另外取名的資料夾），不猜。When the last segment is unexpected.
    """
    target, tails = PROFILE_TARGETS[column]
    if not value or value == target:
        return None
    tail = value.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if tail not in tails:
        raise ValueError(f"{column}={value!r} 的最後一段不是 {'／'.join(tails)}，不知道該改成什麼")
    return target


def plan(builds: list[dict], profiles: list[dict]) -> tuple[list[Change], list[str]]:
    """算出要改的值。Work out the changes.

    Args:
        builds: ``story_builds`` 的 ``build_id``、``game_id``、``template``（沒有存檔設定時為 ``None``）。
            Build rows with their template.
        profiles: ``game_profiles`` 的 ``game_id``、``voice_dir``、``avatar_dir``。Profile rows.

    Returns:
        tuple[list[Change], list[str]]: 要改的值，以及不認得、不改的值的說明。Changes and problems.
    """
    changes: list[Change] = []
    problems: list[str] = []
    for row in builds:
        template = row.get("template")
        if not template:
            continue
        try:
            new = relative_template(row["game_id"], template)
        except ValueError as exc:
            problems.append(f"story_builds {row['build_id']}：{exc}")
            continue
        if new is not None:
            changes.append(Change("story_builds", str(row["build_id"]), "saves.template", row["game_id"], template, new))
    for row in profiles:
        for column in PROFILE_TARGETS:
            try:
                new = relative_profile_dir(column, row.get(column))
            except ValueError as exc:
                problems.append(f"game_profiles {row['game_id']}：{exc}")
                continue
            if new is not None:
                changes.append(Change("game_profiles", row["game_id"], column, row["game_id"], row[column], new))
    return changes, problems


def read_rows(conn) -> tuple[list[dict], list[dict]]:
    """讀出 ``story_builds`` 的樣板與 ``game_profiles`` 的資料夾。Read the current values.

    Args:
        conn: 語料庫連線（DictCursor）。The corpus connection.

    Returns:
        tuple[list[dict], list[dict]]: ``story_builds`` 的 ``build_id``、``game_id``、``status``、``template``
            （沒有存檔設定時為 ``None``），以及 ``game_profiles`` 的 ``game_id``、``voice_dir``、``avatar_dir``。
            Build rows with their template, and profile rows.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT build_id, game_id, status, "
                    "JSON_UNQUOTE(JSON_EXTRACT(config, '$.saves.template')) AS template "
                    "FROM story_builds ORDER BY build_id")
        builds = list(cur.fetchall())
        cur.execute("SELECT game_id, voice_dir, avatar_dir FROM game_profiles ORDER BY game_id")
        profiles = list(cur.fetchall())
    for row in builds:
        if row["template"] in ("null", ""):
            row["template"] = None
    return builds, profiles


def write_values(conn, changes: list[Change], *, use_old: bool = False) -> None:
    """在同一個交易裡寫入；``use_old`` 時寫回原值（還原用）。Write the new (or old) values in one transaction.

    每次更新都要求目前的值是預期的值：寫入時是 ``old``，還原時是 ``new``。所以乾跑之後值被別人改過、
    或備份檔不是這個語料庫的，都不會蓋過去。
    Each update requires the current value to be the expected one (``old`` when
    applying, ``new`` when restoring), so values changed since the dry run, or a
    backup from another database, are never overwritten.

    Args:
        conn: 語料庫連線（不能是 autocommit）。The corpus connection, not in autocommit mode.
        changes: 要寫的值。The changes.
        use_old: 寫 ``old`` 而不是 ``new``。Write ``old`` instead of ``new``.

    Raises:
        RuntimeError: 某個值更新的列數不是 1（列已被刪，或目前的值不是預期的值）；這時整批回滾、不提交。
            When an update does not touch exactly one row; the whole batch is rolled back.
    """
    try:
        with conn.cursor() as cur:
            for change in changes:
                value, expected = (change.old, change.new) if use_old else (change.new, change.old)
                if change.table == "story_builds":
                    cur.execute("UPDATE story_builds SET config = JSON_SET(config, '$.saves.template', %s) "
                                "WHERE build_id = %s "
                                "AND JSON_UNQUOTE(JSON_EXTRACT(config, '$.saves.template')) = %s",
                                (value, int(change.key), expected))
                elif change.column in PROFILE_TARGETS:
                    # 欄位名稱只能來自 PROFILE_TARGETS（備份檔是外部輸入，不直接接進 SQL）
                    cur.execute(f"UPDATE game_profiles SET {change.column} = %s "  # noqa: S608
                                f"WHERE game_id = %s AND {change.column} = %s",
                                (value, change.key, expected))
                else:
                    raise RuntimeError(f"不認得的欄位：{change.table}.{change.column}")
                if cur.rowcount != 1:
                    raise RuntimeError(
                        f"{change.table} {change.key} 的 {change.column} 更新了 {cur.rowcount} 列，預期 1 列"
                        f"（列已不存在，或目前的值不是 {expected!r}）")
    except Exception:
        conn.rollback()
        raise
    conn.commit()


def print_changes(changes: list[Change], problems: list[str]) -> None:
    """列出改前改後。Print the changes."""
    if not changes and not problems:
        print("沒有要改的值（都已經是相對路徑）")
    elif not changes:
        print("沒有可以自動改的值")
    for c in changes:
        print(f"{c.table} {c.key} {c.column}：{c.old} → {c.new}")
    for p in problems:
        print(f"⚠ 不改：{p}")


def main() -> None:
    """執行命令列。Run the command line."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="語料庫的素材路徑改成相對於遊戲素材根目錄（一次性遷移）")
    ap.add_argument("--apply", action="store_true", help="真的寫入（預設只列出改前改後）")
    ap.add_argument("--backup", type=Path,
                    default=Path(f"migrate_relative_paths_backup_{datetime.now():%Y%m%d_%H%M%S}.json"),
                    help="--apply 時把原值存到這個 JSON 檔（預設目前目錄下帶時間的檔名）")
    ap.add_argument("--restore", type=Path, help="依備份檔把值改回原值")
    args = ap.parse_args()

    print(f"語料庫：{corpus_db.database_name()}")
    conn = corpus_db.connect()
    try:
        if args.restore:
            backup = json.loads(args.restore.read_text(encoding="utf-8"))
            if backup.get("database") != corpus_db.database_name():
                raise SystemExit(f"備份檔是語料庫 {backup.get('database')!r} 的，目前連線的是 "
                                 f"{corpus_db.database_name()!r}，不還原")
            changes = [Change(**c) for c in backup["changes"]]
            for c in changes:
                print(f"還原 {c.table} {c.key} {c.column}：{c.new} → {c.old}")
            write_values(conn, changes, use_old=True)
            print(f"已還原 {len(changes)} 個值")
            return
        builds, profiles = read_rows(conn)
        changes, problems = plan(builds, profiles)
        print_changes(changes, problems)
        if not args.apply:
            print("乾跑：沒有寫入。確認無誤後加 --apply")
            return
        if problems:
            raise SystemExit(f"有 {len(problems)} 個值不認得（上面 ⚠ 的那些），沒有寫入；"
                             "先手動改好或確認原因再跑 --apply")
        if not changes:
            return
        if args.backup.exists():
            raise SystemExit(f"備份檔 {args.backup} 已經存在，換一個檔名，免得蓋掉上一次的原值")
        args.backup.write_text(json.dumps({"database": corpus_db.database_name(),
                                           "created_at": datetime.now().isoformat(timespec="seconds"),
                                           "changes": [asdict(c) for c in changes]},
                                          ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"原值已備份到 {args.backup.resolve()}")
        write_values(conn, changes)
        print(f"已寫入 {len(changes)} 個值。還原：python backend/scripts/story/migrate_relative_paths.py "
              f"--restore \"{args.backup.resolve()}\"")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
