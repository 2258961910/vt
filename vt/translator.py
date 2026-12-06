"""翻译引擎：把一批字幕条目送给 OpenAI 兼容接口，拿回严格对齐的译文。

与 liveTranslate(实时) 的差别：
  * 不做流式增量，改为「多条打包成一次请求」，吞吐高且上下文一致
  * 每条字幕附带字数上限（由停留时长算出），避免译文爆框
  * 输出必须按 [[序号]] 一一对应，缺行自动降级为逐条重试
  * 结果写缓存，长视频中断后重跑不重复请求
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from .cache import TranslationCache
from .client import ApiError, ChatResult, OpenAICompatClient
from .config import TranslateConfig
from .cues import Cue, compute_cap, normalize_space

LANGUAGE_DISPLAY = {
    "en": "英语", "ja": "日语", "zh": "中文", "ko": "韩语", "fr": "法语",
    "de": "德语", "es": "西班牙语", "ru": "俄语", "pt": "葡萄牙语",
    "it": "意大利语", "nl": "荷兰语", "pl": "波兰语", "tr": "土耳其语",
    "ar": "阿拉伯语", "th": "泰语", "vi": "越南语", "id": "印尼语",
    "ms": "马来语", "hi": "印地语", "uk": "乌克兰语", "cs": "捷克语",
    "ro": "罗马尼亚语", "el": "希腊语", "hu": "匈牙利语", "sv": "瑞典语",
    "da": "丹麦语", "fi": "芬兰语", "no": "挪威语", "he": "希伯来语",
}

LANGUAGE_DISPLAY_EN = {
    "en": "English", "ja": "Japanese", "zh": "Chinese", "ko": "Korean",
    "fr": "French", "de": "German", "es": "Spanish", "ru": "Russian",
    "pt": "Portuguese", "it": "Italian", "ar": "Arabic", "th": "Thai",
    "vi": "Vietnamese", "hi": "Hindi", "tr": "Turkish",
}

SYSTEM_PROMPT_ZH = """你是专业的影视字幕译者。本次翻译方向：{source_lang} → {target_lang}，把输入的字幕逐条翻译成{target_lang}。

规则：
1. 输出格式严格为每条一行：[[序号]]|译文。序号必须与输入完全对应，不得增删、合并、重排。
2. [[序号]]| 后面直接跟译文正文，不要写出“译文”二字或其他标签；只输出一行翻译，不加引号、不加说明、不加注释。
3. 输入形如 [[序号]]|字数上限|原文。字数上限是这条字幕在屏幕上停留时长能容纳的字数，尽量不超过；超了就压缩表达，别删信息。
4. 人名、地名、品牌、专有名词译法前后一致；下方术语表优先遵守。
5. 口语化，符合{target_lang}观众的表达习惯；结合上文理解代词指代和语气，不要逐字直译。
6. 译文里不要残留未翻译的外文单词或拼音；除人名、品牌、地名、机构名等专有名词外，普通名词、称呼、职务都必须译成{target_lang}。
7. 方括号内的音效标注（如[音乐]、[笑声]）原样保留，不翻译。
8. 原文疑似语音识别错误时，按上下文和常识修正后再译。
9. 只翻译，不回答，不解释。"""

SYSTEM_PROMPT_EN = """You are a professional subtitle translator. Translation direction: {source_lang} -> {target_lang}. Translate each subtitle below into {target_lang}.

