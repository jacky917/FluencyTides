"""Add DracuRiot! to the corpus database without touching other games.

把《ドラクリオット！》加進語料庫 fluencytides_corpus（docs/wip/dracu_riot_flowchart_FEAT_2026-12-06.md）。

Same approach as ``import_senren_banka``: only this game's content rows are
written, and the transaction, re-run guards and id offsets come from that
module's ``write()``. The sources are the compressed asset folder
(``build/story-assets/story/yuzusoft/DracuRiot``), produced by the DR
calibration (``game/ドラクリオット/DR_calib``):

做法同 ``import_senren_banka``：只寫這款遊戲的內容表列，交易、重跑保護與 id 位移都用該模組的
``write()``。來源是壓縮後的素材資料夾（``build/story-assets/story/yuzusoft/DracuRiot``），
由 DR 校準（``game/ドラクリオット/DR_calib``）產生：

- ``calib/DR_point_table.json``: the anchor table, one row per line, measured in the game
  錨點表（每列一句，遊戲實測）
- ``calib/DR_scene_links.json``: the scene links (``flowchart.py``)
  場景連接（``flowchart.py``）
- ``calib/DR_flowchart_nodes.json``: the in-game flowchart nodes, used for the file codes
  遊戲內流程圖節點，用來取檔案代號
- ``calib/DR_bgm_titles.json``: the music-room list with track codes
  音樂鑑賞清單與曲目代號
- ``text/speakers.json`` and ``text/script_lines.jsonl``: speakers and the unpacked script (ruby only)
  說話者與解包劇本（只取注音）

Differences from Senren*Banka: the table has both a Traditional-Chinese and a
Japanese pass, so the thumbnail and the anchor method come from the Japanese
pass (``thumb_jp``, ``hist_matched_jp``) and the other thumbnail is kept in
``attrs.thumb_tw``. Tracks are matched by archive segment, because three
music-room tracks and the title theme have no ``BGMxx`` code; those get the
code ``seg<segment>``.

和千戀＊萬花不同的地方：錨點表有繁中、日文兩輪，縮圖與錨定方式取日文輪（``thumb_jp``、
``hist_matched_jp``），另一張縮圖放 ``attrs.thumb_tw``。BGM 以封存檔段落對曲目，因為音樂鑑賞有三首
與標題曲沒有 ``BGMxx`` 代號；這些曲目的代號是 ``seg<段序號>``。

Usage (from ``backend/``)::

    python -m scripts.database.corpus_rebuild.import_dracu_riot --dry-run
    python -m scripts.database.corpus_rebuild.import_dracu_riot
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

_backend_dir = Path(__file__).resolve().parents[3]
if str(_backend_dir) not in sys.path:
    sys.path.insert(0, str(_backend_dir))

from app.services.story.registry import require_story_game  # noqa: E402
from scripts.database.corpus_rebuild import import_senren_banka as sb  # noqa: E402

GAME_ID = "DracuRiot"
GAME_PROFILE = {
    "game_id": GAME_ID,
    "title_ja_jp": "ドラクリオット！",
    "title_zh_hant": "ドラクリオット！",
    "engine": "kirikiri_packinone",
    "languages": ["ja-JP", "zh-Hant"],
    "voice_dir": "voices",
    "avatar_dir": "avatars",
    "legacy_source": None,
}
#: The compressed-asset folder, from the repo root; pass ``--material`` when running in a worktree.
#: 壓縮後素材的資料夾，從 repo 根目錄算；在 worktree 裡跑時要用 ``--material`` 指定。
DEFAULT_MATERIAL = (Path(__file__).resolve().parents[4] / "build" / "story-assets"
                    / require_story_game(GAME_ID).asset_root())
#: Line-less scenes entered from a menu, not through a link: the prologue start,
#: the after stories (``EXTRA_LINKS`` of the extractor) and replay-only scenes.
#: 從選單進入、不經連接的無台詞場景：序章開頭、after story（擷取器的 ``EXTRA_LINKS``）與只在回想出現的場景。
MENU_ENTRY_RELAYS = frozenset({
    "★プロローグa（始まり）.ks*prologue_A",
    "x_美羽－その１１（おまけ）.ks*Miu_after",
    "x_莉音－第Ｘ話（恥ずかしいこと）ver5.ks*Rio_after",
    "x_エリナ－その１０（マンネリ）.ks*Eri_after",
    "x_梓シナリオ_fix9（台詞数調整後）.ks*Azu_after",
    "x_梓シナリオ_fix9（台詞数調整後）.ks*Azu_after_anus",
    "x_ニコラ－その４_β（既成事実）.ks*dummy7",
    "x_ニコラ－その５（説得_軽量化）.ks*dummy9",
    "x_ニコラ－その６（ネコだにゃ）.ks*dummy9",
    "route_miu.ks*miu_H_4",
})
#: ``hist_matched_jp`` (DR calibration README §5.6 and §5.7) → ``anchor_method``.
#: ``hist_matched_jp``（DR 校準 README §5.6、§5.7）→ ``anchor_method``。
ANCHOR_METHOD = {1: "backlog", 2: "backlog_other", 5: "probe"}
#: ``hist_matched_jp`` values that mean "no backlog match" (choices and three closing lines).
#: 表示「回想紀錄沒有配對」的值（選項與三句收尾台詞）。
NO_ANCHOR = {0}
_ATTR_KEYS = ("segment", "cg_unlock", "replay_unlock", "bgm_unlock", "flags_new", "flags_after_line", "fc_flags",
              "variant_kind", "variant_cond", "thumb_tw")


def _file_label(scene: str) -> tuple[str, str]:
    f, label = scene.split("*", 1)
    return f, label


def file_title(file_name: str) -> str:
    """Return the title part of a script file name.

    回傳腳本檔名的標題部分。

    The ``x_`` prefix, the ``ver5`` suffix and ``.ks`` are dropped, for example
    ``x_莉音－第１話（微熱）ver5.ks`` → ``莉音－第１話（微熱）``.

    去掉 ``x_`` 前綴、``ver5`` 後綴與 ``.ks``，例如 ``x_莉音－第１話（微熱）ver5.ks`` → ``莉音－第１話（微熱）``。

    Args:
        file_name: the script file name
            腳本檔名

    Returns:
        the title
        標題
    """
    t = re.sub(r"(ver[\d.]+)?\.ks$", "", file_name)
    return re.sub(r"^x_", "", t)


def file_codes(nodes: list[dict]) -> dict[str, str]:
    """Map each script file to its in-game flowchart file code (for example ``com03``).

    每個腳本檔 → 遊戲內流程圖的檔案代號（例 ``com03``）。

    Args:
        nodes: the rows of ``DR_flowchart_nodes.json``
            ``DR_flowchart_nodes.json`` 的節點

    A file's first scene node wins; files that only have option or branch nodes (the four
    ``★本編－その１４`` undercover files, ``エリナ－その０．５``) use their first node of any kind.

    以檔案的第一個場景節點為準；只有選項或分歧節點的檔案（四個 ``★本編－その１４`` 臥底檔、
    ``エリナ－その０．５``）用它的第一個任何種類的節點。

    Returns:
        file name → its file code; files with no node at all (``route_*.ks``) are absent
        檔名 → 檔案代號；完全沒有節點的檔案（``route_*.ks``）不在裡面
    """
    out: dict[str, str] = {}
    for scene_only in (True, False):
        for n in nodes:
            if (not scene_only or n.get("kind") == "scene") and n.get("scene") and "*" in n["scene"]:
                f = n["scene"].split("*", 1)[0]
                if not scene_only and f in out:
                    continue
                out.setdefault(f, n["file_code"])
    return out


def load_material(material: Path) -> dict:
    """Read the six source files.

    讀素材資料夾的六個來源。

    Args:
        material: the asset folder of this game
            這款遊戲的素材資料夾

    Returns:
        ``rows``, ``links``, ``nodes``, ``tracks``, ``speakers`` and ``script``
        ``rows``、``links``、``nodes``、``tracks``、``speakers``、``script``

    Raises:
        SystemExit: if a file is missing or malformed
            若檔案不在或格式錯誤
    """
    return {
        "rows": sb._read_json(material / "calib/DR_point_table.json", "rows"),
        "links": sb._read_json(material / "calib/DR_scene_links.json", "links"),
        "nodes": sb._read_json(material / "calib/DR_flowchart_nodes.json"),
        "tracks": sb._read_json(material / "calib/DR_bgm_titles.json", "tracks"),
        "speakers": sb._read_json(material / "text/speakers.json"),
        "script": sb._read_jsonl(material / "text/script_lines.jsonl"),
    }


def _segment_key(archive: str, segment: int | str) -> str:
    return f"{archive}:{segment}"


#: Precedence when two collapsed links join the same scenes: a jump beats the fall-through after it.
#: 收合後兩條連接起訖相同時的優先順序：跳轉優先於跳轉之後的順接。
_KIND_RANK = {"choice": 0, "jump": 1, "next": 2}


def collapse_relays(links: list[dict], has_lines: set[str]) -> tuple[list[dict], dict]:
    """Replace links through line-less labels with direct links between scenes that have lines.

    把經過沒有台詞的標籤的連接，換成有台詞的場景之間的直接連接。

    The calibrated links (``flowchart.py``) follow every label of the script,
    including labels with no line of their own (``Main_part_2``, ``select6``,
    ``branch13_1``, ``route_azu.ks*start``…). The flowchart builder drops
    scenes without lines, so such a chain is followed until it reaches a
    scene with lines or the end of the story. Along a chain the choice link
    (if any) gives the kind and option, otherwise any jump makes it a jump;
    the branch effects are concatenated, and the evidence is ``observed`` only
    when every link was observed. Links from line-less scenes are dropped
    (they are reached through the chain). When collapsing makes two
    non-choice links join the same scenes, the jump is kept and the
    fall-through ``next`` after it is dropped. Two links of the same kind
    that join the same scenes through different relays are alternatives:
    their conditions are joined with "or"; if their branch effects differ,
    the pair is reported under ``conflicts``. Line-less scenes that no chain
    reaches (menu entries such as the prologue or the after stories) are
    reported under ``orphan_relays``.

    校準的連接（``flowchart.py``）照劇本的每個標籤走，包括自己沒有台詞的標籤（``Main_part_2``、
    ``select6``、``branch13_1``、``route_azu.ks*start``…）。建圖程式會丟掉沒有台詞的場景，所以這裡沿著
    連接一直走到有台詞的場景或劇情結束。一條鏈上有選項連接時用它的種類與選項，否則有跳轉就算跳轉；
    分歧旗標依序串接，每一段都是實測時才算 ``observed``。從沒有台詞的場景出發的連接不收（它們已併進
    鏈裡）。收合後兩條非選項連接起訖相同時，保留跳轉，丟掉跳轉之後的順接 ``next``。同種類、起訖相同但
    經過不同中繼的連接是彼此替代的路：條件以「或」併起來；分歧旗標不同時列進 ``conflicts``。沒有任何
    鏈走到的無台詞場景（序章、after story 這類從選單進入的入口）列進 ``orphan_relays``。

    Args:
        links: the calibrated links (``DR_scene_links.json`` ``links``)
            校準的連接（``DR_scene_links.json`` 的 ``links``）
        has_lines: the scenes (``<file>*<label>``) that have lines in the anchor table
            錨點表裡有台詞的場景（``<檔名>*<標籤>``）

    Returns:
        the collapsed links (same keys as the input, ``raw_expression`` joined with ``;``)
        and a report of what was merged or dropped
        收合後的連接（鍵和輸入相同，``raw_expression`` 以 ``;`` 串接）與合併、丟棄的報表
    """
    out_of: dict[str, list[dict]] = collections.defaultdict(list)
    for x in links:
        out_of[x.get("from_scene")].append(x)
    report: collections.Counter = collections.Counter()
    visited: set[str] = set()
    conflicts: list[tuple] = []
    alternatives: dict[tuple, list[str]] = collections.defaultdict(list)
    multi_choice: list[list] = []

    def chains(link: dict, seen: frozenset) -> list[list[dict]]:
        to = link.get("to_scene")
        if not to or to in has_lines:
            return [[link]]
        if to in seen or not out_of.get(to):
            report["dead_end" if to not in seen else "cycle"] += 1
            return []
        report["relay_hops"] += 1
        visited.add(to)
        return [[link, *rest] for nxt in out_of[to] for rest in chains(nxt, seen | {to})]

    merged: dict[tuple, dict] = {}
    for x in links:
        frm = x.get("from_scene")
        if not frm or "*" not in frm:
            report["bad_from"] += 1
            continue
        if frm not in has_lines:
            report["from_relay"] += 1
            continue
        for chain in chains(x, frozenset()):
            if sum(y["kind"] == "choice" for y in chain) > 1:
                multi_choice.append([y.get("from_scene") for y in chain])
            choice = next((y for y in chain if y["kind"] == "choice"), None)
            kind = "choice" if choice else ("jump" if any(y["kind"] == "jump" for y in chain) else "next")
            first = choice or chain[0]
            raws = [y["raw_expression"] for y in chain if y.get("raw_expression")]
            row = {
                **first, "from_scene": x["from_scene"], "to_scene": chain[-1].get("to_scene"),
                "to_point": chain[-1].get("to_point"), "kind": kind,
                "raw_expression": ";".join(raws) or None,
                "condition_text_zh_hant": next((y["condition_text_zh_hant"] for y in chain
                                                if y.get("condition_text_zh_hant")), None),
                "evidence": "observed" if all(y["evidence"] == "observed" for y in chain) else "inferred",
                "note": next((y["note"] for y in chain if y.get("note")), None),
            }
            if kind == "choice":
                key = (row["from_scene"], "choice", row.get("option_index"), row["to_scene"])
            else:
                key = (row["from_scene"], "flow", None, row["to_scene"])
            old = merged.get(key)
            if old is None:
                merged[key] = row
                continue
            if old["kind"] == kind and old.get("raw_expression") == row.get("raw_expression"):
                # 經不同中繼到同一場景、只差條件（例 route_jump 前的五條路線條件）：條件是「或」，收集起來最後併成一句
                cond = row.get("condition_text_zh_hant")
                if cond:
                    alternatives[key].append(cond)
            elif old["kind"] == kind:
                # 同一種連接、起訖相同，分歧旗標卻不同：丟哪一條都會少旗標，交給 check() 擋
                conflicts.append((row["from_scene"], kind, row.get("option_index"), row["to_scene"],
                                  old.get("raw_expression"), row.get("raw_expression")))
            if _KIND_RANK[kind] < _KIND_RANK[old["kind"]]:
                report["fallthrough_dropped"] += 1
                merged[key] = row
            else:
                report["fallthrough_dropped" if old["kind"] != kind else "duplicate"] += 1
    for key, conds in alternatives.items():
        conds = list(dict.fromkeys(c for c in (merged[key].get("condition_text_zh_hant"), *conds) if c))
        if len(conds) > 1:
            merged[key]["condition_text_zh_hant"] = "條件（任一）：" + "；".join(_bare_condition(c) for c in conds)
            report["conditions_merged"] += len(conds) - 1
    out = dict(report)
    # 從沒被任何鏈走到的中繼出發的連接，不會出現在收合結果裡
    orphans = sorted({x["from_scene"] for x in links if x.get("from_scene") and "*" in x["from_scene"]
                      and x["from_scene"] not in has_lines and x["from_scene"] not in visited})
    for name, value in (("conflicts", conflicts), ("multi_choice_chains", multi_choice), ("orphan_relays", orphans)):
        if value:
            out[name] = value
    return list(merged.values()), out


def _bare_condition(text: str) -> str:
    """Return a condition text without its ``條件：`` prefix and ``CheckBranchFlags("…")`` wrapper.

    回傳去掉 ``條件：`` 前綴與 ``CheckBranchFlags("…")`` 外殼的條件文字（併成一句時才放得進 255 字）。
    """
    text = text.removeprefix("條件：")
    m = re.fullmatch(r'CheckBranchFlags\("(.*)"\)', text)
    return m.group(1) if m else text


def build(src: dict) -> sb.Content:
    """Build all content tables with local ids starting at 1.

    組出全部內容表（區域 id 從 1 起）。

    Args:
        src: the sources returned by :func:`load_material`
            ``load_material`` 回傳的來源

    Returns:
        the assembled rows and a report
        組好的資料列與報表

    Raises:
        SystemExit: if a row's ``scene`` is not ``<file>*<label>``
            若有列的 ``scene`` 不是 ``<檔名>*<標籤>``
    """
    c = sb.Content()
    rows = sorted(src["rows"], key=lambda r: r["story_order"])
    codes = file_codes(src["nodes"])

    # ---------- 檔案、場景（依劇情順序第一次出現）/ files and scenes
    file_ids: dict[str, int] = {}
    scene_ids: dict[str, int] = {}
    per_file: collections.Counter = collections.Counter()

    def ensure_scene(scene: str | None) -> int | None:
        if not scene or "*" not in scene:
            return None
        f, label = _file_label(scene)
        if f not in file_ids:
            file_ids[f] = len(file_ids) + 1
            c.files.append({"file_id": file_ids[f], "game_id": GAME_ID, "file_name": f,
                            "file_no": codes.get(f) or re.sub(r"\.ks$", "", f)[:16],
                            "title_ja_jp": file_title(f), "title_zh_hant": None, "file_order": file_ids[f]})
        if scene not in scene_ids:
            scene_ids[scene] = len(scene_ids) + 1
            per_file[f] += 1
            c.scenes.append({"scene_id": scene_ids[scene], "file_id": file_ids[f], "label": label,
                             "scene_order": per_file[f]})
        return scene_ids[scene]

    bad_scene = [(r.get("story_order"), r.get("scene")) for r in rows if not r.get("scene") or "*" not in r["scene"]]
    if bad_scene:
        raise SystemExit(f"❌ 錨點表有 {len(bad_scene)} 列的 scene 不是 <檔名>*<標籤>：{bad_scene[:5]}")
    for r in rows:
        ensure_scene(r["scene"])

    # ---------- 說話者 / speakers（依台詞數）
    speaker_ids: dict[str, int] = {}
    for n, s in enumerate(sorted(src["speakers"], key=lambda x: -x["line_count"]), start=1):
        speaker_ids[s["name_ja_jp"]] = n
        c.speakers.append({"speaker_id": n, "game_id": GAME_ID, "name_ja_jp": s["name_ja_jp"],
                           "name_zh_hant": s.get("name_zh_hant"), "name_zh_hant_src": s.get("name_zh_hant_src"),
                           "voice_prefix": s.get("voice_prefix"), "avatar_file": s.get("avatar_file"),
                           "sort_order": n})

    # ---------- BGM 曲目：音樂鑑賞清單，加上台詞用到、清單沒有的段落 / tracks by archive segment
    by_segment: dict[str, int] = {}
    by_code: dict[str, int] = {}

    def add_track(archive: str, segment: int, code: str | None, gallery_no, title_jp, title_tw) -> None:
        key = _segment_key(archive, segment)
        tid = len(c.tracks) + 1
        by_segment[key] = tid
        code = code or f"seg{segment}"
        by_code[code] = tid
        c.tracks.append({"track_id": tid, "game_id": GAME_ID, "code": code, "archive_index": int(segment),
                         "gallery_no": gallery_no, "title_ja_jp": title_jp or None, "title_zh_hant": title_tw or None})

    for t in sorted(src["tracks"], key=lambda t: t["music_no"]):
        add_track(t["archive"], t["segment"], t.get("code"), t["music_no"], t.get("title_jp"), t.get("title_tw"))
    extra_segments = sorted({s for r in rows for s in (r.get("bgm_segments") or []) if s not in by_segment},
                            key=lambda s: int(s.rsplit(":", 1)[1]))
    for s in extra_segments:
        archive, segment = s.rsplit(":", 1)
        add_track(archive, int(segment), None, None, None, None)

    # ---------- 注音：只有含注音的句子 / ruby, only for lines that have it
    ruby: dict[tuple[str, str, str], str] = {}
    for x in src["script"]:
        if "[" in (x.get("ruby_ja_jp") or ""):
            ruby[(x["file"], x["label"], sb._norm(x["text_ja_jp"]))] = sb._STYLE.sub("", x["ruby_ja_jp"])

    # ---------- 台詞 / lines
    seq: collections.Counter = collections.Counter()
    missing_bgm: collections.Counter = collections.Counter()
    unknown_hist: collections.Counter = collections.Counter()
    last_chapter = None
    for n, r in enumerate(rows):
        is_choice = r["kind"] == "choice"
        sid = scene_ids[r["scene"]]
        text = r.get("text_jp")
        if is_choice and not text:
            text = "選択肢：" + " / ".join(o["jp"] for o in r["choice_options"] or [])
        voices = sb._voices(r.get("voice"))
        attrs = {k: r[k] for k in _ATTR_KEYS if r.get(k)}
        if r.get("chart"):
            attrs["fc_node"] = r["chart"]
        if len(voices) > 1:
            attrs["voices"] = voices
        if is_choice:
            attrs["choice_options"] = r["choice_options"]
        chapter = r.get("chapter_jp") or last_chapter
        last_chapter = chapter
        hist = r.get("hist_matched_jp")
        line = {
            "id": n + 1, "game_id": GAME_ID, "scene_id": sid, "seq": seq[sid], "story_order": r["story_order"],
            "kind": "choice" if is_choice else "line", "point": r["point"], "chapter_label": chapter,
            "speaker_id": speaker_ids.get(r.get("speaker_jp")) if r.get("speaker_jp") else None,
            "text_ja_jp": text, "text_zh_hant": r.get("text_tw") or None,
            "ruby_ja_jp": None if is_choice else ruby.get((r["file"], r["label"], sb._norm(text))),
            "voice_file": voices[0] if voices else None,
            "is_h": 1 if r.get("is_h") else 0, "h_label": None, "thumb": r.get("thumb_jp") or None,
            "bgm_detect": None, "bgm_may_change": 0, "attrs": attrs or None, "status": "active",
            "in_corpus": 0 if is_choice else 1, "origin": "game_only",
            "anchor_method": ANCHOR_METHOD.get(hist), "anchor_verified_at": None,
        }
        if not is_choice and hist not in ANCHOR_METHOD and hist not in NO_ANCHOR:
            unknown_hist[hist] += 1
        seq[sid] += 1
        c.lines.append(line)
        segments = r.get("bgm_segments") or []
        for o, code in enumerate(r.get("bgm_codes") or []):
            # 掃描到的段落優先；只有劇本補的（bgm_sampled＝2）沒有段落，改用代號
            tid = by_segment.get(segments[o]) if o < len(segments) else by_code.get(code)
            if tid:
                c.line_bgm.append((line["id"], o, tid))
            else:
                missing_bgm[segments[o] if o < len(segments) else code] += 1

    # ---------- 場景連接 / scene links：先收合中繼標籤，其餘同 import_senren_banka 的取捨
    collapsed, relay_report = collapse_relays(src["links"], {r["scene"] for r in rows})
    seen: set[tuple] = set()
    skipped: collections.Counter = collections.Counter()
    for x in collapsed:
        frm, to = ensure_scene(x.get("from_scene")), ensure_scene(x.get("to_scene"))
        key = (frm, x["kind"], x.get("option_index"), to)
        if frm is None:
            skipped["bad_from"] += 1
            continue
        if key in seen:
            skipped["duplicate"] += 1
            continue
        if frm == to:
            skipped["self_loop"] += 1
            continue
        seen.add(key)
        c.links.append({
            "link_id": len(c.links) + 1, "game_id": GAME_ID, "from_scene_id": frm, "to_scene_id": to,
            "to_point": x.get("to_point"), "kind": x["kind"], "option_index": x.get("option_index"),
            "option_text_ja_jp": x.get("option_text_ja_jp"), "option_text_zh_hant": x.get("option_text_zh_hant"),
            "condition_text_ja_jp": None, "condition_text_zh_hant": x.get("condition_text_zh_hant"),
            "condition_vars": None, "effects": sb.parse_branch_effects(x.get("raw_expression")) or None,
            "raw_expression": x.get("raw_expression"), "via": x.get("via"), "evidence": x["evidence"],
            "note": x.get("note"),
        })

    c.report = {
        "lines": len(c.lines), "kinds": collections.Counter(x["kind"] for x in c.lines),
        "files": len(c.files), "scenes": len(c.scenes), "speakers": len(c.speakers), "tracks": len(c.tracks),
        "tracks_without_code": [t["code"] for t in c.tracks if t["code"].startswith("seg")],
        "line_bgm": len(c.line_bgm), "links": collections.Counter(x["kind"] for x in c.links),
        "links_evidence": collections.Counter(x["evidence"] for x in c.links),
        "ruby": sum(1 for x in c.lines if x["ruby_ja_jp"]),
        "anchor_method": collections.Counter(x["anchor_method"] for x in c.lines),
        "files_without_code": [f["file_name"] for f in c.files if f["file_name"] not in codes],
        "unknown_hist_matched": dict(unknown_hist),
        "missing_bgm": dict(missing_bgm),
        "links_skipped": dict(skipped), "relays": relay_report,
        "no_speaker_match": sorted({r["speaker_jp"] for r in rows if r.get("speaker_jp") and r["speaker_jp"] not in speaker_ids}),
    }
    return c


def check(c: sb.Content, src: dict) -> list[str]:
    """Run the pre-write checks.

    寫入前檢查。

    Args:
        c: the assembled rows
            組好的資料
        src: the sources
            來源

    Returns:
        the problems found; empty when the data can be written
        發現的問題；可以寫入時為空串列
    """
    problems = []
    orders = [x["story_order"] for x in c.lines]
    if orders != list(range(len(orders))):
        problems.append("story_order 不是 0 起連號")
    pts = collections.Counter((x["scene_id"], x["point"]) for x in c.lines if x["point"] is not None)
    if any(v > 1 for v in pts.values()):
        problems.append("同場景的存檔點重複")
    if c.report["no_speaker_match"]:
        problems.append(f"說話者不在 speakers.json：{c.report['no_speaker_match']}")
    if c.report["missing_bgm"]:
        problems.append(f"BGM 對不到曲目：{c.report['missing_bgm']}")
    if c.report["links_skipped"].get("bad_from"):
        problems.append(f"場景連接的起點不是 <檔名>*<標籤>：{c.report['links_skipped']['bad_from']} 條")
    if c.report["unknown_hist_matched"]:
        problems.append(f"台詞的 hist_matched_jp 不認得：{c.report['unknown_hist_matched']}")
    codes = collections.Counter(f["file_no"] for f in c.files)
    if any(v > 1 for v in codes.values()):
        problems.append(f"檔案代號重複：{[k for k, v in codes.items() if v > 1]}")
    if any(len(f["file_no"]) > 16 for f in c.files):
        problems.append("file_no 超過 16 字")
    want_ruby = sum(1 for x in src["script"] if x.get("in_table") and "[" in (x.get("ruby_ja_jp") or ""))
    if c.report["ruby"] < want_ruby:
        problems.append(f"注音句數 {c.report['ruby']} < 劇本（在錨點表內的）{want_ruby}")
    if any(x["raw_expression"] and len(x["raw_expression"]) > 255 for x in c.links):
        problems.append("場景連接的 raw_expression 超過 255 字")
    relays = c.report["relays"]
    if relays.get("dead_end") or relays.get("cycle"):
        problems.append(f"中繼標籤走不到有台詞的場景：dead_end {relays.get('dead_end')}、cycle {relays.get('cycle')}")
    if relays.get("bad_from"):
        problems.append(f"校準連接的起點不是 <檔名>*<標籤>：{relays['bad_from']} 條")
    if relays.get("conflicts"):
        problems.append(f"收合後起訖相同、分歧旗標不同的連接（丟掉會少旗標）：{relays['conflicts']}")
    if relays.get("multi_choice_chains"):
        problems.append(f"一條鏈上有兩個以上選項（只會留第一個）：{relays['multi_choice_chains']}")
    orphans = sorted(set(relays.get("orphan_relays", [])) - MENU_ENTRY_RELAYS)
    if orphans:
        problems.append(f"沒有鏈走到的無台詞場景（它們之後的連接會消失；確認是選單入口再加進 MENU_ENTRY_RELAYS）：{orphans}")
    if any(x["condition_text_zh_hant"] and len(x["condition_text_zh_hant"]) > 255 for x in c.links):
        problems.append("場景連接的 condition_text_zh_hant 超過 255 字")
    empty = [x["story_order"] for x in c.lines if not x["text_ja_jp"] or x["text_ja_jp"] == "選択肢："]
    if empty:
        problems.append(f"台詞或選項沒有日文文字：{len(empty)} 句（story_order 例 {empty[:5]}）")
    track_codes = collections.Counter(t["code"] for t in c.tracks)
    if any(v > 1 for v in track_codes.values()):
        problems.append(f"曲目代號重複：{[k for k, v in track_codes.items() if v > 1]}")
    for col, n in (("text_ja_jp", 1024), ("text_zh_hant", 1024), ("voice_file", 64), ("chapter_label", 64)):
        if any(x[col] and len(x[col]) > n for x in c.lines):
            problems.append(f"{col} 超過 {n} 字")
    return problems


def main() -> None:
    """Run the import from the command line.

    命令列進入點。
    """
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--material", type=Path, default=DEFAULT_MATERIAL)
    ap.add_argument("--dry-run", action="store_true", help="只輸出報表，不寫資料庫 / report only")
    ap.add_argument("--drop-story-builds", action="store_true", help="一併刪掉這款遊戲的流程圖建置")
    args = ap.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    src = load_material(args.material)
    c = build(src)
    print(json.dumps(c.report, ensure_ascii=False, indent=1, default=dict))
    problems = check(c, src)
    if problems:
        sys.exit("❌ 不寫入：\n" + "\n".join(f"- {p}" for p in problems))
    if args.dry_run:
        print("只檢查（--dry-run），未寫入。")
        return
    # 資料庫只由 .env 的 MYSQL_DATABASE 決定（和後端相同）
    from app.core.config import settings

    result = sb.write(c, settings.MYSQL_DATABASE, args.drop_story_builds, GAME_PROFILE)
    print(f"✅ 已寫入 {settings.MYSQL_DATABASE}：{result}")


if __name__ == "__main__":
    main()
