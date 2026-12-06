"""asr_worker 的 stdout 协议必须与操作系统编码无关。

真实事故：中文 Windows 的控制台是 GBK，worker 往 stdout 写带日文的进度消息
（新增的 raw 字段）时抛 UnicodeEncodeError，整个识别进程 code=1 退出，
界面上只显示"识别失败"。顺带把中文日志也编坏成 "ģ��·��"。
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PROBE = r"""
import sys
sys.path.insert(0, r"{root}/vt")
from asr_worker import emit
emit({{"type": "log", "msg": "模型路径 ・ テスト、中文混排"}})
emit({{"type": "progress", "done": 1.0,
      "raw": [{{"start": 0.0, "end": 2.0, "text": "あの日、俺はすべてを失った。", "words": []}}]}})
"""


class TestWorkerStdout(unittest.TestCase):
    def test_emit_survives_gbk_stdio(self):
        """把子进程 stdout 强行设成 GBK，emit 仍要写出可被 utf-8 解析的 JSON。"""
        env = dict(os.environ, PYTHONIOENCODING="gbk")
        proc = subprocess.run(
            [sys.executable, "-c", PROBE.format(root=ROOT.as_posix())],
            capture_output=True, env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))

        lines = [ln for ln in proc.stdout.decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 2)

        log = json.loads(lines[0])
        self.assertEqual(log["msg"], "模型路径 ・ テスト、中文混排")

        prog = json.loads(lines[1])
        self.assertEqual(prog["raw"][0]["text"], "あの日、俺はすべてを失った。")

    def test_main_forces_utf8_stdio(self):
        """main 入口要主动把 stdio 掰成 UTF-8，避免第三方库 print 时崩。"""
        code = (
            "import sys; sys.path.insert(0, r'%s/vt');"
            "from asr_worker import force_utf8_stdio;"
            "force_utf8_stdio();"
            "print(sys.stdout.encoding.lower(), sys.stderr.encoding.lower())"
        ) % ROOT.as_posix()
        env = dict(os.environ, PYTHONIOENCODING="gbk")
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        out = proc.stdout.decode("utf-8", "replace").strip()
        self.assertEqual(out, "utf-8 utf-8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
