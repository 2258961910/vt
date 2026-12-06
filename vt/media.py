"""媒体层：探测视频信息、抽取 16k 单声道音轨（ffmpeg 子进程）。"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


class MediaError(RuntimeError):
    pass


@dataclass
class MediaInfo:
    path: Path
    duration: float
    audio_streams: int
    container: str
    audio_codec: str = ""
    channels: int = 0
    sample_rate: int = 0


def find_bin(name: str, configured: str = "") -> str:
    if configured:
        p = Path(configured)
        if p.exists():
            return str(p)
        raise MediaError(f"配置的 {name} 路径不存在: {configured}")
    found = shutil.which(name)
    if found:
        return found
    raise MediaError(f"找不到 {name}，请安装 FFmpeg 并加入 PATH，或在 config.toml 的 [media] 里指定路径")


def probe(path: Path, ffprobe: str = "") -> MediaInfo:
    exe = find_bin("ffprobe", ffprobe)
    cmd = [exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise MediaError(f"ffprobe 读取失败: {proc.stderr.strip()[:400]}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    fmt = data.get("format") or {}
    duration = float(fmt.get("duration") or 0)
    if not duration:
        for s in streams:
            if s.get("duration"):
                duration = float(s["duration"])
                break
    first = audio[0] if audio else {}
    return MediaInfo(
        path=path,
        duration=duration,
        audio_streams=len(audio),
        container=(fmt.get("format_name") or "").split(",")[0],
        audio_codec=first.get("codec_name", ""),
        channels=int(first.get("channels") or 0),
        sample_rate=int(first.get("sample_rate") or 0),
    )


def extract_audio(
    src: Path,
    dst: Path,
    duration: float = 0.0,
    ffmpeg: str = "",
    sample_rate: int = 16000,
    progress=None,
) -> Path:
    exe = find_bin("ffmpeg", ffmpeg)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        exe, "-nostdin", "-y", "-i", str(src),
        "-vn", "-map", "0:a:0",
        "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le",
        "-progress", "pipe:1", "-nostats", "-loglevel", "error",
        str(dst),
    ]
    started = time.monotonic()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("out_time_ms=") and duration > 0 and progress:
            try:
                done = int(line.split("=", 1)[1]) / 1_000_000
                progress(min(1.0, done / duration))
            except ValueError:
                pass
    stderr = proc.stderr.read() if proc.stderr else ""
    code = proc.wait()
    if code != 0 or not dst.exists() or dst.stat().st_size == 0:
        raise MediaError(f"抽取音轨失败 (code={code}): {stderr.strip()[:400]}")
    if progress:
        progress(1.0)
    _ = time.monotonic() - started
    return dst
