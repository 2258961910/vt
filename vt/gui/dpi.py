"""界面尺寸换算：字号、边距、控件高度都从显示器密度算出来，不写死。

三层关系先分清，否则很容易越调越糊：

1. ``devicePixelRatio``（系统缩放，Windows 的 100% / 150% / 200%）—— Qt 自己
   会乘到每个逻辑像素上，这一层不需要我们插手；
2. 逻辑像素（QSS 里的 ``px``）—— 已经含了系统缩放，所以 4K/200% 上 13px 的字
   实际落在 26 个物理像素上，尺寸本身是对的；
3. 缺的是**高密度屏上再放大半档**：163ppi 的屏看惯了更大的字，同一套 13px 在
   4K 上显得又小又细，第一眼就是「不清晰」。

所以这里给一个 ``ui_scale()``：默认按 dpr 分档微调（4K/200% → 1.08），
也可以用环境变量 ``VT_UI_SCALE`` 或 config.toml 的 ``[ui] scale`` 写死。
所有字号、边距、控件高度都从 ``px()`` / ``font()`` 出来，改一个数全界面一致，
不会出现「正文变大了、行高还是老的」这种错位。

两个调用顺序不能颠倒：
- ``apply_policy()`` 必须在 QApplication 之前（缩放策略是进程级的）；
- ``ui_scale()`` / ``px()`` 必须在 QApplication 之后（要先有屏幕）。

字体引擎也在 ``apply_policy()`` 里定：Windows 上默认换 FreeType，原因见
``_prefer_freetype()``。
"""

from __future__ import annotations

import os
import sys

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QGuiApplication

# 一档一档加，别一步到位：1.08 大约让 13px → 14px、12px → 13px
STEP_HIDPI = 1.08       # dpr ≥ 1.75（4K / 200%）
STEP_MIDDPI = 1.04      # dpr ≥ 1.30（150%）
MIN_SCALE, MAX_SCALE = 0.75, 2.0

_override: float | None = None
_cached: float | None = None


def apply_policy() -> None:
    """允许非整数缩放因子。必须在 QApplication 创建之前调用。

    Qt6 默认就是 PassThrough，这里显式写一遍是为了防止将来有人改成 Round：
    150% 下 Round 会把 dpr 凑成 2 再让系统缩回去，字就糊了。

    顺便把字体引擎定下来（Windows → FreeType），这一步也只能在 QApplication
    之前做。
    """
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    _prefer_freetype()


def _prefer_freetype() -> None:
    """Windows 上改用 FreeType 渲染字体，别用 DirectWrite。

    4K/200% 上 DirectWrite 画中文偏细，笔画边缘还带红蓝子像素彩边，眼睛收到
    的就是「笔画断断续续、墨不够」。同样的字号换成 FreeType（灰度抗锯齿）
    笔画覆盖率实测高 15% 上下、彩边归零，字宽只差 ±1%，所以布局不用动。

    ``VT_FONT_ENGINE=directwrite`` 可以退回原样；已经自己指定了
    ``QT_QPA_PLATFORM``（offscreen 测试、或命令行 -platform）就不再插手。
    """
    if sys.platform != "win32":
        return
    mode = os.environ.get("VT_FONT_ENGINE", "auto").strip().lower()
    if mode in ("directwrite", "dw", "off", "0", "no"):
        return
    cur = os.environ.get("QT_QPA_PLATFORM", "").strip()
    if cur and not cur.startswith("windows"):
        return                       # offscreen / minimal：测试要可复现，别抢
    if "fontengine" in cur:
        return                       # 别人已经写死引擎了
    os.environ["QT_QPA_PLATFORM"] = (cur or "windows") + ":fontengine=freetype"


def set_scale(value: float | None) -> None:
    """写死缩放系数（0 / None = 自动）。要在建界面之前调用。"""
    global _override, _cached
    value = float(value or 0.0)
    _override = min(MAX_SCALE, max(MIN_SCALE, value)) if value > 0 else None
    _cached = None


def _auto_scale() -> float:
    app = QGuiApplication.instance()
    if app is None:
        return 1.0
    # offscreen / minimal 是测试和渲染用的假屏幕，尺寸要可复现，一律按 1:1
    if app.platformName() in ("offscreen", "minimal"):
        return 1.0
    dpr = 1.0
    screen = app.primaryScreen()
    if screen is not None:
        dpr = float(screen.devicePixelRatio())
    if dpr >= 1.75:
        return STEP_HIDPI
    if dpr >= 1.30:
        return STEP_MIDDPI
    return 1.0


def ui_scale() -> float:
    """当前界面缩放系数。首次调用后缓存，避免每画一次字都去问屏幕。"""
    global _cached
    if _cached is not None:
        return _cached

    env = os.environ.get("VT_UI_SCALE", "").strip()
    if env:
        try:
            value = float(env)
        except ValueError:
            value = 0.0
        if value > 0:
            _cached = min(MAX_SCALE, max(MIN_SCALE, value))
            return _cached
    if _override is not None:
        _cached = _override
        return _cached

    _cached = _auto_scale()
    return _cached


def px(value: float) -> int:
    """逻辑像素 → 缩放后的整数像素。取整是为了让字落在整像素上，不发虚。"""
    return max(1, int(round(float(value) * ui_scale())))


def font(size_px: float, *, bold: bool = False, family: str = "") -> QFont:
    """按像素字号取字体。用像素而不是 pt，是因为 pt 换算后容易出 .5 像素。"""
    f = QFont(family) if family else QFont()
    f.setPixelSize(px(size_px))
    f.setBold(bold)
    return f


def describe() -> str:
    """给日志/截图用的说明，排查「怎么和设计稿不一样」时有用。"""
    app = QGuiApplication.instance()
    screen = app.primaryScreen() if app is not None else None
    dpr = screen.devicePixelRatio() if screen is not None else 1.0
    return f"ui_scale={ui_scale():.2f} dpr={dpr:.2f}"
