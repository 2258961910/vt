"""把 pipeline 放进 QThread 跑，界面线程只负责画。

pipeline 本身是同步阻塞的（识别还会起子进程），必须在工作线程里跑，
否则窗口会被识别过程中的几十秒直接卡死。
"""

from __future__ import annotations

import traceback
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from ..asr import SubprocessAsr
from ..cache import TranslationCache
from ..config import AppConfig
from ..cues import Cue
from ..pipeline import Cancelled, PipelineResult, run as run_pipeline
from ..redo import redo_cue
from ..translator import TranslationEngine, load_glossary


class PipelineThread(QThread):
    log = pyqtSignal(str)
    prog = pyqtSignal(str, float, float)     # stage, done, total
    partial = pyqtSignal(object)            # list[Row] 识别中：新识别出的原文
    cues_append = pyqtSignal(object)        # list[Row] 边识别边断句：新定稿的几行
    cues_ready = pyqtSignal(object)         # list[Row] 断句完成：整表原文就位
    rows_ready = pyqtSignal(object)         # list[Row] 一批译文到货
    done = pyqtSignal(object)               # PipelineResult
    failed = pyqtSignal(str, bool)          # message, cancelled

    def __init__(self, cfg: AppConfig, media: Path, translate: bool = True,
                 limit: int = 0, reuse_asr: bool = False, engine=None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.media = media
        self.translate = translate
        self.limit = limit
        self.reuse_asr = reuse_asr
        self.engine = engine        # 测试里注入假引擎，正式运行留空
        self._cancel = False

    def cancel(self) -> None:
        """协作式取消：识别时直接终止子进程，其余在阶段之间检查。"""
        self._cancel = True

    def run(self) -> None:
        try:
            res: PipelineResult = run_pipeline(
                self.cfg,
                self.media,
                translate=self.translate,
                limit=self.limit,
                log=self.log.emit,
                progress=lambda stage, done, total: self.prog.emit(stage, done, total),
                cancel=lambda: self._cancel,
                on_partial=self.partial.emit,
                on_cues=self.cues_ready.emit,
                on_rows=self.rows_ready.emit,
                on_append=self.cues_append.emit,
                reuse_asr=self.reuse_asr,
                engine=self.engine,
            )
        except Cancelled:
            self.failed.emit("已取消", True)
            return
        except Exception as e:
            detail = traceback.format_exc(limit=3)
            self.log.emit(detail.strip().splitlines()[-1] if detail else str(e))
            self.failed.emit(str(e), False)
            return
        self.done.emit(res)


class RetransThread(QThread):
    """单条重译。只有一条请求，但也得离开界面线程，否则窗口会冻几秒。"""

    ok = pyqtSignal(int, str, object)        # idx, 译文, flags
    failed = pyqtSignal(int, str)            # idx, 错误

    def __init__(self, cfg: AppConfig, cue: Cue, cues: list[Cue],
                 source_lang: str = "auto", hard: bool = True, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        # 只带一份副本进线程，界面那份留给主线程随便读
        self.cue = Cue(idx=cue.idx, start=cue.start, end=cue.end, text=cue.text)
        self.cues = list(cues)
        self.source_lang = source_lang or "auto"
        self.hard = hard

    def run(self) -> None:
        cfg = self.cfg
        try:
            glossary = (load_glossary(cfg.resolve_path(cfg.glossary.path))
                        if cfg.glossary.path else {})
            cache = (TranslationCache(cfg.resolve_path(cfg.cache.path))
                     if cfg.cache.enabled else None)
            engine = TranslationEngine(cfg.translate, glossary=glossary,
                                       cache=cache, log=self._log)
            cue = engine.retranslate_one(self.cue, self.source_lang,
                                         cues=self.cues, hard=self.hard)
        except Exception as e:      # 网络/接口错误都要落回界面，别静默
            self.failed.emit(self.cue.idx, f"{type(e).__name__}: {e}")
            return
        if not cue.translation:
            self.failed.emit(cue.idx, "模型没有返回译文")
            return
        self.ok.emit(cue.idx, cue.translation, list(cue.flags))

    def _log(self, msg: str) -> None:
        # 线程里没有界面日志通道，走控制台，界面上用状态栏说话
        print(f"[retrans] {msg}", flush=True)


class ResegThread(QThread):
    """局部重新识别：只把选中的这一句送回模型，整片结果原样不动。

    识别器默认按配置现建（子进程），测试里也可以塞一个 mock 进来。
    """

    ok = pyqtSignal(int, str, float, float)     # idx, 新原文, start, end
    failed = pyqtSignal(int, str)               # idx, 错误

    def __init__(self, cfg: AppConfig, cue: Cue, audio: Path,
                 language: str = "auto", workdir: Path | None = None,
                 next_start: float | None = None, asr=None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        # 与重译同理：只带副本进线程，界面那份留给主线程
        self.cue = Cue(idx=cue.idx, start=cue.start, end=cue.end, text=cue.text)
        self.audio = Path(audio)
        self.language = language or "auto"
        self.workdir = Path(workdir) if workdir else self.audio.parent / "redo"
        self.next_start = next_start
        self.asr = asr

    def run(self) -> None:
        try:
            asr = self.asr
            if asr is None:
                asr = SubprocessAsr(self.cfg.asr, self.cfg.root,
                                    log=lambda m: print(f"[redo] {m}", flush=True))
                asr.verify()
            new = redo_cue(self.cfg, self.audio, self.cue, self.next_start, asr,
                           self.language, self.workdir,
                           log=lambda m: print(f"[redo] {m}", flush=True))
        except Exception as e:          # 裁剪失败/模型没加载/没听出字，都要回到界面
            self.failed.emit(self.cue.idx, f"{type(e).__name__}: {e}")
            return
        self.ok.emit(new.idx, new.text, new.start, new.end)
