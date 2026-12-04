"""Restore the fields that ``migrate_official_zh.py`` rewrote (dry run by default).

把 ``migrate_official_zh.py`` 改寫過的欄位還原（預設只乾跑）。

The backup is the migration's plan file, which holds each field's value
before (``old``) and after (``new``) the migration. A field is written back
to ``old`` only while it still holds ``new``; a field that already holds
``old`` is counted as restored, and one that holds anything else was
edited after the migration, so it is listed and left alone.

備份就是遷移的計畫檔，裡面記了每個欄位遷移前（``old``）與遷移後（``new``）的值。只有欄位
目前仍是 ``new`` 才寫回 ``old``；已經是 ``old`` 的算作已還原；是其他值的代表遷移之後又被
改過，列出來並且不動。

``--execute`` writes through the migration's ``write_checked``: it syncs
first, checks again that every field still holds ``new``, then writes,
reads back and syncs.

``--execute`` 透過遷移腳本的 ``write_checked`` 寫入：先同步、再確認每個欄位仍是
``new``，然後寫入、讀回核對、同步。

Usage (in ``backend``):
    python scripts/local_anki/common/restore_official_zh.py --backup ../build/.../plan_XXXX.json
    python scripts/local_anki/common/restore_official_zh.py --backup ../build/.../plan_XXXX.json --execute
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# Make the backend root importable and load .env before importing app modules.
# 確保 sys.path 包含 backend 根目錄並載入 .env，再匯入 app 模組。
_backend_dir = Path(__file__).resolve().parents[3]
if str(_backend_dir) not in sys.path:
    sys.path.insert(0, str(_backend_dir))
import scripts.common.env  # noqa: E402,F401

from app.infrastructure.anki.client import AnkiClient  # noqa: E402
from scripts.local_anki.common.migrate_official_zh import (  # noqa: E402
    EXIT_OK,
    field_value,
    read_notes,
    write_checked,
)

# Exit code when some fields could not be restored. 有欄位無法還原時的結束碼。
EXIT_INCOMPLETE = 7


@dataclass
class RestorePlan:
    """What a restore would do.

    還原會做的事。

    Attributes:
        restore: ``(note_id, field, old value)`` to write back
            要寫回的 ``(筆記 ID, 欄位, 改前的值)``
        already: the number of fields that already hold their old value
            已經是改前值的欄位數
        conflicts: ``(note_id, field)`` edited after the migration; left alone
            遷移之後又被改過的欄位；不動
        missing: note ids Anki no longer has
            Anki 已經沒有的筆記
    """

    restore: list[tuple[int, str, str]] = field(default_factory=list)
    already: int = 0
    conflicts: list[tuple[int, str]] = field(default_factory=list)
    missing: list[int] = field(default_factory=list)


def plan_restore(changes: list[dict], current: dict[int, str | None | object]) -> RestorePlan:
    """Decide which fields to write back.

    決定哪些欄位要寫回。

    This is pure: ``current`` holds the values read from Anki.

    這是純函式：``current`` 是從 Anki 讀到的值。

    Args:
        changes: the ``changes`` of the plan file; each has ``note_id``,
            ``field``, ``old`` and ``new``
            計畫檔的 ``changes``；每筆有 ``note_id``、``field``、``old``、``new``
        current: ``(note_id, field)`` mapped to the value in Anki now;
            ``None`` when the note is gone
            ``(筆記 ID, 欄位)`` 對應目前 Anki 裡的值；筆記不存在時為 ``None``

    Returns:
        the restore plan
        還原規劃
    """
    plan = RestorePlan()
    for ch in changes:
        nid, name = int(ch["note_id"]), ch["field"]
        value = current.get((nid, name))
        if value is None:
            plan.missing.append(nid)
        elif value == ch["new"]:
            plan.restore.append((nid, name, ch["old"]))
        elif value == ch["old"]:
            plan.already += 1
        else:
            plan.conflicts.append((nid, name))
    return plan


async def run(args: argparse.Namespace) -> int:
    """Read the backup, compare it with Anki, and with ``--execute`` write the old values back.

    讀備份、和 Anki 比對，有 ``--execute`` 時把改前的值寫回去。

    Args:
        args: the parsed arguments
            解析後的參數

    Returns:
        the exit code: what ``write_checked`` returns when writing fails,
        otherwise ``EXIT_INCOMPLETE`` when some fields were edited after the
        migration or their notes are gone, and ``EXIT_OK`` when every field
        holds its old value
        結束碼：寫入失敗時是 ``write_checked`` 的回傳值；否則有欄位在遷移後被改過或筆記
        已不存在時為 ``EXIT_INCOMPLETE``，全部都是改前值時為 ``EXIT_OK``
    """
    backup = Path(args.backup)
    data = json.loads(backup.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "changes" not in data:
        print(f"❌ {backup} 不是 migrate_official_zh.py 寫出的 plan_*.json（沒有 changes）")
        return EXIT_INCOMPLETE
    changes, game_id = data["changes"], data.get("game_id", "<遊戲代號>")
    client = AnkiClient()
    try:
        notes = await read_notes(client, sorted({int(c["note_id"]) for c in changes}))
        current = {
            (int(c["note_id"]), c["field"]): field_value(notes[int(c["note_id"])], c["field"])
            for c in changes if int(c["note_id"]) in notes
        }
        plan = plan_restore(changes, current)
        print(f"備份 {backup}：{len(changes)} 個欄位")
        print(f"   要寫回 {len(plan.restore)}、已是改前值 {plan.already}、"
              f"遷移後又被改過（不動）{len(plan.conflicts)}、筆記已不存在 {len(plan.missing)}")
        for nid, name in plan.conflicts[:20]:
            print(f"   不動 note {nid} {name}：目前的值不是遷移寫入的值")
        if plan.missing:
            print(f"   筆記已不存在：{plan.missing[:20]}{' …' if len(plan.missing) > 20 else ''}")
        incomplete = EXIT_INCOMPLETE if plan.conflicts or plan.missing else EXIT_OK
        if not args.execute:
            print("（乾跑；加 --execute 才會寫回 Anki）")
            return EXIT_OK
        if not plan.restore:
            print("沒有要寫回的欄位。")
            return incomplete
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        new_by_field = {(int(c["note_id"]), c["field"]): c["new"] for c in changes}
        expected_now = [(nid, name, new_by_field[(nid, name)]) for nid, name, _ in plan.restore]
        code = await write_checked(client, plan.restore, expected_now, backup.parent, f"restore_{stamp}",
                                   f"python scripts/local_anki/common/migrate_official_zh.py --game {game_id} --execute"
                                   "（先不加 --execute 乾跑確認）")
        return code if code != EXIT_OK else incomplete
    finally:
        await client.close()


def main() -> None:
    """Parse the arguments and run the restore.

    解析參數並執行還原。
    """
    parser = argparse.ArgumentParser(description="依 migrate_official_zh.py 的計畫檔把欄位還原（預設乾跑）")
    parser.add_argument("--backup", required=True, help="migrate_official_zh.py 寫出的 plan_*.json")
    parser.add_argument("--execute", action="store_true", help="正式寫回 Anki；沒有這個參數一律只乾跑")
    args = parser.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
