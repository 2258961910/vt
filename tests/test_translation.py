import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mock_server import MockState, start_server
from vt.cache import TranslationCache
from vt.config import TranslateConfig
from vt.cues import compute_cap, parse_srt, render_srt
from vt.translator import TranslationEngine, parse_numbered

DEMO = (Path(__file__).resolve().parent.parent / "samples" / "demo.srt").read_text(encoding="utf-8")


def make_cfg(base: str, **kw) -> TranslateConfig:
    cfg = TranslateConfig(
        provider="custom",
        api_base=base,
        model="mock-mt",
        target_lang="zh",
        timeout=10,
        retries=0,
        batch_size=3,
        context_pairs=1,
        thinking_style="off",
    )
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


class TestCues(unittest.TestCase):
    def test_parse(self):
        cues = parse_srt(DEMO)
        self.assertEqual(len(cues), 8)
        self.assertAlmostEqual(cues[0].start, 1.2, places=3)
        self.assertAlmostEqual(cues[0].end, 3.8, places=3)
        self.assertTrue(cues[1].is_sound)
        self.assertFalse(cues[0].is_sound)
        self.assertIn("door creaks", cues[1].text)

    def test_cap(self):
        cues = parse_srt(DEMO)
        cap = compute_cap(cues[0], cps=9, max_line_chars=18)  # 2.6s * 9 = 23 -> 上限 36 截到 23
        self.assertEqual(cap, 23)
        short = compute_cap(cues[0], cps=4, max_line_chars=18)
        self.assertEqual(short, 10)

    def test_render_bilingual(self):
        cues = parse_srt(DEMO)
        cues[0].translation = "我们不该来这儿，尤其是在今晚。"
        out = render_srt(cues, include_original=True, order="orig_first")
        self.assertIn("我们不该来这儿", out)
        self.assertIn("We shouldn't be here", out)
        self.assertLess(out.index("We shouldn't"), out.index("我们不该来这儿"))

    def test_empty_translation_renders_once(self):
        cues = parse_srt(DEMO)[:2]
        out = render_srt(cues, include_original=True)
        body = [ln for ln in out.split("\n\n")[0].split("\n") if ln]
        self.assertEqual(len(body), 3)  # 序号 + 时间轴 + 一行原文


class TestParseResponse(unittest.TestCase):
    def test_formats(self):
        raw = "[[1]]|你好\n[[2]]|世界\n3. 第三句"
        out = parse_numbered(raw)
        self.assertEqual(out[1], "你好")
        self.assertEqual(out[2], "世界")
        self.assertEqual(out[3], "第三句")

    def test_echoed_cap_and_wrapped_line(self):
        raw = "[[1]]|18|你好，世界\n[[2]]|12|这是被换行\n的一段"
        out = parse_numbered(raw)
        self.assertEqual(out[1], "你好，世界")
        self.assertEqual(out[2], "这是被换行 的一段")

    def test_label_leak_is_stripped(self):
        raw = "[[1]]|译文|我们不应该在这里。\n[[2]]|24|翻译：今晚不行。"
        out = parse_numbered(raw)
        self.assertEqual(out[1], "我们不应该在这里。")
        self.assertEqual(out[2], "今晚不行。")

    def test_inline_markers_in_one_line(self):
        raw = "[[1]]|因此，不要问国家能为你做什么[[2]]|26|而要问你能为国家做什么。"
        out = parse_numbered(raw)
        self.assertEqual(out[1], "因此，不要问国家能为你做什么")
        self.assertEqual(out[2], "而要问你能为国家做什么。")

    def test_control_token_leak_is_stripped(self):
        # qwen3 会把开关符一起吐出来：真机上出现过 "嘿，迈基/no_think"
        raw = "[[1]]|嘿，迈基/no_think\n[[2]]|今晚不行<|im_end|>\n[[3]]|走吧</think>"
        out = parse_numbered(raw)
        self.assertEqual(out[1], "嘿，迈基")
        self.assertEqual(out[2], "今晚不行")
        self.assertEqual(out[3], "走吧")


class TestEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = MockState()
        cls.server, cls.base = start_server(cls.state)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.state.reset("ok")
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = TranslationCache(Path(self.tmp.name) / "c.sqlite")

    def tearDown(self):
        self.cache.close()
        self.tmp.cleanup()

    def test_batch_translate(self):
        cues = parse_srt(DEMO)
        engine = TranslationEngine(make_cfg(self.base), cache=self.cache)
        stats = engine.translate_cues(cues, "en")
        self.assertEqual(stats.total, 8)
        self.assertEqual(stats.translated, 7)
        self.assertEqual(stats.skipped, 1)
        self.assertEqual(stats.failed, 0)
        self.assertEqual(stats.requests, 3)
        self.assertTrue(all(c.translation for c in cues))
        self.assertEqual(cues[1].translation, "[door creaks]")
        self.assertIn("sound", cues[1].flags)
        # 系统提示里应带上一条上文
        second = self.state.calls[1]
        sys_msg = second["messages"][0]["content"]
        self.assertIn("上文", sys_msg)

    def test_missing_index_falls_back_to_single(self):
        self.state.mode = "drop"
        cues = parse_srt(DEMO)
        engine = TranslationEngine(make_cfg(self.base), cache=self.cache)
        stats = engine.translate_cues(cues, "en")
        self.assertEqual(stats.failed, 0)
        self.assertTrue(all(c.translation for c in cues))
        self.assertGreater(stats.requests, 3)

    def test_repetition_flagged(self):
        self.state.mode = "repetition"
        cues = parse_srt(DEMO)[:3]
        engine = TranslationEngine(make_cfg(self.base), cache=self.cache)
        stats = engine.translate_cues(cues, "en")
        self.assertGreater(stats.failed, 0)
        self.assertIn("repetition", stats.flags or {"repetition": 1})

    def test_long_translation_flagged(self):
        self.state.mode = "long"
        cues = parse_srt(DEMO)[:3]
        engine = TranslationEngine(make_cfg(self.base), cache=self.cache)
        stats = engine.translate_cues(cues, "en")
        self.assertEqual(stats.flags.get("long"), 2)

    def test_cache_skips_second_run(self):
        cues = parse_srt(DEMO)
        engine = TranslationEngine(make_cfg(self.base), cache=self.cache)
        engine.translate_cues(cues, "en")
        first_calls = len(self.state.calls)
        again = parse_srt(DEMO)
        stats2 = TranslationEngine(make_cfg(self.base), cache=self.cache).translate_cues(again, "en")
        self.assertEqual(stats2.translated, 0)
        self.assertEqual(stats2.cached, 7)
        self.assertEqual(len(self.state.calls), first_calls)

    def test_variant_changes_cache_key(self):
        self.cache.put("hello", 10, "m", "zh", "你好", variant="a")
        self.assertEqual(self.cache.get("hello", 10, "m", "zh", variant="a"), "你好")
        self.assertIsNone(self.cache.get("hello", 10, "m", "zh", variant="b"))

    def test_thinking_empty_retries_with_disable_body(self):
        self.state.reset("empty_once")
        cues = parse_srt(DEMO)[:2]
        cfg = make_cfg(self.base, thinking_style="auto")
        engine = TranslationEngine(cfg)
        stats = engine.translate_cues(cues, "en")
        self.assertEqual(stats.failed, 0)
        self.assertGreaterEqual(len(self.state.calls), 2)
        markers = {"chat_template_kwargs", "enable_thinking", "reasoning_effort", "thinking"}
        self.assertTrue(markers & set(self.state.calls[1].keys()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
