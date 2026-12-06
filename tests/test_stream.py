"""边识别边翻译：增量断句（CueStream）与流水线里的边跑边译。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vt.config import AppConfig                    # noqa: E402
from vt.cues import Cue, RawSegment, Word          # noqa: E402
from vt.stream import CueStream                    # noqa: E402
from vt.translator import Stats                    # noqa: E402


def seg(a: float, b: float, text: str) -> RawSegment:
    words = [Word(a + i * 0.2, a + i * 0.2 + 0.2, f" {w}") for i, w in enumerate(text.split())]
    return RawSegment(a, b, text, words, "en")


def test_leaves_tail_uncommitted() -> None:
    """末尾两条先不定稿：下一块可能把它俩并成一条。"""
    st = CueStream()
    new = st.feed([seg(0.0, 2.0, "one two"), seg(3.0, 5.0, "three four")])
    assert new == [], [c.text for c in new]
    assert st.committed == 0
    new = st.feed([seg(6.0, 8.0, "five six")])
    assert [c.text for c in new] == ["one two"], [c.text for c in new]
    assert st.committed == 1


def test_finish_returns_everything() -> None:
    st = CueStream()
    st.feed([seg(0.0, 2.0, "one two"), seg(3.0, 5.0, "three four")])
    cues = st.finish()
    assert len(cues) == 2, [c.text for c in cues]
    assert [c.idx for c in cues] == [1, 2]
    assert st.committed == 2


def test_carry_translation_across_rebuild() -> None:
    """每次 rebuild 都是新对象，已译的译文必须按 (起止, 原文) 搬回来。"""
    st = CueStream()
    st.feed([seg(0.0, 2.0, "one two"), seg(3.0, 5.0, "three four")])
    st.cues[0].translation = "一 二"
    st.cues[0].add_flag("short")
    new = st.feed([seg(6.0, 8.0, "five six")])
    assert [c.text for c in new] == ["one two"]
    assert st.cues[0].translation == "一 二"
    assert st.cues[0].flags == ["short"]
    assert st.cues[1].translation == ""


def test_finish_is_stable_and_renumbers() -> None:
    """收尾再断一次，结果和增量阶段一致，序号是连续的。"""
    st = CueStream()
    for i in range(3):
        st.feed([seg(i * 3.0, i * 3.0 + 2.0, f"line {i}")])
    st.cues[1].translation = "第二句"
    cues = st.finish()
    assert [c.idx for c in cues] == list(range(1, len(cues) + 1))
    assert cues[1].translation == "第二句"
    assert st.committed == len(cues)


def test_empty_feed_is_noop() -> None:
    st = CueStream()
    assert st.feed([]) == []
    assert st.feed(None) == []
    assert st.finish() == []


# ---------------- 流水线 ----------------

class BatchAsr:
    """模拟分块识别：每块识别完就回调 partial，最后返回全部段落。"""

    def __init__(self, batches: list[list[RawSegment]], language: str = "en"):
        self.batches = batches
        self.language = language
        self.language_sent = False

    def transcribe(self, wav: Path, language: str, out_json: Path,
                   log_path=None, progress=None, cancel=None, partial=None,
                   on_language=None) -> object:
        if on_language:
            on_language(self.language)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text('{"segments": [], "language": "en"}', encoding="utf-8")
        for batch in self.batches:
            if partial:
                partial(batch)
        return type("R", (), {"segments": [s for b in self.batches for s in b],
                              "language": self.language, "vad": {}})()


class FakeEngine:
    """假引擎：只记录被要求翻哪一段，译文直接拼个前缀。"""

    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []
        self.translated_calls = 0

    def translate_cues(self, cues, source_lang="auto", progress=None,
                       on_batch=None, start=0, stop=None) -> Stats:
        stop = len(cues) if stop is None else stop
        self.calls.append((start, stop))
        self.translated_calls += 1
        done = 0
        for cue in cues[start:stop]:
            if not cue.translation:
                cue.translation = f"[{source_lang}]{cue.text}"
                done += 1
        if on_batch:
            on_batch(cues[start:stop])
        return Stats(total=stop - start, translated=done, requests=1)


def test_stream_on_by_default() -> None:
    """默认就走边识别边翻译，不再按端点/设备分叉方案。"""
    cfg = AppConfig()
    assert cfg.translate.stream is True

    cfg.translate.provider = "ollama"
    cfg.translate.api_base = "http://127.0.0.1:11434/v1"
    assert cfg.translate.stream is True          # 本地模型同卡也照开

    cfg.translate.stream = False                 # 排查时可关
    assert cfg.translate.stream is False


def make_cfg(tmp: Path) -> AppConfig:
    cfg = AppConfig(root=tmp)
    cfg.media.workdir = "work"
    cfg.cache.enabled = False
    cfg.translate.stream = True
    return cfg


def test_pipeline_streams_translation_while_recognizing(tmp_path: Path) -> None:
    from vt.pipeline import run

    batches = [[seg((b * 3 + i) * 1.6 + 0.2, (b * 3 + i) * 1.6 + 1.4, f"line {b * 3 + i}")
                for i in range(3)] for b in range(4)]
    engine = FakeEngine()
    cfg = make_cfg(tmp_path)
    cfg.translate.batch_size = 2
    appended: list[int] = []
    rows_seen: list[str] = []

    res = run(cfg, ROOT / "samples" / "jfk.mp4",
              output=tmp_path / "out.srt", translate=True,
              asr=BatchAsr(batches), engine=engine, log=lambda _m: None,
              on_append=lambda rows: appended.append(len(rows)),
              on_rows=lambda rows: rows_seen.extend(r.idx for r in rows))

    assert res.cues, "应当产出字幕"
    assert appended, "识别过程中就该有新句子追加进界面"
    assert len(appended) >= 2, appended
    assert rows_seen, "翻译结果应当分批回到界面"
    assert all(c.translation for c in res.cues), [c.translation for c in res.cues]
    # 第一批请求只包含"已定稿"的部分，不是整片
    assert engine.calls[0][0] == 0 and engine.calls[0][1] < len(res.cues), engine.calls
    # 收尾补译不会重复翻已译的
    total_translated = res.stats.translated
    assert total_translated == len(res.cues), (total_translated, len(res.cues))


def test_engine_param_is_used_for_single_pass(tmp_path: Path) -> None:
    """stream 关掉时仍走老路：整片识别完，再一次性翻译。"""
    from vt.pipeline import run

    cfg = make_cfg(tmp_path)
    cfg.translate.stream = False            # 显式关掉：识别完再整段译
    engine = FakeEngine()
    cfg.translate.batch_size = 2
    appended: list[int] = []
    res = run(cfg, ROOT / "samples" / "jfk.mp4", output=tmp_path / "out.srt",
              translate=True, asr=BatchAsr([[seg(0.2, 1.8, "one two")],
                                            [seg(2.2, 3.8, "three four")]]),
              engine=engine, log=lambda _m: None,
              on_append=lambda rows: appended.append(len(rows)))
    assert appended == [], appended
    assert engine.calls == [(0, len(res.cues))], engine.calls
    assert all(c.translation for c in res.cues)


if __name__ == "__main__":
    import inspect
    import tempfile

    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            tmp = Path(tempfile.mkdtemp(prefix="streamtest_"))
            try:
                if inspect.signature(fn).parameters:
                    fn(tmp)
                else:
                    fn()
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
            else:
                print(f"ok   {name}")
    print(f"\n{'FAIL' if fails else 'PASS'}  {fails} 失败")
    sys.exit(1 if fails else 0)
