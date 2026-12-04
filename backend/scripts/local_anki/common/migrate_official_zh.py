"""Replace the LLM translations on a game's verb child cards with the official text (dry run by default).

把一款遊戲既有動詞子卡上的 LLM 翻譯換成官方繁體中文（預設只乾跑）。

For every ``card_gen_log`` record of the game, the context is rebuilt with
``ContextBuilder.build(..., include_official_zh=True)`` using the same
context sizes as the two ``generate_child_cards.py`` scripts, then the
Context card's ``Dialog_JSON`` translations and the Cloze card's
``Translation`` are compared with it (see ``official_zh_migration.py``).
When the configured sizes leave turns unmatched, a wider context is tried
as well, because older cards may have been cut from a different window.

對這款遊戲的每一筆 ``card_gen_log``，用 ``ContextBuilder.build(..., include_official_zh=True)``
以兩支 ``generate_child_cards.py`` 相同的前後文行數重建上下文，再和 Context 卡的
``Dialog_JSON`` 翻譯、Cloze 卡的 ``Translation`` 比對（見 ``official_zh_migration.py``）。
設定的行數有句子對不上時，會再用較寬的前後文試一次，因為舊卡可能是從不同範圍截出來的。

Every run writes a plan file and a Markdown report under ``build/``. The
plan file lists each field's old and new value, so it is also the backup
that ``restore_official_zh.py`` restores from. With ``--execute``, after
the plan file is written, Anki is synced with AnkiWeb (stopping if that
fails), the notes are read again and nothing is written if any field
changed since planning, the fields are written in batches with each
written field logged, read back, and synced again (see
:func:`write_checked`).

每次執行都會在 ``build/`` 底下寫出計畫檔與 Markdown 報告。計畫檔記了每個欄位的改前與改後，
所以同時是 ``restore_official_zh.py`` 還原用的備份。有 ``--execute`` 時，寫好計畫檔之後：
先和 AnkiWeb 同步（失敗就停）、重新讀取筆記（有任一欄位在規劃後被改過就一個都不寫）、
分批寫入並記下每個寫入的欄位、讀回核對，最後再同步一次（見 ``write_checked``）。

Usage (in ``backend``):
    python scripts/local_anki/common/migrate_official_zh.py --game SabbatOfTheWitch
    python scripts/local_anki/common/migrate_official_zh.py --game SabbatOfTheWitch --only-note-ids 123,456 --execute
    python scripts/local_anki/common/migrate_official_zh.py --game SabbatOfTheWitch --execute

See docs/wip/sabbat_official_zh_migration_FEAT_2026-12-04.md.
詳見 docs/wip/sabbat_official_zh_migration_FEAT_2026-12-04.md。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

# Make the backend root importable and load .env before importing app modules.
# 確保 sys.path 包含 backend 根目錄並載入 .env，再匯入 app 模組。
_backend_dir = Path(__file__).resolve().parents[3]
if str(_backend_dir) not in sys.path:
    sys.path.insert(0, str(_backend_dir))
import scripts.common.env  # noqa: E402,F401

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.infrastructure.anki.client import AnkiClient, AnkiConnectError  # noqa: E402
from app.infrastructure.database.corpus_database import (  # noqa: E402
    corpus_async_session_factory,
    dispose_corpus_engine,
)
from app.infrastructure.database.corpus_tables import CARD_GEN_LOG  # noqa: E402
from scripts.common.database.corpus_repository import get_game_profile  # noqa: E402
from scripts.common.database.log_repository import PROJECT_JP_CORE_VERB  # noqa: E402
from scripts.common.game_decks import child_decks  # noqa: E402
from scripts.fastapi_client.JP_VerbPair.pipeline_components.context_builder import ContextBuilder  # noqa: E402
from scripts.local_anki.common.deletion.profiles import build_registry  # noqa: E402
from scripts.local_anki.common.official_zh_migration import ContextPlan, plan_cloze, plan_context  # noqa: E402

logger = logging.getLogger(__name__)

# Lines before and after the target for the fallback context. 備用的較寬前後文行數。
WIDE_CONTEXT = 60
# Notes per notesInfo call and per multi write. 每次 notesInfo 與每批寫入的筆記數。
READ_BATCH = 200
WRITE_BATCH = 50
DIALOG_FIELD = "Dialog_JSON"
CLOZE_FIELD = "Translation"
# Exit codes of a write; nothing is written on 2 and 3.
# 寫入的結束碼；2 與 3 代表什麼都沒寫。
EXIT_OK = 0
EXIT_SYNC_BEFORE_FAILED = 2
EXIT_CHANGED_SINCE_PLAN = 3
EXIT_WRITE_INTERRUPTED = 4
EXIT_VERIFY_FAILED = 5
EXIT_SYNC_AFTER_FAILED = 6
_DEFAULT_OUT_DIR = _backend_dir.parent / "build" / f"official_zh_migration_{datetime.now():%Y%m%d}"


@dataclass(frozen=True)
class LogRecord:
    """One ``card_gen_log`` record with at least one child note.

    一筆至少有一張子卡的 ``card_gen_log`` 紀錄。

    Attributes:
        log_id: ``card_gen_log.id``
            ``card_gen_log.id``
        line_id: the target line's id
            目標台詞的 id
        card_type: ``jp_verb_pair`` or ``jp_core_verb``
            ``jp_verb_pair`` 或 ``jp_core_verb``
        context_note_id: the Context note; ``None`` when there is none
            Context 筆記；沒有時為 ``None``
        cloze_note_id: the Cloze note; ``None`` when there is none
            Cloze 筆記；沒有時為 ``None``
    """

    log_id: int
    line_id: int
    card_type: str
    context_note_id: int | None
    cloze_note_id: int | None


@dataclass
class FieldChange:
    """One note field the migration rewrites.

    遷移要改寫的一個筆記欄位。

    Attributes:
        note_id: the note
            筆記
        field: ``Dialog_JSON`` or ``Translation``
            ``Dialog_JSON`` 或 ``Translation``
        old: the value before the migration
            遷移前的值
        new: the value after the migration
            遷移後的值
        log_id: the ``card_gen_log`` record the note belongs to
            筆記所屬的 ``card_gen_log`` 紀錄
        line_id: the target line
            目標台詞
        card_type: the card type
            卡片類型
        context_size: ``"configured"`` or ``"wide"``, the context that matched,
            or ``"manual"`` when only manual entries changed the field
            對上的是哪一種前後文：``"configured"``（設定的行數）或 ``"wide"``（較寬）；
            只有手動項目改到這個欄位時為 ``"manual"``
        turns: for ``Dialog_JSON``, the replaced turns with their old and new
            translation; empty for ``Translation``
            ``Dialog_JSON`` 被換掉的句子與改前、改後翻譯；``Translation`` 為空
    """

    note_id: int
    field: str
    old: str
    new: str
    log_id: int
    line_id: int
    card_type: str
    context_size: str
    turns: list[dict] = field(default_factory=list)


@dataclass
class MigrationReport:
    """Everything one run found.

    一次執行找到的所有結果。

    Attributes:
        changes: the fields to rewrite
            要改寫的欄位
        skipped: ``(note_id, kind, reason)`` for notes left alone
            不動的筆記、種類與原因
        unmatched: ``(note_id, turn index, Japanese text)`` for turns whose
            text does not match the rebuilt context
            日文和重建的上下文對不上的句子
        counts: counters for the summary
            摘要用的計數
        orphans: notes in the game's child decks that no record points to
            遊戲子牌組裡、沒有任何紀錄指向的筆記
    """

    changes: list[FieldChange] = field(default_factory=list)
    skipped: list[tuple[int, str, str]] = field(default_factory=list)
    unmatched: list[tuple[int, int, str]] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)
    orphans: list[int] = field(default_factory=list)


def field_value(note, name: str) -> str | None:
    """Return a field's value from a ``notesInfo`` note.

    從 ``notesInfo`` 的筆記取出一個欄位的值。

    Args:
        note: an ``AnkiNoteInfo``
            一筆 ``AnkiNoteInfo``
        name: the field name
            欄位名稱

    Returns:
        the value; ``None`` when the note has no such field
        欄位值；筆記沒有這個欄位時為 ``None``
    """
    value = note.fields.get(name)
    return None if value is None else str(value.get("value", ""))


async def load_records(session: AsyncSession, game_id: str) -> list[LogRecord]:
    """Read the game's active records that have a child note.

    讀這款遊戲未軟刪、而且至少有一張子卡的紀錄。

    Args:
        session: the corpus session
            語料庫 session
        game_id: the game id
            遊戲代號

    Returns:
        the records in ``id`` order
        依 ``id`` 排列的紀錄
    """
    rows = (await session.execute(text(
        f"SELECT id, line_id, card_type, context_note_id, cloze_note_id FROM {CARD_GEN_LOG} "
        "WHERE game_id = :game_id AND is_deleted = FALSE "
        "AND (context_note_id IS NOT NULL OR cloze_note_id IS NOT NULL) ORDER BY id"
    ), {"game_id": game_id})).all()
    return [
        LogRecord(int(r[0]), int(r[1]), r[2], int(r[3]) if r[3] is not None else None,
                  int(r[4]) if r[4] is not None else None)
        for r in rows
    ]


async def read_notes(client: AnkiClient, note_ids: list[int]) -> dict[int, object]:
    """Read notes in batches.

    分批讀取筆記。

    Args:
        client: the AnkiConnect client
            AnkiConnect 客戶端
        note_ids: the note ids; may be empty
            筆記 ID，可為空

    Returns:
        note id mapped to its ``AnkiNoteInfo``; notes Anki does not have are
        absent
        筆記 ID 對應 ``AnkiNoteInfo``；Anki 沒有的筆記不在結果中
    """
    notes: dict[int, object] = {}
    for i in range(0, len(note_ids), READ_BATCH):
        for note in await client.get_notes_info(notes=note_ids[i:i + READ_BATCH]):
            notes[int(note.noteId)] = note
    return notes


async def write_fields(client: AnkiClient, updates: list[tuple[int, str, str]], progress_path: Path) -> None:
    """Write field values in batches, logging every written field.

    分批寫入欄位值，並記下每個寫入的欄位。

    Each batch is one ``multi`` request of ``updateNoteFields`` actions.
    AnkiConnect runs every action of a batch even when one fails, and the
    client then raises for the first error, so a failed batch may be
    partly written: it is read back and the fields that hold the new value
    are logged with ``"partial": true`` before the error is raised again.

    每一批是一個 ``multi`` 請求，裡面是多個 ``updateNoteFields``。AnkiConnect 即使其中一個
    失敗也會執行完整批，客戶端再對第一個錯誤拋出例外，所以失敗的一批可能已寫入一部分：
    這時先讀回這一批，把已經是新值的欄位以 ``"partial": true`` 記下，再重新拋出例外。

    Args:
        client: the AnkiConnect client
            AnkiConnect 客戶端
        updates: ``(note_id, field, value)`` to write
            要寫入的 ``(筆記 ID, 欄位, 值)``
        progress_path: the JSON Lines file each batch's written
            ``[note_id, field]`` pairs are appended to
            每一批寫入的 ``[筆記 ID, 欄位]`` 追加進去的 JSON Lines 檔

    Raises:
        AnkiConnectError: if a request fails; every field written so far,
            including the failed batch's, is in ``progress_path``
            若請求失敗；目前為止寫入的欄位（含失敗那批已寫入的）都記在 ``progress_path``
    """
    def log(fields: list[tuple[int, str]], *, partial: bool = False) -> None:
        with progress_path.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps({"fields": [[nid, name] for nid, name in fields], "partial": partial},
                                ensure_ascii=False) + "\n")

    for i in range(0, len(updates), WRITE_BATCH):
        batch = updates[i:i + WRITE_BATCH]
        try:
            await client.multi([
                {"action": "updateNoteFields", "params": {"note": {"id": nid, "fields": {name: value}}}}
                for nid, name, value in batch
            ])
        except AnkiConnectError:
            notes = await read_notes(client, sorted({nid for nid, _, _ in batch}))
            applied = [(nid, name) for nid, name, value in batch
                       if nid in notes and field_value(notes[nid], name) == value]
            log(applied, partial=True)
            print(f"   第 {i // WRITE_BATCH + 1} 批失敗；這批實際寫入 {len(applied)}/{len(batch)}")
            raise
        log([(nid, name) for nid, name, _ in batch])
        print(f"   已寫入 {min(i + WRITE_BATCH, len(updates))}/{len(updates)}")


async def verify_fields(client: AnkiClient, expected: list[tuple[int, str, str]]) -> list[str]:
    """Read the notes again and list fields that do not hold the expected value.

    重新讀取筆記，列出值和預期不同的欄位。

    Args:
        client: the AnkiConnect client
            AnkiConnect 客戶端
        expected: ``(note_id, field, value)`` that should now be stored
            現在應該存著的 ``(筆記 ID, 欄位, 值)``

    Returns:
        problem descriptions; empty when every field matches
        問題描述；全部相符時為空
    """
    notes = await read_notes(client, sorted({nid for nid, _, _ in expected}))
    problems = []
    for nid, name, value in expected:
        note = notes.get(nid)
        if note is None:
            problems.append(f"筆記 {nid} 查不到")
        elif (actual := field_value(note, name)) != value:
            problems.append(f"筆記 {nid} 的 {name}：預期 {value[:60]!r}，實際 {(actual or '')[:60]!r}")
    return problems


def _save_list(path: Path, lines: list[str]) -> Path:
    """Write one line per item and return the path.

    一行一項寫進檔案，並回傳路徑。

    Args:
        path: the file to write
            要寫的檔案
        lines: the items
            各項內容

    Returns:
        ``path``
        ``path``
    """
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


async def write_checked(
    client: AnkiClient,
    updates: list[tuple[int, str, str]],
    expected_now: list[tuple[int, str, str]],
    out_dir: Path,
    stamp: str,
    undo_cmd: str,
) -> int:
    """Sync, check that nothing changed since planning, write, verify, and sync again.

    同步、確認規劃後沒有被改過、寫入、核對，再同步一次。

    The first sync must succeed and comes before the check, so edits made
    on other devices are pulled in and caught instead of overwritten. If
    any field no longer holds the value it held when planned, nothing is
    written. Every failure prints what state Anki is in and what to do
    next, and long lists are saved under ``out_dir``.

    第一次同步必須成功，而且排在比對之前，這樣其他裝置的修改會先拉下來、被比對抓到，而不會被
    蓋掉。只要有任一欄位已經不是規劃時的值，就一個都不寫。每種失敗都會印出 Anki 現在的狀態
    與下一步，較長的清單存在 ``out_dir``。

    Args:
        client: the AnkiConnect client
            AnkiConnect 客戶端
        updates: ``(note_id, field, value)`` to write
            要寫入的 ``(筆記 ID, 欄位, 值)``
        expected_now: ``(note_id, field, value)`` each field must hold
            before writing; a missing note counts as changed
            寫入前每個欄位應有的 ``(筆記 ID, 欄位, 值)``；筆記不存在也算被改過
        out_dir: the folder for the progress file and problem lists
            進度檔與問題清單的資料夾
        stamp: the timestamp used in file names
            檔名用的時間戳
        undo_cmd: the command that undoes this write, printed with the
            result
            復原這次寫入的指令，和結果一起印出

    Returns:
        one of the ``EXIT_*`` codes
        ``EXIT_*`` 其中一個結束碼
    """
    try:
        await client.sync(force=True, raise_errors=True)
    except AnkiConnectError as e:
        print(f"❌ 寫入前同步 AnkiWeb 失敗，一個欄位都沒寫：{e}")
        print("   請確認 Anki 已登入、能正常同步後重跑。")
        return EXIT_SYNC_BEFORE_FAILED

    current = await read_notes(client, sorted({nid for nid, _, _ in expected_now}))
    changed = [f"note {nid} {name}" for nid, name, value in expected_now
               if nid not in current or field_value(current[nid], name) != value]
    if changed:
        path = _save_list(out_dir / f"changed_since_plan_{stamp}.txt", changed)
        print(f"❌ 有 {len(changed)} 個欄位在規劃後被改過或筆記已刪除，一個欄位都沒寫；請重跑乾跑。清單：{path}")
        return EXIT_CHANGED_SINCE_PLAN

    progress_path = out_dir / f"written_{stamp}.jsonl"
    try:
        await write_fields(client, updates, progress_path)
    except AnkiConnectError as e:
        print(f"❌ 寫入中斷：{e}")
        print(f"   已寫入的欄位記在 {progress_path}（最後一行是失敗那批實際寫入的）；尚未同步到 AnkiWeb。")
        print("   繼續：重跑同一個指令（已寫入的會算「已是官方」，不會重複改）。")
        print(f"   要復原這次寫入：{undo_cmd}")
        return EXIT_WRITE_INTERRUPTED

    problems = await verify_fields(client, updates)
    if problems:
        path = _save_list(out_dir / f"verify_problems_{stamp}.txt", problems)
        print(f"❌ 寫入後讀回有 {len(problems)} 個欄位和預期不同，清單：{path}")
        print("\n".join(f"   {p}" for p in problems[:5]))
        print(f"   要復原這次寫入：{undo_cmd}")
        return EXIT_VERIFY_FAILED

    await client.sync(force=True)
    last = client.last_sync
    if last is None or not last.ok:
        print(f"⚠️ 已寫入並核對 {len(updates)} 個欄位，但同步 AnkiWeb 失敗（{last.error if last else '未執行'}）；"
              "請在 Anki 手動同步。")
        return EXIT_SYNC_AFTER_FAILED
    print(f"✅ 已寫入、核對並同步 {len(updates)} 個欄位。要復原：{undo_cmd}")
    return EXIT_OK


class ContextCache:
    """Rebuilt contexts, built once per line and context size.

    重建的上下文；每句台詞、每種前後文行數只建一次。
    """

    def __init__(self, session: AsyncSession, game_id: str, voice_dir: Path, avatar_dir: Path) -> None:
        """Create an empty cache for one game.

        為一款遊戲建立空的快取。

        Args:
            session: the corpus session
                語料庫 session
            game_id: the game id, used as the media prefix
                遊戲代號，當作媒體前綴
            voice_dir: the voice directory (only affects audio tags)
                語音資料夾（只影響音檔標記）
            avatar_dir: the avatar directory (only affects avatar names)
                頭像資料夾（只影響頭像檔名）
        """
        self._session = session
        self._game_id = game_id
        self._voice_dir = voice_dir
        self._avatar_dir = avatar_dir
        self._builder = ContextBuilder()
        self._cache: dict[tuple[int, int, int], list[dict]] = {}

    async def get(self, line_id: int, prev: int, nxt: int) -> list[dict]:
        """Return the context of a line, rebuilding it on first use.

        回傳一句台詞的上下文，第一次用到時才重建。

        Args:
            line_id: the target line
                目標台詞
            prev: lines before the target
                目標句之前的行數
            nxt: lines after the target
                目標句之後的行數

        Returns:
            the blocks with ``official_translation``; empty when the line is
            not in the corpus. Callers must not modify them.
            帶 ``official_translation`` 的各塊；台詞不在語料庫時為空。呼叫端不可修改。
        """
        key = (line_id, prev, nxt)
        if key not in self._cache:
            self._cache[key] = await self._builder.build(
                self._session, line_id, self._voice_dir, self._avatar_dir, self._game_id, prev, nxt,
                include_official_zh=True,
            )
        return self._cache[key]


def context_sizes(card_type: str) -> tuple[int, int]:
    """Return the configured context size of a card type.

    回傳一種卡片類型設定的前後文行數。

    The same settings the two ``generate_child_cards.py`` scripts use.

    和兩支 ``generate_child_cards.py`` 用的設定相同。

    Args:
        card_type: ``jp_verb_pair`` or ``jp_core_verb``
            ``jp_verb_pair`` 或 ``jp_core_verb``

    Returns:
        ``(prev, next)``
        ``(前, 後)`` 行數
    """
    if card_type == PROJECT_JP_CORE_VERB:
        return settings.JP_CORE_VERB_CONTEXT_PREV, settings.JP_CORE_VERB_CONTEXT_NEXT
    return settings.JP_VERB_PAIR_CONTEXT_PREV, settings.JP_VERB_PAIR_CONTEXT_NEXT


def _context_score(plan: ContextPlan) -> tuple[int, int]:
    """Rank context plans: planned beats skipped, then fewer unmatched turns.

    為 Context 規劃排名：有規劃勝過跳過，其次是對不上的句子較少。
    """
    return (0 if plan.skip_reason else 1, -len(plan.unmatched))


async def plan_record(
    record: LogRecord,
    notes: dict[int, object],
    cache: ContextCache,
    models: dict[str, tuple[str, str]],
    report: MigrationReport,
) -> None:
    """Plan the Context and Cloze notes of one record into ``report``.

    規劃一筆紀錄的 Context 與 Cloze 筆記，結果寫進 ``report``。

    Args:
        record: the record
            紀錄
        notes: the notes read from Anki, by id
            從 Anki 讀到的筆記，以 ID 為鍵
        cache: the context cache
            上下文快取
        models: card type mapped to its ``(context model, cloze model)``
            卡片類型對應 ``(Context 筆記類型, Cloze 筆記類型)``
        report: the report to add to
            要加入結果的報告
    """
    prev, nxt = context_sizes(record.card_type)
    sizes = (("configured", prev, nxt), ("wide", max(prev, WIDE_CONTEXT), max(nxt, WIDE_CONTEXT)))
    context_model, cloze_model = models[record.card_type]

    if record.context_note_id is not None:
        nid = record.context_note_id
        note = notes.get(nid)
        if note is None:
            report.skipped.append((nid, "context", "Anki 沒有這張筆記"))
        elif note.modelName != context_model:
            report.skipped.append((nid, "context", f"筆記類型是 {note.modelName}，不是 {context_model}"))
        else:
            dialog_json = field_value(note, DIALOG_FIELD) or ""
            best_label, best = None, None
            for label, p, n in sizes:
                plan = plan_context(dialog_json, await cache.get(record.line_id, p, n))
                if best is None or _context_score(plan) > _context_score(best):
                    best_label, best = label, plan
                if not plan.skip_reason and not plan.unmatched:
                    break
            if best.skip_reason:
                report.skipped.append((nid, "context", best.skip_reason))
            else:
                report.counts[f"context_size_{best_label}"] += 1
                report.counts["turns_changed"] += len(best.changes)
                report.counts["turns_unchanged"] += best.unchanged
                report.counts["turns_kept_llm"] += len(best.kept)
                report.counts["turns_unmatched"] += len(best.unmatched)
                report.unmatched.extend((nid, k, t) for k, t in best.unmatched)
                if best.unmatched:
                    report.counts["context_notes_partial"] += 1
                if best.new_dialog_json is None:
                    report.counts["context_notes_no_change"] += 1
                else:
                    report.changes.append(FieldChange(
                        nid, DIALOG_FIELD, dialog_json, best.new_dialog_json, record.log_id, record.line_id,
                        record.card_type, best_label, [asdict(c) for c in best.changes]))

    if record.cloze_note_id is not None:
        nid = record.cloze_note_id
        note = notes.get(nid)
        if note is None:
            report.skipped.append((nid, "cloze", "Anki 沒有這張筆記"))
        elif note.modelName != cloze_model:
            report.skipped.append((nid, "cloze", f"筆記類型是 {note.modelName}，不是 {cloze_model}"))
        else:
            old = field_value(note, CLOZE_FIELD) or ""
            html = field_value(note, "Full_Sentence_HTML") or ""
            best_label, best = None, None
            for label, p, n in sizes:
                plan = plan_cloze(old, html, await cache.get(record.line_id, p, n))
                best_label, best = label, plan
                if plan.status != "skip":
                    break
            report.counts[f"cloze_{best.status}"] += 1
            if best.status == "skip":
                report.skipped.append((nid, "cloze", best.reason or ""))
            elif best.status == "change":
                report.changes.append(FieldChange(
                    nid, CLOZE_FIELD, old, best.new, record.log_id, record.line_id, record.card_type, best_label))


def apply_manual(
    report: MigrationReport,
    notes: dict[int, object],
    records: dict[int, LogRecord],
    entries: list[dict],
) -> None:
    """Add translations chosen by hand for turns and notes the matching left alone.

    把手動選定的翻譯，加到比對時沒動的句子與筆記上。

    Each entry names a note and a field. A ``Dialog_JSON`` entry also
    names a ``turn`` and its Japanese ``text``, which must equal the
    turn's text exactly; a ``Translation`` entry sets the Cloze note's
    translation. An entry may only cover what the automatic matching did
    not change, so a mistake in the file cannot overwrite a matched turn.
    Resolved turns leave ``report.unmatched`` and notes they complete
    leave ``report.skipped``; the turns are marked ``"manual": true``.

    每一筆指定筆記與欄位。``Dialog_JSON`` 的項目還要指定 ``turn`` 與那句的日文 ``text``，
    必須和卡片上那句完全相同；``Translation`` 的項目設定 Cloze 筆記的翻譯。項目只能涵蓋
    自動比對沒改的部分，所以檔案寫錯也蓋不到已對上的句子。處理掉的句子從
    ``report.unmatched`` 移除，補齊的筆記從 ``report.skipped`` 移除；這些句子標記
    ``"manual": true``。

    Args:
        report: the planned report, changed in place
            規劃好的報告，就地修改
        notes: the notes read from Anki, by id
            從 Anki 讀到的筆記，以 ID 為鍵
        records: each child note id mapped to its ``card_gen_log`` record
            每張子卡的 ID 對應它的 ``card_gen_log`` 紀錄
        entries: the manual entries, each with ``note_id``, ``field``,
            ``translation``, and for ``Dialog_JSON`` ``turn`` and ``text``
            手動項目，每筆有 ``note_id``、``field``、``translation``；
            ``Dialog_JSON`` 另有 ``turn`` 與 ``text``

    Raises:
        ValueError: if an entry does not fit the cards: an unknown note or
            field, a turn whose text differs, a turn or Cloze note already
            changed automatically, or a field whose JSON would not round-trip
            若有項目和卡片對不上：筆記或欄位不認得、句子日文不同、句子或 Cloze 已被自動
            改過，或欄位的 JSON 無法原樣轉回
    """
    changes = {(c.note_id, c.field): c for c in report.changes}
    by_note: dict[tuple[int, str], list[dict]] = {}
    for e in entries:
        nid, name = int(e["note_id"]), e["field"]
        if name not in (DIALOG_FIELD, CLOZE_FIELD):
            raise ValueError(f"手動項目的欄位 {name} 不認得（note {nid}）")
        if nid not in notes or nid not in records:
            raise ValueError(f"手動項目的 note {nid} 不在這次處理的子卡裡")
        if not e.get("translation"):
            raise ValueError(f"手動項目 note {nid} 沒有翻譯")
        by_note.setdefault((nid, name), []).append(e)

    resolved: set[tuple[int, int]] = set()
    for (nid, name), group in by_note.items():
        record, current = records[nid], field_value(notes[nid], name)
        if current is None:
            raise ValueError(f"note {nid} 沒有 {name} 欄位")
        existing = changes.get((nid, name))
        if name == CLOZE_FIELD:
            if existing is not None or len(group) != 1:
                raise ValueError(f"note {nid} 的 Cloze 已被自動改過，或手動項目不只一筆")
            ch = FieldChange(nid, name, current, group[0]["translation"], record.log_id, record.line_id,
                             record.card_type, "manual")
            report.changes.append(ch)
            report.counts["manual_cloze"] += 1
        else:
            if existing is None and json.dumps(json.loads(current), ensure_ascii=False) != current:
                raise ValueError(f"note {nid} 的 Dialog_JSON 無法原樣轉回，不手動修改")
            turns = json.loads(existing.new if existing else current)
            auto = {t["index"] for t in existing.turns} if existing else set()
            manual_turns = []
            for e in group:
                i = int(e["turn"])
                if not 0 <= i < len(turns) or turns[i].get("text") != e["text"]:
                    raise ValueError(f"note {nid} 第 {i} 句的日文和手動項目不同")
                if i in auto:
                    raise ValueError(f"note {nid} 第 {i} 句已被自動換過，不可手動指定")
                manual_turns.append({"index": i, "speaker": turns[i].get("speaker", ""), "text": e["text"],
                                     "old": turns[i].get("translation", ""), "new": e["translation"],
                                     "manual": True})
                turns[i]["translation"] = e["translation"]
                resolved.add((nid, i))
            new = json.dumps(turns, ensure_ascii=False)
            if existing is not None:
                existing.new = new
                existing.turns.extend(manual_turns)
            else:
                report.changes.append(FieldChange(nid, name, current, new, record.log_id, record.line_id,
                                                  record.card_type, "manual", manual_turns))
            report.counts["manual_turns"] += len(manual_turns)
        if name == CLOZE_FIELD and any(s[0] == nid for s in report.skipped):
            report.counts["cloze_skip"] -= 1
        report.skipped = [s for s in report.skipped if s[0] != nid]

    report.unmatched = [u for u in report.unmatched if (u[0], u[1]) not in resolved]
    report.counts["turns_unmatched"] = len(report.unmatched)
    report.counts["context_notes_partial"] = len({u[0] for u in report.unmatched})


def drop_duplicate_notes(records: list[LogRecord], report: MigrationReport) -> list[LogRecord]:
    """Leave out notes that more than one record points to.

    排除被不只一筆紀錄指向的筆記。

    Such a note's context is ambiguous, so it is reported and left alone;
    the record's other note is still planned.

    這種筆記不知道該用哪一句的上下文，所以列入報告並且不動；同一筆紀錄的另一張筆記照常規劃。

    Args:
        records: the records
            紀錄
        report: the report the duplicates are added to
            要加入重複筆記的報告

    Returns:
        the records with duplicated note ids set to ``None``
        把重複的筆記 ID 設成 ``None`` 之後的紀錄
    """
    seen = Counter(nid for r in records for nid in (r.context_note_id, r.cloze_note_id) if nid is not None)
    dupes = {nid for nid, count in seen.items() if count > 1}
    for nid in sorted(dupes):
        report.skipped.append((nid, "?", f"有 {seen[nid]} 筆 card_gen_log 指向這張筆記"))
    return [
        LogRecord(r.log_id, r.line_id, r.card_type,
                  None if r.context_note_id in dupes else r.context_note_id,
                  None if r.cloze_note_id in dupes else r.cloze_note_id)
        for r in records
    ]


def report_to_json(report: MigrationReport, *, game_id: str, created_at: str) -> dict:
    """Turn a report into the plan file, which is also the restore backup.

    把報告轉成計畫檔（同時是還原用的備份）。

    Args:
        report: the report
            報告
        game_id: the game id
            遊戲代號
        created_at: the creation time as text
            建立時間（文字）

    Returns:
        a JSON-ready dict; ``changes`` holds each field's ``old`` and ``new``
        可直接轉成 JSON 的字典；``changes`` 記了每個欄位的 ``old`` 與 ``new``
    """
    return {
        "game_id": game_id,
        "created_at": created_at,
        "counts": dict(report.counts),
        "changes": [asdict(c) for c in report.changes],
        "skipped": [{"note_id": n, "kind": k, "reason": r} for n, k, r in report.skipped],
        "unmatched": [{"note_id": n, "turn": k, "text": t} for n, k, t in report.unmatched],
        "orphans": report.orphans,
    }


def summarize(report: MigrationReport) -> list[str]:
    """Return the human-readable summary lines.

    回傳給人看的摘要。

    Args:
        report: the report
            報告

    Returns:
        the summary lines
        摘要的各行
    """
    c = report.counts
    by_field = Counter(ch.field for ch in report.changes)
    by_type = Counter((ch.card_type, ch.field) for ch in report.changes)
    lines = [
        f"要改的筆記：{len(report.changes)} 張（Context {by_field[DIALOG_FIELD]}、Cloze {by_field[CLOZE_FIELD]}）",
        *(f"    {t} {f}: {n}" for (t, f), n in sorted(by_type.items())),
        f"Context 句子：換成官方 {c['turns_changed']}、已是官方 {c['turns_unchanged']}、"
        f"保留 LLM {c['turns_kept_llm']}、對不上不動 {c['turns_unmatched']}",
        f"Context 筆記：有句子對不上（只換對上的句子）{c['context_notes_partial']}、"
        f"不用改 {c['context_notes_no_change']}；"
        f"用設定行數對上 {c['context_size_configured']}、用較寬前後文對上 {c['context_size_wide']}",
        f"Cloze 筆記：換成官方 {c['cloze_change']}、已是官方 {c['cloze_unchanged']}、"
        f"保留 LLM {c['cloze_kept']}、跳過 {c['cloze_skip']}",
        f"手動指定：Context 句子 {c['manual_turns']}、Cloze {c['manual_cloze']}",
        f"整張不動的筆記：{len(report.skipped)} 張",
        *(f"    {reason}: {n}" for reason, n in Counter(r for _, _, r in report.skipped).most_common()),
        f"子牌組裡沒有紀錄指向的筆記（不處理）：{len(report.orphans)} 張",
    ]
    return lines


def render_markdown(report: MigrationReport, *, game_id: str, created_at: str, samples: int) -> str:
    """Render the dry-run report as Markdown.

    把乾跑報告寫成 Markdown。

    Args:
        report: the report
            報告
        game_id: the game id
            遊戲代號
        created_at: the creation time as text
            建立時間（文字）
        samples: how many random changes of each field to show
            每種欄位隨機列出幾筆改前／改後對照

    Returns:
        the Markdown text
        Markdown 文字
    """
    rng = random.Random(0)
    out = [f"# 官方中文遷移報告：{game_id}（{created_at}）", "", "## 統計", ""]
    out += [f"- {line.strip()}" for line in summarize(report)]
    contexts = [c for c in report.changes if c.field == DIALOG_FIELD]
    clozes = [c for c in report.changes if c.field == CLOZE_FIELD]
    out += ["", f"## Context 改前／改後（隨機 {min(samples, len(contexts))} 張）", ""]
    for ch in rng.sample(contexts, min(samples, len(contexts))):
        out += [f"### note {ch.note_id}（{ch.card_type}，line {ch.line_id}，{ch.context_size}）", ""]
        for t in ch.turns:
            out += [f"- [{t['index']}] {t['speaker']}：{t['text']}", f"  - 改前：{t['old']}", f"  - 改後：{t['new']}"]
        out.append("")
    out += [f"## Cloze 改前／改後（隨機 {min(samples, len(clozes))} 張）", ""]
    for ch in rng.sample(clozes, min(samples, len(clozes))):
        out += [f"- note {ch.note_id}（{ch.card_type}，line {ch.line_id}）",
                f"  - 改前：{ch.old}", f"  - 改後：{ch.new}"]
    out += ["", f"## 整張不動的筆記（{len(report.skipped)}）", ""]
    out += [f"- note {n}（{k}）：{r}" for n, k, r in report.skipped[:200]]
    out += ["", f"## 有句子對不上的 Context 筆記（{report.counts['context_notes_partial']}）", ""]
    unmatched_by_note = Counter(n for n, _, _ in report.unmatched)
    turns_by_note = {c.note_id: len(json.loads(c.old)) for c in contexts if c.note_id in unmatched_by_note}
    ratio = sorted((unmatched_by_note[n] / turns_by_note[n], n) for n in turns_by_note)
    out += [f"- note {n}：{unmatched_by_note[n]}/{turns_by_note[n]} 句對不上" for _, n in reversed(ratio)]
    out += ["", f"## 對不上、沒動的句子（{len(report.unmatched)}）", ""]
    out += [f"- note {n} turn {k}：{t}" for n, k, t in report.unmatched[:200]]
    out += ["", f"## 子牌組裡沒有紀錄指向的筆記（{len(report.orphans)}）", ""]
    out += [", ".join(str(n) for n in report.orphans[:500])]
    return "\n".join(out) + "\n"


async def _find_orphans(client: AnkiClient, decks: list[str], referenced: set[int]) -> list[int]:
    """Return notes in the given decks that no record points to.

    回傳這些牌組裡、沒有任何紀錄指向的筆記。
    """
    in_decks: set[int] = set()
    for deck in decks:
        in_decks.update(int(n) for n in await client.find_notes(f'"deck:{deck}"'))
    return sorted(in_decks - referenced)


async def run(args: argparse.Namespace) -> int:
    """Plan the migration, write the plan and report, and with ``--execute`` write Anki.

    規劃遷移、寫出計畫檔與報告；有 ``--execute`` 時才寫入 Anki。

    Args:
        args: the parsed arguments
            解析後的參數

    Returns:
        the exit code: ``EXIT_OK`` for a dry run, otherwise what
        :func:`write_checked` returns
        結束碼：乾跑時為 ``EXIT_OK``，否則是 ``write_checked`` 的回傳值
    """
    registry = build_registry()
    models = {key: (p.context_model, p.cloze_model) for key, p in registry.items()}
    only = {int(x) for x in args.only_note_ids.split(",")} if args.only_note_ids else None
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report = MigrationReport()
    client = AnkiClient()
    try:
        async with corpus_async_session_factory() as session:
            game = await get_game_profile(session, args.game)
            records = drop_duplicate_notes(await load_records(session, args.game), report)
            if only is not None:
                records = [LogRecord(r.log_id, r.line_id, r.card_type,
                                     r.context_note_id if r.context_note_id in only else None,
                                     r.cloze_note_id if r.cloze_note_id in only else None) for r in records]
                records = [r for r in records if r.context_note_id or r.cloze_note_id]
                found = {n for r in records for n in (r.context_note_id, r.cloze_note_id) if n is not None}
                if missing := sorted(only - found):
                    print(f"⚠️ 這些 note ID 不是本遊戲有效 card_gen_log 的子卡（或被兩筆紀錄共用，見報告）：{missing}")
            note_ids = sorted({n for r in records for n in (r.context_note_id, r.cloze_note_id) if n is not None})
            print(f"🎮 {game.game_id}（{game.title_ja_jp}）：{len(records)} 筆紀錄、{len(note_ids)} 張子卡")
            notes = await read_notes(client, note_ids)
            # The migration compares only text and official translations, so the media
            # folders do not matter; a path that does not exist keeps the builder from
            # reading GAME_ASSETS_ROOT, and main() hides the missing-voice warnings it causes.
            # 遷移只比對文字與官方中文，媒體資料夾用不到；給不存在的路徑，ContextBuilder 就不會
            # 讀 GAME_ASSETS_ROOT，因此產生的缺語音檔警告由 main() 濾掉。
            no_media = Path("__migration_ignores_media__")
            cache = ContextCache(session, game.game_id, no_media, no_media)
            for i, record in enumerate(records, 1):
                if record.card_type not in models:
                    for nid, kind in ((record.context_note_id, "context"), (record.cloze_note_id, "cloze")):
                        if nid is not None:
                            report.skipped.append((nid, kind, f"紀錄 {record.log_id} 的卡片類型 {record.card_type} 不認得"))
                    continue
                await plan_record(record, notes, cache, models, report)
                if i % 500 == 0:
                    print(f"   已規劃 {i}/{len(records)} 筆")
        if args.manual:
            by_child = {n: r for r in records for n in (r.context_note_id, r.cloze_note_id) if n is not None}
            apply_manual(report, notes, by_child, json.loads(Path(args.manual).read_text(encoding="utf-8")))
        if only is None:
            decks = [d for p in registry.values() for d in child_decks(p.root_deck, game.title_ja_jp)]
            referenced = {n for r in records for n in (r.context_note_id, r.cloze_note_id) if n is not None}
            report.orphans = await _find_orphans(client, decks, referenced)

        plan_path = out_dir / f"plan_{stamp}.json"
        report_path = out_dir / f"report_{stamp}.md"
        plan_path.write_text(json.dumps(report_to_json(report, game_id=args.game, created_at=stamp),
                                        ensure_ascii=False, indent=1), encoding="utf-8")
        report_path.write_text(render_markdown(report, game_id=args.game, created_at=stamp, samples=args.samples),
                               encoding="utf-8")
        print("\n".join(summarize(report)))
        print(f"   計畫檔（同時是還原用的備份）：{plan_path}")
        print(f"   報告：{report_path}")
        if not args.execute:
            print("（乾跑；加 --execute 才會寫入 Anki）")
            return 0
        if not report.changes:
            print("沒有要改的欄位。")
            return 0

        undo_cmd = f"python scripts/local_anki/common/restore_official_zh.py --backup {plan_path}"
        updates = [(c.note_id, c.field, c.new) for c in report.changes]
        expected_old = [(c.note_id, c.field, c.old) for c in report.changes]
        return await write_checked(client, updates, expected_old, out_dir, stamp, undo_cmd)
    finally:
        await client.close()
        await dispose_corpus_engine()


def main() -> None:
    """Parse the arguments and run the migration.

    解析參數並執行遷移。
    """
    parser = argparse.ArgumentParser(description="把既有動詞子卡的 LLM 翻譯換成官方繁體中文（預設乾跑）")
    parser.add_argument("--game", required=True, help="遊戲代號（game_profiles.game_id），例如 SabbatOfTheWitch")
    parser.add_argument("--only-note-ids", default=None, help="只處理這些子卡（逗號分隔的 note ID），用於少量實測")
    parser.add_argument("--samples", type=int, default=30, help="報告裡每種欄位隨機列出幾筆改前／改後（預設 30）")
    parser.add_argument("--out", default=str(_DEFAULT_OUT_DIR),
                        help="計畫檔、報告與進度檔的資料夾（預設在 build/ 底下）")
    parser.add_argument("--manual", default=None,
                        help="手動選定翻譯的 JSON 檔（比對時沒動的句子與筆記；格式見 apply_manual）")
    parser.add_argument("--execute", action="store_true", help="正式寫入 Anki；沒有這個參數一律只乾跑")
    args = parser.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    # Missing voice files only drop audio tags, which the migration does not use;
    # every other warning of the builder is still printed.
    # 缺語音檔只會少音檔標記，遷移用不到，所以只濾掉這類警告；ContextBuilder 的其他警告照印。
    logging.getLogger("scripts.fastapi_client.JP_VerbPair.pipeline_components.context_builder").addFilter(
        lambda record: "語音檔不存在" not in record.getMessage())
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
