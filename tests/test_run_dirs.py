"""每次运行一个目录：识别结果不覆盖历史，也不再出现"要重跑却复用了旧结果"。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vt.config import AppConfig
from vt.pipeline import _find_previous_segments, run_dirs


def cfg_at(root: Path) -> AppConfig:
    cfg = AppConfig(root=root)
    cfg.media.workdir = "work"
    return cfg


class TestRunDirs(unittest.TestCase):
    def test_each_run_gets_its_own_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_at(Path(tmp))
            task1, run1 = run_dirs(cfg, Path("/videos/ep01.mp4"))
            task2, run2 = run_dirs(cfg, Path("/videos/ep01.mp4"))
            self.assertEqual(task1, task2)                 # 任务目录共用
            self.assertEqual(task1.name, "ep01")
            self.assertNotEqual(run1, run2)                # 运行目录各自独立
            self.assertTrue(run1.is_dir() and run2.is_dir())
            self.assertTrue(run1.name.startswith("run-"))

    def test_different_videos_get_different_task_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_at(Path(tmp))
            a, _ = run_dirs(cfg, Path("/videos/ep01.mp4"))
            b, _ = run_dirs(cfg, Path("/videos/ep02.mp4"))
            self.assertNotEqual(a, b)

    def test_previous_segments_are_opt_in_only(self):
        """默认（不传 reuse_asr）不会去找旧结果；显式复用时要按参数指纹命中。"""
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "ep01"
            old = task / "run-20261205-140000"
            new = task / "run-20261205-150000"
            old.mkdir(parents=True)
            new.mkdir(parents=True)
            (old / "segments.json").write_text(
                json.dumps({"sig": "aaa", "segments": []}), encoding="utf-8")

            self.assertIsNone(_find_previous_segments(task, "bbb", exclude=new))
            self.assertIsNone(_find_previous_segments(task, "aaa", exclude=old))
            found = _find_previous_segments(task, "aaa", exclude=new)
            self.assertEqual(found, old / "segments.json")


if __name__ == "__main__":
    unittest.main(verbosity=2)