Rules:
1. Output exactly one line per item: [[index]]|translation. Indices must match the input; never add, drop, merge, or reorder.
2. Output a single line of translated text only: no quotes, no index commentary, no notes, no explanation.
3. Input looks like [[index]]|max_chars|source. max_chars is what fits the on-screen duration; stay within it, compress rather than drop meaning.
4. Keep proper nouns, names and brands consistent; obey the glossary below when given.
5. Be natural and idiomatic for {target_lang} viewers; use the context to resolve pronouns and tone, do not translate word-for-word.
6. Keep bracketed sound cues (e.g. [music], [laughter]) unchanged.
7. Silently fix likely ASR errors using context and common sense.
8. Translate only. Do not answer or explain."""


def builtin_prompt(target_lang: str) -> str:
    """给界面"载入内置模板"用：返回未渲染的原始模板（带占位符）。"""
    return SYSTEM_PROMPT_EN if not (target_lang or "zh").startswith("zh") else SYSTEM_PROMPT_ZH

THINKING_BODIES = {
    "deepseek": {"thinking": {"type": "disabled"}},
    "qwen": {"enable_thinking": False},
    "vllm": {"chat_template_kwargs": {"enable_thinking": False}},
    "openai": {"reasoning_effort": "none"},
    "off": {},
}

LOCAL_HINTS = ("127.0.0.1", "localhost", "0.0.0.0", "::1")

# 中文译文里成串的拉丁字母 / 假名 / 韩文，多半是模型漏译（专名除外，仍值得人眼扫一下）
FOREIGN_RE = re.compile(r"[A-Za-z]{3,}|[\u3040-\u30ff\uac00-\ud7af]{2,}")

# 模型有时把开关符、模板标记一起吐进译文：/<no_think>、<|im_end|>、[/INST] 之类
CONTROL_RE = re.compile(
    r"(?:/no_think|/think|<\|[^|>]{1,20}\|>|\[/?(?:INST|SYS|no_think|think)\]"
    r"|</?(?:think|thinking|answer|response)>)",
    re.I,
)

ITEM_RES = (
    re.compile(r"^\s*\[\[\s*(\d+)\s*\]\]\s*\|?\s*(?:(\d+)\s*\|)?\s*(.*)$"),
    re.compile(r"^\s*(\d+)\s*[|｜]\s*(?:(\d+)\s*[|｜]\s*)?(.+)$"),
    re.compile(r"^\s*(\d+)\s*[.、）)]\s*(.+)$"),
)


LABEL_RE = re.compile(
    r"^(?:译文内容|译文|翻译结果|翻译|translation|output)\s*[:：|｜»→]\s*", re.I
)


def _clean_line(s: str) -> str:
    s = s.strip()
    s = re.sub(r"^\*\*(.+)\*\*$", r"\1", s)
    s = re.sub(r"^[`\"'“”]+|[`\"'“”]+$", "", s)
    s = LABEL_RE.sub("", s)
    s = re.sub(r"^(?:\[\[\s*\d+\s*\]\]\s*\|?\s*)+", "", s)
    s = CONTROL_RE.sub("", s)          # 避免 "嘿，迈基/no_think" 这种开关符流进成品
    return s.strip(" \t|｜·,，、")


def _strip_thinking(s: str) -> str:
    if "</think>" in s:
        s = s.split("</think>")[-1]
    return s.strip()


MARK_RE = re.compile(r"\[\[\s*(\d+)\s*\]\]")
DOT_ITEM_RE = re.compile(r"^(\d+)\s*[.、)）]\s*(.*)$")
CAP_PREFIX_RE = re.compile(r"^\s*\|?\s*\d{1,3}\s*[|｜]\s*")


def _flatten(body: str) -> str:
    """把条目正文里的换行压成一行（模型常把一条译文折成多行）。"""
    return normalize_space(" ".join(ln.strip() for ln in body.split("\n") if ln.strip()))


def _prep_body(raw: str) -> str:
    """剥掉模型顺手带出来的分隔符、字数上限、以及"译文|"这类标签。"""
    body = re.sub(r"^[|｜»→:：\s]+", "", (raw or "").strip())
    body = CAP_PREFIX_RE.sub("", body)
    body = LABEL_RE.sub("", body)
    return _clean_line(body)


def _match_item(line: str) -> tuple[int, str] | None:
    for i, rx in enumerate(ITEM_RES):
        m = rx.match(line)
        if m:
            return int(m.group(1)), (m.group(3) if i < 2 else m.group(2))
    return None


def parse_numbered(text: str) -> dict[int, str]:
    """解析模型输出，容忍三种常见形态：

    * 每行一条：  [[1]]|译文
    * 挤成一行：  [[1]]|译文一[[2]]|译文二
    * 退化格式：  1|译文 / 1. 译文
    """
    text = (text or "").replace("\r\n", "\n")
    out: dict[int, str] = {}

    tokens = MARK_RE.split(text)
    if len(tokens) > 1:
        for i in range(1, len(tokens) - 1, 2):
            try:
                idx = int(tokens[i])
            except ValueError:
                continue
            lines = tokens[i + 1].split("\n")
            segments: list[tuple[int, str]] = [(idx, lines[0] if lines else "")]
            for line in lines[1:]:
                m = DOT_ITEM_RE.match(line.strip())
                if m:  # 模型在同一块里续写成 "3. 第三句"
                    segments.append((int(m.group(1)), m.group(2)))
                else:
                    segments[-1] = (segments[-1][0], segments[-1][1] + "\n" + line)
            for sidx, body in segments:
                body = _prep_body(_flatten(body))
                if body:
                    out[sidx] = f"{out[sidx]} {body}".strip() if sidx in out else body
        if out:
            return out

    last_idx: int | None = None
    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        hit = _match_item(line)
        if hit:
            idx, body = hit
            body = _prep_body(body)
            if body:
                out[idx] = f"{out[idx]} {body}".strip() if idx in out else body
            last_idx = idx
        elif last_idx is not None:
            body = _prep_body(line)
            if body:
                out[last_idx] = f"{out[last_idx]} {body}".strip()
    return out


def _check_repetition(text: str) -> bool:
    if not text or len(text) < 40:
        return False
    for plen in range(8, len(text) // 2 + 1):
        if text[plen:plen * 2] == text[:plen]:
            return True
    return False


@dataclass
class Stats:
    total: int = 0
    translated: int = 0
    cached: int = 0
    skipped: int = 0
    failed: int = 0
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    elapsed: float = 0.0
    flags: dict[str, int] = field(default_factory=dict)

    def flag(self, name: str) -> None:
        self.flags[name] = self.flags.get(name, 0) + 1

    def unflag(self, name: str) -> None:
        """问题已经修掉了，撤销计数（否则成品干净了还显示一堆待检查）。"""
        if self.flags.get(name):
            self.flags[name] -= 1
            if not self.flags[name]:
                del self.flags[name]


class TranslationEngine:
    def __init__(
        self,
        cfg: TranslateConfig,
        glossary: dict[str, str] | None = None,
        cache: TranslationCache | None = None,
        log: Callable[[str], None] | None = None,
    ):
        self.cfg = cfg
        self.glossary = glossary or {}
        self.cache = cache
        self.log = log or (lambda _msg: None)
        self.client = OpenAICompatClient(
            cfg.base_url(), cfg.api_key, cfg.timeout, cfg.proxy, cfg.retries
        )
        self._bodies = self._thinking_candidates()
        self._preferred_body: dict | None = None
        # 提示词/术语表/语言方向变了，缓存必须失效，否则改了提示词看起来"没生效"
        fingerprint = SYSTEM_PROMPT_ZH + SYSTEM_PROMPT_EN + "\x00" + (cfg.system_prompt or "") + "\x00" + "\x00".join(
            f"{k}={v}" for k, v in sorted(self.glossary.items())
        ) + f"\x00{cfg.target_lang}"
        self.variant = hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:10]

    # ---------------- prompt ----------------

    def _thinking_candidates(self) -> list[dict]:
        style = (self.cfg.thinking_style or "auto").lower()
        if style == "off":
            return [{}]
        if style in THINKING_BODIES and style != "auto":
            return [THINKING_BODIES[style], {}]
        base = self.cfg.base_url().lower()
        is_local = any(h in base for h in LOCAL_HINTS)
        if not is_local:
            model = (self.cfg.model or "").lower()
            if "deepseek" in base or "deepseek" in model:
                return [THINKING_BODIES["deepseek"], {}]
            return [THINKING_BODIES["qwen"], THINKING_BODIES["openai"], {}]
        # 本地端点实测差异很大：Ollama 只认 reasoning_effort，llama.cpp 认 chat_template_kwargs
        if "11434" in base or "ollama" in base:
            return [
                {"reasoning_effort": "none"},
                THINKING_BODIES["qwen"],
                THINKING_BODIES["vllm"],
                THINKING_BODIES["deepseek"],
                {},
            ]
        return [
            THINKING_BODIES["vllm"],
            THINKING_BODIES["qwen"],
            {"reasoning_effort": "none"},
            THINKING_BODIES["deepseek"],
            {},
        ]

    def _lang_name(self, code: str) -> str:
        code = (code or "auto").lower()
        if code == "auto":
            return ("自动识别的原文语言" if self.cfg.target_lang.startswith("zh")
                    else "the auto-detected source language")
        table = LANGUAGE_DISPLAY if self.cfg.target_lang.startswith("zh") else LANGUAGE_DISPLAY_EN
        return table.get(code, code)

    def _render(self, template: str, source_lang: str) -> str:
        """用占位符替换，不用 str.format —— 用户模板里可能有 JSON 的花括号。"""
        return (template
                .replace("{source_lang_code}", source_lang or "auto")
                .replace("{target_lang_code}", self.cfg.target_lang)
                .replace("{source_lang}", self._lang_name(source_lang))
                .replace("{target_lang}", self._lang_name(self.cfg.target_lang)))

    def _glossary_block(self, texts: list[str]) -> str:
        if not self.glossary:
            return ""
        joined = " ".join(texts).lower()
        hit = [
            f"{src} = {dst}" for src, dst in self.glossary.items()
            if src and src.lower() in joined
        ]
        if not hit:
            return ""
        head = "术语表（必须遵守）：" if self.cfg.target_lang.startswith("zh") else "Glossary (must follow):"
        return head + "\n" + "\n".join(hit[:40])

    def _context_block(self, cues: list[Cue], pos: int) -> str:
        n = int(self.cfg.context_pairs or 0)
        if n <= 0 or pos <= 0:
            return ""
        prev = [c for c in cues[max(0, pos - n):pos] if c.translation]
        if not prev:
            return ""
        lines = ["上文（仅供理解语境，不要翻译，不要输出）："]
        for c in prev:
            lines.append(f"原文：{c.text}")
            lines.append(f"译文：{c.translation}")
        return "\n".join(lines)

    def build_system_prompt(self, source_lang: str, cues: list[Cue], pos: int,
                            batch_texts: list[str]) -> str:
        is_zh = (self.cfg.target_lang or "zh").startswith("zh")
        custom = (self.cfg.system_prompt or "").strip()
        # 界面里可以整段替换提示词；占位符 {source_lang} / {target_lang} 会填成语言名
        template = custom or (SYSTEM_PROMPT_ZH if is_zh else SYSTEM_PROMPT_EN)
        prompt = self._render(template, source_lang)
        extra = [b for b in (self._glossary_block(batch_texts), self._context_block(cues, pos)) if b]
        if extra:
            prompt += "\n\n" + "\n\n".join(extra)
        return prompt

    @staticmethod
    def build_user_prompt(items: list[tuple[int, int, str]]) -> str:
        return "\n".join(f"[[{i}]]|{cap}|{text}" for i, cap, text in items)

    # ---------------- call ----------------

    def _chat(self, messages: list[dict], temperature: float) -> ChatResult:
        candidates = self._bodies
        if self._preferred_body is not None:
            candidates = [self._preferred_body] + [
                b for b in self._bodies if b != self._preferred_body
            ]
        last_error: ApiError | None = None
        for body in candidates:
            try:
                result = self.client.chat(
                    messages,
                    model=self.cfg.model,
                    temperature=temperature,
                    max_tokens=self.cfg.max_tokens,
                    extra_body=body or None,
                )
            except ApiError as e:
                last_error = e
                if e.bad_request:
                    continue  # 该服务不认这个参数，换一种
                raise
            content = _strip_thinking(result.content)
            if content:
                result.content = content
                self._preferred_body = body
                return result
            # 空回复：可能整段预算被思考吃掉，换下一种关闭方式
            if self._preferred_body == body:
                self._preferred_body = None
            continue
        if last_error:
            raise last_error
        return ChatResult(content="")

    def _translate_batch(self, items: list[tuple[int, int, str]],
                         system_prompt: str) -> tuple[dict[int, str], ChatResult]:
        user = self.build_user_prompt(items)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user},
        ]
        result = self._chat(messages, self.cfg.temperature)
        parsed = parse_numbered(result.content)
        return parsed, result

    # ---------------- main ----------------

    def translate_cues(self, cues: list[Cue], source_lang: str = "auto",
                       progress: Callable[[int, int], None] | None = None,
                       on_batch: Callable[[list[Cue]], None] | None = None,
                       start: int = 0, stop: int | None = None) -> Stats:
        """翻译 cues[start:stop]。默认整段。

        边识别边翻译时，每次只把新定稿的那几条交进来 —— 前面的已经译好，
        传完整 cues 只是为了让提示词里能带上文语境。
        """
        cfg = self.cfg
        stop = len(cues) if stop is None else min(int(stop), len(cues))
        start = max(0, min(int(start), stop))
        stats = Stats(total=stop - start)
        started = time.monotonic()
        batch_size = max(1, int(cfg.batch_size))
        cps = cfg.cps()
        done = 0

        for pos in range(start, stop, batch_size):
            batch = cues[pos:pos + batch_size]
            pending: list[tuple[int, int, str]] = []  # (序号, 字数上限, 原文)

            for local_i, cue in enumerate(batch, 1):
                if cue.text.strip() == "":
                    stats.skipped += 1
                    continue
                if cue.is_sound:
                    cue.translation = cue.text
                    cue.add_flag("sound")
                    stats.skipped += 1
                    continue
                if cue.translation:  # 断点续跑
                    stats.cached += 1
                    continue
                cap = compute_cap(cue, cps, cfg.max_line_chars)
                if self.cache:
                    hit = self.cache.get(cue.text, cap, cfg.model, cfg.target_lang, self.variant)
                    if hit:
                        # 旧缓存可能带着历史脏字符，读出来也过一遍清洗
                        hit = _clean_line(hit)
                        cue.translation = hit
                        stats.cached += 1
                        self._post_checks(cue, hit, cap, stats)
                        continue
                pending.append((local_i, cap, cue.text))

            if pending:
                system_prompt = self.build_system_prompt(
                    source_lang, cues, pos, [t for _i, _c, t in pending]
                )
                try:
                    parsed, result = self._translate_batch(pending, system_prompt)
                    stats.requests += 1
                    stats.prompt_tokens += result.prompt_tokens
                    stats.completion_tokens += result.completion_tokens
                except ApiError as e:
                    self.log(f"批次失败，转逐条重试: {e}")
                    parsed = {}

                for local_i, cap, text in pending:
                    cue = batch[local_i - 1]
                    got = parsed.get(local_i, "").strip()
                    if not got or _check_repetition(got):
                        got = self._translate_single(cue, cap, system_prompt, stats)
                    if not got:
                        cue.add_flag("missing")
                        cue.translation = cue.text
                        stats.failed += 1
                        stats.flag("missing")
                    else:
                        cue.translation = got
                        stats.translated += 1
                        self._post_checks(cue, got, cap, stats)
                        if self.cache:
                            self.cache.put(text, cap, cfg.model, cfg.target_lang, got, self.variant)

            if self.glossary:
                self._enforce_terms(batch, cues, pos, source_lang, stats, cfg)

            done += len(batch)
            if on_batch:
                on_batch(batch)      # 这一批已经落定（含术语修正），界面可以刷新这几行
            if progress:
                progress(done, stop - start)
            elif self.log:
                self.log(f"[{start + done}/{stop}]")

        stats.elapsed = time.monotonic() - started
        return stats

    def _enforce_terms(self, batch: list[Cue], cues: list[Cue], pos: int,
                       source_lang: str, stats: Stats, cfg) -> None:
        """术语表列了但模型没照做时，带硬要求单独重译这一条。

        实测 qwen3 会挑着听术语表（ヒナ 一半译成日向、一半原样留着），
        只在提示词里列一遍不够，必须针对这条再要一次。
        """
        todo = [c for c in batch if "term" in c.flags]
        if not todo:
            return
        prompt = self.build_system_prompt(source_lang, cues, pos, [c.text for c in todo])
        cps = cfg.cps()
        for cue in todo:
            terms = [(src, dst) for src, dst in self.glossary.items()
                     if src in cue.text and dst not in cue.translation]
            if not terms:
                self._clear_term_flag(cue)
                stats.unflag("term")
                continue
            cap = compute_cap(cue, cps, cfg.max_line_chars)
            force = "、".join(f"{src} 必须译成 {dst}" for src, dst in terms)
            got = self._translate_single(
                cue, cap, f"{prompt}\n\n强制要求：{force}。这些专名不得保留原文。", stats)
            if got and all(dst in got for _src, dst in terms):
                cue.translation = got
                self._clear_term_flag(cue)
                stats.unflag("term")
                if self.cache:
                    self.cache.put(cue.text, cap, cfg.model, cfg.target_lang, got, self.variant)
                self.log(f"术语已修正: {cue.text[:24]} -> {got[:24]}")

    @staticmethod
    def _clear_term_flag(cue: Cue) -> None:
        if "term" in cue.flags:
            cue.flags.remove("term")

    def _post_checks(self, cue: Cue, got: str, cap: int, stats: Stats) -> None:
        """译文质量体检：超长、漏译、术语未落实。命中缓存的条目也要标记，否则重跑就丢了提示。"""
        if len(got) > int(cap * 1.6):
            cue.add_flag("long")
            stats.flag("long")
        if self.cfg.target_lang.startswith("zh") and FOREIGN_RE.search(got):
            cue.add_flag("untranslated")
            stats.flag("untranslated")
        # 术语表列了但模型没照做（实测 qwen 会挑着听），这类必须让人眼过一遍
        if self.glossary and self.cfg.target_lang.startswith("zh"):
            missed = [dst for src, dst in self.glossary.items()
                      if src and src in cue.text and dst and dst not in got]
            if missed:
                cue.add_flag("term")
                stats.flag("term")
                self.log(f"术语未落实: {cue.text[:28]} -> 缺少 {', '.join(missed[:3])}")

    def retranslate_one(self, cue: Cue, source_lang: str = "auto",
                        cues: list[Cue] | None = None,
                        hard: bool = False) -> Cue:
        """单条重译：不吃缓存、也不用已有译文（界面「重译本行」用）。

        默认加一条硬要求——迭代多次的实测里，模型对英文歌词/念白会原样抄回来，
        只有明确"必须译成目标语言"才会真译。
        """
        cfg = self.cfg
        stats = Stats(total=1)
        ctx = cues or [cue]
        try:
            pos = ctx.index(cue)
        except ValueError:
            pos = 0
        cap = compute_cap(cue, cfg.cps(), cfg.max_line_chars)
        prompt = self.build_system_prompt(source_lang, ctx, pos, [cue.text])
        if hard:
            target = self._lang_name(cfg.target_lang)
            prompt += (f"\n\n强制要求：这一条必须译成{target}，"
                       f"不得保留任何{target}以外的原句、歌词或外文片段。")
        got = self._translate_single(cue, cap, prompt, stats)
        if not got:
            self.log(f"重译失败 #{cue.idx}: {cue.text[:30]}")
            return cue
        cue.translation = got
        cue.flags = [f for f in cue.flags if f == "sound"]   # 旧标记作废，按新译文重新体检
        self._post_checks(cue, got, cap, stats)
        if self.cache:
            self.cache.put(cue.text, cap, cfg.model, cfg.target_lang, got, self.variant)
        flags = f"  标记: {','.join(cue.flags)}" if cue.flags else ""
        self.log(f"重译 #{cue.idx}: {cue.text[:24]} -> {got[:24]}{flags}")
        return cue

    def _translate_single(self, cue: Cue, cap: int, system_prompt: str,
                          stats: Stats) -> str:
        for attempt, temp in enumerate((max(0.0, self.cfg.temperature - 0.1), 0.0)):
            try:
                result = self._chat(
                    [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": f"[[1]]|{cap}|{cue.text}"},
                    ],
                    temp,
                )
                stats.requests += 1
                stats.prompt_tokens += result.prompt_tokens
                stats.completion_tokens += result.completion_tokens
                parsed = parse_numbered(result.content)
                text = (parsed.get(1) or "").strip()
                if text and not _check_repetition(text):
                    return text
                if text and attempt == 0:
                    stats.flag("repetition")
                    continue
            except ApiError as e:
                self.log(f"单条失败 #{cue.idx}: {e}")
                break
        return ""


def load_glossary(path) -> dict[str, str]:
    from pathlib import Path

    p = Path(path)
    if not path or not p.exists():
        return {}
    glossary: dict[str, str] = {}
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            src, dst = line.split("=", 1)
        elif "," in line:
            src, dst = line.split(",", 1)
        elif "\t" in line:
            src, dst = line.split("\t", 1)
        else:
            continue
        src, dst = src.strip(), dst.strip()
        if src and dst:
            glossary[src] = dst
    return glossary
