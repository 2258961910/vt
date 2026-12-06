"""命令行入口：探测端点、试翻译、批量字幕翻译。"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .cache import TranslationCache
from .client import ApiError, OpenAICompatClient
from .config import PROVIDER_PRESETS, AppConfig, load_config
from .cues import parse_srt, render_srt
from .translator import TranslationEngine, load_glossary


def _safe_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _read_text(path: Path) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def cmd_ping(cfg: AppConfig, args) -> int:
    targets: list[tuple[str, str]] = []
    try:
        targets.append((cfg.translate.provider or "custom", cfg.translate.base_url()))
    except ValueError as e:
        print(f"配置错误: {e}")
        return 2
    if args.probe_all:
        for name, base in PROVIDER_PRESETS.items():
            if base and (name, base) not in targets:
                targets.append((name, base))

    print("=== 本地/远程端点探测 ===")
    online: list[tuple[str, str, list[str]]] = []
    for name, base in targets:
        client = OpenAICompatClient(base, cfg.translate.api_key or "not-needed",
                                    timeout=3, proxy=cfg.translate.proxy, retries=0)
        t0 = time.monotonic()
        try:
            models = client.list_models(timeout=3)
            ms = (time.monotonic() - t0) * 1000
            print(f"[OK]   {name:<10} {base}  ({ms:.0f} ms)")
            for m in models:
                mark = "  <- 当前配置" if m == cfg.translate.model else ""
                print(f"         - {m}{mark}")
            online.append((name, base, models))
        except ApiError as e:
            print(f"[--]   {name:<10} {base}  不可用 ({str(e)[:60]})")

    if not online:
        print("\n没有任何端点在线。先启动 LM Studio / Ollama / llama-server 再试。")
        return 1

    base = cfg.translate.base_url()
    match = [m for (_n, b, ms) in online if b.rstrip("/") == base.rstrip("/") for m in ms]
    if not cfg.translate.model:
        print("\n配置里 model 为空。上面列出的模型 id 填一个进 config.toml。")
        return 2
    if match and cfg.translate.model not in match:
        print(f"\n警告: 配置的 model='{cfg.translate.model}' 不在该端点的模型列表里。")
        print(f"      可用: {', '.join(match[:10])}")

    print(f"\n=== 试译（model={cfg.translate.model} -> {cfg.translate.target_lang}） ===")
    engine = TranslationEngine(cfg.translate, log=lambda m: None)
    sample = args.text or "I never thought I'd see this place again."
    t0 = time.monotonic()
    try:
        result = engine._chat(
            [
                {"role": "system", "content": engine.build_system_prompt("en", [], 0, [sample])},
                {"role": "user", "content": f"[[1]]|24|{sample}"},
            ],
            cfg.translate.temperature,
        )
    except ApiError as e:
        print(f"调用失败: {e}")
        return 1
    ms = (time.monotonic() - t0) * 1000
    print(f"原文: {sample}")
    print(f"输出: {result.content.strip()[:400] or '（空回复）'}")
    print(f"耗时: {ms:.0f} ms    tokens: {result.prompt_tokens}+{result.completion_tokens}")
    if not result.content.strip():
        print("空回复说明模型把预算花在思考上了，试试 config.toml 里 thinking_style 换一个值。")
        return 1
    return 0


def cmd_translate(cfg: AppConfig, args) -> int:
    src_path = Path(args.input)
    if not src_path.exists():
        print(f"找不到文件: {src_path}")
        return 2
    cues = parse_srt(_read_text(src_path))
    if not cues:
        print("没有解析到任何字幕条目，检查一下 SRT 格式。")
        return 2
    if args.limit:
        cues = cues[: args.limit]

    cfg.translate.target_lang = args.to or cfg.translate.target_lang
    if args.model:
        cfg.translate.model = args.model
    if args.batch_size:
        cfg.translate.batch_size = args.batch_size
    if args.context is not None:
        cfg.translate.context_pairs = args.context
    if args.thinking:
        cfg.translate.thinking_style = args.thinking
    if args.source:
        cfg.translate.source_lang = args.source

    glossary = load_glossary(args.glossary or cfg.glossary.path) if (args.glossary or cfg.glossary.path) else {}
    cache = None
    if not args.no_cache and cfg.cache.enabled:
        cache = TranslationCache(cfg.resolve_path(cfg.cache.path), enabled=True)

    engine = TranslationEngine(cfg.translate, glossary=glossary, cache=cache,
                               log=lambda m: print(m, flush=True))

    print(f"文件: {src_path.name}   条目: {len(cues)}   模型: {cfg.translate.model}")
    print(f"目标语言: {cfg.translate.target_lang}   打包: {cfg.translate.batch_size} 条/请求   上下文: {cfg.translate.context_pairs} 条")
    if glossary:
        print(f"术语表: {len(glossary)} 条")

    if args.dry_run:
        for pos in range(0, min(len(cues), cfg.translate.batch_size * 2), cfg.translate.batch_size):
            batch = cues[pos:pos + cfg.translate.batch_size]
            from .cues import compute_cap

            items = [
                (i, compute_cap(c, cfg.translate.cps(), cfg.translate.max_line_chars), c.text)
                for i, c in enumerate(batch, 1)
            ]
            print("\n--- system ---")
            print(engine.build_system_prompt(cfg.translate.source_lang, cues, pos, [t for _i, _c, t in items]))
            print("--- user ---")
            print(engine.build_user_prompt(items))
        return 0

    last_pct = [-1]

    def progress(done: int, total: int) -> None:
        pct = int(done * 100 / total) if total else 100
        if pct != last_pct[0]:
            last_pct[0] = pct
            print(f"  翻译进度 {done}/{total} ({pct}%)", flush=True)

    stats = engine.translate_cues(cues, cfg.translate.source_lang or "auto", progress=progress)

    out_path = Path(args.output) if args.output else src_path.with_name(
        f"{src_path.stem}.{cfg.translate.target_lang}{src_path.suffix}"
    )
    content = render_srt(
        cues,
        include_original=not args.translation_only,
        order=args.order,
        wrap=args.wrap,
        use_translation_only=args.translation_only,
    )
    out_path.write_text(content, encoding="utf-8")
    if cache:
        cache.close()

    print("\n=== 完成 ===")
    print(f"输出: {out_path}")
    print(f"新译 {stats.translated} / 命中缓存 {stats.cached} / 跳过 {stats.skipped} / 失败 {stats.failed}")
    print(f"请求 {stats.requests} 次   tokens {stats.prompt_tokens}+{stats.completion_tokens}"
          f"   耗时 {stats.elapsed:.1f}s")
    if stats.flags:
        print(f"需人工检查: {', '.join(f'{k}={v}' for k, v in stats.flags.items())}")
        bad = [c for c in cues if c.flags][:12]
        for c in bad:
            print(f"  #{c.idx} [{'/'.join(c.flags)}] {c.text[:40]} -> {c.translation[:40]}")
    return 0


def cmd_run(cfg: AppConfig, args) -> int:
    from .pipeline import run as run_pipeline

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"找不到文件: {input_path}")
        return 2
    if args.to:
        cfg.translate.target_lang = args.to
    if args.model:
        cfg.translate.model = args.model
    if args.asr_model:
        cfg.asr.model = args.asr_model
    if args.asr_python:
        cfg.asr.python = args.asr_python
    if args.batch_size:
        cfg.translate.batch_size = args.batch_size
    if args.no_word_ts:
        cfg.asr.word_timestamps = False
    if args.no_vad:
        cfg.asr.vad = False
    if args.vad_threshold is not None:
        cfg.asr.vad_threshold = args.vad_threshold
    if args.glossary:
        cfg.glossary.path = args.glossary
    if args.from_prompt:
        cfg.translate.source_lang = args.from_prompt

    print(f"=== {input_path.name} -> {cfg.translate.target_lang} ===")
    started = time.monotonic()
    try:
        res = run_pipeline(
            cfg, input_path,
            output=Path(args.output) if args.output else None,
            source_lang=args.source,
            target_lang=cfg.translate.target_lang,
            force=args.force,
            translate=not args.no_translate,
            limit=args.limit,
            reuse_asr=args.reuse_asr,
            log=lambda m: print(m, flush=True),
        )
    except Exception as e:
        print(f"\n失败: {e}")
        return 1

    total = time.monotonic() - started
    print("\n=== 完成 ===")
    print(f"输出: {res.output}")
    print(f"原文: {res.source_srt}")
    print(f"运行目录: {res.workdir}")
    print(f"任务目录: {res.taskdir}")
    print(f"字幕条数: {len(res.cues)}   识别语言: {res.language or '?'}")
    if res.stats:
        s = res.stats
        print(f"翻译: 新译 {s.translated} / 缓存 {s.cached} / 跳过 {s.skipped} / 失败 {s.failed}")
        print(f"请求 {s.requests} 次   tokens {s.prompt_tokens}+{s.completion_tokens}")
        if s.flags:
            print(f"需人工检查: {', '.join(f'{k}={v}' for k, v in s.flags.items())}")
    t = res.timings
    print(f"分段耗时: 音轨 {t.get('audio', 0):.1f}s / 识别 {t.get('asr', 0):.1f}s / "
          f"断句 {t.get('segment', 0):.1f}s / 翻译 {t.get('translate', 0):.1f}s / 合计 {total:.1f}s")
    if res.info and res.info.duration > 0:
        print(f"实时倍率: {res.info.duration / total:.1f}x")
    return 0


def _runs_of(taskdir: Path) -> list[Path]:
    """任务目录下的运行目录，按时间从新到旧。老布局（run.log 直接在任务目录）也算一次。"""
    runs = [d for d in taskdir.iterdir() if d.is_dir() and d.name.startswith("run-")]
    runs.sort(key=lambda d: d.name, reverse=True)
    if not runs and (taskdir / "run.log").exists():
        runs = [taskdir]
    return runs


def cmd_log(cfg: AppConfig, args) -> int:
    """查看任务日志：默认看最新一次运行（.work/<片名>/run-20261205-150213/run.log）。"""
    media = Path(args.input)
    root = cfg.resolve_path(cfg.media.workdir)
    taskdir = root / (args.name or media.stem)
    if not taskdir.is_dir() and not args.name:
        # 只给了残缺名字：按包含关系找最近的
        cands = [d for d in root.iterdir() if d.is_dir() and media.stem[:6] in d.name] if root.is_dir() else []
        if len(cands) == 1:
            taskdir = cands[0]
        elif cands:
            print("匹配到多个任务目录，请指定完整名字：")
            for d in cands[:10]:
                print("  -", d.name)
            return 2

    if not taskdir.is_dir():
        print(f"没有这个任务目录: {taskdir}")
        return 2

    runs = _runs_of(taskdir)
    if args.list:
        print(f"任务: {taskdir.name}   共 {len(runs)} 次运行")
        for d in runs:
            log = d / "run.log"
            size = f"{log.stat().st_size/1024:.1f} KB" if log.exists() else "无日志"
            seg = "有 segments.json" if (d / "segments.json").exists() else ""
            print(f"  {d.name:<28} {size:<12} {seg}")
        return 0

    if args.run:
        hits = [d for d in runs if args.run in d.name]
        if not hits:
            print(f"找不到运行目录: {args.run}（用 --list 看看有哪些）")
            return 2
        run_dir = hits[0]
    else:
        if not runs:
            print(f"该任务还没有运行记录: {taskdir}")
            return 2
        run_dir = runs[0]

    path = run_dir / "run.log"
    if not path.exists():
        print(f"这次运行没有日志: {path}")
        print("目录下的文件:")
        for f in sorted(run_dir.iterdir()):
            print(f"  {f.name}  {f.stat().st_size/1024:.1f} KB")
        return 2

    if len(runs) > 1:
        print(f"# 任务 {taskdir.name} · 运行 {run_dir.name}"
              f"（共 {len(runs)} 次，--list 可看全部）")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if args.tail:
        lines = lines[-args.tail:]
    print("\n".join(lines))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vt", description="视频字幕翻译（调用本地/远程 OpenAI 兼容接口）")
    p.add_argument("-c", "--config", default=None, help="配置文件，默认 ./config.toml")
    sub = p.add_subparsers(dest="cmd", required=True)

    pp = sub.add_parser("ping", help="探测端点、列出模型、试译一句")
    pp.add_argument("--probe-all", action="store_true", help="同时探测 1234/11434/8080/8000 全部预设")
    pp.add_argument("--text", default="", help="自定义试译句子")
    pp.set_defaults(func=cmd_ping)

    pt = sub.add_parser("translate", help="把 SRT 翻译成双语 SRT")
    pt.add_argument("input", help="输入的 .srt")
    pt.add_argument("-o", "--output", default=None, help="输出路径")
    pt.add_argument("--to", default=None, help="目标语言，如 zh / en / ja")
    pt.add_argument("--from", dest="source", default=None,
                    help="源语言代码，如 ja / en；默认用配置里的 source_lang")
    pt.add_argument("--model", default=None, help="临时覆盖模型 id")
    pt.add_argument("--batch-size", type=int, default=None)
    pt.add_argument("--context", type=int, default=None, help="带上文条数")
    pt.add_argument("--thinking", default=None, help="thinking_style: auto/off/qwen/deepseek/vllm/openai")
    pt.add_argument("--glossary", default=None, help="术语表路径")
    pt.add_argument("--wrap", type=int, default=0, help="译文软换行宽度，0=不换行")
    pt.add_argument("--order", choices=["orig_first", "trans_first"], default="orig_first")
    pt.add_argument("--translation-only", action="store_true", help="只输出译文，不要原文")
    pt.add_argument("--no-cache", action="store_true")
    pt.add_argument("--limit", type=int, default=0, help="只处理前 N 条（试跑用）")
    pt.add_argument("--dry-run", action="store_true", help="只打印 prompt，不请求")
    pt.set_defaults(func=cmd_translate)

    pr = sub.add_parser("run", help="视频/音频 -> 双语字幕（识别+断句+翻译全流程）")
    pr.add_argument("input", help="视频或音频文件")
    pr.add_argument("-o", "--output", default=None, help="输出 SRT 路径")
    pr.add_argument("--to", default=None, help="目标语言，如 zh")
    pr.add_argument("--from", dest="source", default="auto", help="源语言，默认 auto 自动检测")
    pr.add_argument("--model", default=None, help="翻译模型 id")
    pr.add_argument("--asr-model", default=None, help="识别模型，如 large-v3 / medium")
    pr.add_argument("--asr-python", default=None, help="装了 faster-whisper 的解释器路径")
    pr.add_argument("--batch-size", type=int, default=None)
    pr.add_argument("--limit", type=int, default=0, help="只处理前 N 条字幕（试跑）")
    pr.add_argument("--no-vad", action="store_true", help="关闭 VAD 预扫（对照实验用）")
    pr.add_argument("--vad-threshold", type=float, default=None,
                    help="VAD 人声阈值，BGM 重可提到 0.6")
    pr.add_argument("--no-word-ts", action="store_true", help="关闭词级时间戳（更快，断句略粗）")
    pr.add_argument("--glossary", default=None, help="术语表路径（角色名/专名一致性）")
    pr.add_argument("--no-translate", action="store_true", help="只做识别+断句，输出原文字幕")
    pr.add_argument("--reuse-asr", action="store_true",
                    help="复用上一次参数相同的识别结果（默认每次都重新识别）")
    pr.add_argument("--from-prompt", default=None, metavar="LANG",
                    help="提示词里使用的源语言，如 ja；默认 auto = 用识别结果")
    pr.add_argument("--force", action="store_true", help="忽略中间产物，全部重跑")
    pr.set_defaults(func=cmd_run)

    pl = sub.add_parser("log", help="查看某个任务的历史运行日志")
    pl.add_argument("input", help="视频/音频文件路径，或任务目录名")
    pl.add_argument("--name", default=None, help="直接给 .work 下的任务目录名")
    pl.add_argument("--tail", type=int, default=0, help="只看最后 N 行")
    pl.add_argument("--run", default=None, help="指定某次运行的目录名，默认最新一次")
    pl.add_argument("--list", action="store_true", help="列出这个任务的历次运行")
    pl.set_defaults(func=cmd_log)
    return p


def main(argv: list[str] | None = None) -> int:
    _safe_stdout()
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    return args.func(cfg, args)
