"""复用上次结果的两个前提：参数指纹一致、源文件还是那一份。

同名但内容换过的片子（重新压制、换配音）不能沿用旧音轨和旧识别结果；
segments.json 可能几十 MB，只看文件头拿指纹，不全量解析。
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vt.pipeline import _sig_of, _same_source


class TestSourceGuard(unittest.TestCase):
    def _video(self, tmp: Path, name: str = "ep01.mp4", body: bytes = b"x" * 64) -> Path:
        path = tmp / name
        path.write_bytes(body)
        return path

    def test_first_run_is_trusted_and_stamped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task, video = root / "ep01", self._video(root)
            task.mkdir()
            self.assertTrue(_same_source(task, video))          # 没有记录：按同一份算
            self.assertTrue((task / "source.json").exists())    # 顺手把尺子记下来

    def test_same_file_still_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task, video = root / "ep01", self._video(root)
            task.mkdir()
            _same_source(task, video)
            self.assertTrue(_same_source(task, video))

    def test_replaced_file_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task, video = root / "ep01", self._video(root)
            task.mkdir()
            _same_source(task, video)
            video.write_bytes(b"y" * 4096)                      # 同名，内容换过
            os.utime(video, (1, 1))                             # 连时间也改掉
            self.assertFalse(_same_source(task, video))
            self.assertTrue(_same_source(task, video))          # 记录已更新，别再报一次

    def test_broken_stamp_is_not_fatal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task, video = root / "ep01", self._video(root)
            task.mkdir()
            (task / "source.json").write_text("{oops", encoding="utf-8")
            self.assertTrue(_same_source(task, video))


class TestSigLookup(unittest.TestCase):
    def test_reads_sig_from_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "segments.json"
            path.write_text(json.dumps({"sig": "abc123", "segments": []}), encoding="utf-8")
            self.assertEqual(_sig_of(path), "abc123")

    def test_sig_far_from_head_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "segments.json"
            # sig 排在很多数据之后：文件头读不到，得老实解析
            path.write_text(json.dumps({"words": ["x" * 20000], "sig": "late999"}),
                            encoding="utf-8")
            self.assertEqual(_sig_of(path), "late999")

    def test_missing_or_broken_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "segments.json"
            self.assertEqual(_sig_of(path), "")
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(_sig_of(path), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
