"""ドラクリオット！語料庫匯入的測試：中繼標籤收合、組資料（build／check）與寫入（假連線）。

Tests for the DracuRiot! corpus import: collapsing line-less relay labels,
the in-memory build and checks, and ``write()`` with the DR profile against
a fake connection.
"""

import pytest

from scripts.database.corpus_rebuild import import_dracu_riot as importer
from scripts.database.corpus_rebuild import import_senren_banka as sb
from tests.test_corpus_import_senren_banka import FakeConn

F1 = "★本編－その３（初事件）.ks"
F2 = "x_美羽－その１（意識）.ks"
F3 = "route_miu.ks"


def _link(frm, to, kind="next", evidence="observed", **kw):
    base = {"from_scene": frm, "to_scene": to, "to_point": None, "kind": kind, "option_index": None,
            "option_text_ja_jp": None, "option_text_zh_hant": None, "condition_text_zh_hant": None,
            "raw_expression": None, "via": None, "evidence": evidence, "note": None}
    base.update(kw)
    return base


def _row(order, scene, point, kind="line", **kw):
    f, label = scene.split("*", 1)
    base = {"story_order": order, "kind": kind, "scene": scene, "file": f, "label": label, "point": point,
            "chapter_jp": "CHAPTER 2-3", "chart": None, "speaker_jp": None, "text_jp": f"台詞{order}",
            "text_tw": f"台詞{order}", "voice": "", "is_h": 0, "thumb_jp": f"jp{order}", "thumb_tw": f"tw{order}",
            "bgm_codes": [], "bgm_segments": [], "choice_options": None, "hist_matched_jp": 1}
    base.update(kw)
    return base


def _src():
    rows = [
        _row(0, f"{F1}*dummy1", 1, chart="com03*Main_part_3", speaker_jp="美羽", voice="miu003_001.ogg",
             bgm_codes=["BGM18"], bgm_segments=["data.xp3:109"]),
        _row(1, f"{F1}*dummy1", 2, chapter_jp=None, bgm_codes=[""], bgm_segments=["data.xp3:137"]),
        _row(2, f"{F1}*dummyselect1", 0, kind="choice", text_jp="選択肢：美羽と一緒 / 布良さんと一緒",
             hist_matched_jp=0, choice_options=[{"idx": 0, "jp": "美羽と一緒"}, {"idx": 1, "jp": "布良さんと一緒"}]),
        _row(3, f"{F1}*part003_01A", 1, bgm_codes=["BGM19"], bgm_sampled=2),
        _row(4, f"{F2}*dummy1", 1, hist_matched_jp=5, chapter_jp="AFTER STORY", bgm_segments=["data.xp3:177"],
             bgm_codes=[""]),
    ]
    links = [
        # dummy1 → (中繼) select3 → dummyselect1
        _link(f"{F1}*dummy1", f"{F1}*select3"),
        _link(f"{F1}*select3", f"{F1}*dummyselect1", evidence="inferred"),
        # 選項 → 有台詞的場景
        _link(f"{F1}*dummyselect1", f"{F1}*part003_01A", kind="choice", option_index=0,
              option_text_ja_jp="美羽と一緒", raw_expression='SetBranchFlags("com03*select3",1)'),
        # 經過沒有台詞的路線入口：跳轉與其後的順接指向同一處
        _link(f"{F1}*part003_01A", f"{F3}*start", kind="jump"),
        _link(f"{F1}*part003_01A", f"{F3}*start"),
        _link(f"{F3}*start", f"{F2}*Miu_part_01", kind="jump"),
        _link(f"{F2}*Miu_part_01", f"{F2}*dummy1"),
        _link(f"{F2}*dummy1", None, note="結局：回到標題"),
    ]
    nodes = [
        {"node": "com03*Main_part_3", "file_code": "com03", "kind": "scene", "tab": "common",
         "scene": f"{F1}*Main_part_3"},
        {"node": "miu01*Miu_part_01", "file_code": "miu01", "kind": "scene", "tab": "miu",
         "scene": f"{F2}*Miu_part_01"},
    ]
    tracks = [
        {"music_no": 3, "archive": "data.xp3", "segment": 109, "code": "BGM18", "title_jp": "Dazzling Sun",
         "title_tw": "Dazzling Sun"},
        {"music_no": 13, "archive": "data.xp3", "segment": 137, "code": None, "title_jp": "Boke and Tsukkomi",
         "title_tw": "Boke and Tsukkomi"},
        {"music_no": 34, "archive": "data.xp3", "segment": 139, "code": "BGM19", "title_jp": "Love Deepens",
         "title_tw": "Love Deepens"},
    ]
    speakers = [{"name_ja_jp": "美羽", "name_zh_hant": "美羽", "name_zh_hant_src": "game", "voice_prefix": "miu",
                 "avatar_file": "美羽.jpg", "line_count": 9}]
    script = [{"file": F1, "label": "dummy1", "text_ja_jp": "台詞0", "ruby_ja_jp": "[だい]台詞0", "in_table": True}]
    return {"rows": rows, "links": links, "nodes": nodes, "tracks": tracks, "speakers": speakers, "script": script}


