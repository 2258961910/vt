"""ASR 客户端：以子进程方式调用 asr_worker（重依赖隔离），支持注入 mock。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import AsrConfig
from .cues import RawSegment, Word


class AsrError(RuntimeError):
    pass


@dataclass
class AsrResult:
    segments: list[RawSegment] = field(default_factory=list)
    language: str = ""
    vad: dict = field(default_factory=dict)


def _segments_from_json(data: dict) -> AsrResult:
    segs: list[RawSegment] = []
    for item in data.get("segments") or []:
        words = [
            Word(start=float(w[0]), end=float(w[1]), text=str(w[2]))
            for w in (item.get("words") or [])
            if len(w) >= 3
        ]
        segs.append(RawSegment(
            start=float(item.get("start") or 0),
            end=float(item.get("end") or 0),
            text=(item.get("text") or "").strip(),
            words=words,
            lang=item.get("lang", "") or data.get("language", ""),
        ))
    return AsrResult(segments=segs, language=data.get("language", ""),
                     vad=data.get("vad") or {})


class SubprocessAsr:
    """在独立的解释器里跑 faster-whisper，避免主程序被 torch 版本绑死。"""

    def __init__(self, cfg: AsrConfig, root: Path, worker: Path | None = None,
                 log=None):
        self.cfg = cfg
        self.root = root
        self.worker = worker or (root / "vt" / "asr_worker.py")
        self.log = log or (lambda _m: None)

    def python(self) -> str:
        return self.cfg.python or sys.executable

    def verify(self) -> None:
        py = self.python()
        if not Path(py).exists():
            raise AsrError(f"配置的 python 不存在: {py}")
        proc = subprocess.run(
            [py, "-c", "import faster_whisper, torch; print(torch.cuda.is_available())"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if proc.returncode != 0:
            raise AsrError(
                f"该解释器缺少 faster-whisper/torch: {py}\n"
                f"{proc.stderr.strip()[:300]}\n"
                "→ 把 config.toml 里 [asr] python 指到一个装好的解释器（例如 LiveTranslate 的 .venv）"
            )

    def transcribe(self, wav: Path, language: str, out_json: Path,
                   log_path: Path | None = None, progress=None,
                   cancel=None, partial=None, on_language=None) -> AsrResult:
        """partial: 每块识别完的原始段落（预览/增量翻译用）。

        on_language: 识别语言一确定就回调，边翻译时提示词要用它。
        """
        cfg = self.cfg
        cmd = [
            self.python(), "-u", str(self.worker),
            "--audio", str(wav),
            "--out", str(out_json),
            "--engine", cfg.engine,
            "--model", cfg.model,
            "--device", cfg.device,
            "--compute-type", cfg.compute_type,
            "--language", language or cfg.language or "auto",
            "--word-timestamps", "1" if cfg.word_timestamps else "0",
            "--vad", "1" if cfg.vad else "0",
            "--vad-threshold", str(cfg.vad_threshold),
            "--vad-min-silence", str(cfg.vad_min_silence),
            "--vad-min-speech", str(cfg.vad_min_speech),
            "--vad-pad", str(cfg.vad_pad),
            "--vad-merge-gap", str(cfg.vad_merge_gap),
            "--vad-max-chunk", str(cfg.vad_max_chunk),
            "--chunk-target", str(cfg.chunk_target),
            "--vad-hard-gap", str(cfg.vad_hard_gap),
            "--chunk-min-sec", str(cfg.chunk_min_sec),
            "--beam-size", str(cfg.beam_size),
        ]
        if cfg.hf_home:
            cmd += ["--hf-home", cfg.hf_home]

        log_path = log_path or (out_json.parent / "asr.log")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        # 子进程也要说 UTF-8：否则中文 Windows 的 GBK 控制台写不进日文原文
        env = dict(os.environ, PYTHONIOENCODING="utf-8:replace", PYTHONUTF8="1")
        with log_path.open("w", encoding="utf-8", errors="replace") as logf:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=logf, env=env,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
            assert proc.stdout is not None
            error = ""
            for line in proc.stdout:
                if cancel and cancel():
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise AsrError("已取消")
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = msg.get("type")
                if kind == "progress":
                    if progress:
                        progress(float(msg.get("done") or 0), float(msg.get("total") or 0),
                                 float(msg.get("elapsed") or 0))
                    raw = msg.get("raw")
                    if raw and partial:
                        # 界面边识别边显示：每块刚识别出来的原文先送到表格里
                        partial(_segments_from_json({"segments": raw}).segments)
                elif kind == "log":
                    self.log(str(msg.get("msg", "")))
                elif kind == "info":
                    if on_language:
                        on_language(str(msg.get("language") or ""))
                    self.log(f"识别语言: {msg.get('language') or '?'} "
                             f"({float(msg.get('probability') or 0):.2f}) on "
                             f"{msg.get('device')}/{msg.get('compute_type')}")
                    vad = msg.get("vad") or {}
                    if vad.get("enabled"):
                        self.log(f"VAD 切块: {vad.get('chunks')} 块，"
                                 f"语音 {float(vad.get('speech_sec') or 0):.1f}s / "
                                 f"总 {float(vad.get('duration') or 0):.1f}s "
                                 f"({float(vad.get('speech_ratio') or 0) * 100:.0f}%)")
                elif kind == "error":
                    error = str(msg.get("msg") or "")
            code = proc.wait()

        if code != 0:
            tail = ""
            try:
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-800:]
            except Exception:
                pass
            raise AsrError(f"识别失败 (code={code}): {error or tail}")
        if not out_json.exists():
            raise AsrError(f"识别没有产出结果文件: {out_json}")

        data = json.loads(out_json.read_text(encoding="utf-8"))
        result = _segments_from_json(data)
        self.log(f"识别完成: {len(result.segments)} 段，用时 {time.monotonic() - started:.1f}s")
        return result


class MockAsr:
    """测试用：直接返回预置段落。"""

    def __init__(self, segments: list[RawSegment], language: str = "en"):
        self.segments = segments
        self.language = language

    def verify(self) -> None:
        return None

    def transcribe(self, wav: Path, language: str, out_json: Path,
                   log_path: Path | None = None, progress=None,
                   cancel=None, partial=None, on_language=None) -> AsrResult:
        if on_language:
            on_language(self.language)
        if progress:
            progress(1, 1, 0)
        if partial and self.segments:
            partial(list(self.segments))
        return AsrResult(segments=list(self.segments), language=self.language)
