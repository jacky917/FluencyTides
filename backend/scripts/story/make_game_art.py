"""Convert a game's key art to WebP, cut the game-list covers, and upload them.

把遊戲的宣傳圖轉成 WebP、裁出遊戲清單用的封面，並上傳。

The game folder is the extractor output (for example ``build/story-assets/story/yuzusoft/SenrenBanka``). The original
image goes in ``<game folder>/art/source/`` (exactly one file, any format Pillow reads) and is never modified. This
script writes next to it, into ``<game folder>/art/``:

- ``original.webp``: the original at full size (quality 90), kept so other crops can be cut later
- ``cover-1280x720.webp`` and ``cover-640x360.webp``: 16:9 covers for the ``/story`` game list (quality 85)

遊戲資料夾是擷取器的輸出（例 ``build/story-assets/story/yuzusoft/SenrenBanka``）。原圖放在
``<遊戲資料夾>/art/source/``（剛好一個檔案，Pillow 讀得懂的格式都可以），本腳本不會改動它。
產出寫在旁邊的 ``<遊戲資料夾>/art/``：

- ``original.webp``：原尺寸（品質 90），留著以後裁別的版本
- ``cover-1280x720.webp``、``cover-640x360.webp``：``/story`` 遊戲清單的 16:9 封面（品質 85）

With ``--assets``, the files written are uploaded to ``<game root>/art/<name>.webp`` (overwriting; the root is the
game adapter's ``asset_root()``, for example ``story/yuzusoft/SenrenBanka``),
which is where ``GET /api/v1/story/games/{game}/art/{name}`` reads from. ``game_id`` comes from the game folder's
``MANIFEST.json``, or from ``--game``. Art is not part of a build, so this needs no database and can be re-run at any
time. Pillow is only needed by this script, not by the backend.

加上 ``--assets`` 時，寫出的檔案會上傳成 ``<遊戲根目錄>/art/<圖名>.webp``（覆寫；根目錄是遊戲適配器的
``asset_root()``，例 ``story/yuzusoft/SenrenBanka``），
也就是 ``GET /api/v1/story/games/{game}/art/{name}`` 讀的位置。``game_id`` 取自遊戲資料夾的
``MANIFEST.json``，或用 ``--game`` 指定。宣傳圖不屬於建置版本，所以不需要資料庫，隨時可以重跑。
只有這支腳本需要 Pillow，後端不需要。

Usage / 用法::

    python backend/scripts/story/make_game_art.py build/story-assets/story/yuzusoft/SenrenBanka
    python backend/scripts/story/make_game_art.py build/story-assets/story/yuzusoft/SenrenBanka --assets local:build/story-assets
    python backend/scripts/story/make_game_art.py build/story-assets/story/yuzusoft/SenrenBanka --assets minio
    python backend/scripts/story/make_game_art.py build/story-assets/story/yuzusoft/SabbatOfTheWitch --focus 0.5,0.3
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.story.import_story_build import make_sink  # noqa: E402

from app.services.story.registry import require_story_game  # noqa: E402

#: The crops cut from the original: name, then output size. The frontend (``StoryGameCard``) uses these names.
#: 從原圖裁出的版本：圖名與輸出尺寸。前端（``StoryGameCard``）用的就是這些圖名。
COVERS: tuple[tuple[str, tuple[int, int]], ...] = (
    ("cover-1280x720", (1280, 720)),
    ("cover-640x360", (640, 360)),
)
ORIGINAL_QUALITY = 90
COVER_QUALITY = 85


def crop_to_aspect(size: tuple[int, int], aspect: float, focus: tuple[float, float]) -> tuple[int, int, int, int]:
    """Return the largest box of the given aspect ratio around a focus point.

    回傳以焦點為中心、指定長寬比的最大裁切框。

    The box is shifted to stay inside the image, so a focus near an edge yields a box touching that edge.

    裁切框會平移到留在圖內，所以焦點靠近邊緣時，裁切框會貼齊那一邊。

    Args:
        size: the image width and height in pixels
            圖片的寬與高（像素）
        aspect: the wanted width / height ratio; must be positive
            想要的寬高比（寬 / 高），必須為正數
        focus: the focus point as fractions of the width and height, each from 0 to 1
            焦點，以寬與高的比例表示，各為 0 到 1

    Returns:
        the box as ``(left, top, right, bottom)``, the same as Pillow's ``Image.crop`` takes
        裁切框 ``(left, top, right, bottom)``，和 Pillow 的 ``Image.crop`` 參數相同
    """
    w, h = size
    if w / h > aspect:
        cw, ch = round(h * aspect), h
    else:
        cw, ch = w, round(w / aspect)
    x = min(max(round(focus[0] * w - cw / 2), 0), w - cw)
    y = min(max(round(focus[1] * h - ch / 2), 0), h - ch)
    return x, y, x + cw, y + ch


def find_source(art_dir: Path) -> Path:
    """Return the single original image in ``art_dir/source``.

    回傳 ``art_dir/source`` 裡唯一的原圖。

    Args:
        art_dir: the game's ``art`` folder
            遊戲的 ``art`` 資料夾

    Returns:
        the path of the original image
        原圖的路徑

    Raises:
        SystemExit: if the folder is missing, empty, or holds more than one file
            若資料夾不存在、是空的，或有不只一個檔案
    """
    src_dir = art_dir / "source"
    files = sorted(p for p in src_dir.iterdir() if p.is_file()) if src_dir.is_dir() else []
    if len(files) != 1:
        raise SystemExit(f"{src_dir} 要剛好放一個原圖檔案，現在有 {len(files)} 個")
    return files[0]


def read_game_id(game_dir: Path, override: str | None) -> str:
    """Return the game id from ``--game`` or the game folder's ``MANIFEST.json``.

    回傳 ``--game`` 指定的，或遊戲資料夾 ``MANIFEST.json`` 裡的遊戲代號。

    Args:
        game_dir: the game folder
            遊戲資料夾
        override: the ``--game`` value; ``None`` means read ``MANIFEST.json``
            ``--game`` 的值；``None`` 表示讀 ``MANIFEST.json``

    Returns:
        the game id
        遊戲代號

    Raises:
        SystemExit: if there is no ``--game`` and ``MANIFEST.json`` is missing or has no ``game_id``
            若沒有 ``--game``，而且 ``MANIFEST.json`` 不存在或沒有 ``game_id``
    """
    if override:
        return override
    manifest = game_dir / "MANIFEST.json"
    if manifest.is_file():
        game_id = json.loads(manifest.read_text(encoding="utf-8")).get("game_id")
        if game_id:
            return game_id
    raise SystemExit(f"{manifest} 讀不到 game_id，請用 --game 指定")


def make_art(source: Path, art_dir: Path, focus: tuple[float, float], log=print) -> list[Path]:
    """Write ``original.webp`` and the covers from ``source`` into ``art_dir``.

    從 ``source`` 產生 ``original.webp`` 與各尺寸封面，寫到 ``art_dir``。

    Existing files with the same names are overwritten; other files in ``art_dir`` are left alone.

    同名的既有檔案會被覆寫；``art_dir`` 裡的其他檔案不動。

    Args:
        source: the original image
            原圖
        art_dir: the output folder
            輸出資料夾
        focus: the crop focus point, as fractions of the width and height
            裁切焦點，以寬與高的比例表示
        log: the output function
            輸出函式

    Returns:
        the files written, ``original.webp`` first
        寫出的檔案，``original.webp`` 在最前面
    """
    try:
        from PIL import Image
    except ImportError:
        raise SystemExit("這支腳本需要 Pillow：pip install Pillow") from None
    image = Image.open(source).convert("RGB")
    written = [art_dir / "original.webp"]
    image.save(written[0], "WEBP", quality=ORIGINAL_QUALITY, method=6)
    for name, (cw, ch) in COVERS:
        if image.width < cw or image.height < ch:
            log(f"⚠ 原圖 {image.width}x{image.height} 比 {name} 小，會被放大")
        box = crop_to_aspect(image.size, cw / ch, focus)
        out = art_dir / f"{name}.webp"
        image.crop(box).resize((cw, ch), Image.LANCZOS).save(out, "WEBP", quality=COVER_QUALITY, method=6)
        written.append(out)
    for path in written:
        log(f"  {path.name}：{path.stat().st_size // 1024} KB")
    return written


def _parse_focus(raw: str) -> tuple[float, float]:
    try:
        x, y = (float(v) for v in raw.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("--focus 要寫成 X,Y，例 0.5,0.3") from None
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise argparse.ArgumentTypeError("--focus 的 X、Y 都要在 0 到 1 之間")
    return x, y


def main() -> None:
    """Run the command line.

    執行命令列。
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="遊戲宣傳圖轉 WebP、裁封面並上傳")
    parser.add_argument("game_dir", type=Path, help="遊戲資料夾（原圖放在 <遊戲資料夾>/art/source/）")
    parser.add_argument("--game", help="遊戲代號；不給時讀遊戲資料夾的 MANIFEST.json")
    parser.add_argument("--focus", type=_parse_focus, default=(0.5, 0.4),
                        help="裁切焦點 X,Y（0 到 1，預設 0.5,0.4）；原圖不是 16:9 時決定保留哪一塊")
    parser.add_argument("--assets", default="none", help="上傳目的地：none（預設，只產生檔案）、minio、local:<資料夾>")
    args = parser.parse_args()

    game_id = read_game_id(args.game_dir, args.game)
    sink = make_sink(args.assets)
    game = None
    if sink is not None:
        try:
            game = require_story_game(game_id)  # 產生檔案前就檢查，免得做完才發現不能上傳
        except LookupError as exc:
            raise SystemExit(str(exc)) from exc
    art_dir = args.game_dir / "art"
    source = find_source(art_dir)
    print(f"{game_id}：{source.name} → {art_dir}")
    written = make_art(source, art_dir, args.focus)
    if game is None:
        return
    for path in written:
        key = game.asset_key(f"art/{path.name}")
        sink.put(key, path)
        print(f"  已上傳 {key}")


if __name__ == "__main__":
    main()