# ---------- 中繼標籤收合 / relay collapsing ----------


def test_relays_collapse_into_direct_links():
    src = _src()
    links, report = importer.collapse_relays(src["links"], {r["scene"] for r in src["rows"]})
    got = {(x["from_scene"], x["kind"], x["to_scene"]) for x in links}
    assert got == {
        (f"{F1}*dummy1", "next", f"{F1}*dummyselect1"),
        (f"{F1}*dummyselect1", "choice", f"{F1}*part003_01A"),
        (f"{F1}*part003_01A", "jump", f"{F2}*dummy1"),
        (f"{F2}*dummy1", "next", None),
    }
    # 順接那條經過路線入口的跳轉，收合後也是跳轉，和第一條重複
    assert report["from_relay"] == 3 and report["duplicate"] == 1


def test_collapsed_link_is_observed_only_when_every_hop_was():
    src = _src()
    links, _ = importer.collapse_relays(src["links"], {r["scene"] for r in src["rows"]})
    by_from = {x["from_scene"]: x for x in links}
    assert by_from[f"{F1}*dummy1"]["evidence"] == "inferred"
    assert by_from[f"{F1}*part003_01A"]["evidence"] == "observed"


def test_choice_through_a_relay_keeps_its_option_and_effects():
    links = [_link("a.ks*x", "a.ks*sel", kind="choice", option_index=1, option_text_ja_jp="B",
                   raw_expression='SetBranchFlags("a*s",2)'),
             _link("a.ks*sel", "a.ks*y", raw_expression='SetBranchFlags("a*t",1)')]
    (link,), _ = importer.collapse_relays(links, {"a.ks*x", "a.ks*y"})
    assert (link["kind"], link["option_index"], link["option_text_ja_jp"], link["to_scene"]) == ("choice", 1, "B", "a.ks*y")
    assert link["raw_expression"] == 'SetBranchFlags("a*s",2);SetBranchFlags("a*t",1)'
    assert sb.parse_branch_effects(link["raw_expression"]) == [
        {"var": "a*s", "op": "set", "value": 2}, {"var": "a*t", "op": "set", "value": 1}]


def test_relay_branches_fan_out_and_dead_ends_are_reported():
    links = [_link("a.ks*x", "a.ks*branch"), _link("a.ks*branch", "a.ks*p", kind="jump"),
             _link("a.ks*branch", "a.ks*q"), _link("a.ks*q", "a.ks*nowhere")]
    out, report = importer.collapse_relays(links, {"a.ks*x", "a.ks*p"})
    assert [(x["kind"], x["to_scene"]) for x in out] == [("jump", "a.ks*p")]
    assert report["dead_end"] == 1


def test_relay_cycles_stop():
    links = [_link("a.ks*x", "a.ks*r1"), _link("a.ks*r1", "a.ks*r2"), _link("a.ks*r2", "a.ks*r1")]
    out, report = importer.collapse_relays(links, {"a.ks*x"})
    assert out == [] and report["cycle"] == 1


# ---------- build ----------


def test_build_maps_files_scenes_and_links():
    c = importer.build(_src())
    assert [(f["file_name"], f["file_no"], f["title_ja_jp"]) for f in c.files] == [
        (F1, "com03", "★本編－その３（初事件）"), (F2, "miu01", "美羽－その１（意識）")]
    # 只有有台詞的場景與它們之間的連接
    assert [s["label"] for s in c.scenes] == ["dummy1", "dummyselect1", "part003_01A", "dummy1"]
    assert {(x["kind"], x["to_scene_id"]) for x in c.links} == {("next", 2), ("choice", 3), ("jump", 4), ("next", None)}
    choice = next(x for x in c.links if x["kind"] == "choice")
    assert choice["effects"] == [{"var": "com03*select3", "op": "set", "value": 1}]
    assert importer.check(c, _src()) == []


def test_build_line_fields_from_the_japanese_pass():
    c = importer.build(_src())
    first, second, choice, _, after = c.lines
    assert (first["thumb"], first["attrs"]["thumb_tw"], first["attrs"]["fc_node"]) == ("jp0", "tw0", "com03*Main_part_3")
    assert first["voice_file"] == "miu003_001" and first["speaker_id"] == 1
    assert first["ruby_ja_jp"] == "[だい]台詞0"
    assert second["chapter_label"] == "CHAPTER 2-3"  # 沒有章節時沿用上一句
    assert (choice["kind"], choice["in_corpus"], choice["anchor_method"]) == ("choice", 0, None)
    assert choice["text_ja_jp"] == "選択肢：美羽と一緒 / 布良さんと一緒"
    assert [x["anchor_method"] for x in c.lines] == ["backlog", "backlog", None, "backlog", "probe"]
    assert after["chapter_label"] == "AFTER STORY"


