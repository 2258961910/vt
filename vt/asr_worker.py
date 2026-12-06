#!/usr/bin/env python
"""ASR worker —— 在装了 torch/faster-whisper 的解释器里独立运行。

主进程（可能是另一个 Python 版本）通过子进程调用它，读 stdout 的 JSON 行拿进度，
结果写进 --out 指定的 JSON。这样重依赖不和主程序耦合，也方便以后打包成 sidecar。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from chunker import build_chunks, merge_regions, speech_stats  # noqa: E402


def force_utf8_stdio() -> None:
    """子进程的 stdout 默认跟控制台走（中文 Windows 是 GBK），
    一旦往协议里塞日文/中文就会 UnicodeEncodeError 直接崩掉。
    统一按 UTF-8，并且遇到实在编不了的字符就替换掉，别为了一个字符丢整次识别。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def emit(obj: dict) -> None:
    """写一行 JSON。直接往 fd 写 UTF-8 字节，绕开 text 包装层的 locale 编码。"""
    data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8", "replace")
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except (AttributeError, ValueError):     # 极端情况：stdout 被替换成纯文本流
        sys.stdout.write(data.decode("utf-8"))
        sys.stdout.flush()


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--engine", default="faster_whisper")
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--compute-type", default="float16")
    ap.add_argument("--language", default="auto")
    ap.add_argument("--word-timestamps", type=int, default=1)
    ap.add_argument("--vad", type=int, default=1)
    ap.add_argument("--vad-threshold", type=float, default=0.5)
    ap.add_argument("--vad-min-silence", type=int, default=500)   # ms，判定为“说完一句”
    ap.add_argument("--vad-min-speech", type=int, default=250)    # ms，短于此视为噪声
    ap.add_argument("--vad-pad", type=int, default=80)            # ms，两侧留白，太大拖时间轴
    ap.add_argument("--vad-merge-gap", type=int, default=350)     # ms，间隙小于此仍算同一段
    ap.add_argument("--vad-max-chunk", type=float, default=25.0)  # 秒，别碰 whisper 的 30s 窗口
    ap.add_argument("--chunk-target", type=float, default=12.0)   # 秒，累积到这么长才考虑切块
    ap.add_argument("--vad-hard-gap", type=int, default=1800)     # ms，这么长的静音一定切块
    ap.add_argument("--chunk-min-sec", type=float, default=0.6)
    ap.add_argument("--beam-size", type=int, default=5)
    ap.add_argument("--hf-home", default="")
    return ap.parse_args()


def resolve_model_path(model: str, hf_home: str) -> str:
    """优先直接用本地已缓存的 snapshot 目录，彻底绕开 huggingface_hub 的联网校验。"""
    p = os.path.expanduser(model)
    if os.path.isdir(p):
        return p
    if not hf_home:
        return model
    hub = os.path.join(os.path.expanduser(hf_home), "hub")
    if not os.path.isdir(hub):
        return model
    import glob

    patterns = [
        os.path.join(hub, f"models--*--faster-whisper-{model}", "snapshots", "*"),
        os.path.join(hub, f"models--*--{model}", "snapshots", "*"),
    ]
    cands: list[str] = []
    for pat in patterns:
        cands.extend(glob.glob(pat))
    for path in sorted(cands, key=os.path.getmtime, reverse=True):
        if os.path.exists(os.path.join(path, "model.bin")):
            return path
    return model


def force_offline() -> None:
    """模型已在本机时不要联网；代理环境下 hub 的校验请求会直接 502。"""
    for key in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE"):
        os.environ[key] = "1"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                "ALL_PROXY", "all_proxy"):
        os.environ.pop(key, None)


def load_whisper(args):
    from faster_whisper import WhisperModel

    model_path = resolve_model_path(args.model, args.hf_home)
    emit({"type": "log", "msg": f"模型路径: {model_path}"})

    errors = []
    for device, ctype in ((args.device, args.compute_type), ("cpu", "int8"), ("cpu", "float32")):
        try:
            emit({"type": "log", "msg": f"加载模型 {args.model} on {device}/{ctype}"})
            return WhisperModel(model_path, device=device, compute_type=ctype), device, ctype
        except Exception as e:  # 显存不够 / 没有 CUDA，都退到 CPU
            errors.append(f"{device}/{ctype}: {e}")
            emit({"type": "log", "msg": f"加载失败，回退: {errors[-1]}"})
    raise RuntimeError("无法加载 whisper 模型: " + " | ".join(errors))


