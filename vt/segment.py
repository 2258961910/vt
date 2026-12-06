"""二次断句：把 ASR 的长段落切成可用的字幕条目。

字幕不是"文字转录"而是"时间轴约束下的文字"，这一层决定了成品能不能看：
  * 单条不超过 max_duration 秒（长了对不上口型，也读不完）
  * 单条不超过两行的字符预算（中文按字算，拉丁按 42 字符/行）
  * 尽量在标点处断，其次在词边界断，实在不行才硬切
  * 有词级时间戳时按真实词边界对齐；没有就按字数比例分摊
  * 碎片合并、相邻重复去掉、轻微重叠裁掉
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .config import SubtitleConfig
from .cues import Cue, RawSegment, Word, normalize_space

STRONG_PUNCT = "。！？!?…"
WEAK_PUNCT = "，、；：,;:—"

# 日文断行的禁则处理：这些字符不能出现在行首（换行后紧跟它们就是断错词）。
# whisper 的日文词级时间戳是逐字的（'タ' 'イ' 'ム' 'リ' 'ー'），按"词边界"切
# 会把 タイムリーパー 切成 "…タイムリーパ / ーだと思ってる"，所以必须挡一层。
NO_LINE_START = set(
    "、。，．,.;:：；！？!?…‥"            # 标点
    "ー〜～‐-―"                          # 长音符、连接号
    "ぁぃぅぇぉっゃゅょゎゕゖ"              # 小写假名
    "ァィゥェォッャュョヮヵヶヷヸヹヺ"
    "々ゝゞヽヾ゛゜"                       # 叠字、浊点
    "）］｝〉》」』】〕〗〙〛”’"              # 收尾符号
)
NO_LINE_END = set("（［｛〈《「『【〔〖〘〚“‘")   # 开引号不能挂在行尾


def _can_start(token: str) -> bool:
    """这个 token 能不能当作新一行的开头。"""
    t = token.lstrip()
    return bool(t) and t[0] not in NO_LINE_START


def _can_end(token: str) -> bool:
    """这个 token 能不能当作一行的结尾。"""
    t = token.rstrip()
    return bool(t) and t[-1] not in NO_LINE_END


def _is_katakana(ch: str) -> bool:
    return bool(ch) and "\u30a0" <= ch <= "\u30ff"


def _can_break(prev: str, token: str) -> bool:
    """能否在 prev 之后、token 之前断行。日文按字给 token，规则要更严。"""
    if not token:
        return True
    if not _can_start(token) or not _can_end(prev):
        return False
    # 连续片假名多是外来语或人名（タイムリーパー、マイキー），从中间劈开就读不通
    if prev and token.lstrip() and _is_katakana(prev[-1]) and _is_katakana(token.lstrip()[0]):
        return False
    return True


def _adjust_cut(text: str, cut: int) -> int:
    """把切点挪到合法位置：行首不落在禁则字符上，行尾不挂开引号。"""
    n = len(text)
    cut = max(1, min(cut, n - 1))
    for _ in range(4):
        if cut < n and text[cut] in NO_LINE_START:
            cut += 1
            continue
        if text[cut - 1] in NO_LINE_END:
            cut += 1
            continue
        break
    return min(max(1, cut), n - 1)

HALLUCINATION_PATTERNS = [
    r"^(?:字幕由|字幕提供|本字幕|字幕组|翻译[:：]|校对[:：]|时间轴[:：])",
    r"(?:请不吝点赞|不吝点赞|訂閱|订阅频道|点赞订阅|打赏支持)",
    r"(?:thanks?\s+for\s+watching|please\s+subscribe|amara\.org|subtitles?\s+by)",
    r"^[\s\.\-–—·]*$",
]
HALLU_RE = [re.compile(p, re.I) for p in HALLUCINATION_PATTERNS]


def is_cjk(text: str) -> bool:
    return bool(re.search(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", text))


def char_budget(text: str, max_line_chars: int) -> int:
    """两行的字符预算：CJK 按字（18x2），拉丁按 42x2。"""
    return max_line_chars * 2 if is_cjk(text) else int(max_line_chars * 2 * 2.33)


def _len(text: str) -> int:
    return len(normalize_space(text))


def _join(parts: list[str], cjk: bool) -> str:
    return ("" if cjk else " ").join(p for p in parts if p)


def _is_word_continuation(prev: Word, w: Word) -> bool:
    """whisper 的逐字时间戳常把一个英文词劈成两截：L(135.248) + oud(135.408)。

    判据只管这种"鹰架"：前一段是单个拉丁字母、后一段小写开头、时间几乎相接。
    正常英文句子里 "I love you" 的 I 也满足前两条，但词间会留出说话间隙，
    所以时间戳这一条能把两者分开。
    """
    p = (prev.text or "").strip()
    t = (w.text or "").strip()
    if len(p) != 1 or not (p.isascii() and p.isalpha()):
        return False
    if not t or not t[0].islower() or not t[0].isascii():
        return False
    return (w.start - prev.end) <= 0.05


def _join_words(words: list[Word], cjk: bool) -> str:
    """词级拼接：CJK 不加空格，标点前不加空格，被劈开的英文词补回去。"""
    out = ""
    prev: Word | None = None
    for w in words:
        t = (w.text or "").strip()
        if not t:
            continue
        if not out:
            out = t
        elif cjk or t[0] in (STRONG_PUNCT + WEAK_PUNCT):
            out += t
        elif prev is not None and _is_word_continuation(prev, w):
            out += t
        else:
            out += " " + t
        prev = w
    return out


def _join_tokens(tokens: list[str], cjk: bool) -> str:
    """纯字符串版本（没有时间戳可用时的兜底）。"""
    out = ""
    for raw in tokens:
        t = raw.strip()
        if not t:
            continue
        if not out:
            out = t
        elif cjk or t[0] in (STRONG_PUNCT + WEAK_PUNCT):
            out += t
        else:
            out += " " + t
    return out


def _split_pieces(text: str) -> list[str]:
    """按标点切成小片，标点留在片尾。"""
    pieces: list[str] = []
    buf = ""
    for ch in text:
        buf += ch
        if ch in STRONG_PUNCT or ch in WEAK_PUNCT:
            if buf.strip():
                pieces.append(buf.strip())
            buf = ""
    if buf.strip():
        pieces.append(buf.strip())
    return pieces


def _hard_split(text: str, budget: int) -> list[str]:
    """没有标点可用时的硬切：拉丁优先在空格处断。"""
    if _len(text) <= budget:
        return [text]
    out: list[str] = []
    rest = text
    while _len(rest) > budget:
        window = rest[: budget + 8]
        cut = -1
        for ch in reversed(window):
            if ch in STRONG_PUNCT or ch in WEAK_PUNCT or ch == " ":
                cut = window.rindex(ch)
                break
        if cut <= budget * 0.4:
            cut = budget
        cut = _adjust_cut(rest, cut)
        out.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        out.append(rest)
    return out


def _split_two(text: str) -> list[str]:
    """把一段文本在靠近中点的地方切成两半。"""
    n = _len(text)
    if n < 4:
        return [text]
    mid = _adjust_cut(text, n // 2)
    for offset in range(0, 10):
        for pos in (mid - offset, mid + offset):
            if 0 < pos < n and text[pos - 1] in (STRONG_PUNCT + WEAK_PUNCT + " "):
                return [text[:pos].strip(), text[pos:].strip()]
    return [text[:mid].strip(), text[mid:].strip()]


def _split_into(text: str, parts: int, budget: int) -> list[str]:
    """把一段文本切成至少 parts 片，优先在标点处断。"""
    if parts <= 1:
        return _hard_split(text, budget)
    target = max(1, math.ceil(_len(text) / parts))
    chunks: list[str] = []
    cur = ""
    for p in _split_pieces(text):
        cand = _join([cur, p], is_cjk(text))
        if cur and _len(cand) > target and len(chunks) < parts - 1:
            chunks.append(cur)
            cur = p
        else:
            cur = cand
    if cur:
        chunks.append(cur)
    # 片数不够就继续对最长的片二分
    while len(chunks) < parts:
        idx = max(range(len(chunks)), key=lambda i: _len(chunks[i]))
        head, tail = _split_two(chunks[idx])
        if not tail:
            break
        chunks[idx:idx + 1] = [head, tail]
    final: list[str] = []
    for c in chunks:
        final.extend(_hard_split(c, budget))
    return final


# ---------------------------------------------------------------- word path


def _punct_cut(words: list[Word]) -> int:
    """已累积的词里最后一个标点断点（返回前缀长度，0 = 没有）。

    "Loud and loud, loud as" 这种在逗号后断更自然，比硬按预算切在 "as|high"
    中间好读，翻译也不容易被切成半句话。
    """
    for i in range(len(words) - 1, 0, -1):
        t = (words[i].text or "").strip()
        if t and t[-1] in STRONG_PUNCT + WEAK_PUNCT:
            return i + 1
    return 0


def _from_words(seg: RawSegment, cfg: SubtitleConfig, budget: int) -> list[Cue]:
    cjk = is_cjk(seg.text)
    cues: list[Cue] = []
    cur: list[Word] = []

    def flush() -> None:
        nonlocal cur
        if not cur:
            return
        text = normalize_space(_join_words(cur, cjk))
        if text:
            cues.append(Cue(0, cur[0].start, cur[-1].end, text))
        cur = []

    for w in seg.words:
        token = w.text.strip()
        if not token:
            continue
        if not cur:
            cur = [w]
            continue
        cand_text = _join_words([*cur, w], cjk)
        cand_dur = w.end - cur[0].start
        if _len(cand_text) > budget or cand_dur > cfg.max_duration:
            # 只有断点合法才切；禁则字符之前宁可让这一行略长，也不能把词劈开
            over = _len(cand_text) - budget
            hard = over > 6 or cand_dur > cfg.max_duration + 1.2
            # 优先落在已有的标点上：比卡着预算切在词中间好读，翻译也不会只剩半句
            cut = _punct_cut(cur)
            if 0 < cut < len(cur) and _len(_join_words(cur[:cut], cjk)) >= budget * 0.4:
                tail = cur[cut:]
                cur = cur[:cut]
                flush()
                cur = tail
            elif _can_break(cur[-1].text, token) or hard:
                flush()
                cur = [w]
                continue
        cur.append(w)
        ends_strong = token[-1:] in STRONG_PUNCT
        if ends_strong and (w.end - cur[0].start) >= cfg.min_duration * 1.5:
            flush()
    flush()
    return cues


# ---------------------------------------------------------------- text path


def _from_text(seg: RawSegment, cfg: SubtitleConfig, budget: int) -> list[Cue]:
    cjk = is_cjk(seg.text)
    # 语速反推：这段话说得越慢，7 秒里能容纳的字越少，单靠字符预算会切出超长条目
    if seg.duration > 0:
        rate = _len(seg.text) / seg.duration
        budget = max(8, min(budget, int(cfg.max_duration * rate) or 8))
    pieces = _split_pieces(seg.text)
    chunks: list[str] = []
    cur = ""
    for p in pieces:
        cand = _join([cur, p], cjk)
        if cur and _len(cand) > budget:
            chunks.append(cur)
            cur = p
        else:
            cur = cand
    if cur:
        chunks.append(cur)

    # 时长也要卡：超长 chunk 再按秒数细分
    expanded: list[str] = []
    for c in chunks:
        share = _len(c) / max(1, _len(seg.text))
        dur = seg.duration * share
        need = max(1, math.ceil(dur / cfg.max_duration))
        expanded.extend(_split_into(c, need, budget))

    total = sum(_len(c) for c in expanded) or 1
    cues: list[Cue] = []
    cursor = seg.start
    for i, c in enumerate(expanded):
        share = _len(c) / total
        length = seg.duration * share
        start = cursor
        end = seg.end if i == len(expanded) - 1 else cursor + length
        cues.append(Cue(0, start, max(end, start + 0.2), c))
        cursor = end
    return cues


# ---------------------------------------------------------------- pipeline


def _looks_like_hallucination(seg: RawSegment) -> bool:
    text = seg.text.strip()
    if not text:
        return True
    if seg.duration < 0.25:
        return True
    if seg.duration <= 3.5 and any(rx.search(text) for rx in HALLU_RE):
        return True
    return False


def _merge_short(cues: list[Cue], cfg: SubtitleConfig, max_line_chars: int) -> list[Cue]:
    merged: list[Cue] = []
    for cue in cues:
        if merged:
            prev = merged[-1]
            budget = char_budget(cue.text, max_line_chars)
            too_short = cue.duration < cfg.min_duration
            small = _len(cue.text) < budget * 0.35
            gap = cue.start - prev.end
            if too_short and small and gap <= 0.7 and \
                    (cue.end - prev.start) <= cfg.max_duration and \
                    _len(prev.text) + _len(cue.text) <= budget * 1.15:
                sep = "" if is_cjk(prev.text) else " "
                prev.text = normalize_space(prev.text + sep + cue.text)
                prev.end = max(prev.end, cue.end)
                continue
        merged.append(cue)

    # 补齐最短停留，但不要压到下一句
    for i, cue in enumerate(merged):
        if cue.duration < cfg.min_duration:
            limit = merged[i + 1].start - 0.04 if i + 1 < len(merged) else cue.start + cfg.max_duration
            cue.end = min(cue.start + cfg.min_duration, max(cue.end, limit))
            cue.end = max(cue.end, cue.start + 0.2)

    # 裁掉重叠
    for i in range(1, len(merged)):
        prev, cur = merged[i - 1], merged[i]
        if cur.start < prev.end - 0.01:
            prev.end = max(prev.start + 0.2, cur.start - 0.04)
    return merged


def _dedupe(cues: list[Cue]) -> list[Cue]:
    out: list[Cue] = []
    for cue in cues:
        if out and normalize_space(out[-1].text) == normalize_space(cue.text):
            out[-1].end = max(out[-1].end, cue.end)
            continue
        out.append(cue)
    return out


def build_cues(
    segments: list[RawSegment],
    cfg: SubtitleConfig | None = None,
    lang: str = "auto",
    log=None,
) -> list[Cue]:
    cfg = cfg or SubtitleConfig()
    all_cues: list[Cue] = []
    dropped = 0

    for seg in segments:
        text = normalize_space(seg.text)
        if not text:
            continue
        if _looks_like_hallucination(seg):
            dropped += 1
            continue
        seg.text = text
        budget = char_budget(text, cfg.max_line_chars)
        # 语速约束：源语言每秒字数超载也必须拆
        overload = seg.duration * cfg.source_cps
        budget = int(min(budget, max(8, overload))) if overload > 0 else budget

        words = [w for w in seg.words if w.text.strip()]
        parts = _from_words(seg, cfg, budget) if len(words) >= 3 else _from_text(seg, cfg, budget)
        all_cues.extend(parts)

    all_cues.sort(key=lambda c: c.start)
    all_cues = _merge_short(all_cues, cfg, cfg.max_line_chars)
    all_cues = _dedupe(all_cues)
    for i, cue in enumerate(all_cues, 1):
        cue.idx = i

    if log:
        log(f"断句: {len(segments)} 段 -> {len(all_cues)} 条字幕"
            + (f"，丢弃 {dropped} 段疑似幻听" if dropped else ""))
    return all_cues
