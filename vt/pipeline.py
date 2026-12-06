"""把各层串起来：视频 -> 音轨 -> 识别 -> 断句 -> 翻译 -> 双语字幕。"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .asr import AsrResult, MockAsr, _segments_from_json
from .cache import TranslationCache
from .config import AppConfig, output_dir_for
from .cues import Cue, RawSegment, render_srt
from .media import MediaInfo, extract_audio, probe
from .runlog import RunLog
from .segment import build_cues
from .stream import CueStream
from .translator import Stats, TranslationEngine, load_glossary


@dataclass
class Cancelled(RuntimeError):
    """用户中途取消，不是错误。"""


@dataclass
class PipelineResult:
    video: Path
    workdir: Path
    taskdir: Path | None = None
    audio: Path | None = None
    segments_json: Path | None = None
    source_srt: Path | None = None
    output: Path | None = None
    info: MediaInfo | None = None
    language: str = ""
    cues: list[Cue] = field(default_factory=list)
    stats: Stats | None = None
    timings: dict[str, float] = field(default_factory=dict)


@dataclass
class Row:
    """给界面用的一行（不含业务逻辑），界面按事件增量刷新表格。

    传 Row 而不是 Cue，是为了不把工作线程里还在被翻译引擎改写的对象共享给界面。
    """

    idx: int
    start: float
    end: float
    text: str
    translation: str = ""
    flags: tuple[str, ...] = ()


def _rows(segments) -> list[Row]:
    return [Row(idx=i, start=float(s.start), end=float(s.end), text=s.text)
            for i, s in enumerate(segments, 1)]


def _cue_rows(cues) -> list[Row]:
    return [Row(idx=c.idx, start=c.start, end=c.end, text=c.text,
                translation=c.translation, flags=tuple(c.flags))
            for c in cues]


def run_dirs(cfg: AppConfig, video: Path) -> tuple[Path, Path]:
    """任务目录（每个片子一个，放共用的 audio.wav）与运行目录（每次跑一个）。

    识别结果按"这一次运行"落盘：改了模型/参数/vad 再跑不会覆盖上次的
    segments.json，两次结果可以并排比较，也不会再出现"明明要重跑却复用了旧结果"。
    """
    video = Path(video)
    taskdir = cfg.resolve_path(cfg.media.workdir) / video.stem
    taskdir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    rundir = taskdir / f"run-{stamp}"
    n = 2
    while rundir.exists():
        rundir = taskdir / f"run-{stamp}-{n}"
        n += 1
    rundir.mkdir(parents=True)
    return taskdir, rundir


def _load_segments(path: Path) -> AsrResult:
    return _segments_from_json(json.loads(path.read_text(encoding="utf-8")))


def _sig_of(path: Path) -> str:
    """只读文件头拿指纹：几十 MB 的 segments.json 全量解析太亏。"""
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            head = fh.read(4096)
    except OSError:
        return ""
    m = re.search(r'"sig"\s*:\s*"([^"]*)"', head)
    if m:
        return m.group(1)
    try:                        # 指纹不在头部（手改过的文件）：老实解析一遍
        return str(json.loads(path.read_text(encoding="utf-8")).get("sig") or "")
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return ""


def _find_previous_segments(taskdir: Path, sig: str, exclude: Path) -> Path | None:
    """上一次运行里参数指纹相同的 segments.json（仅 --reuse-asr 时用）。"""
    cands = [d for d in taskdir.iterdir()
             if d.is_dir() and d != exclude and (d / "segments.json").exists()]
    for d in sorted(cands, key=lambda p: p.stat().st_mtime, reverse=True):
        if _sig_of(d / "segments.json") == sig:
            return d / "segments.json"
    return None


SOURCE_STAMP = "source.json"


def _same_source(taskdir: Path, video: Path) -> bool:
    """同名不同内容也算换片：任务目录靠片名建，得认一下文件本身。

    只看大小 + 修改时间（不哈希整个文件：几 GB 的片子不值得为这点事多读一遍）。
    没有记录的老目录按"同一份"处理，否则升级后第一次跑会白重抽一遍音轨。
    """
    path = taskdir / SOURCE_STAMP
    try:
        st = Path(video).stat()
    except OSError:
        return True
    stamp = {"name": Path(video).name, "size": st.st_size, "mtime": int(st.st_mtime)}
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        old = None
    if old == stamp:
        return True
    try:
        path.write_text(json.dumps(stamp), encoding="utf-8")
    except OSError:
        pass
    return old is None


def asr_signature(cfg: AppConfig, source_lang: str) -> str:
    """识别参数指纹。改了模型的任何一项就不该复用旧的 segments.json。"""
    a = cfg.asr
    payload = "\x00".join(str(x) for x in (
        a.engine, a.model, a.device, a.compute_type,
        source_lang or a.language, int(a.word_timestamps), a.beam_size,
        int(a.vad), a.vad_threshold, a.vad_min_silence, a.vad_min_speech,
        a.vad_pad, a.vad_merge_gap, a.vad_max_chunk, a.chunk_target,
        a.vad_hard_gap, a.chunk_min_sec,
    ))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _save_segments(path: Path, result: AsrResult, sig: str = "") -> None:
    data = {
        "sig": sig,
        "language": result.language,
        "vad": result.vad,
        "segments": [
            {"start": s.start, "end": s.end, "text": s.text,
             "words": [[w.start, w.end, w.text] for w in s.words]}
            for s in result.segments
        ],
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def run(
    cfg: AppConfig,
    video: Path,
    output: Path | None = None,
    source_lang: str = "auto",
    target_lang: str | None = None,
    force: bool = False,
    translate: bool = True,
    limit: int = 0,
    asr=None,
    log=print,
    progress=None,
    cancel=None,
    on_partial=None,
    on_cues=None,
    on_rows=None,
    on_append=None,
    reuse_asr: bool = False,
    engine=None,
) -> PipelineResult:
    """入口：包一层任务日志，异常也落盘，之后能 `vt log` 回看。"""
    video = Path(video)
    started_at = time.time()
    taskdir, rundir = run_dirs(cfg, video)
    run_log = RunLog(rundir / "run.log", log)
    src = cfg.translate.source_lang or "auto"
    run_log(f"任务: {video.name}   {video.parent}")
    run_log(f"目录: {rundir}")
    run_log(f"翻译: {cfg.translate.provider}/{cfg.translate.model}   "
            f"{src} -> {target_lang or cfg.translate.target_lang}   "
            f"识别: {cfg.asr.model}   VAD={cfg.asr.vad_threshold}"
            + ("   提示词: 自定义" if (cfg.translate.system_prompt or "").strip() else ""))
    try:
        res = _run(cfg, video, output=output, source_lang=source_lang,
                   target_lang=target_lang, force=force, translate=translate,
                   limit=limit, asr=asr, log=run_log, progress=progress,
                   cancel=cancel, on_partial=on_partial, on_cues=on_cues,
                   on_rows=on_rows, on_append=on_append, reuse_asr=reuse_asr,
                   engine=engine, dirs=(taskdir, rundir))
    except Cancelled:
        run_log("已取消")
        _write_meta(rundir, _meta_common(cfg, video, rundir, started_at)
                    | {"interrupted": True, "note": "已取消"})
        raise
    except BaseException as exc:          # 含 KeyboardInterrupt，都要留痕
        run_log.fail(exc)
        _write_meta(rundir, _meta_common(cfg, video, rundir, started_at)
                    | {"interrupted": True, "note": f"{type(exc).__name__}: {exc}"})
        raise
    else:
        run_log(f"完成: {res.output}")
        _write_meta(rundir, _meta_common(cfg, video, rundir, started_at)
                    | {"output": str(res.output) if res.output else "",
                       "translate": bool(translate),
                       "cues": len(res.cues),
                       "duration": round(res.info.duration, 3) if res.info else 0,
                       "language": res.language or "",
                       "finished": datetime.now().isoformat(timespec="seconds"),
                       "elapsed": round(time.time() - started_at, 1)})
        return res
    finally:
        run_log.close()


def _run(
    cfg: AppConfig,
    video: Path,
    output: Path | None = None,
    source_lang: str = "auto",
    target_lang: str | None = None,
    force: bool = False,
    translate: bool = True,
    limit: int = 0,
    asr=None,
    log=print,
    progress=None,
    cancel=None,
    on_partial=None,
    on_cues=None,
    on_rows=None,
    on_append=None,
    reuse_asr: bool = False,
    engine=None,
    dirs: tuple[Path, Path] | None = None,
) -> PipelineResult:
    def emit_progress(stage: str, done: float, total: float) -> None:
        if progress:
            progress(stage, float(done), float(total))

    def check_cancel() -> None:
        if cancel and cancel():
            raise Cancelled("已取消")
    video = Path(video)
    if not video.exists():
        raise FileNotFoundError(video)

    taskdir, rundir = dirs if dirs else run_dirs(cfg, video)
    taskdir.mkdir(parents=True, exist_ok=True)
    rundir.mkdir(parents=True, exist_ok=True)
    res = PipelineResult(video=video, workdir=rundir, taskdir=taskdir)

    # 1) 探测
    check_cancel()
    t0 = time.monotonic()
    info = probe(video, cfg.media.ffprobe)
    if info.audio_streams == 0:
        raise RuntimeError(f"{video.name} 里没有音轨，无法识别")
    res.info = info
    log(f"媒体: {video.name}  {info.duration/60:.1f} 分钟  "
        f"{info.audio_codec} {info.channels}ch {info.sample_rate}Hz")
    res.timings["probe"] = time.monotonic() - t0

    # 2) 音轨（与识别参数无关，放在任务目录里跨运行复用，不必每次重抽）
    #    同名文件被换过内容时不能沿用：先认一下这次的是不是上次那份
    same_source = _same_source(taskdir, video)
    if not same_source:
        force = True
        log("源文件与上次不同（同名但大小/时间变了）：重抽音轨，识别结果不复用")
    audio = taskdir / "audio.wav"
    if audio.exists() and not force and audio.stat().st_size > 1000:
        log(f"音轨: 复用 {audio.name}")
    else:
        t0 = time.monotonic()
        log("音轨: 抽取中 (ffmpeg)...")
        # extract_audio 给的是 0~1 的比例，是单参数回调
        extract_audio(video, audio, duration=info.duration, ffmpeg=cfg.media.ffmpeg,
                      progress=lambda frac: emit_progress("audio", frac, 1.0))
        res.timings["audio"] = time.monotonic() - t0
    res.audio = audio

    # 3) 识别
    check_cancel()
    seg_json = rundir / "segments.json"     # 每次运行一个目录，不覆盖历史结果
    # 显式传参 > 配置里的 [asr] language > auto（以前 "auto" 会顶掉配置，等于配置失效）
    asr_lang = source_lang if source_lang not in ("", "auto") else (cfg.asr.language or "auto")
    sig = asr_signature(cfg, asr_lang)
    t0 = time.monotonic()
    prev = (_find_previous_segments(taskdir, sig, exclude=rundir)
            if (reuse_asr and same_source) else None)

    # 边识别边翻译：识别出一条就译一条，两条腿并行，界面边出原文边出译文。
    # 复用上次识别结果时没有"边跑边出"，关掉这条路，走整段翻译。
    cache = None
    streamer: CueStream | None = None
    tr_state = {"src": "", "done": 0, "stats": [], "started": 0.0}
    stream_on = bool(translate and prev is None and cfg.translate.streaming)
    if stream_on:
        cfg.translate.target_lang = target_lang or cfg.translate.target_lang
        if engine is None:
            glossary = (load_glossary(cfg.resolve_path(cfg.glossary.path))
                        if cfg.glossary.path else {})
            cache = (TranslationCache(cfg.resolve_path(cfg.cache.path))
                     if cfg.cache.enabled else None)
            engine = TranslationEngine(cfg.translate, glossary=glossary, cache=cache, log=log)
        streamer = CueStream(cfg.subtitle)
        tr_state["started"] = time.monotonic()

        def feed_stream(new_segments) -> None:
            """新到一块：断句，定稿的先给界面、再送去翻译。"""
            new_cues = streamer.feed(new_segments)
            if not new_cues:
                return
            if on_append:
                on_append(_cue_rows(new_cues))
            stop = streamer.committed
            batch = max(1, int(cfg.translate.batch_size))
            if stop - tr_state["done"] < batch:
                return
            if cancel and cancel():
                return          # 取消交给 transcribe 处理，别在这里抛
            src = tr_state["src"] or (asr_lang if asr_lang not in ("", "auto") else "auto")
            stats = engine.translate_cues(
                list(streamer.cues), src,
                on_batch=(lambda b: on_rows(_cue_rows(b))) if on_rows else None,
                start=tr_state["done"], stop=stop,
            )
            tr_state["stats"].append(stats)
            tr_state["done"] = stop

        def set_stream_lang(lang: str) -> None:
            tr_state["src"] = lang or ""

    if prev is not None:
        result = _load_segments(prev)
        log(f"识别: 复用上次结果（{prev.parent.name}，{len(result.segments)} 段）")
        _save_segments(seg_json, result, sig)     # 本次目录也留一份，方便对照
    else:
        log("识别: 开始 (faster-whisper)…"
            + ("  参数与历次不同，重新识别" if force else "  不复用历史结果"))
        runner = asr or _build_asr(cfg, rundir, log)
        try:
            result = runner.transcribe(
                audio, asr_lang, seg_json,
                log_path=rundir / "asr.log",
                progress=_asr_progress(log, info.duration, emit_progress),
                cancel=cancel,
                partial=(feed_stream if streamer is not None
                         else (lambda segs: on_partial(_rows(segs))) if on_partial else None),
                on_language=set_stream_lang if streamer is not None else None,
            )
        except BaseException:
            # 边识别边译时缓存提前开了：识别挂了也得关，否则临时目录删不掉
            if cache:
                cache.close()
            raise
        _save_segments(seg_json, result, sig)
    res.timings["asr"] = time.monotonic() - t0
    res.segments_json = seg_json
    res.language = result.language or ("" if asr_lang == "auto" else asr_lang)
    vad = result.vad or {}
    if vad.get("enabled") and vad.get("duration"):
        ratio = float(vad.get("speech_ratio") or 0)
        log(f"VAD: {vad.get('regions', 0)} 段语音 / {vad.get('chunks', 0)} 个识别块，"
            f"语音占比 {ratio*100:.0f}%")
        if ratio < 0.03 and float(vad.get("duration") or 0) > 120:
            log("  ! 语音占比极低，可能是纯音乐/阈值偏高，检查 [asr] vad_threshold")

    # 4) 断句
    check_cancel()
    t0 = time.monotonic()
    if streamer is not None:
        cues = streamer.finish()          # 尾巴也定稿，已译过的译文会带回来
        log(f"断句: {len(result.segments)} 段 -> {len(cues)} 条字幕（边识别边断句）")
    else:
        cues = build_cues(result.segments, cfg.subtitle, res.language, log=log)
    if limit:
        cues = cues[:limit]
        for i, c in enumerate(cues, 1):
            c.idx = i
    if not cues:
        raise RuntimeError("识别结果为空，检查音轨或换 ASR 配置")
    res.cues = cues
    res.timings["segment"] = time.monotonic() - t0

    src_srt = rundir / "source.srt"
    # 只写原文：这个文件是"识别结果"，历史回看靠它取原文，混进译文会串行
    src_srt.write_text(render_srt(cues, original_only=True, wrap=cfg.subtitle.wrap),
                       encoding="utf-8")
    res.source_srt = src_srt
    log(f"原文: {src_srt}")
    if on_cues:
        on_cues(_cue_rows(cues))      # 原文一次到位，界面先显示"待翻译"

    # 5) 翻译（边识别边翻译过的话，这里只补尾巴：留着的两条、边界并句、漏译）
    streamed = streamer is not None
    if translate:
        check_cancel()
        cfg.translate.target_lang = target_lang or cfg.translate.target_lang
        # 翻译方向：配置里指定了源语言就用指定的，auto 则用识别结果
        prompt_src = (cfg.translate.source_lang or "auto").lower()
        if prompt_src in ("", "auto"):
            prompt_src = res.language or "auto"
        if engine is None:
            glossary = (load_glossary(cfg.resolve_path(cfg.glossary.path))
                        if cfg.glossary.path else {})
            cache = (TranslationCache(cfg.resolve_path(cfg.cache.path))
                     if cfg.cache.enabled else None)
            engine = TranslationEngine(cfg.translate, glossary=glossary, cache=cache,
                                       log=log)   # 批次失败/术语未落实都要进 run.log
            log(f"翻译方向: {prompt_src} -> {cfg.translate.target_lang}")
            t0 = time.monotonic()
        else:
            log(f"翻译方向: {prompt_src} -> {cfg.translate.target_lang}（识别时已边译 {tr_state['done']} 条）")
        try:
            res.stats = engine.translate_cues(
                cues, prompt_src,
                progress=_tr_progress(log, len(cues), emit_progress),
                on_batch=(lambda batch: on_rows(_cue_rows(batch))) if on_rows else None,
            )
        finally:
            if cache:
                cache.close()
                cache = None
        for early in tr_state["stats"]:
            res.stats = _merge_stats(early, res.stats)
        res.timings["translate"] = (time.monotonic() - tr_state["started"]) if streamed \
            else (time.monotonic() - t0)
        s = res.stats
        log(f"翻译: 新译 {s.translated} / 缓存 {s.cached} / 跳过 {s.skipped} / 失败 {s.failed}"
            f"   请求 {s.requests} 次   tokens {s.prompt_tokens}+{s.completion_tokens}"
            f"   {s.elapsed:.1f}s")
        if s.flags:
            log("需人工检查: " + ", ".join(f"{k}={v}" for k, v in s.flags.items()))

    # 6) 输出：默认跟视频一个目录（cfg.media.output_dir = auto）
    check_cancel()
    name = (f"{video.stem}.{cfg.translate.target_lang}.srt" if translate
            else f"{video.stem}.src.srt")
    if output:
        out_path = Path(output)
    else:
        out_path = output_dir_for(cfg, video) / name
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        _probe_writable(out_path.parent)
    except OSError as e:
        # 视频在只读盘/网盘/系统目录时别整个任务白跑，退到运行目录
        fallback = rundir / name
        log(f"警告: 无法写入 {out_path.parent}（{e}），改存到 {fallback}")
        out_path = fallback
    out_path.write_text(
        render_srt(
            cues,
            include_original=not translate,
            order="orig_first",
            wrap=cfg.subtitle.wrap,
            use_translation_only=False,
        ),
        encoding="utf-8",
    )
    res.output = out_path
    emit_progress("done", 1, 1)
    log(f"字幕: {len(cues)} 条  (音轨 {res.timings.get('audio', 0):.1f}s / "
        f"识别 {res.timings.get('asr', 0):.1f}s / 断句 {res.timings.get('segment', 0):.1f}s / "
        f"翻译 {res.timings.get('translate', 0):.1f}s"
        + ("  识别与翻译并行" if streamed else "") + ")")
    return res


def _merge_stats(a: Stats, b: Stats) -> Stats:
    """两段翻译的统计相加（边识别边译时，一批批攒下来的那些）。"""
    return Stats(
        total=a.total + b.total,
        translated=a.translated + b.translated,
        cached=a.cached + b.cached,
        skipped=a.skipped + b.skipped,
        failed=a.failed + b.failed,
        requests=a.requests + b.requests,
        prompt_tokens=a.prompt_tokens + b.prompt_tokens,
        completion_tokens=a.completion_tokens + b.completion_tokens,
        elapsed=a.elapsed + b.elapsed,
        flags={**a.flags, **{k: a.flags.get(k, 0) + v for k, v in b.flags.items()}},
    )


def _write_meta(rundir: Path, data: dict) -> None:
    """运行目录里的 meta.json：历史菜单靠它认出视频、成品字幕和状态。"""
    try:
        (rundir / "meta.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass          # 写不了索引不影响主流程，回看时还能从 source.srt 兜底


def _meta_common(cfg: AppConfig, video: Path, rundir: Path, started_at: float) -> dict:
    src = rundir / "source.srt"
    return {
        "video": str(Path(video).resolve()),
        "source": str(src) if src.exists() else "",
        "output": "",
        "language": _meta_language(rundir),
        "target_lang": cfg.translate.target_lang,
        "translate": False,
        "cues": _srt_count(src),
        "started": datetime.fromtimestamp(started_at).isoformat(timespec="seconds"),
        "interrupted": False,
    }


def _meta_language(rundir: Path) -> str:
    path = rundir / "segments.json"
    try:
        return str(json.loads(path.read_text(encoding="utf-8")).get("language") or "")
    except (OSError, json.JSONDecodeError):
        return ""


def _srt_count(path: Path) -> int:
    try:
        return len(re.findall(r"-->", path.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return 0


def _probe_writable(folder: Path) -> None:
    """真写一个临时文件确认目录可写（只看 os.access 在网盘/只读挂载上会骗人）。"""
    probe_file = folder / f".vt-write-test-{time.time_ns()}"
    probe_file.write_bytes(b"")
    probe_file.unlink(missing_ok=True)


def _build_asr(cfg: AppConfig, workdir: Path, log):
    from .asr import SubprocessAsr

    runner = SubprocessAsr(cfg.asr, cfg.root, log=log)
    runner.verify()
    return runner


def _asr_progress(log, total: float, emit=None):
    state = {"pct": -1}

    def cb(done: float, duration: float, elapsed: float) -> None:
        duration = duration or total
        if duration <= 0:
            return
        if emit:
            emit("asr", done, duration)
        pct = int(done * 100 / duration)
        if pct >= state["pct"] + 5 or pct >= 100:
            state["pct"] = pct
            speed = (done / elapsed) if elapsed > 0 else 0
            log(f"  识别 {pct}%  ({done/60:.1f}/{duration/60:.1f} 分钟, {speed:.1f}x)")

    return cb


def _tr_progress(log, total: int, emit=None):
    state = {"pct": -1}

    def cb(done: int, _total: int) -> None:
        if emit:
            emit("translate", done, total)
        pct = int(done * 100 / max(1, total))
        if pct >= state["pct"] + 10 or pct >= 100:
            state["pct"] = pct
            log(f"  翻译 {done}/{total} ({pct}%)")

    return cb
