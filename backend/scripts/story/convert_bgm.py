"""把遊戲解包出來的 BGM 轉成流程圖用的 Ogg Vorbis，檔名統一成語料庫的曲目代號。

Convert a game's unpacked BGM files into the Ogg Vorbis files the story
flowchart serves, named by the corpus track codes.

計畫書 docs/wip/story_bgm_playback_FEAT_2026-12-06.md D7。三款遊戲的 BGM 統一是 Ogg Vorbis 品質 6
（``game_assets_layout_FEAT_2026-12-06.md``），保留原本的取樣率（``.sli`` 的循環點是原檔的取樣點，
重新取樣會對不上）。

- 來源：``SRC`` 資料夾裡的 ``*.opus``、``*.ogg``、``*.flac``、``*.wav``。檔名去掉副檔名後，不分大小寫對照
  語料庫 ``game_bgm_tracks.code`` 與遊戲適配器的 ``title_bgm``（例 ``bgm01.opus`` → ``BGM01``、
  ``BGM51v.opus`` → ``BGM51V``）。對不上的來源只列出、不轉。
- 循環點：``<原檔名>.sli`` 或 ``<原檔名去掉副檔名>.sli``，先找 ``SRC``，再依序找 ``--sli-dir``（魔女的夜宴
  有幾個 ``.sli`` 放在 ``unpack\\data``、``unpack\\adult``）。複製成 ``<代號>.sli``。
- 輸出：``--out`` 資料夾的 ``<代號>.ogg``、``<代號>.sli``。已經存在的 ``.ogg`` 跳過（``--force`` 重轉）；
  ``.sli`` 每次都重新複製。轉檔先寫 ``<代號>.ogg.part``，成功才改名，中斷時不會留下半截的 ``.ogg``。
  有曲子轉失敗時照樣轉完其他的，最後列出失敗的曲子並以非 0 結束。
- 預設乾跑，只列出對照；``--apply`` 才呼叫 ffmpeg 轉檔。

Sources are matched to codes case-insensitively by file stem; unmatched
sources are only listed. Loop files (``.sli``) are looked up next to the
source and then in each ``--sli-dir``. Existing ``.ogg`` outputs are skipped
unless ``--force``; each one is written to ``.part`` first and renamed on
success, and failed tracks are listed at the end with a non-zero exit. Dry
run by default; ``--apply`` runs ffmpeg.

用法 / Usage::

    python backend/scripts/story/convert_bgm.py SabbatOfTheWitch "Y:/ゆずソフト - 素材/サノバウィッチ/unpack/bgm" \\
        --sli-dir "Y:/ゆずソフト - 素材/サノバウィッチ/unpack/data" --sli-dir "Y:/ゆずソフト - 素材/サノバウィッチ/unpack/adult" \\
        --out build/story-assets/story/yuzusoft/SabbatOfTheWitch/bgm --apply
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.story.common import corpus_db  # noqa: E402

from app.services.story.registry import get_story_game  # noqa: E402

#: 認得的來源音檔副檔名。Source audio extensions.
AUDIO_EXTS = (".opus", ".ogg", ".flac", ".wav")
#: Ogg Vorbis 的品質（三款遊戲統一）。Vorbis quality shared by all games.
VORBIS_QUALITY = 6


@dataclass(frozen=True)
class Job:
    """一首要轉的 BGM。One track to convert.

    Attributes:
        code: 語料庫的曲目代號（輸出檔名）。The corpus code (output name).
        source: 來源音檔。The source audio file.
        sli: 循環點檔；沒有時為 ``None``。The loop file, or ``None``.
    """

    code: str
    source: Path
    sli: Path | None


@lru_cache(maxsize=None)
def _sli_names(folder: Path) -> dict[str, Path]:
    """一個資料夾裡的 ``.sli``（小寫檔名 → 路徑），每個資料夾只列一次（NAS 上的資料夾很大）。

    The ``.sli`` files of a folder by lower-case name, listed once per folder.
    """
    if not folder.is_dir():
        return {}
    return {p.name.lower(): p for p in folder.iterdir() if p.suffix.lower() == ".sli" and p.is_file()}


def find_sli(source: Path, sli_dirs: list[Path]) -> Path | None:
    """找一個來源音檔的 ``.sli``。Find the loop file of a source.

    依序看來源所在資料夾與 ``sli_dirs``，每個資料夾先找 ``<檔名>.sli``（例 ``BGM02.opus.sli``），再找
    ``<去掉副檔名>.sli``（例 ``BGM02.sli``）；檔名不分大小寫。
    Looks next to the source, then in each of ``sli_dirs``, for ``<name>.sli``
    and then ``<stem>.sli``, case-insensitively.

    Args:
        source: 來源音檔。The source audio file.
        sli_dirs: 其他要找的資料夾。Extra folders to search.

    Returns:
        Path | None: 找到的檔案；都沒有時為 ``None``。The loop file, or ``None``.
    """
    wanted = (f"{source.name}.sli".lower(), f"{source.stem}.sli".lower())
    for folder in [source.parent, *sli_dirs]:
        names = _sli_names(folder)
        for name in wanted:
            if name in names:
                return names[name]
    return None


def plan_jobs(sources: list[Path], codes: set[str], sli_dirs: list[Path]) -> tuple[list[Job], list[Path], list[str]]:
    """把來源音檔對到曲目代號。Match sources to codes.

    Args:
        sources: 來源音檔。The source audio files.
        codes: 要轉的曲目代號（語料庫加上標題畫面 BGM）。The wanted codes.
        sli_dirs: 另外找 ``.sli`` 的資料夾。Extra folders for loop files.

    Returns:
        tuple[list[Job], list[Path], list[str]]: 依代號排序的工作、對不上代號的來源、找不到來源的代號。
            Jobs by code, unmatched sources, and codes without a source.

    Raises:
        ValueError: 兩個來源對到同一個代號（例 ``BGM02.opus`` 與 ``BGM02.ogg``）。Two sources for one code.
    """
    by_upper = {c.upper(): c for c in codes}
    jobs: dict[str, Job] = {}
    extras: list[Path] = []
    for src in sorted(sources):
        code = by_upper.get(src.stem.upper())
        if code is None:
            extras.append(src)
            continue
        if code in jobs:
            raise ValueError(f"{code} 有兩個來源：{jobs[code].source.name}、{src.name}")
        jobs[code] = Job(code, src, find_sli(src, sli_dirs))
    missing = sorted(codes - set(jobs))
    return [jobs[c] for c in sorted(jobs)], extras, missing


def ffmpeg_command(source: Path, target: Path, quality: int = VORBIS_QUALITY) -> list[str]:
    """轉成 Ogg Vorbis 的 ffmpeg 指令（保留取樣率與聲道）。The ffmpeg command line.

    Args:
        source: 來源音檔。The source.
        target: 輸出檔（可以是 ``.ogg.part``，所以明確指定 ``-f ogg``）。The output; the format is given
            explicitly because the name may end in ``.part``.
        quality: Vorbis 品質。Vorbis quality.

    Returns:
        list[str]: 指令與參數。The command and its arguments.
    """
    return ["ffmpeg", "-v", "error", "-y", "-i", str(source), "-map", "0:a:0", "-map_metadata", "-1",
            "-c:a", "libvorbis", "-q:a", str(quality), "-f", "ogg", str(target)]


def corpus_codes(game_id: str) -> set[str]:
    """語料庫裡這款遊戲的曲目代號。The corpus track codes of a game."""
    conn = corpus_db.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT code FROM game_bgm_tracks WHERE game_id = %s", (game_id,))
            return {row["code"] for row in cur.fetchall()}
    finally:
        conn.close()


def main() -> None:
    """執行命令列。Run the command line."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="遊戲解包的 BGM 轉成流程圖用的 Ogg Vorbis（檔名＝語料庫曲目代號）")
    ap.add_argument("game_id", help="遊戲代號，例 SabbatOfTheWitch")
    ap.add_argument("src", type=Path, help="解包出來的 BGM 資料夾")
    ap.add_argument("--out", type=Path, required=True, help="輸出資料夾（流程圖素材的 bgm/）")
    ap.add_argument("--sli-dir", type=Path, action="append", default=[], help="另外找 .sli 的資料夾（可重複）")
    ap.add_argument("--quality", type=int, default=VORBIS_QUALITY, help=f"Vorbis 品質（預設 {VORBIS_QUALITY}）")
    ap.add_argument("--force", action="store_true", help="輸出已經存在也重轉")
    ap.add_argument("--apply", action="store_true", help="真的轉檔（預設只列出對照）")
    args = ap.parse_args()

    codes = corpus_codes(args.game_id)
    title = get_story_game(args.game_id).title_bgm
    if title:
        codes.add(title)
    if not codes:
        raise SystemExit(f"語料庫裡沒有 {args.game_id} 的曲目")
    sources = [p for p in args.src.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS]
    jobs, extras, missing = plan_jobs(sources, codes, args.sli_dir)
    for job in jobs:
        print(f"{job.code:<8} ← {job.source.name}  循環點：{job.sli.name if job.sli else '（沒有，整首循環）'}")
    for src in extras:
        print(f"⚠ 語料庫沒有這首，不轉：{src.name}")
    for code in missing:
        print(f"⚠ 找不到來源：{code}")
    print(f"共 {len(jobs)} 首，{sum(1 for j in jobs if j.sli)} 首有循環點")
    if not args.apply:
        print("乾跑：沒有轉檔。確認無誤後加 --apply")
        return
    if shutil.which("ffmpeg") is None:
        raise SystemExit("找不到 ffmpeg")
    args.out.mkdir(parents=True, exist_ok=True)
    done = skipped = 0
    failed: list[str] = []
    for job in jobs:
        target = args.out / f"{job.code}.ogg"
        if target.exists() and not args.force:
            skipped += 1
        else:
            # 先寫暫存檔、成功才改名：中斷或失敗時不留半截的 .ogg（下次會被當成已存在而跳過）
            part = args.out / f"{job.code}.ogg.part"
            result = subprocess.run(ffmpeg_command(job.source, part, args.quality))
            if result.returncode != 0:
                part.unlink(missing_ok=True)
                print(f"✗ {job.code} 轉檔失敗（ffmpeg 結束碼 {result.returncode}）：{job.source}")
                failed.append(job.code)
                continue
            part.replace(target)
            done += 1
        if job.sli:
            shutil.copyfile(job.sli, args.out / f"{job.code}.sli")
    print(f"轉檔 {done} 首、已存在跳過 {skipped} 首，輸出在 {args.out.resolve()}")
    if failed:
        raise SystemExit(f"{len(failed)} 首轉檔失敗：{'、'.join(failed)}")


if __name__ == "__main__":
    main()
