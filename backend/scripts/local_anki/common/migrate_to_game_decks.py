"""Move the verb projects' cards into per-game decks (dry run by default).

把自他動詞、核心動詞的卡片搬進「遊戲」那一層的牌組（預設只乾跑）。

Old layout: ``<root>::Master``, ``<root>::Context``, ``<root>::Cloze``. New layout:
``<root>::<game title>::Master|Context|Cloze`` (see ``scripts/common/game_decks.py``). The game of a child card is
the ``Game::`` tag it carries; masters have no game tag yet, so ``--master-game`` says whose they are (every
existing master belongs to the default game) and the tag is added when they are moved.

舊結構是 ``<根牌組>::Master``、``::Context``、``::Cloze``；新結構是 ``<根牌組>::<遊戲名稱>::Master|Context|Cloze``
（見 ``scripts/common/game_decks.py``）。子卡屬於哪款遊戲看它自己的 ``Game::`` 標籤；母卡還沒有遊戲標籤，所以用
``--master-game`` 指定（現有母卡全部是預設遊戲的），搬的時候順便補上標籤。

Every run writes a plan file (also a dry run): the moves with each card's original deck, which is also the rollback
file. ``--rollback <file>`` moves the cards back and removes the tags the migration added.

每次執行（乾跑也一樣）都會寫出計畫檔：要搬的卡與各自的原牌組，這個檔同時就是回滾檔。``--rollback <檔案>`` 把卡搬回
原牌組，並移除遷移加上的標籤。

Usage:
    python scripts/local_anki/common/migrate_to_game_decks.py                       # dry run, both projects
    python scripts/local_anki/common/migrate_to_game_decks.py --only-note-ids 123   # dry run for one note
    python scripts/local_anki/common/migrate_to_game_decks.py --only-note-ids 123 --execute
    python scripts/local_anki/common/migrate_to_game_decks.py --rollback plan.json --execute
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

# 確保 sys.path 包含 backend 根目錄並載入 .env
_backend_dir = Path(__file__).resolve().parents[3]
if str(_backend_dir) not in sys.path:
    sys.path.insert(0, str(_backend_dir))
import scripts.common.env  # noqa: E402,F401

from app.infrastructure.anki.client import AnkiClient  # noqa: E402
from app.infrastructure.database.corpus_database import dispose_corpus_engine  # noqa: E402
from scripts.common.database.corpus_repository import DEFAULT_GAME_ID  # noqa: E402
from scripts.common.game_decks import (  # noqa: E402
    CLOZE_SUBDECK,
    CONTEXT_SUBDECK,
    MASTER_SUBDECK,
    game_root_deck,
    game_tag,
    game_title_from_tag,
    load_game_title,
    load_game_titles,
)
from scripts.local_anki.common.deletion.profiles import ProjectProfile, build_registry  # noqa: E402

_BATCH = 500
_DEFAULT_OUT_DIR = _backend_dir.parent / "build" / "game_decks_migration"


@dataclass(frozen=True)
class CardMove:
    """One card to move.

    要搬的一張卡。

    Attributes:
        card_id: the card ID
            卡片 ID
        note_id: the ID of the note the card belongs to
            卡片所屬筆記的 ID
        kind: ``master``, ``context`` or ``cloze``
            ``master``、``context`` 或 ``cloze``
        from_deck: the deck the card is in now
            卡片目前所在的牌組
        to_deck: the deck the card should go to
            卡片要去的牌組
    """

    card_id: int
    note_id: int
    kind: str
    from_deck: str
    to_deck: str


@dataclass
class MigrationPlan:
    """What the migration would do for one project.

    遷移對一個專案會做的事。

    Attributes:
        project: the ``card_gen_log.card_type`` of the project
            專案的 ``card_gen_log.card_type``
        moves: the cards to move
            要搬的卡
        tag_additions: ``(note_id, tag)`` pairs to add, for masters that have no ``Game::`` tag yet
            要加的 ``(note_id, 標籤)``，給還沒有 ``Game::`` 標籤的母卡
        unresolved: ``(note_id, reason)`` for notes the migration leaves alone
            遷移不動的筆記與原因
        already_in_place: the number of cards already in their target deck
            已經在目標牌組的卡片數
    """

    project: str
    moves: list[CardMove] = field(default_factory=list)
    tag_additions: list[tuple[int, str]] = field(default_factory=list)
    unresolved: list[tuple[int, str]] = field(default_factory=list)
    already_in_place: int = 0


def plan_project(
    profile: ProjectProfile,
    notes: list,
    card_decks: dict[int, str],
    *,
    known_titles: set[str],
    master_title: str,
    only_note_ids: set[int] | None = None,
) -> MigrationPlan:
    """Decide where every card of a project goes.

    決定一個專案的每張卡要去哪個牌組。

    This is pure: it reads no Anki or database, so it can be tested with plain data.

    這是純函式：不讀 Anki 或資料庫，用普通資料就能測。

    Args:
        profile: the project profile (note types and root deck)
            專案 profile（筆記類型與根牌組）
        notes: the notes of the project, each with ``noteId``, ``modelName``, ``tags`` and ``cards``
            專案的筆記，每筆有 ``noteId``、``modelName``、``tags``、``cards``
        card_decks: card ID mapped to the deck it is in now
            卡片 ID 對應目前所在的牌組
        known_titles: the Japanese titles of every game in ``game_profiles``; a ``Game::`` tag with another title
            is left unresolved
            ``game_profiles`` 裡每款遊戲的日文名稱；``Game::`` 標籤是別的名稱時不處理
        master_title: the game title the masters belong to
            母卡所屬遊戲的名稱
        only_note_ids: when given, only these notes are planned
            有給時只規劃這些筆記

    Returns:
        the plan; a card whose deck is already the target is counted, not listed
        規劃結果；已經在目標牌組的卡只計數，不列入
    """
    plan = MigrationPlan(project=profile.project_key)
    subdecks = {
        profile.master_model: ("master", MASTER_SUBDECK),
        profile.context_model: ("context", CONTEXT_SUBDECK),
        profile.cloze_model: ("cloze", CLOZE_SUBDECK),
    }
    for note in notes:
        note_id = int(note.noteId)
        if only_note_ids is not None and note_id not in only_note_ids:
            continue
        if note.modelName not in subdecks:
            plan.unresolved.append((note_id, f"筆記類型 {note.modelName} 不是這個專案的母卡或子卡"))
            continue
        kind, subdeck = subdecks[note.modelName]

        if kind == "master":
            tag_titles = {t for t in (game_title_from_tag(tag) for tag in note.tags) if t}
            if len(tag_titles) > 1:
                plan.unresolved.append((note_id, f"母卡帶有多個 Game:: 標籤：{sorted(tag_titles)}"))
                continue
            title = next(iter(tag_titles), master_title)
            if not tag_titles:
                plan.tag_additions.append((note_id, game_tag(title)))
        else:
            tag_titles = {t for t in (game_title_from_tag(tag) for tag in note.tags) if t}
            if len(tag_titles) != 1:
                plan.unresolved.append((note_id, f"子卡的 Game:: 標籤不是剛好一個：{sorted(tag_titles)}"))
                continue
            title = next(iter(tag_titles))
        if title not in known_titles:
            plan.unresolved.append((note_id, f"Game:: 標籤的名稱 {title!r} 不在 game_profiles"))
            continue

        target = f"{game_root_deck(profile.root_deck, title)}::{subdeck}"
        for card_id in note.cards:
            current = card_decks.get(int(card_id))
            if current is None:
                plan.unresolved.append((note_id, f"查不到卡片 {card_id} 的牌組"))
            elif current == target:
                plan.already_in_place += 1
            else:
                plan.moves.append(CardMove(int(card_id), note_id, kind, current, target))
    return plan


def plan_to_json(plan: MigrationPlan, *, created_at: str) -> dict:
    """Turn a plan into the JSON that is saved as the plan and rollback file.

    把規劃結果轉成存成計畫檔與回滾檔的 JSON。

    Args:
        plan: the plan
            規劃結果
        created_at: the creation time as text
            建立時間（文字）

    Returns:
        a JSON-ready dict; ``rollback`` maps each card ID to its original deck
        可直接轉成 JSON 的字典；``rollback`` 是每張卡的 ID 對應原牌組
    """
    return {
        "project": plan.project,
        "created_at": created_at,
        "moves": [asdict(m) for m in plan.moves],
        "tag_additions": [{"note_id": n, "tag": t} for n, t in plan.tag_additions],
        "unresolved": [{"note_id": n, "reason": r} for n, r in plan.unresolved],
        "already_in_place": plan.already_in_place,
        "rollback": {str(m.card_id): m.from_deck for m in plan.moves},
    }


def summarize(plan: MigrationPlan) -> list[str]:
    """Return human-readable lines: how many cards move from which deck to which.

    回傳給人看的摘要：多少張卡從哪個牌組搬到哪個牌組。

    Args:
        plan: the plan
            規劃結果

    Returns:
        the summary lines
        摘要的各行
    """
    lines = [f"[{plan.project}] 要搬 {len(plan.moves)} 張卡，已在目標牌組 {plan.already_in_place} 張，"
             f"不處理 {len(plan.unresolved)} 筆，要補 Game:: 標籤的母卡 {len(plan.tag_additions)} 張"]
    routes = Counter((m.from_deck, m.to_deck) for m in plan.moves)
    for (src, dst), count in sorted(routes.items()):
        lines.append(f"    {count:>6} 張  {src}  →  {dst}")
    for note_id, reason in plan.unresolved[:20]:
        lines.append(f"    不處理 note {note_id}：{reason}")
    if len(plan.unresolved) > 20:
        lines.append(f"    …還有 {len(plan.unresolved) - 20} 筆不處理")
    return lines


async def _fetch_notes_and_decks(client: AnkiClient, root_deck: str) -> tuple[list, dict[int, str]]:
    """Read every note under a root deck and the deck of each of their cards.

    讀一個根牌組底下所有筆記，以及每張卡所在的牌組。

    Args:
        client: the AnkiConnect client
            AnkiConnect 客戶端
        root_deck: the root deck; its sub-decks are included
            根牌組；含子牌組

    Returns:
        the notes, and card ID mapped to its deck name
        筆記串列，以及卡片 ID 對應牌組名稱
    """
    note_ids = sorted(await client.find_notes(f'"deck:{root_deck}"'))
    notes: list = []
    for i in range(0, len(note_ids), _BATCH):
        notes.extend(await client.get_notes_info(notes=note_ids[i:i + _BATCH]))
    card_ids = [int(c) for n in notes for c in n.cards]
    card_decks: dict[int, str] = {}
    for i in range(0, len(card_ids), _BATCH):
        for info in await client.get_cards_info(card_ids[i:i + _BATCH]):
            card_decks[int(info["cardId"])] = str(info["deckName"])
    return notes, card_decks


async def _verify(client: AnkiClient, expected: dict[int, str]) -> list[str]:
    """Read the cards again and list those that are not in their expected deck.

    重新讀這些卡，列出不在預期牌組的。

    Args:
        client: the AnkiConnect client
            AnkiConnect 客戶端
        expected: card ID mapped to the deck it should be in
            卡片 ID 對應應該在的牌組

    Returns:
        problem descriptions; empty when every card is where it should be
        問題描述；每張卡都在該在的地方時為空
    """
    problems: list[str] = []
    ids = list(expected)
    for i in range(0, len(ids), _BATCH):
        infos = await client.get_cards_info(ids[i:i + _BATCH])
        seen = set()
        for info in infos:
            cid = int(info["cardId"])
            seen.add(cid)
            if info["deckName"] != expected[cid]:
                problems.append(f"卡片 {cid} 在 {info['deckName']}，預期 {expected[cid]}")
        for cid in ids[i:i + _BATCH]:
            if cid not in seen:
                problems.append(f"卡片 {cid} 搬完後查不到")
    return problems


async def _apply_moves(client: AnkiClient, moves: list[CardMove], *, reverse: bool = False) -> None:
    """Move cards, one ``changeDeck`` call per target deck.

    搬卡片，每個目標牌組呼叫一次 ``changeDeck``。

    Args:
        client: the AnkiConnect client
            AnkiConnect 客戶端
        moves: the moves
            要搬的卡
        reverse: move each card back to ``from_deck`` instead of to ``to_deck``
            改成把卡搬回 ``from_deck``，而不是搬去 ``to_deck``
    """
    by_deck: dict[str, list[int]] = {}
    for move in moves:
        by_deck.setdefault(move.from_deck if reverse else move.to_deck, []).append(move.card_id)
    for deck, cards in by_deck.items():
        for i in range(0, len(cards), _BATCH):
            await client.change_deck(cards[i:i + _BATCH], deck)
        print(f"   → {deck}：{len(cards)} 張")


def _moves_from_json(data: dict) -> list[CardMove]:
    """Rebuild the moves of a plan file.

    從計畫檔還原要搬的卡。

    Args:
        data: the loaded plan JSON
            讀進來的計畫 JSON

    Returns:
        the moves
        要搬的卡
    """
    return [CardMove(**m) for m in data["moves"]]


async def _run_plan(args: argparse.Namespace) -> int:
    """Plan, write the plan file and (with ``--execute``) move the cards.

    規劃、寫出計畫檔，有 ``--execute`` 時才搬卡。

    Args:
        args: the parsed arguments
            解析後的參數

    Returns:
        the exit code; 1 if a card is not in its target deck after the move
        結束碼；搬完有卡不在目標牌組時為 1
    """
    registry = build_registry()
    keys = list(registry) if args.project == "all" else [args.project]
    known_titles = set(await load_game_titles())
    master_title = await load_game_title(args.master_game)
    only = {int(x) for x in args.only_note_ids.split(",")} if args.only_note_ids else None
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    client = AnkiClient()
    exit_code = 0
    try:
        for key in keys:
            profile = registry[key]
            notes, card_decks = await _fetch_notes_and_decks(client, profile.root_deck)
            plan = plan_project(profile, notes, card_decks, known_titles=known_titles,
                                master_title=master_title, only_note_ids=only)
            plan_path = out_dir / f"{key}_{stamp}.json"
            plan_path.write_text(
                json.dumps(plan_to_json(plan, created_at=stamp), ensure_ascii=False, indent=2), encoding="utf-8")
            print("\n".join(summarize(plan)))
            print(f"   計畫檔（同時是回滾檔）：{plan_path}")

            if not args.execute or not plan.moves and not plan.tag_additions:
                continue
            if only is None:
                answer = await asyncio.to_thread(input, f"要正式搬 {len(plan.moves)} 張 {key} 的卡嗎？ [y/N]: ")
                if answer.strip().lower() != "y":
                    print("已取消。")
                    continue
            print("🚚 搬移中...")
            await _apply_moves(client, plan.moves)
            by_tag: dict[str, list[int]] = {}
            for note_id, tag in plan.tag_additions:
                by_tag.setdefault(tag, []).append(note_id)
            for tag, note_ids in by_tag.items():
                await client.add_tags(note_ids, tag)
                print(f"   🏷️ {tag}：{len(note_ids)} 張母卡")
            problems = await _verify(client, {m.card_id: m.to_deck for m in plan.moves})
            if problems:
                exit_code = 1
                print("❌ 搬完後比對有問題：")
                print("\n".join(f"   {p}" for p in problems[:20]))
            else:
                print(f"✅ {len(plan.moves)} 張卡都已在目標牌組。")
    finally:
        await client.close()
        await dispose_corpus_engine()
    return exit_code


async def _run_rollback(args: argparse.Namespace) -> int:
    """Move the cards of a plan file back to their original decks.

    把計畫檔裡的卡搬回原牌組。

    Args:
        args: the parsed arguments; ``rollback`` is the plan file
            解析後的參數；``rollback`` 是計畫檔

    Returns:
        the exit code; 1 if a card is not back in its original deck
        結束碼；有卡沒回到原牌組時為 1
    """
    data = json.loads(Path(args.rollback).read_text(encoding="utf-8"))
    moves = _moves_from_json(data)
    tags = data.get("tag_additions", [])
    print(f"回滾 {args.rollback}：{len(moves)} 張卡搬回原牌組，移除 {len(tags)} 個遷移加上的標籤。")
    if not args.execute:
        print("（乾跑；加 --execute 才會執行）")
        return 0
    client = AnkiClient()
    try:
        await _apply_moves(client, moves, reverse=True)
        by_tag: dict[str, list[int]] = {}
        for item in tags:
            by_tag.setdefault(item["tag"], []).append(int(item["note_id"]))
        for tag, note_ids in by_tag.items():
            await client.remove_tags(note_ids, tag)
        problems = await _verify(client, {m.card_id: m.from_deck for m in moves})
        if problems:
            print("❌ 回滾後比對有問題：")
            print("\n".join(f"   {p}" for p in problems[:20]))
            return 1
        print("✅ 全部回到原牌組。")
        return 0
    finally:
        await client.close()


def main() -> None:
    """Parse the arguments and run the migration or the rollback.

    解析參數並執行遷移或回滾。
    """
    parser = argparse.ArgumentParser(description="把自他動詞、核心動詞的卡片搬進遊戲那一層的牌組（預設乾跑）")
    parser.add_argument("--project", choices=["all", *build_registry()], default="all", help="要處理的專案")
    parser.add_argument("--master-game", default=DEFAULT_GAME_ID,
                        help=f"現有母卡屬於哪款遊戲（game_profiles.game_id，預設 {DEFAULT_GAME_ID}）")
    parser.add_argument("--only-note-ids", default=None, help="只處理這些筆記（逗號分隔的 note ID），用於單張實測")
    parser.add_argument("--out", default=str(_DEFAULT_OUT_DIR), help="計畫檔與回滾檔的資料夾（預設在 build/ 底下）")
    parser.add_argument("--rollback", default=None, help="依這個計畫檔把卡搬回原牌組")
    parser.add_argument("--execute", action="store_true", help="正式寫入 Anki；沒有這個參數一律只乾跑")
    args = parser.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    runner = _run_rollback if args.rollback else _run_plan
    sys.exit(asyncio.run(runner(args)))


if __name__ == "__main__":
    main()
