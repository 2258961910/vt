"""配置加载：TOML（标准库 tomllib）+ 环境变量覆盖。"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

PROVIDER_PRESETS = {
    "lmstudio": "http://127.0.0.1:1234/v1",
    "ollama": "http://127.0.0.1:11434/v1",
    "llamacpp": "http://127.0.0.1:8080/v1",
    "vllm": "http://127.0.0.1:8000/v1",
    "custom": "",
}

# 目标语言默认字幕阅读速度（字/秒）
CPS_BY_LANG = {
    "zh": 9.0,
    "ja": 9.0,
    "ko": 10.0,
}


@dataclass
class TranslateConfig:
    provider: str = "ollama"
    api_base: str = ""
    api_key: str = "not-needed"
    model: str = ""
    target_lang: str = "zh"
    source_lang: str = "auto"      # auto = 用 ASR 识别出的语言；也可写死 ja / en
    # 自定义系统提示词，留空用内置。占位符: {source_lang} {target_lang} {target_lang_code}
    system_prompt: str = ""
    proxy: str = "none"
    timeout: float = 120.0
    temperature: float = 0.2
    max_tokens: int = 2048
    batch_size: int = 6
    # 边识别边翻译：识别出一条就送去翻译一条，界面边出原文边出译文。
    # 实测（3 分钟素材，ASR 与本地 ollama 同卡）总耗时与整段翻译持平，
    # 首条译文早 6~9 秒，所以默认开；置 false 只用于排查翻译端点。
    stream: bool = True
    context_pairs: int = 3
    thinking_style: str = "auto"
    cps_cap: float = 0.0
    max_line_chars: int = 18
    retries: int = 2

    @property
    def streaming(self) -> bool:
        """读到旧配置里的字符串（true/auto/off）也能判对。"""
        v = self.stream
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() not in ("off", "false", "no", "0", "none", "")

    def base_url(self) -> str:
        base = (self.api_base or PROVIDER_PRESETS.get(self.provider, "")).strip()
        if not base:
            raise ValueError(
                "未配置 api_base，且 provider 无法识别。"
                f"可选预设: {', '.join(PROVIDER_PRESETS)}"
            )
        return base.rstrip("/")

    def cps(self) -> float:
        if self.cps_cap and self.cps_cap > 0:
            return float(self.cps_cap)
        lang = (self.target_lang or "zh").lower()[:2]
        return CPS_BY_LANG.get(lang, 15.0)


@dataclass
class CacheConfig:
    enabled: bool = True
    path: str = ".cache/translations.db"


@dataclass
class GlossaryConfig:
    path: str = ""


@dataclass
class MediaConfig:
    ffmpeg: str = ""      # 留空使用 PATH 中的 ffmpeg
    ffprobe: str = ""
    workdir: str = ".work"
    # 字幕成品目录：auto（默认）= 跟视频同一个目录；也可填绝对路径或相对项目根的路径
    output_dir: str = "auto"


@dataclass
class AsrConfig:
    engine: str = "faster_whisper"
    # 装了 torch/faster-whisper 的解释器；留空用当前解释器
    python: str = ""
    model: str = "large-v3"
    device: str = "cuda"
    compute_type: str = "float16"
    language: str = "auto"
    word_timestamps: bool = True
    vad: bool = True
    # VAD（语音活动检测）预扫参数：决定切块，直接影响时间轴与幻觉
    vad_threshold: float = 0.5      # 判为人声的概率阈值，BGM 重可提到 0.55~0.65
    vad_min_silence: int = 500      # ms，多长的静音算“一段说完”
    vad_min_speech: int = 250       # ms，短于此的碎片丢弃
    vad_pad: int = 80               # ms，语音两侧留白，过大会让字幕提前/延后
    vad_merge_gap: int = 350        # ms，小于此的间隙不切块
    vad_max_chunk: float = 25.0     # s，单块上限，别超过 whisper 的 30s 窗口
    chunk_target: float = 12.0      # s，累积到这么长才切块，太碎会丢上下文
    vad_hard_gap: int = 1800        # ms，这么长的静音一定切开
    chunk_min_sec: float = 0.6      # s，忽略更短的孤立语音段
    beam_size: int = 5
    hf_home: str = ""     # 已缓存的 HuggingFace 模型目录，留空则用默认缓存


@dataclass
class SubtitleConfig:
    max_duration: float = 7.0
    min_duration: float = 0.8
    max_line_chars: int = 18
    source_cps: float = 12.0
    wrap: int = 0


@dataclass
class UiConfig:
    # 界面缩放：0 = 跟着显示器密度自动（4K/200% 放大半档），也可写 1.1 / 1.25 微调
    scale: float = 0.0


@dataclass
class AppConfig:
    translate: TranslateConfig = field(default_factory=TranslateConfig)
    cache: CacheConfig = field(default_factory=CacheConfig)
    glossary: GlossaryConfig = field(default_factory=GlossaryConfig)
    media: MediaConfig = field(default_factory=MediaConfig)
    asr: AsrConfig = field(default_factory=AsrConfig)
    subtitle: SubtitleConfig = field(default_factory=SubtitleConfig)
    ui: UiConfig = field(default_factory=UiConfig)
    root: Path = field(default_factory=Path.cwd)

    def resolve_path(self, p: str) -> Path:
        path = Path(p)
        return path if path.is_absolute() else (self.root / path)


# output_dir 里这些写法都表示“跟着视频走”
AUTO_DIRS = {"", "auto", "same", "video", "跟随视频"}


def output_dir_for(cfg: AppConfig, video: Path) -> Path:
    """字幕成品放哪：默认（auto / 留空）= 视频所在目录。"""
    raw = (cfg.media.output_dir or "").strip()
    if raw.lower() in AUTO_DIRS:
        return Path(video).parent
    if raw.startswith("~"):
        return Path(raw).expanduser()
    return cfg.resolve_path(raw)


def _apply(dc, data: dict, allowed: set) -> None:
    for key, value in (data or {}).items():
        if key in allowed and value is not None:
            setattr(dc, key, value)


SECTIONS = {
    "translate": TranslateConfig,
    "cache": CacheConfig,
    "glossary": GlossaryConfig,
    "media": MediaConfig,
    "asr": AsrConfig,
    "subtitle": SubtitleConfig,
    "ui": UiConfig,
}


def apply_toml(cfg: AppConfig, cfg_path: Path) -> bool:
    """把一份 toml 覆盖到 cfg 上，返回是否真的读了文件。"""
    if not cfg_path.exists():
        return False
    with cfg_path.open("rb") as f:
        raw = tomllib.load(f)
    for name, dc in SECTIONS.items():
        _apply(getattr(cfg, name), raw.get(name, {}), set(dc.__dataclass_fields__))
    return True


def load_config(path: str | None = None) -> AppConfig:
    """读 config.toml，再用同目录的 config.local.toml 覆盖（界面改的设置写在这）。"""
    cfg_path = Path(path) if path else Path("config.toml")
    cfg = AppConfig()

    if apply_toml(cfg, cfg_path):
        cfg.root = cfg_path.resolve().parent
    # 本机覆盖层：不需要保留 config.toml 里的注释也不会丢
    apply_toml(cfg, cfg_path.with_name("config.local.toml"))

    env = os.environ
    if env.get("VT_API_BASE"):
        cfg.translate.api_base = env["VT_API_BASE"]
    if env.get("VT_MODEL"):
        cfg.translate.model = env["VT_MODEL"]
    if env.get("VT_API_KEY"):
        cfg.translate.api_key = env["VT_API_KEY"]
    if env.get("VT_TARGET"):
        cfg.translate.target_lang = env["VT_TARGET"]

    return cfg
