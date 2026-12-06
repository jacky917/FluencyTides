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

    # 上傳成 <遊戲根目錄>/art/<圖名>.webp，就是 API 讀的位置
    sink = LocalAssetSink(tmp_path / "assets")
    for p in written:
        sink.put(f"story/G/art/{p.name}", p)
    assert sorted(p.name for p in (tmp_path / "assets/story/G/art").iterdir()) == sorted(sizes)


def test_main_uploads_under_the_game_adapters_root(tmp_path, monkeypatch):
    """--assets 上傳到適配器的 asset_root()（有廠商一層），和 API 讀的位置一致。"""
    image = pytest.importorskip("PIL.Image")
    game_dir = tmp_path / "SenrenBanka"
    (game_dir / "art" / "source").mkdir(parents=True)
    image.new("RGB", (1920, 1080), (10, 20, 30)).save(game_dir / "art" / "source" / "key.png")
    assets = tmp_path / "assets"
    monkeypatch.setattr("sys.argv", ["make_game_art.py", str(game_dir), "--game", "SenrenBanka",
                                     "--assets", f"local:{assets}"])
    art.main()
    uploaded = sorted(p.name for p in (assets / "story/yuzusoft/SenrenBanka/art").iterdir())
    assert uploaded == ["cover-1280x720.webp", "cover-640x360.webp", "original.webp"]
    assert not (assets / "story/SenrenBanka").exists()


def test_main_refuses_to_upload_for_a_game_without_adapter(tmp_path, monkeypatch):
    """沒有適配器就不知道廠商資料夾：產生檔案前就報錯，不會默默上傳到 story/<遊戲代號>。"""
    game_dir = tmp_path / "NoSuchGame"
    (game_dir / "art" / "source").mkdir(parents=True)
    assets = tmp_path / "assets"
    monkeypatch.setattr("sys.argv", ["make_game_art.py", str(game_dir), "--game", "NoSuchGame",
                                     "--assets", f"local:{assets}"])
    with pytest.raises(SystemExit, match="NoSuchGame 沒有遊戲適配器"):
        art.main()
    assert not assets.exists()
    assert list((game_dir / "art").iterdir()) == [game_dir / "art" / "source"]
