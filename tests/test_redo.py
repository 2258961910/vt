"""局部重新识别的逻辑：裁剪窗口、时间轴平移、结果拼句。"""

import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vt.cues import Cue, RawSegment, Word
from vt.redo import PAD, local_cue, merge_text, shift, span_for


def test_span_pads_both_sides() -> None:
    cue = Cue(idx=0, start=5.0, end=7.0, text="a")
    a, b = span_for(cue)
    assert (a, b) == (round(5.0 - PAD, 3), round(7.0 + PAD, 3))


def test_span_never_goes_negative() -> None:
    a, _b = span_for(Cue(idx=0, start=0.0, end=1.0, text="a"))
    assert a == 0.0


def test_span_stops_before_next_cue() -> None:
    """下一句很近时，尾巴别吃进下一句的开头。"""
    cue = Cue(idx=0, start=5.0, end=6.0, text="a")
    _a, b = span_for(cue, next_start=6.05)
    assert b <= 6.05, b


def test_span_gives_short_cue_enough_audio() -> None:
    cue = Cue(idx=0, start=3.0, end=3.05, text="a")
    a, b = span_for(cue)
    assert b - a >= 0.35, (a, b)


def test_shift_moves_segments_and_words() -> None:
    segs = [RawSegment(0.2, 1.1, "hello", [Word(0.2, 0.5, " hello")])]
    out = shift(segs, 10.0)
    assert out[0].start == 10.2 and out[0].end == 11.1
    assert out[0].words[0].start == 10.2 and out[0].words[0].text == " hello"


def test_merge_text_cjk_without_space() -> None:
    segs = [RawSegment(0, 1, "こんにちは"), RawSegment(1, 2, "世界")]
    assert merge_text(segs) == "こんにちは世界"


def test_merge_text_latin_with_space() -> None:
    segs = [RawSegment(0, 1, "hello"), RawSegment(1, 2, "world")]
    assert merge_text(segs) == "hello world"


def test_merge_text_skips_blank() -> None:
    segs = [RawSegment(0, 1, "  "), RawSegment(1, 2, " hi ")]
    assert merge_text(segs) == "hi"


def test_local_cue_takes_new_text_and_times() -> None:
    cue = Cue(idx=7, start=5.0, end=7.0, text="L oud and loud")
    segs = shift([RawSegment(0.3, 1.8, "loud and loud")], 4.88)
    new = local_cue(cue, segs, 4.88, 7.12)
    assert new is not None
    assert new.idx == 7
    assert new.text == "loud and loud"
    assert (new.start, new.end) == (5.18, 6.68)


def test_local_cue_keeps_inside_clip() -> None:
    """模型给出越界的幻觉时间也不能把时间轴撑到窗口外。"""
    cue = Cue(idx=1, start=5.0, end=6.0, text="a")
    segs = [RawSegment(4.0, 99.0, "b")]
    new = local_cue(cue, segs, 4.88, 6.12)
    assert new is not None
    assert new.start >= 4.88 and new.end <= 6.12


def test_local_cue_clamped_by_next_cue() -> None:
    cue = Cue(idx=1, start=5.0, end=6.0, text="a")
    new = local_cue(cue, [RawSegment(5.0, 6.4, "b")], 4.88, 6.6, next_start=6.3)
    assert new is not None
    assert new.end <= 6.29


def test_local_cue_empty_returns_none() -> None:
    cue = Cue(idx=1, start=5.0, end=6.0, text="a")
    assert local_cue(cue, [], 4.88, 6.12) is None
    assert local_cue(cue, [RawSegment(5.0, 5.5, "   ")], 4.88, 6.12) is None


def test_local_cue_keeps_timing_when_model_missed_half() -> None:
    """只听到半句（时长腰斩）时，别把字幕时间一起缩短。"""
    cue = Cue(idx=2, start=10.0, end=14.0, text="a")     # 4 秒
    new = local_cue(cue, [RawSegment(10.1, 11.2, "b")], 9.88, 14.12)
    assert new is not None
    assert new.text == "b"
    assert (new.start, new.end) == (10.0, 14.0)


def test_local_cue_zero_length_falls_back() -> None:
    cue = Cue(idx=1, start=5.0, end=6.0, text="a")
    new = local_cue(cue, [RawSegment(5.5, 5.5, "b")], 4.88, 6.12)
    assert new is not None
    assert (new.start, new.end) == (5.0, 6.0)


def test_redo_cue_cuts_and_shifts(tmp_path: Path) -> None:
    """整体流程：裁剪 → 识别（用 mock）→ 拼回一条。"""
    from vt.config import load_config
    from vt.redo import redo_cue

    class FakeAsr:
        def __init__(self) -> None:
            self.clip = None

        def transcribe(self, wav, language, out_json, log_path=None, **_k):
            self.clip = Path(wav)
            return type("R", (), {"segments": [RawSegment(0.1, 0.9, "你好")],
                                  "language": "ja"})()

    cfg = load_config(Path(__file__).resolve().parents[1] / "config.toml")
    audio = tmp_path / "audio.wav"
    with wave.open(str(audio), "wb") as f:       # 3 秒静音，够裁出这一句
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(16000)
        f.writeframes(b"\x00\x00" * 16000 * 3)
    cue = Cue(idx=3, start=2.0, end=3.0, text="旧")
    asr = FakeAsr()
    new = redo_cue(cfg, audio, cue, None, asr, "ja", tmp_path / "redo")
    assert new.text == "你好"
    assert new.idx == 3
    assert asr.clip is not None and asr.clip.name == "redo-3.wav"


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            import inspect

            tmp = Path(__file__).resolve().parent / ".tmp_redo"
            tmp.mkdir(exist_ok=True)
            try:
                fn(tmp) if inspect.signature(fn).parameters else fn()
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
            else:
                print(f"ok   {name}")
    print(f"\n{'FAIL' if fails else 'PASS'}  {fails} 失败")
    sys.exit(1 if fails else 0)