def test_tracks_match_by_segment_and_codeless_ones_get_a_segment_code():
    c = importer.build(_src())
    assert [(t["code"], t["archive_index"], t["gallery_no"]) for t in c.tracks] == [
        ("BGM18", 109, 3), ("seg137", 137, 13), ("BGM19", 139, 34), ("seg177", 177, None)]
    code = {t["track_id"]: t["code"] for t in c.tracks}
    assert [(lid, code[tid]) for lid, _, tid in c.line_bgm] == [(1, "BGM18"), (2, "seg137"), (4, "BGM19"), (5, "seg177")]
    assert c.report["tracks_without_code"] == ["seg137", "seg177"]


def test_unknown_hist_matched_is_a_problem():
    src = _src()
    src["rows"][0]["hist_matched_jp"] = 7
    c = importer.build(src)
    assert any("hist_matched_jp" in p for p in importer.check(c, src))


def test_file_codes_fall_back_to_option_nodes():
    nodes = [{"node": "com14m*Main_part_14miu", "file_code": "com14m", "kind": "option", "tab": "common",
              "scene": "★本編－その１４（美羽アンダーカバー）.ks*Main_part_14miu"},
             {"node": "com03*select3", "file_code": "com03", "kind": "choice", "tab": "common",
              "scene": f"{F1}*dummyselect1"},
             {"node": "com03*Main_part_3", "file_code": "com03x", "kind": "scene", "tab": "common",
              "scene": f"{F1}*Main_part_3"}]
    assert importer.file_codes(nodes) == {F1: "com03x", "★本編－その１４（美羽アンダーカバー）.ks": "com14m"}


def test_file_title_strips_prefix_and_version():
    assert importer.file_title("x_莉音－第１話（微熱）ver5.ks") == "莉音－第１話（微熱）"
    assert importer.file_title("莉音－第９話（真相）ver5.1.ks") == "莉音－第９話（真相）"


# ---------- write（假連線，共用千戀＊萬花的 write）----------


