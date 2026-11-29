"""遊戲宣傳圖腳本（``scripts/story/make_game_art.py``）的裁切、產檔與上傳。"""

import pytest

from scripts.story import make_game_art as art
from scripts.story.import_story_build import LocalAssetSink


def test_crop_to_aspect_keeps_box_inside_image():
    # 寬圖裁 16:9：高度用滿、寬度置中
    assert art.crop_to_aspect((2000, 900), 16 / 9, (0.5, 0.5)) == (200, 0, 1800, 900)
    # 焦點貼左邊：裁切框平移回圖內
    assert art.crop_to_aspect((2000, 900), 16 / 9, (0.0, 0.5)) == (0, 0, 1600, 900)
    # 高圖裁 16:9：寬度用滿、依焦點決定上下
    assert art.crop_to_aspect((900, 1600), 16 / 9, (0.5, 0.0)) == (0, 0, 900, 506)
    assert art.crop_to_aspect((900, 1600), 16 / 9, (0.5, 1.0)) == (0, 1094, 900, 1600)
    # 剛好 16:9：整張
    assert art.crop_to_aspect((1920, 1080), 16 / 9, (0.3, 0.3)) == (0, 0, 1920, 1080)


def test_find_source_requires_exactly_one_file(tmp_path):
    with pytest.raises(SystemExit):
        art.find_source(tmp_path)
    (tmp_path / "source").mkdir()
    (tmp_path / "source" / "a.jpg").write_bytes(b"x")
    assert art.find_source(tmp_path).name == "a.jpg"
    (tmp_path / "source" / "b.jpg").write_bytes(b"x")
    with pytest.raises(SystemExit):
        art.find_source(tmp_path)


def test_read_game_id(tmp_path):
    assert art.read_game_id(tmp_path, "Given") == "Given"
    with pytest.raises(SystemExit):
        art.read_game_id(tmp_path, None)
    (tmp_path / "MANIFEST.json").write_text('{"game_id": "SenrenBanka"}', encoding="utf-8")
    assert art.read_game_id(tmp_path, None) == "SenrenBanka"


def test_make_art_writes_original_and_covers(tmp_path):
    image = pytest.importorskip("PIL.Image")
    art_dir = tmp_path / "art"
    (art_dir / "source").mkdir(parents=True)
    src = art_dir / "source" / "key.jpg"
    image.new("RGB", (1438, 810), (200, 120, 80)).save(src)
    written = art.make_art(src, art_dir, (0.5, 0.4), log=lambda _: None)
    assert [p.name for p in written] == ["original.webp", "cover-1280x720.webp", "cover-640x360.webp"]
    sizes = {p.name: image.open(p).size for p in written}
    assert sizes == {"original.webp": (1438, 810), "cover-1280x720.webp": (1280, 720), "cover-640x360.webp": (640, 360)}
    assert all(image.open(p).format == "WEBP" for p in written)
    assert src.read_bytes()[:2] == b"\xff\xd8"  # 原圖不動

    # 上傳成 story/<game_id>/art/<圖名>.webp，就是 API 讀的位置
    sink = LocalAssetSink(tmp_path / "assets")
    for p in written:
        sink.put(f"story/G/art/{p.name}", p)
    assert sorted(p.name for p in (tmp_path / "assets/story/G/art").iterdir()) == sorted(sizes)
