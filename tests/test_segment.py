import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vt.config import SubtitleConfig
from vt.cues import RawSegment, Word
from vt.segment import build_cues, char_budget


def cfg(**kw) -> SubtitleConfig:
    base = SubtitleConfig(max_duration=7.0, min_duration=0.8, max_line_chars=18, source_cps=12.0)
    for k, v in kw.items():
        setattr(base, k, v)
    return base


class TestTextSplit(unittest.TestCase):
    def test_long_english_segment_is_split(self):
        text = ("I never thought I would come back to this town, but here I am, "
                "standing in front of the old house where we used to play, "
                "and nothing has changed except everything.")
        seg = RawSegment(start=0.0, end=26.0, text=text)
        cues = build_cues([seg], cfg())
        self.assertGreater(len(cues), 2)
        for c in cues:
            self.assertLessEqual(c.duration, 7.05)
            self.assertLessEqual(len(c.text), char_budget(text, 18) + 12)
        # 时间不重叠且落在原段内
        for a, b in zip(cues, cues[1:]):
            self.assertLessEqual(a.end, b.start + 0.01)
        self.assertGreaterEqual(cues[0].start, 0.0)
        self.assertLessEqual(cues[-1].end, 26.01)
        # 内容不丢字
        joined = " ".join(c.text for c in cues)
        self.assertIn("nothing has changed", joined)

    def test_chinese_segment_split(self):
        text = ("我不想再回到这个地方了，可是他们把房子卖了，"
                "我总得回来一趟看看最后一眼，哪怕只是一眼也好。")
        seg = RawSegment(start=5.0, end=18.0, text=text)
        cues = build_cues([seg], cfg())
        self.assertGreaterEqual(len(cues), 2)
        for c in cues:
            self.assertLessEqual(len(c.text), 36)
            self.assertLessEqual(c.duration, 7.05)
        self.assertAlmostEqual(cues[0].start, 5.0, places=1)

    def test_short_segment_kept_as_is(self):
        seg = RawSegment(start=1.0, end=3.0, text="We shouldn't be here.")
        cues = build_cues([seg], cfg())
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].text, "We shouldn't be here.")
        self.assertEqual(cues[0].end, 3.0)


class TestWordSplit(unittest.TestCase):
    def test_boundaries_follow_words(self):
        words = [Word(s * 0.5, s * 0.5 + 0.45, w) for s, w in enumerate(
            ["We", "should", "not", "be", "here,", "not", "tonight,", "not", "ever", "again."])]
        seg = RawSegment(start=0.0, end=5.0, text=" ".join(w.text for w in words), words=words)
        cues = build_cues([seg], cfg(max_duration=2.0, min_duration=0.1))
        self.assertGreater(len(cues), 1)
        starts = {round(w.start, 3) for w in words}
        ends = {round(w.end, 3) for w in words}
        for c in cues:
            self.assertIn(round(c.start, 3), starts)
            self.assertIn(round(c.end, 3), ends)

    def test_prefer_break_at_punctuation(self):
        toks = ["Hello,", "this", "is", "a", "test.", "And", "this", "is", "another", "line."]
        words = [Word(i * 0.6, i * 0.6 + 0.55, t) for i, t in enumerate(toks)]
        seg = RawSegment(start=0.0, end=6.0, text=" ".join(toks), words=words)
        cues = build_cues([seg], cfg(max_duration=3.0, min_duration=0.5, max_line_chars=12))
        self.assertTrue(any(c.text.endswith("test.") for c in cues))


class TestCleanup(unittest.TestCase):
    def test_hallucination_dropped(self):
        segs = [
            RawSegment(0, 2, "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目"),
            RawSegment(2.5, 5, "We shouldn't be here."),
        ]
        cues = build_cues(segs, cfg())
        self.assertEqual(len(cues), 1)
        self.assertIn("shouldn't", cues[0].text)

    def test_consecutive_duplicates_merged(self):
        segs = [RawSegment(0, 2, "Same line."), RawSegment(2.2, 4, "Same line.")]
        cues = build_cues(segs, cfg())
        self.assertEqual(len(cues), 1)
        self.assertAlmostEqual(cues[0].end, 4.0, places=2)

    def test_tiny_fragment_merged(self):
        segs = [
            RawSegment(0, 2.0, "I told you not to come here"),
            RawSegment(2.1, 2.4, "tonight"),
        ]
        cues = build_cues(segs, cfg())
        self.assertEqual(len(cues), 1)
        self.assertIn("tonight", cues[0].text)

    def test_min_duration_padded_without_overlap(self):
        segs = [RawSegment(0, 0.5, "Hey!"), RawSegment(1.0, 3.0, "What are you doing here?")]
        cues = build_cues(segs, cfg())
        self.assertGreaterEqual(cues[0].duration, 0.79)
        self.assertLessEqual(cues[0].end, cues[1].start + 0.01)


class TestJapaneseBreak(unittest.TestCase):
    """日文词级时间戳是逐字的，切点必须遵守禁则，不能把词劈开。"""

    def _segment(self):
        # 真实的 whisper 日文输出形态：每个字一个 token
        text = "未来へ返すだとお前俺がタイムリーパーだと思ってるのか違うのか俺は"
        words, t = [], 60.72
        for ch in text:
            dur = 0.3 if ch in "ー" else 0.16
            words.append(Word(t, t + dur, ch))
            t += dur
        return RawSegment(60.72, round(t, 2), text, words=words)

    def test_no_line_starts_with_prolonged_mark(self):
        cues = build_cues([self._segment()], cfg(max_line_chars=8))
        self.assertGreater(len(cues), 1)
        for c in cues:
            self.assertNotIn(c.text[0], "ーぁぃぅぇぉっゃゅょァィゥェォッャュョ",
                             f"行首是禁则字符: {c.text!r}")

    def test_word_not_split_across_cues(self):
        cues = build_cues([self._segment()], cfg(max_line_chars=8))
        joined = "".join(c.text for c in cues)
        self.assertIn("タイムリーパー", joined)   # 仍是完整的一个词
        self.assertFalse(any(c.text.startswith("ー") for c in cues))


if __name__ == "__main__":
    unittest.main(verbosity=2)