def test_write_uses_the_dracu_riot_profile(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(sb, "connect", lambda database: conn)
    result = sb.write(importer.build(_src()), "fluencytides_corpus", False, importer.GAME_PROFILE)
    assert result == {"lines": 5, "id_range": [1, 5]}
    deletes = [params for sql, params in conn.log if sql.startswith("DELETE")]
    assert deletes and all(p == ("DracuRiot",) for p in deletes)
    profile = next(params for sql, params in conn.log if sql.startswith("INSERT INTO game_profiles"))
    assert profile[0] == "DracuRiot" and profile[3] == "kirikiri_packinone"
    refs = [sql for sql, _ in conn.log if "card_gen_log" in sql]
    assert refs and all("'DracuRiot'" in sql for sql in refs)
    assert conn.committed


def test_write_refuses_content_of_another_game_before_connecting(monkeypatch):
    # 忘了傳 profile：預設是千戀＊萬花，DR 的內容不能拿去刪千戀＊萬花的列
    monkeypatch.setattr(sb, "connect", lambda database: pytest.fail("不應該連線"))
    with pytest.raises(SystemExit, match="不寫入"):
        sb.write(importer.build(_src()), "fluencytides_corpus", False)


@pytest.mark.parametrize("table", ["card_gen_log", "rel_links"])
def test_write_refuses_when_dracu_riot_lines_are_referenced(monkeypatch, table):
    conn = FakeConn(refs={table: 1})
    monkeypatch.setattr(sb, "connect", lambda database: conn)
    with pytest.raises(SystemExit, match="不能重匯"):
        sb.write(importer.build(_src()), "fluencytides_corpus", False, importer.GAME_PROFILE)
    assert conn.rolled_back and not conn.committed


def test_jump_beats_the_fall_through_next_to_the_same_scene():
    links = [_link("a.ks*x", "a.ks*y"), _link("a.ks*x", "a.ks*y", kind="jump")]
    (link,), report = importer.collapse_relays(links, {"a.ks*x", "a.ks*y"})
    assert link["kind"] == "jump" and report["fallthrough_dropped"] == 1


# ---------- 收合時不能無聲丟資料 / collapsing must not drop data silently ----------


def _route_jump_links(effects=(None, None)):
    # 兩條路線入口（中繼）各帶條件，都順接到同一個有台詞的 route_jump
    return [_link("a.ks*x", "a.ks*jump_miu", kind="jump", condition_text_zh_hant='條件：CheckBranchFlags("miu_flag == 0xF")',
                  raw_expression=effects[0]),
            _link("a.ks*x", "a.ks*jump_azu", kind="jump", condition_text_zh_hant='條件：CheckBranchFlags("azu_flag == 0xF")',
                  raw_expression=effects[1]),
            _link("a.ks*jump_miu", "a.ks*route_jump"), _link("a.ks*jump_azu", "a.ks*route_jump")]


def test_alternative_conditions_to_the_same_scene_are_joined():
    (link,), report = importer.collapse_relays(_route_jump_links(), {"a.ks*x", "a.ks*route_jump"})
    assert link["condition_text_zh_hant"] == "條件（任一）：miu_flag == 0xF；azu_flag == 0xF"
    assert report["conditions_merged"] == 1 and "conflicts" not in report


def test_links_with_different_effects_to_the_same_scene_are_a_conflict():
    effects = ('SetBranchFlags("a*s",1)', 'SetBranchFlags("a*s",2)')
    _, report = importer.collapse_relays(_route_jump_links(effects), {"a.ks*x", "a.ks*route_jump"})
    assert [c[4:] for c in report["conflicts"]] == [effects]


def test_a_chain_with_two_choices_is_reported():
    links = [_link("a.ks*x", "a.ks*sel", kind="choice", option_index=0),
             _link("a.ks*sel", "a.ks*y", kind="choice", option_index=1)]
    _, report = importer.collapse_relays(links, {"a.ks*x", "a.ks*y"})
    assert report["multi_choice_chains"] == [["a.ks*x", "a.ks*sel"]]


def test_bad_origins_and_unreached_relays_are_reported():
    links = [_link(None, "a.ks*y"), _link("broken", "a.ks*y"), _link("a.ks*menu", "a.ks*y")]
    out, report = importer.collapse_relays(links, {"a.ks*y"})
    assert out == [] and report["bad_from"] == 2 and report["orphan_relays"] == ["a.ks*menu"]


def _checked(src, **relays):
    c = importer.build(src)
    c.report["relays"].update(relays)
    return importer.check(c, src)


@pytest.mark.parametrize("relays, message", [
    ({"conflicts": [("a", "jump", None, "b", "x", "y")]}, "分歧旗標不同"),
    ({"multi_choice_chains": [["a", "b"]]}, "兩個以上選項"),
    ({"bad_from": 1}, "起點不是"),
    ({"orphan_relays": ["a.ks*menu"]}, "MENU_ENTRY_RELAYS"),
])
def test_check_stops_on_dropped_links(relays, message):
    assert any(message in p for p in _checked(_src(), **relays))


def test_check_accepts_the_known_menu_entries():
    entries = sorted(importer.MENU_ENTRY_RELAYS)
    assert _checked(_src(), orphan_relays=entries) == []


def test_check_stops_on_lines_without_text_and_duplicate_track_codes():
    src = _src()
    src["rows"][1]["text_jp"] = None
    src["tracks"][2]["code"] = "BGM18"
    problems = importer.check(importer.build(src), src)
    assert any("沒有日文文字" in p for p in problems) and any("曲目代號重複" in p for p in problems)


# ---------- write() 的 profile 與空內容 / write() profile and empty content ----------


def test_write_takes_profile_values_by_column_name(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(sb, "connect", lambda database: conn)
    shuffled = dict(reversed(list(importer.GAME_PROFILE.items())))
    sb.write(importer.build(_src()), "fluencytides_corpus", False, shuffled)
    profile = next(params for sql, params in conn.log if sql.startswith("INSERT INTO game_profiles"))
    assert profile[0] == "DracuRiot" and profile[3] == "kirikiri_packinone"


@pytest.mark.parametrize("change, message", [
    (lambda p: p.pop("engine"), "profile 欄位不符"),
    (lambda p: p.update(extra=1), "profile 欄位不符"),
])
def test_write_refuses_a_bad_profile_before_connecting(monkeypatch, change, message):
    monkeypatch.setattr(sb, "connect", lambda database: pytest.fail("不應該連線"))
    profile = dict(importer.GAME_PROFILE)
    change(profile)
    with pytest.raises(SystemExit, match=message):
        sb.write(importer.build(_src()), "fluencytides_corpus", False, profile)


def test_write_refuses_empty_content_before_connecting(monkeypatch):
    # 校準輸出壞掉只剩空陣列時，不能把這款遊戲清空
    monkeypatch.setattr(sb, "connect", lambda database: pytest.fail("不應該連線"))
    c = importer.build(_src())
    c.lines.clear()
    with pytest.raises(SystemExit, match="沒有任何台詞"):
        sb.write(c, "fluencytides_corpus", False, importer.GAME_PROFILE)
