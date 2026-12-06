"""单条重译：不吃缓存、不吃旧译文，并带一条明确的硬要求。"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mock_server import MockState, start_server         # noqa: E402
from vt.cache import TranslationCache                    # noqa: E402
from vt.config import TranslateConfig                    # noqa: E402
from vt.cues import Cue                                  # noqa: E402
from vt.translator import TranslationEngine              # noqa: E402


def engine_for(base: str, **kw) -> TranslationEngine:
    cfg = TranslateConfig(model="mock-mt", target_lang="zh",
                          api_base=base, thinking_style="off", temperature=0.2, **kw)
    return TranslationEngine(cfg)


def run_case(cache: TranslationCache | None = None):
    state = MockState()
    server, base = start_server(state)
    try:
        engine = engine_for(base)
        if cache is not None:
            engine.cache = cache
        cue = Cue(7, 135.248, 137.128, "L oud and loud, loud", "L oud and loud, loud",
                  flags=["untranslated"])
        engine.retranslate_one(cue, "ja", cues=[cue], hard=True)
        return cue, state
    finally:
        server.shutdown()


def test_retranslate_overwrites_stale_text() -> None:
    cue, state = run_case()
    assert cue.translation.startswith("译文1："), cue.translation
    assert cue.translation != cue.text
    assert len(state.calls) == 1, len(state.calls)


def test_hard_requirement_in_prompt() -> None:
    _cue, state = run_case()
    system = state.calls[0]["messages"][0]["content"]
    assert "强制要求" in system, system[-120:]
    assert "中文" in system
    assert "日语" in system and "→" in system        # A -> B 方向仍在提示词里


def test_flags_recomputed() -> None:
    """旧标记作废，按新译文重新体检。mock 返回的译文混着日文，应当重新标未译。"""
    cue, _state = run_case()
    assert "untranslated" in cue.flags, cue.flags


def test_cache_updated() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "t.db"
        cache = TranslationCache(db)
        try:
            cue, _state = run_case(cache)
            rows = cache._conn.execute("select src, dst from tr").fetchall()
        finally:
            cache.close()
        assert any(src == "L oud and loud, loud" and dst == cue.translation
                   for src, dst in rows), rows


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("全部通过")
