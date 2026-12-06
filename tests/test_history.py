"""历史记录：目录扫描 -> 记录 -> 回看字幕。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vt.config import AppConfig          # noqa: E402
from vt.history import list_runs, load_run, read_srt   # noqa: E402


def ts(sec: float) -> str:
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}".replace(".", ",")


def srt(entries) -> str:
    """entries: [(start, end, 正文或行列表)]"""
    blocks = []
    for i, (a, b, body) in enumerate(entries, 1):
        lines = body if isinstance(body, list) else [body]
        blocks.append(f"{i}\n{ts(a)} --> {ts(b)}\n" + "\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def make_cfg(tmp: Path) -> AppConfig:
    cfg = AppConfig(root=tmp)
    cfg.media.workdir = "work"
    return cfg


def make_run(tmp: Path, task: str = "片子", run: str = "run-20260101-120000",
             source=None, output=None, meta=None) -> tuple[Path, Path]:
    taskdir = tmp / "work" / task
    rundir = taskdir / run
    rundir.mkdir(parents=True)
    if source is not None:
        (rundir / "source.srt").write_text(source, encoding="utf-8")
    if output is not None:
        meta = dict(meta or {})
        path = Path(meta.get("output") or (tmp / "work" / task / f"{task}.zh.srt"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(output, encoding="utf-8")
        meta.setdefault("output", str(path))
    if meta is not None:
        (rundir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False),
                                           encoding="utf-8")
    return taskdir, rundir


SRC = srt([(1.0, 2.5, "おはよう"), (3.0, 4.5, "またね")])
ZH = srt([(1.0, 2.5, "早上好"), (3.0, 4.5, "回头见")])


def test_list_and_restore(tmp_path: Path) -> None:
    video = tmp_path / "片子.mp4"
    video.write_bytes(b"")
    make_run(tmp_path, meta={"video": str(video), "language": "ja",
                             "target_lang": "zh", "translate": True,
                             "cues": 2, "finished": "2026-01-01T12:00:00"},
             source=SRC, output=ZH)
    runs = list_runs(make_cfg(tmp_path))
    assert len(runs) == 1, runs
    rec = runs[0]
    assert rec.title == "片子", rec.title
    assert rec.state_text == "已翻译", rec.state_text
    assert rec.cues == 2, rec.cues
    assert rec.video_ok

    got = load_run(rec)
    assert len(got.cues) == 2
    assert got.cues[0].text == "おはよう", got.cues[0].text
    assert got.cues[0].translation == "早上好", got.cues[0].translation
    assert got.cues[1].translation == "回头见"
    assert got.video == video


def test_bilingual_output(tmp_path: Path) -> None:
    """成品是双语（原文+译文各一行）时，只取译文那一行。"""
    bilingual = srt([(1.0, 2.5, ["おはよう", "早上好"]),
                     (3.0, 4.5, ["またね", "回头见"])])
    make_run(tmp_path, meta={"video": "", "translate": True},
             source=SRC, output=bilingual)
    rec = list_runs(make_cfg(tmp_path))[0]
    got = load_run(rec)
    assert [c.translation for c in got.cues] == ["早上好", "回头见"], got.cues


def test_old_layout_without_meta(tmp_path: Path) -> None:
    """早先的目录没有 meta.json，只要有 source.srt 就该出现在历史里。"""
    run = tmp_path / "work" / "老片子" / "run-20250101-090000"
    run.mkdir(parents=True)
    (run / "source.srt").write_text(SRC, encoding="utf-8")
    runs = list_runs(make_cfg(tmp_path))
    assert len(runs) == 1, runs
    assert runs[0].video is None
    assert runs[0].state_text == "仅原文"
    got = load_run(runs[0])
    assert [c.translation for c in got.cues] == ["", ""]
    assert got.video is None


def test_truncated_output_pairs_by_time(tmp_path: Path) -> None:
    """成品只译出前几条（中途取消）时，按时间配对，不能错位。"""
    src = srt([(1.0, 2.0, "一"), (5.0, 6.0, "二"), (9.0, 10.0, "三")])
    part = srt([(1.0, 2.0, "甲"), (9.0, 10.0, "丙")])     # 跳过中间那条
    make_run(tmp_path, meta={"translate": True}, source=src, output=part)
    got = load_run(list_runs(make_cfg(tmp_path))[0])
    assert [c.translation for c in got.cues] == ["甲", "", "丙"], got.cues


def test_newest_first(tmp_path: Path) -> None:
    make_run(tmp_path, task="旧", run="run-20260101-100000",
             meta={"finished": "2026-01-01T10:00:00"}, source=SRC)
    make_run(tmp_path, task="新", run="run-20260101-180000",
             meta={"finished": "2026-01-01T18:00:00"}, source=SRC)
    runs = list_runs(make_cfg(tmp_path))
    assert [r.title for r in runs] == ["新", "旧"], [r.title for r in runs]


def test_sidecar_output_found_without_meta_output(tmp_path: Path) -> None:
    """meta 里没写 output 时，按片名到任务目录里找成品。"""
    video = tmp_path / "片子.mp4"
    video.write_bytes(b"")
    make_run(tmp_path, meta={"video": str(video), "translate": True},
             source=SRC, output=ZH)
    meta_path = tmp_path / "work" / "片子" / "run-20260101-120000" / "meta.json"
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    data.pop("output", None)
    meta_path.write_text(json.dumps(data), encoding="utf-8")
    rec = list_runs(make_cfg(tmp_path))[0]
    assert rec.output is not None, rec
    assert rec.state_text == "已翻译"


def test_interrupted_flag(tmp_path: Path) -> None:
    make_run(tmp_path, meta={"translate": False, "interrupted": True,
                             "note": "已取消"}, source=SRC)
    rec = list_runs(make_cfg(tmp_path))[0]
    assert rec.state_text == "中断", rec.state_text
    assert rec.available


def test_log_fallback_restores_video_and_output(tmp_path: Path) -> None:
    """没有 meta.json 的旧目录：从 run.log 的"任务/完成"行找回视频和成品。"""
    video = tmp_path / "demo" / "片子.mp4"
    video.parent.mkdir()
    video.write_bytes(b"")
    out = video.parent / "片子.zh.srt"
    out.write_text(ZH, encoding="utf-8")

    run = tmp_path / "work" / "片子" / "run-20250101-090000"
    run.mkdir(parents=True)
    (run / "source.srt").write_text(SRC, encoding="utf-8")
    (run / "run.log").write_text(
        "\n===== 2026-01-01 09:00:00 =====\n"
        f"[09:00:00] 任务: 片子.mp4   {video.parent}\n"
        "[09:00:03] 媒体: 片子.mp4  24.5 分钟  aac 2ch 44100Hz\n"
        f"[09:02:00] 完成: {out}\n"
        "===== 结束 用时 120.0s =====\n", encoding="utf-8")

    runs = list_runs(make_cfg(tmp_path))
    assert len(runs) == 1, runs
    rec = runs[0]
    assert rec.video == video, rec.video
    assert rec.output == out, rec.output
    assert rec.state_text == "已翻译", rec.state_text
    got = load_run(rec)
    assert [c.translation for c in got.cues] == ["早上好", "回头见"]
    assert got.video == video


def test_read_srt_crlf_and_bom(tmp_path: Path) -> None:
    path = tmp_path / "x.srt"
    path.write_bytes(b"\xef\xbb\xbf" + SRC.replace("\n", "\r\n").encode("utf-8"))
    blocks = read_srt(path)
    assert [b[2][0] for b in blocks] == ["おはよう", "またね"], blocks


def test_missing_source_raises(tmp_path: Path) -> None:
    make_run(tmp_path, meta={"translate": True}, output=ZH)
    rec = list_runs(make_cfg(tmp_path))[0]
    assert not rec.available
    try:
        load_run(rec)
    except FileNotFoundError:
        pass
    else:                                  # pragma: no cover
        raise AssertionError("没有 source.srt 应当报错")


def test_pipeline_writes_meta(tmp_path: Path) -> None:
    """新跑的记录要落 meta.json，历史菜单才认得出视频和成品。"""
    from vt.asr import MockAsr
    from vt.cues import RawSegment
    from vt.pipeline import run

    cfg = make_cfg(tmp_path)
    out = tmp_path / "out.srt"
    res = run(cfg, ROOT / "samples" / "jfk.mp4", output=out, translate=False,
              asr=MockAsr([RawSegment(0.5, 2.0, "hello world")], "en"),
              log=lambda _m: None)
    meta = json.loads((res.workdir / "meta.json").read_text(encoding="utf-8"))
    assert meta["translate"] is False, meta
    assert meta["cues"] == 1, meta
    assert meta["language"] == "en", meta
    assert Path(meta["video"]).exists()
    assert Path(meta["output"]) == out
    assert meta["interrupted"] is False

    rec = list_runs(cfg)[0]
    assert rec.state_text == "仅原文", rec.state_text
    assert rec.available and rec.video_ok
    got = load_run(rec)
    assert got.cues[0].text == "hello world"


def test_failed_run_is_indexed_as_interrupted(tmp_path: Path) -> None:
    """跑挂了也要留一条记录：至少能翻日志和识别到一半的原文。"""
    from vt.pipeline import run

    class Boom:
        def transcribe(self, *_a, **_k):
            raise RuntimeError("模型没加载")

    cfg = make_cfg(tmp_path)
    try:
        run(cfg, ROOT / "samples" / "jfk.mp4", output=tmp_path / "x.srt",
            translate=True, asr=Boom(), log=lambda _m: None)
    except RuntimeError:
        pass
    else:                                  # pragma: no cover
        raise AssertionError("应当抛出")

    runs = list_runs(cfg)
    assert len(runs) == 1, runs
    assert runs[0].state_text == "中断", runs[0].state_text
    assert "模型没加载" in runs[0].note, runs[0].note


if __name__ == "__main__":
    import tempfile
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            with tempfile.TemporaryDirectory() as d:
                fn(Path(d))
            print(f"ok  {name}")
    print("全部通过")
