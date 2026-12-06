"""把一次运行的日志落盘到 `工作目录/run.log`。

界面里的日志面板滚过去就没了，出问题时（模型没听指令、识别吃了静音、
翻译中途失败）根本没有证据可查。这里做一层双写：既给界面/终端，
也追加到任务目录，事后一条命令就能翻。

append 模式，多次运行保留历史，每次带分隔头和耗时。
"""

from __future__ import annotations

import time
import traceback
from pathlib import Path


class RunLog:
    def __init__(self, path: Path | str, sink=None):
        self.path = Path(path)
        self.sink = sink
        self._t0 = time.monotonic()
        self._stamp = time.strftime("%H:%M:%S")
        self._fh = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = self.path.open("a", encoding="utf-8")
        except OSError:
            self._fh = None
        self._raw("")
        self._raw(f"===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====")

    # ---------------------------------------------------------- 内部
    def _raw(self, line: str) -> None:
        if not self._fh:
            return
        try:
            self._fh.write(line + "\n")
            self._fh.flush()
        except OSError:
            pass

    # ---------------------------------------------------------- 对外
    def __call__(self, msg) -> None:
        """当作普通 log 函数用；同时写文件、喂给界面。"""
        text = str(msg).rstrip()
        if not text:
            return
        self._raw(f"[{time.strftime('%H:%M:%S')}] {text}")
        if self.sink:
            try:
                self.sink(text)
            except Exception:
                pass   # 界面挂了不能连带把流水线弄崩

    def fail(self, exc: BaseException) -> None:
        self(f"失败: {type(exc).__name__}: {exc}")
        tb = traceback.format_exc()
        if tb and "NoneType: None" not in tb:
            for line in tb.rstrip().splitlines():
                self._raw(f"    {line}")

    def close(self) -> None:
        self._raw(f"===== 结束 用时 {time.monotonic() - self._t0:.1f}s =====")
        if self._fh:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
