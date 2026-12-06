"""字幕成品目录：默认跟视频走，也能在配置里改。"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vt.asr import MockAsr                     # noqa: E402
from vt.config import AppConfig, MediaConfig, output_dir_for  # noqa: E402
from vt.cues import RawSegment                 # noqa: E402
from vt import pipeline                          # noqa: E402


def cfg_with(output_dir: str, root: Path) -> AppConfig:
    cfg = AppConfig()
    cfg.root = root
    cfg.media = MediaConfig(workdir=str(root / "work"), output_dir=output_dir)
    cfg.cache.enabled = False
    cfg.asr.device = "cpu"
    return cfg


def test_auto_means_video_dir() -> None:
    root = Path("/proj")
    cfg = cfg_with("auto", root)
    for raw in ("auto", "", "  ", "same", "video"):
        cfg.media.output_dir = raw
        assert output_dir_for(cfg, Path("/videos/a.mp4")) == Path("/videos"), raw
    cfg.media.output_dir = "AUTO"
    assert output_dir_for(cfg, Path("/videos/a.mp4")) == Path("/videos")


def test_absolute_and_relative() -> None:
    root = Path("/proj")
    cfg = cfg_with("/out/subs", root)
    assert output_dir_for(cfg, Path("/videos/a.mp4")) == Path("/out/subs")
    cfg.media.output_dir = "out"
    assert output_dir_for(cfg, Path("/videos/a.mp4")) == root / "out"


def test_pipeline_writes_beside_video() -> None:
    """真跑一遍（MockAsr + 不翻译），字幕必须落在视频旁边。"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        video_dir = tmp / "片子"
        video_dir.mkdir()
        video = video_dir / "第1集.wav"
        shutil.copy(ROOT / "samples" / "vad_test.wav", video)

        cfg = cfg_with("auto", tmp)
        asr = MockAsr([RawSegment(0.5, 3.2, "テストです。"),
                       RawSegment(3.6, 7.0, "もう一度お願いします。")], "ja")
        res = pipeline.run(cfg, video, translate=False, asr=asr, log=lambda m: None)

        assert res.output == video_dir / "第1集.src.srt", res.output
        assert res.output.exists()
        assert res.workdir != res.output.parent      # 中间产物仍在 work 下
        assert res.workdir.parent.parent == tmp / "work"   # <work>/<片名>/run-xxx


def test_pipeline_respects_output_dir() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        video_dir = tmp / "片子"
        video_dir.mkdir()
        video = video_dir / "a.wav"
        shutil.copy(ROOT / "samples" / "vad_test.wav", video)

        cfg = cfg_with(str(tmp / "统一输出"), tmp)
        asr = MockAsr([RawSegment(0.5, 3.2, "テストです。")], "ja")
        res = pipeline.run(cfg, video, translate=False, asr=asr, log=lambda m: None)
        assert res.output == tmp / "统一输出" / "a.src.srt", res.output


def test_readonly_dir_falls_back() -> None:
    """目标目录写不进去时退到本次运行目录，不能让整个任务白跑。"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        video = tmp / "a.wav"
        shutil.copy(ROOT / "samples" / "vad_test.wav", video)

        # 用一个“文件”当目标目录，mkdir 必失败
        blocked = tmp / "blocked"
        blocked.write_text("not a dir", encoding="utf-8")
        cfg = cfg_with(str(blocked), tmp)
        logs: list[str] = []
        asr = MockAsr([RawSegment(0.5, 3.2, "テストです。")], "ja")
        res = pipeline.run(cfg, video, translate=False, asr=asr, log=logs.append)

        assert res.output.parent == res.workdir, res.output
        assert res.output.exists()
        assert any("无法写入" in m for m in logs), logs


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("全部通过")
