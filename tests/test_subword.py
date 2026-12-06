"""英文词被逐字时间戳劈开时，拼接要能补回去（"L oud" -> "Loud"）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vt.cues import RawSegment, Word          # noqa: E402
from vt.segment import _from_words, build_cues  # noqa: E402
from vt.config import SubtitleConfig           # noqa: E402


def seg_of(text: str, words: list[tuple[float, float, str]]) -> RawSegment:
    return RawSegment(words[0][0], words[-1][1], text,
                      words=[Word(a, b, t) for a, b, t in words])


def test_subword_glued() -> None:
    seg = seg_of("Loud and loud, loud as high as high", [
        (135.248, 135.408, "L"), (135.408, 135.408, "oud"),
        (135.408, 135.468, "and"), (135.468, 135.808, "loud,"),
        (135.828, 136.148, "loud"), (136.148, 136.308, "as"),
        (136.308, 136.568, "high"), (136.568, 136.728, "as"),
        (136.728, 137.128, "high"),
    ])
    text = " ".join(c.text for c in build_cues([seg], SubtitleConfig()))
    assert "L oud" not in text, text
    assert "Loud and loud" in text, text


def test_real_word_gap_kept() -> None:
    """正常词语之间有间隙，不能粘成 "Ilove"。"""
    seg = seg_of("I love you", [(0.0, 0.2, "I"), (0.42, 0.7, "love"), (0.8, 1.1, "you")])
    text = " ".join(c.text for c in build_cues([seg], SubtitleConfig()))
    assert text.strip() == "I love you", text


def test_cjk_unaffected() -> None:
    seg = seg_of("そうか", [(0.0, 0.3, "そ"), (0.3, 0.5, "う"), (0.5, 0.9, "か")])
    text = "".join(c.text for c in build_cues([seg], SubtitleConfig()))
    assert text.strip() == "そうか", text


def test_prefer_punctuation_break() -> None:
    """放不下时优先断在逗号，而不是切断 "as | high"。"""
    seg = seg_of("Loud and loud, loud as high as high", [
        (0.0, 0.16, "Loud"), (0.16, 0.28, "and"), (0.28, 0.56, "loud,"),
        (0.6, 0.8, "loud"), (0.8, 0.9, "as"), (0.9, 1.1, "high"),
        (1.1, 1.2, "as"), (1.2, 1.5, "high"),
    ])
    # 预算 18 字：整句 32 字放不下，理想切点是逗号，而不是 "as|high" 中间
    texts = [c.text for c in _from_words(seg, SubtitleConfig(), 18)]
    assert texts[0] == "Loud and loud,", texts
    assert "as high as" in texts[1], texts


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("全部通过")