def read_wav(path: str):
    """直接读 PCM wav 成 float32，绕开 faster-whisper 的 av 解码依赖。

    某些版本的 faster-whisper 与 av 不兼容（open() got an unexpected keyword
    argument 'metadata_errors'），而我们的音轨本来就是 ffmpeg 产出的 16k 单声道
    PCM，没必要再走一遍解码。
    """
    import numpy as np
    import wave

    with wave.open(path, "rb") as w:
        channels = w.getnchannels()
        width = w.getsampwidth()
        rate = w.getframerate()
        frames = w.readframes(w.getnframes())

    if width == 2:
        data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    elif width == 1:
        data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 4:
        data = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise RuntimeError(f"不支持的采样位宽: {width}")

    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    if rate != 16000:
        raise RuntimeError(f"采样率应为 16000，实际 {rate}（应由 ffmpeg 统一转好）")
    return data


def quiet_point(audio, sr: int = 16000):
    """返回 (lo, hi, target) → 切点秒数：落在能量最低的 30ms 帧，避免把词切开。"""
    import numpy as np

    def pick(lo: float, hi: float, target: float) -> float:
        win = int(0.03 * sr)
        lo_i = max(int(lo * sr), int(target * sr) - int(1.5 * sr), 0)
        hi_i = min(int(hi * sr), int(target * sr) + int(1.5 * sr), len(audio))
        if hi_i - lo_i < win * 3:
            return target
        n = (hi_i - lo_i) // win
        seg = audio[lo_i:lo_i + n * win].astype(np.float32)
        rms = np.sqrt((seg.reshape(n, win) ** 2).mean(axis=1))
        return (lo_i + int(np.argmin(rms)) * win + win // 2) / sr

    return pick


def plan_chunks(audio, args) -> tuple[list[tuple], dict]:
    """VAD 预扫：找出真正的说话区间，合并成识别块。

    这一步解决三个问题：
    1. 纯音乐/音效段不进模型 —— 静默段是幻觉字幕的最大来源；
    2. 长静音处断开 —— 否则 whisper 的 30 秒窗口会从句中切断；
    3. 超长连续对白按能量低谷切块 —— 不越过 30 秒窗口。
    """
    import numpy as np

    sr = 16000
    dur = len(audio) / sr
    info = {"enabled": bool(args.vad), "duration": round(dur, 2),
            "regions": 0, "speech_sec": 0.0, "speech_ratio": 0.0, "chunks": 0}

    if not args.vad:
        info["chunks"] = 1
        return [(0.0, dur)], info

    from faster_whisper.vad import VadOptions, get_speech_timestamps

    opts = VadOptions(
        threshold=float(args.vad_threshold),
        min_speech_duration_ms=int(args.vad_min_speech),
        min_silence_duration_ms=int(args.vad_min_silence),
        speech_pad_ms=int(args.vad_pad),
        max_speech_duration_s=float("inf"),   # 不在这里切，交给 split_span 按能量切
    )
    raw = get_speech_timestamps(audio, vad_options=opts, sampling_rate=sr)
    spans = [(r["start"] / sr, r["end"] / sr) for r in raw]
    info["regions"] = len(spans)

    merged = merge_regions(spans, float(args.vad_merge_gap) / 1000.0)

    if not merged:
        # 完全没检到人声：短片退回整段识别，长片直接返回空（避免整片幻觉）
        emit({"type": "log", "msg": f"VAD 未检测到人声（{dur:.1f}s），"
                                    + ("退回整段识别" if dur <= 120 else "跳过识别")})
        if dur <= 120:
            info["chunks"] = 1
            return [(0.0, dur)], info
        return [], info

    merged = [(max(0.0, s), min(dur, e)) for s, e in merged]
    chunks = build_chunks(
        merged,
        max_sec=float(args.vad_max_chunk),
        target=float(args.chunk_target),
        hard_gap=float(args.vad_hard_gap) / 1000.0,
        min_sec=float(args.chunk_min_sec),
        quiet=quiet_point(audio, sr),
    )
    if not chunks:
        chunks = [(0.0, dur)]

    info.update(speech_stats(merged, dur))
    info["chunks"] = len(chunks)
    info["spans"] = [[round(s, 2), round(e, 2)] for s, e in merged]
    info["plan"] = [[round(s, 2), round(e, 2)] for s, e in chunks]
    return chunks, info


def detect_language(model, audio, chunks, sr: int = 16000) -> tuple[str, float]:
    """只在最长的一块上检测一次语言，避免逐块检测导致中途换语言。"""
    s, e = max(chunks, key=lambda c: c[1] - c[0])
    piece = audio[int(s * sr):int(min(e, s + 30) * sr)]
    try:
        lang, prob, _ = model.detect_language(piece)
        return lang or "", float(prob or 0)
    except Exception as e:  # 老版本没有这个接口
        emit({"type": "log", "msg": f"语言检测失败，交给首块自动判断: {e}"})
        return "", 0.0


def run_faster_whisper(args) -> dict:
    model, device, ctype = load_whisper(args)
    audio = read_wav(args.audio)
    sr = 16000
    chunks, vad_info = plan_chunks(audio, args)

    language = None if args.language in ("", "auto", None) else args.language
    prob = 0.0
    if not language and chunks:
        language, prob = detect_language(model, audio, chunks)
    if not language:
        language = None

    total = vad_info["duration"]
    emit({"type": "info", "language": language or "auto", "probability": prob,
          "duration": total, "device": device, "compute_type": ctype,
          "vad": vad_info})
    if args.vad:
        emit({"type": "log", "msg": f"VAD: 语音 {vad_info['speech_sec']}s / 总 {total}s "
                                    f"({vad_info['speech_ratio']*100:.0f}%)，切 {len(chunks)} 块"})

    out = []
    started = time.monotonic()
    for idx, (cs, ce) in enumerate(chunks):
        before = len(out)              # 这一块新产出的段落，随进度回传给界面边识别边显示
        piece = audio[int(cs * sr):int(ce * sr)]
        if len(piece) < int(0.2 * sr):
            continue
        segments_iter, _info = model.transcribe(
            piece,
            language=language,
            beam_size=int(args.beam_size),
            vad_filter=False,          # 已经按 VAD 切好了，别再让内部 VAD 吃掉首尾
            word_timestamps=bool(args.word_timestamps),
            condition_on_previous_text=False,   # 关掉可避免循环复读和幻觉扩散
            temperature=0.0,
        )
        for seg in segments_iter:
            text = (seg.text or "").strip()
            if not text:
                continue
            start = cs + float(seg.start)
            end = min(cs + float(seg.end), ce)
            if end <= start:
                end = min(ce, start + 0.2)
            words = []
            for w in (getattr(seg, "words", None) or []):
                txt = (w.word or "").strip()
                if txt:
                    words.append([round(cs + float(w.start), 3),
                                  round(min(cs + float(w.end), ce), 3), txt])
            out.append({
                "start": round(start, 3),
                "end": round(end, 3),
                "text": text,
                "words": words,
                "chunk": idx,
            })
        emit({"type": "progress", "done": round(ce, 2), "total": total,
              "segments": len(out), "chunk": idx + 1, "chunks": len(chunks),
              "raw": out[before:], "elapsed": round(time.monotonic() - started, 1)})

    return {"language": language or "", "segments": out, "vad": vad_info}


def main() -> int:
    force_utf8_stdio()
    args = parse_args()
    if args.hf_home:
        os.environ["HF_HOME"] = args.hf_home
        os.environ.setdefault("HUGGINGFACE_HUB_CACHE", os.path.join(args.hf_home, "hub"))
    force_offline()
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

    if args.engine != "faster_whisper":
        emit({"type": "error", "msg": f"暂不支持引擎: {args.engine}（当前只有 faster_whisper）"})
        return 2

    try:
        result = run_faster_whisper(args)
    except Exception as e:
        emit({"type": "error", "msg": f"{e}", "trace": traceback.format_exc()[-1200:]})
        return 1

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)
    emit({"type": "done", "segments": len(result["segments"]), "language": result["language"]})
    return 0


if __name__ == "__main__":
    sys.exit(main())
