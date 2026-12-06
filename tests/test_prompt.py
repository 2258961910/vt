"""提示词必须带明确的 A -> B 语言方向，且能在配置里整段替换。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vt.config import TranslateConfig
from vt.cues import Cue
from vt.translator import TranslationEngine, builtin_prompt


def engine(**kw) -> TranslationEngine:
    kw.setdefault("target_lang", "zh")
    cfg = TranslateConfig(model="mock-mt", **kw)
    return TranslationEngine(cfg)


class TestPromptDirection(unittest.TestCase):
    def test_detected_source_language_appears(self):
        e = engine()
        prompt = e.build_system_prompt("ja", [], 0, [])
        self.assertIn("日语", prompt)
        self.assertIn("中文", prompt)
        self.assertIn("→", prompt)

    def test_auto_source_is_explained(self):
        e = engine()
        prompt = e.build_system_prompt("auto", [], 0, [])
        self.assertIn("自动识别的原文语言", prompt)

    def test_english_target_uses_english_prompt(self):
        e = engine(target_lang="en")
        prompt = e.build_system_prompt("ja", [], 0, [])
        self.assertIn("Japanese", prompt)
        self.assertIn("English", prompt)

    def test_custom_prompt_replaces_builtin(self):
        e = engine(system_prompt="把 {source_lang} 译成 {target_lang}，只输出译文。")
        prompt = e.build_system_prompt("ja", [], 0, [])
        self.assertTrue(prompt.startswith("把 日语 译成 中文"))
        self.assertNotIn("影视字幕译者", prompt)

    def test_custom_prompt_can_use_language_codes(self):
        e = engine(system_prompt="{source_lang_code}->{target_lang_code}")
        self.assertEqual(e.build_system_prompt("ja", [], 0, []), "ja->zh")

    def test_custom_prompt_tolerates_json_braces(self):
        """用户模板里有花括号（举例 JSON）也不能 keyerror —— 我们用 replace 不是 format。"""
        e = engine(system_prompt='示例输出 {"a": 1}；把{source_lang}译成{target_lang}')
        prompt = e.build_system_prompt("en", [], 0, [])
        self.assertIn('{"a": 1}', prompt)
        self.assertIn("英语", prompt)
        self.assertIn("中文", prompt)

    def test_glossary_still_appended(self):
        e = engine(system_prompt="自定义 {source_lang}->{target_lang}")
        e.glossary = {"ヒナ": "日向"}
        cue = Cue(1, 0.0, 1.0, "ヒナが来た")
        prompt = e.build_system_prompt("ja", [cue], 0, ["ヒナが来た"])
        self.assertIn("术语表", prompt)
        self.assertIn("ヒナ = 日向", prompt)

    def test_prompt_change_invalidates_cache_variant(self):
        a = engine()
        b = engine(system_prompt="换一套说法")
        self.assertNotEqual(a.variant, b.variant)

    def test_builtin_prompt_keeps_placeholders(self):
        self.assertIn("{source_lang}", builtin_prompt("zh"))
        self.assertIn("{target_lang}", builtin_prompt("en"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
