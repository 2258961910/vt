"""历史记录：把每次运行的产物变成"点一下就能看"的一行。

程序关掉之后，识别/翻译结果只是躺在 `工作目录/<片名>/run-*/` 里，
想再看一眼就得重新导入视频、重跑一遍。这里只做两件事：
把运行目录读成记录，把记录读回成字幕。

不另建索引文件 —— 目录本身就是索引，删掉目录记录就没了，
不会出现"列表里有、文件已不在"的假记录。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .config import AppConfig
from .cues import Cue, normalize_space

META = "meta.json"
SRT_TIME = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*"
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")
# 旧的运行目录没有 meta.json，只能从 run.log 的头尾把视频和成品捞回来
_LOG_PREFIX = r"^(?:\[[^\]]*\]\s*)?"
LOG_TASK = re.compile(_LOG_PREFIX + r"任务:\s*(.+?)\s{2,}(.+?)\s*$")
LOG_DONE = re.compile(_LOG_PREFIX + r"完成:\s*(.+?)\s*$")


@dataclass
class RunRecord:
    """一次运行留下的可回看记录。"""

    rundir: Path
    taskdir: Path
    when: float                       # 排序用的时间戳
    title: str
    video: Path | None = None
    source: Path | None = None        # source.srt：断句后的原文
    output: Path | None = None        # 成品字幕（含译文时才有意义）
    language: str = ""
    target_lang: str = "zh"
    cues: int = 0
    translated: bool = False
    interrupted: bool = False         # 取消/失败，原文可能已写出
    duration: float = 0.0             # 媒体时长（秒）
    note: str = ""

    @property
    def time_text(self) -> str:
        try:
            return datetime.fromtimestamp(self.when).strftime("%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            return ""

    @property
    def full_time_text(self) -> str:
        try:
            return datetime.fromtimestamp(self.when).strftime("%Y-%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            return ""

    @property
    def state_text(self) -> str:
        if self.output is not None and self.translated:
            return "已翻译"
        if self.interrupted:
            return "中断"
        return "仅原文"

    @property
    def video_ok(self) -> bool:
        return bool(self.video and self.video.exists())

    @property
    def available(self) -> bool:
        return bool(self.source and self.source.exists())

    @property
    def label(self) -> str:
        """菜单里一行能放下：时间 + 片名 + 条数/状态。"""
        bits = [self.time_text, self.title, f"{self.cues} 条"]
        if self.state_text != "已翻译":
            bits.append(self.state_text)
        return "  ".join(b for b in bits if b)


@dataclass
class Restored:
    """回看需要的东西：字幕（原文+译文）、能播放的视频、来源。"""

    record: RunRecord
    cues: list[Cue] = field(default_factory=list)
    video: Path | None = None
    language: str = ""
    output: Path | None = None

    @property
    def translated(self) -> bool:
        return any(c.translation for c in self.cues)


# ---------------------------------------------------------------- 读取

def read_srt(path: Path) -> list[tuple[float, float, list[str]]]:
    """按块读 SRT，保留正文的每一行（双语字幕要拆开，不能拼成一句）。"""
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = []
    for chunk in re.split(r"\n\s*\n", raw.strip()):
        lines = chunk.split("\n")
        pos = -1
        m = None
        for i, line in enumerate(lines):
            m = SRT_TIME.search(line)
            if m:
                pos = i
                break
        if not m or pos < 0:
            continue
        a, b = _seconds(m, 1), _seconds(m, 5)
        body = [ln.strip() for ln in lines[pos + 1:] if ln.strip()]
        if body:
            blocks.append((a, b, body))
    return blocks


def _seconds(m: re.Match, at: int) -> float:
    h, mi, s = (int(m.group(at)), int(m.group(at + 1)), int(m.group(at + 2)))
    frac = int((m.group(at + 3) or "0").ljust(3, "0")[:3])
    return h * 3600 + mi * 60 + s + frac / 1000


def list_runs(cfg: AppConfig, limit: int = 60) -> list[RunRecord]:
    """扫描工作目录，最近的排前面。"""
    root = cfg.resolve_path(cfg.media.workdir)
    if not root.exists():
        return []
    recs: list[RunRecord] = []
    try:
        tasks = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return []
    for taskdir in tasks:
        runs = [d for d in _safe_iter(taskdir)
                if d.is_dir() and d.name.startswith("run-")]
        if not runs:
            # 老布局：结果直接放在任务目录里
            rec = _record(taskdir, taskdir)
            if rec:
                recs.append(rec)
            continue
        for rundir in runs:
            rec = _record(taskdir, rundir)
            if rec:
                recs.append(rec)
    recs.sort(key=lambda r: r.when, reverse=True)
    return recs[:limit]


def _safe_iter(path: Path):
    try:
        return list(path.iterdir())
    except OSError:
        return []


def _record(taskdir: Path, rundir: Path) -> RunRecord | None:
    meta = _read_meta(rundir / META)
    source = rundir / "source.srt"
    log = _read_log(rundir / "run.log")
    if not source.exists():
        source = None
    if meta is None and source is None and not log:
        return None

    video = Path(meta["video"]) if meta and meta.get("video") else None
    if video is None and log.get("video"):
        video = log["video"]
    title = video.stem if video else taskdir.name
    when = _meta_time(meta) or _mtime(rundir) or _mtime(taskdir)
    language = str((meta or {}).get("language") or "") or _seg_language(rundir)
    target = str((meta or {}).get("target_lang") or "zh")

    output = _find_output(meta, rundir, taskdir, video, target, log.get("output"))
    # 没有 meta 的旧记录只能看文件名：.src.srt 是"只识别"的产物
    src_only = bool(output and output.name.endswith(".src.srt"))
    translated = bool(output) and not src_only and bool((meta or {}).get("translate", True))
    n = int((meta or {}).get("cues") or 0)
    if not n and source is not None:
        n = len(read_srt(source))

    return RunRecord(
        rundir=rundir, taskdir=taskdir, when=when, title=title, video=video,
        source=source, output=output, language=language, target_lang=target,
        cues=n, translated=translated,
        interrupted=bool((meta or {}).get("interrupted")),
        duration=float((meta or {}).get("duration") or 0),
        note=str((meta or {}).get("note") or ""),
    )


def _read_log(path: Path) -> dict:
    """从 run.log 捞视频路径和成品路径（只认开头/结尾那两种行）。"""
    info: dict = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return info
    for line in lines[:40]:
        m = LOG_TASK.match(line)
        if m:
            name, folder = m.group(1), m.group(2)
            info["video"] = Path(folder) / name
            break
    for line in reversed(lines[-200:]):
        m = LOG_DONE.match(line)
        if m:
            info["output"] = Path(m.group(1))
            break
    return info


def _seg_language(rundir: Path) -> str:
    """老记录没写 meta：识别语言从 segments.json 里拿。"""
    try:
        data = json.loads((rundir / "segments.json").read_text(encoding="utf-8"))
        return str(data.get("language") or "")
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return ""


def _read_meta(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def _meta_time(meta: dict | None) -> float:
    if not meta:
        return 0.0
    raw = str(meta.get("finished") or meta.get("started") or "")
    if not raw:
        return 0.0
    try:
        return datetime.fromisoformat(raw).timestamp()
    except ValueError:
        return 0.0


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _find_output(meta, rundir: Path, taskdir: Path, video: Path | None,
                 target: str, hint: Path | None = None) -> Path | None:
    """成品字幕在哪：先看 meta，再看 run.log，最后按命名在几个目录里找。"""
    for cand in ((Path(str(meta["output"])) if meta and meta.get("output") else None),
                 hint):
        if cand and cand.exists():
            return cand
    stem = video.stem if video else taskdir.name
    names = [f"{stem}.{target}.srt", f"{stem}.src.srt"]
    for folder in (rundir, taskdir, video.parent if video else None):
        if not folder:
            continue
        for name in names:
            cand = folder / name
            if cand.exists() and cand != (rundir / "source.srt"):
                return cand
    return None


# ---------------------------------------------------------------- 恢复

def load_run(record: RunRecord) -> Restored:
    """把一条记录读回字幕。原文来自 source.srt，译文按序号从成品字幕贴回来。"""
    if not record.available:
        raise FileNotFoundError("这条记录没有 source.srt，无法回看")
    blocks = read_srt(record.source)
    out_blocks = read_srt(record.output) if record.output and record.output.exists() else []
    same = len(out_blocks) == len(blocks)
    cues = [Cue(idx=i, start=a, end=b,
                text=_source_text(lines, out_blocks[i - 1][2] if same else []))
            for i, (a, b, lines) in enumerate(blocks, 1)]

    if out_blocks:
        _attach_translations(cues, out_blocks)

    return Restored(record=record, cues=cues,
                    video=record.video if record.video_ok else None,
                    language=record.language, output=record.output)


def _source_text(lines: list[str], out_lines: list[str]) -> str:
    """旧版本的 source.srt 是双语的（原文 + 当时已译好的译文），这里把尾巴切掉。

    新版本只写原文，lines 就是纯原文，走最后一条分支。
    """
    joined = normalize_space(" ".join(lines))
    out_text = normalize_space(" ".join(out_lines)).strip()
    if out_text and len(joined) > len(out_text) and joined.endswith(out_text):
        head = joined[: len(joined) - len(out_text)].strip()
        if head:
            return head
    return joined


def _attach_translations(cues: list[Cue], out_blocks) -> None:
    if not out_blocks or not cues:
        return
    same_count = len(out_blocks) == len(cues)
    for i, (start, _end, lines) in enumerate(out_blocks):
        cue = cues[i] if same_count else _nearest(cues, start)
        if cue is None:
            continue
        text = _translation_text(lines, cue)
        if text:
            cue.translation = text


def _nearest(cues: list[Cue], start: float) -> Cue | None:
    """条数对不上（中途取消、被截断）时按时间就近配对。"""
    best, dist = None, 0.35
    for c in cues:
        d = abs(c.start - start)
        if d <= dist:
            best, dist = c, d
    return best


def _translation_text(lines: list[str], cue: Cue | None) -> str:
    """成品字幕可能是双语的：第一行等于原文时，译文在后面。"""
    body = [ln for ln in lines if ln.strip()]
    if len(body) >= 2 and cue is not None:
        first = normalize_space(body[0])
        if first and _same_text(first, cue.text):
            return normalize_space(" ".join(body[1:]))
    return normalize_space(" ".join(body))


def _same_text(a: str, b: str) -> bool:
    a, b = _compact(a), _compact(b)
    return bool(a) and (a == b or a.startswith(b) or b.startswith(a))


def _compact(s: str) -> str:
    return re.sub(r"\s+", "", s or "")
