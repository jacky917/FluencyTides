"""Guard card templates against text that Anki mistakes for sound tags.

防止卡片模板裡出現會被 Anki 誤認成語音標記的文字。

Anki scans the whole rendered card, scripts and comments included, for
sound tags and replaces each one with a play button. A tag-like string
in a template therefore makes Anki look up a file that does not exist
(the app reports missing files) and can break the script it sits in.
The pattern below matches what Anki treats as a sound tag: a non-empty
name between the tag prefix and the next closing bracket on one line.

Anki 會掃描整張渲染後的卡片（包含腳本與註解）找語音標記，並把每個標記換成
播放鈕。模板裡若有長得像標記的字串，Anki 會去找不存在的檔案（App 提示
「遺失檔案」），還可能弄壞它所在的腳本。下面的樣式比照 Anki 的判斷：
標記前綴與同一行下一個右方括號之間有非空的名稱。
"""

import re
from pathlib import Path

import pytest

MODEL_DIR = Path("app/anki_models")
TEMPLATES = sorted(p for p in MODEL_DIR.iterdir() if p.suffix in {".html", ".css"})

# Built from parts so that this test file is not itself a match.
# 分段組合，免得這個測試檔本身就符合樣式。
SOUND_TAG = re.compile(r"\[" + "sound" + r":(.+?)\]")


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_template_has_no_sound_tag_lookalike(template: Path):
    """Fail when a template contains text Anki would read as a sound tag.

    模板含有 Anki 會當成語音標記的文字時失敗。
    """
    hits = [
        f"{template.name}:{number}: {match.group(0)}"
        for number, line in enumerate(template.read_text(encoding="utf-8").splitlines(), 1)
        for match in SOUND_TAG.finditer(line)
    ]
    assert not hits, "模板裡有會被 Anki 當成語音標記的字樣：\n" + "\n".join(hits)


def test_pattern_matches_what_anki_treats_as_a_tag():
    """Check the pattern against known tag and non-tag strings.

    用已知是／不是標記的字串檢查樣式。
    """
    assert SOUND_TAG.search("去掉 [" + "sound:…]")
    assert SOUND_TAG.search(r"/\[" + r"sound:[^\]]*\]/g")
    assert not SOUND_TAG.search("(不含 [" + "sound:] 語法)")
