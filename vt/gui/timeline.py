"""时间轴视图：大画面 + 一条语音段时间轴，点哪句看哪句、播哪句。

每句话就是轴上的一段色块，长度＝时长，原文直接写在块里；译文只在上方浮层里显示，
不重复一遍。点中某句会把轴放大到读得清原文，同时把浮层切成编辑态。
表格视图仍然保留，菜单里可以切回去。
"""

from __future__ import annotations

import bisect

from PyQt6.QtCore import (QElapsedTimer, QPoint, QPointF, QRectF, Qt, QTimer,
                          pyqtSignal)
from PyQt6.QtGui import (QColor, QFontMetrics, QPainter, QPen, QPolygonF)
from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QScrollArea,
                             QSizePolicy, QToolTip, QVBoxLayout, QWidget)

from .dpi import font as ui_font
from .overlay import CueOverlay

TOP = 4              # 语音段离顶边的距离
SEG_H = 30           # 语音段
AXIS_H = 20          # 刻度
TRACK_H = TOP + SEG_H + AXIS_H
PAD = 14             # 左右留白，第一句不会贴着边缘
MIN_PPS, MAX_PPS = 0.15, 90.0
DRAG_PX = 10         # 死区：移动不到这么多像素算点击，别一抖就把整句挪走
EDGE_PX = 6          # 色块左右这几像素是改时间的把手
MIN_DRAG_W = 12      # 比这还窄的块只能点，拖不动（长视频全览时一句就几像素）
MIN_CUE = 0.20       # 拖到最短保留 0.2 秒：再短就没法读了
SEEK_JUMP = 0.75     # 位置一次跨这么多秒 = 用户跳转了（不是连续播放）

C_SEG = "#2f6fed"        # 已译：明显的主色
C_SEG_SEL = "#1c4fd8"
C_FLAG = "#d97706"       # 需检查
C_PENDING = "#c7ced9"    # 只有原文 / 待译
C_PLAY = "#0b8a6b"       # 播放头
C_MUTED = "#6e7681"
C_LINE = "#eceef2"


def fmt(sec: float) -> str:
    sec = max(0.0, float(sec))
    m = int(sec // 60)
    return f"{m:02d}:{sec - m * 60:04.1f}"


def fmt_short(sec: float) -> str:
    """刻度用：整分钟不要小数点，30 秒这种才带。"""
    sec = max(0, int(round(sec)))
    m, s = divmod(sec, 60)
    return f"{m:d}:{s:02d}"


class TimelineWidget(QWidget):
    """一条时间轴：语音段（长度＝时长×比例）+ 刻度。原文写在段里，译文看浮层。

    键盘：← → 上一条/下一条（只选中，不播），Enter 播这一条，空格播放/暂停。
    右键某一段弹出快捷菜单（试听 / 编辑 / 重译 / 重识 / 撤销）。
    鼠标：拖色块 = 搬家（保持时长），拖左右边缘 = 改起止，拖空白 = 平移；
          滚轮平移、Ctrl+滚轮缩放（锚在光标处）。
    """

    cueClicked = pyqtSignal(int)         # 第几条（1 起）
    cueDoubleClicked = pyqtSignal(int)   # 双击：只播这一句
    seekRequested = pyqtSignal(float)
    stepRequested = pyqtSignal(int)      # ←/→，参数是 ±1
    playCueRequested = pyqtSignal(int)   # Enter
    playToggleRequested = pyqtSignal()   # 空格
    cueMenuRequested = pyqtSignal(int, QPoint)   # 右键：哪一条 + 弹出位置
    zoomRequested = pyqtSignal(float, float)     # 缩放倍数 + 锚点秒数
    panRequested = pyqtSignal(int)               # 横向平移像素（正 = 往右滚）
    cueDragStarted = pyqtSignal(int)             # 开始拖某条（先存撤销快照）
    cueTimesChanged = pyqtSignal(int)            # 拖完：数据变了，该刷新表格了

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cues: list = []
        self.duration = 0.0
        self.position = 0.0
        self.selected = 0
        self.current = 0
        self.pps = 6.0                    # 每秒多少像素
        self._hover = 0
        self._hover_edge = ""
        self._drag: dict | None = None
        self._tip_idx = 0                 # 当前弹着提示的是哪条，同一块内移动不重弹
        self._tip_text = ""
        self._viewport = 600
        self._manual_zoom = False
        # 刻度和块内文字都用像素字号：缩放后不会出现 .5 像素的字
        self._f_axis = ui_font(11)
        # 语音段里内嵌的原文：比刻度字大一点，压在 22px 高的色块里还能居中
        self._f_seg = ui_font(12)
        self.setMouseTracking(True)
        self.setFixedHeight(TRACK_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # 点一下就拿到焦点，←/→/空格/Enter 才能在轴上用；焦点跑到浮层输入框时自然失效
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # 注意：别给轴设 setToolTip()。块上的原文/译文提示是手写的 QToolTip，
        # 控件自带的 tooltip 会跟它轮流冒出来，看起来就是"一直闪"。快捷说明
        # 改挂在下方状态行上（见 TimelinePage）。

    # ---------------- 数据 ----------------

    def set_cues(self, cues, duration: float = 0.0) -> None:
        self.cues = list(cues)
        if duration:
            self.duration = float(duration)
        elif self.cues:
            self.duration = max(self.duration, self.cues[-1].end)
        self._relayout()
        self.update()

    def set_duration(self, duration: float) -> None:
        if duration and abs(duration - self.duration) > 0.05:
            self.duration = float(duration)
            self._relayout()
            self.update()

    def _relayout(self) -> None:
        # 时长从"未知"变成已知时，之前按 1 秒算出来的缩放要重来一遍
        if not self._manual_zoom:
            self._fit()
        else:
            self._resize_canvas()

    def set_position(self, sec: float) -> None:
        old = self.current
        self.position = max(0.0, float(sec))
        self.current = self._cue_at(self.position)
        if self.current != old or self.isVisible():
            self.update()

    def set_selected(self, idx: int) -> None:
        if idx != self.selected:
            self.selected = idx
            self.update()

    def set_viewport_width(self, w: int) -> None:
        self._viewport = max(200, int(w))
        if not self._manual_zoom:
            self._fit()
        else:
            self._resize_canvas()

    def zoom(self, factor: float, anchor_sec: float | None = None) -> None:
        target = self.pps * factor
        if target <= self._fit_pps() + 1e-9:
            # 缩到底就等于"适应"：再缩下去只是右边多一块留白，没有信息
            self._manual_zoom = False
            self._fit()
            return
        self._manual_zoom = True
        self.pps = min(MAX_PPS, max(MIN_PPS, target))
        self._resize_canvas()
        self.update()

    def fit(self) -> None:
        self._manual_zoom = False
        self._fit()

    def set_pps(self, pps: float) -> None:
        """直接定每秒像素数（点段放大用）。"""
        self._manual_zoom = True
        self.pps = min(MAX_PPS, max(MIN_PPS, float(pps)))
        self._resize_canvas()
        self.update()

    def _fit_pps(self) -> float:
        """铺满一屏所需的每秒像素数（也就是缩放的底线）。"""
        if self.duration <= 0:
            # 还不知道多长：先给个正常密度，等 set_duration 再算
            return 6.0
        return min(MAX_PPS, max(MIN_PPS, (self._viewport - PAD * 2) / self.duration))

    def _fit(self) -> None:
        self.pps = self._fit_pps()
        self._resize_canvas()

    def _resize_canvas(self) -> None:
        w = int(PAD * 2 + max(self.duration, 0.0) * self.pps)
        self.setFixedWidth(max(self._viewport, w, 200))

    # ---------------- 坐标 ----------------

    def x_of(self, sec: float) -> float:
        return PAD + max(0.0, sec) * self.pps

    def sec_at(self, x: float) -> float:
        return max(0.0, (x - PAD) / self.pps) if self.pps else 0.0

    def _cue_at(self, sec: float) -> int:
        """播放位置落在哪一条（间隙就算上一条，字幕不要闪）。"""
        if not self.cues:
            return 0
        starts = [c.start for c in self.cues]
        i = bisect.bisect_right(starts, sec) - 1
        if i < 0:
            return self.cues[0].idx
        cue = self.cues[min(i, len(self.cues) - 1)]
        if sec <= cue.end + 0.9 or i == len(self.cues) - 1:
            return cue.idx
        return self.cues[min(i + 1, len(self.cues) - 1)].idx

    def cue_at_x(self, x: float) -> int:
        """点中的是哪一条。全览时一条只有一两像素，按像素距离放宽到 4px。"""
        sec = self.sec_at(x)
        for c in self.cues:
            if c.start - 0.12 <= sec <= c.end + 0.05:
                return c.idx
        best, dist = 0, None
        for c in self.cues:
            x0, x1 = self.x_of(c.start), self.x_of(c.end)
            d = x0 - x if x < x0 else (x - x1 if x > x1 else 0.0)
            if dist is None or d < dist:
                best, dist = c.idx, d
        return best if dist is not None and dist <= 4.0 else 0

    # ---------------- 绘制 ----------------

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), QColor("#ffffff"))

        if not self.cues:
            p.setPen(QColor(C_MUTED))
            p.setFont(ui_font(13))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "还没有识别结果：导入视频后，这里会按时间铺开每一句")
            return

        self._paint_segments(p)
        self._paint_axis(p)
        self._paint_playhead(p)

    def _seg_rect(self, c) -> QRectF:
        x0 = self.x_of(c.start)
        w = max(4.0, self.x_of(c.end) - x0 - 1)
        return QRectF(x0, TOP + 4, w, SEG_H - 8)

    def _paint_segments(self, p: QPainter) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        for c in self.cues:
            r = self._seg_rect(c)
            if r.left() > self.width():
                break
            if c.flags:
                color = C_FLAG
            elif (c.translation or "").strip():
                color = C_SEG
            else:
                color = C_PENDING
            p.setBrush(QColor(color))
            p.drawRoundedRect(r, 3.5, 3.5)

            if c.idx == self.current and c.idx != self.selected:
                p.setBrush(QColor(255, 255, 255, 150))
                p.drawRoundedRect(r, 3.5, 3.5)

            # 段里只放原文：译文在浮层里已经有了
            # 放大后一眼能看出这段在说什么，不用先点开
            pale = c.idx == self.current and c.idx != self.selected
            self._paint_seg_text(p, r, c, color, pale)

            if c.idx == self.selected:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(C_SEG_SEL), 2))
                p.drawRoundedRect(r.adjusted(-1, -1, 1, 1), 4.5, 4.5)
                p.setPen(Qt.PenStyle.NoPen)

        if self._hover and self._hover != self.selected:
            for c in self.cues:
                if c.idx == self._hover:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(C_SEG_SEL), 1.4))
                    p.drawRoundedRect(self._seg_rect(c).adjusted(-1, -1, 1, 1), 4.5, 4.5)
                    p.setPen(Qt.PenStyle.NoPen)
                    break

    def _paint_seg_text(self, p: QPainter, r: QRectF, c, color: str,
                        pale: bool = False) -> None:
        """把原文压在色块里。块太窄就只留纯色，缩到全览时不至于糊成一片。

        pale：当前播放的那条但没被选中，块上盖过一层白蒙版，字得跟着换深色。
        """
        text = " ".join((c.text or "").split())     # SRT 里可能带换行，单行画不下
        if not text or r.width() < 44:
            return
        fm = QFontMetrics(self._f_seg)
        inner = r.adjusted(6, 0, -6, 0)
        if inner.width() < 18:
            return
        p.setFont(self._f_seg)
        p.setPen(QColor("#1f2328" if (color == C_PENDING or pale) else "#ffffff"))
        p.drawText(inner, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   fm.elidedText(text, Qt.TextElideMode.ElideRight, int(inner.width())))
        p.setPen(Qt.PenStyle.NoPen)

    def _paint_axis(self, p: QPainter) -> None:
        y = TOP + SEG_H
        p.setPen(QPen(QColor(C_LINE), 1))
        p.drawLine(0, y, self.width(), y)
        p.setFont(self._f_axis)

        step = self._tick_step()
        t = 0.0
        while t <= self.duration + 0.01:
            x = self.x_of(t)
            if x > self.width():
                break
            p.setPen(QPen(QColor("#d8dce3"), 1))
            p.drawLine(int(x), y, int(x), y + 4)
            p.setPen(QColor("#9aa3af"))
            p.drawText(QPoint(int(x) + 3, y + 16), fmt_short(t))
            t += step

    def _tick_step(self) -> float:
        for step in (1, 2, 5, 10, 15, 30, 60, 120, 300, 600):
            if step * self.pps >= 54:
                return float(step)
        return 900.0

    def _paint_playhead(self, p: QPainter) -> None:
        x = self.x_of(self.position)
        if x < -2 or x > self.width() + 2:
            return
        p.setPen(QPen(QColor(C_PLAY), 1.6))
        p.drawLine(QPointF(x, TOP - 2), QPointF(x, self.height() - 2))
        # 顶上的小三角压住段的上沿：段从 TOP+4 开始，三角尖落到 TOP+5
        tri = QPolygonF([QPointF(x - 5, 0), QPointF(x + 5, 0), QPointF(x, TOP + 5)])
        p.setBrush(QColor(C_PLAY))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(tri)

    # ---------------- 交互 ----------------

    def mouseMoveEvent(self, event) -> None:
        x = event.position().x()
        d = self._drag
        if d is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            dx = x - d["x0"]
            if (not d["active"] and d["mode"] != "none"
                    and abs(dx) >= DRAG_PX):
                d["active"] = True
                # 死区这段位移不算：块从激活处起算，不会"啪"地跳到鼠标前面
                d["d0"] = dx
                if d["mode"] != "pan":
                    self.cueDragStarted.emit(d["idx"])     # app 在这里存撤销快照
                    self.setCursor(Qt.CursorShape.SizeHorCursor if d["mode"] == "times"
                                   else Qt.CursorShape.ClosedHandCursor)
            if d["active"]:
                if d["mode"] == "pan":
                    step = int(dx)
                    if step:
                        self.panRequested.emit(-step)      # 往右拖 → 视口往回走
                        d["x0"] += step
                else:
                    self._drag_times(dx - d.get("d0", 0.0))
                    self._drag_tip(d["idx"], event.globalPosition().toPoint())
                self.update()
                return

        idx = self.cue_at_x(x)
        edge = self._edge_at(idx, x) if idx else ""
        if idx != self._hover or edge != self._hover_edge:
            self._hover, self._hover_edge = idx, edge
            if edge:
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif idx:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            elif self.width() > self._viewport:
                self.setCursor(Qt.CursorShape.OpenHandCursor)   # 空白处可以拖着平移
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        if d is None:
            if idx:
                self._show_cue_tip(idx, event.globalPosition().toPoint())
            else:
                self._hide_cue_tip()
        super().mouseMoveEvent(event)

    def _show_cue_tip(self, idx: int, pos) -> None:
        """块上显示原文/译文。同一条、同样的字不重复弹。

        每次鼠标移动都 showText 会让 Qt 反复隐藏再重建提示，看起来在闪；
        而且会和控件自带的 tooltip 轮流冒出来，所以才把 setToolTip 挪走了。
        传整条轴的矩形，提示在轴内移动时就不会自己消失。
        """
        c = next((x for x in self.cues if x.idx == idx), None)
        if c is None:
            return
        text = f"{fmt(c.start)} – {fmt(c.end)}（{c.end - c.start:.1f}s）\n{c.text}"
        if (c.translation or "").strip():
            text += f"\n{c.translation}"
        if idx == self._tip_idx and text == self._tip_text:
            return
        self._tip_idx, self._tip_text = idx, text
        QToolTip.showText(pos, text, self, self.rect())

    def _hide_cue_tip(self, *, force: bool = False) -> None:
        if not force and not (self._tip_idx or self._tip_text):
            return
        self._tip_idx, self._tip_text = 0, ""
        QToolTip.hideText()

    def _drag_tip(self, idx: int, pos) -> None:
        """拖动时跟着光标报时间：不看刻度也知道拖到几秒了。"""
        c = next((x for x in self.cues if x.idx == idx), None)
        if c is None:
            return
        QToolTip.showText(pos, f"{fmt(c.start)} – {fmt(c.end)}  ·  "
                               f"{c.end - c.start:.1f}s", self)

    def leaveEvent(self, event) -> None:
        if self._hover:
            self._hover, self._hover_edge = 0, ""
            self.update()
        self._hide_cue_tip(force=True)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._hide_cue_tip(force=True)      # 按下去就别让原文提示挡着拖动
        x = event.position().x()
        idx = self.cue_at_x(x)
        d = {"mode": "pan", "idx": idx, "edge": "", "x0": x,
             "start0": 0.0, "end0": 0.0, "active": False, "d0": 0.0}
        if idx:
            c = next(c for c in self.cues if c.idx == idx)
            if self._seg_rect(c).width() < MIN_DRAG_W:
                # 长视频全览时一句只剩一两像素：拖它只会把时间改得莫名其妙，
                # 老老实实当点击用（放大后再拖）
                d["mode"] = "none"
            else:
                d["edge"] = self._edge_at(idx, x)
                d["mode"] = "times" if d["edge"] else "move"
                d["start0"], d["end0"] = c.start, c.end
            self.selected = idx          # 按下去先高亮：拖动中不换浮层，别让轴跳缩放
            self.update()
        self._drag = d
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        d, self._drag = self._drag, None
        if d is None:
            return
        self._hide_cue_tip(force=True)      # 拖完把时间提示收掉
        if d["active"]:
            if d["mode"] != "pan":
                self.cueTimesChanged.emit(d["idx"])       # 拖完了，app 落数据、刷新表格
            self._hover_edge = ""
            self.setCursor(Qt.CursorShape.PointingHandCursor if d["idx"]
                           else Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        # 没拖动 = 一次点击
        if d["idx"]:
            self.cueClicked.emit(d["idx"])
        else:
            self.seekRequested.emit(self.sec_at(event.position().x()))
        event.accept()

    def _edge_at(self, idx: int, x: float) -> str:
        """落在色块左右那几像素上就是调边界；块太窄则整块拖，不拆边缘。"""
        if not idx:
            return ""
        c = next((x0 for x0 in self.cues if x0.idx == idx), None)
        if c is None:
            return ""
        r = self._seg_rect(c)
        if r.width() < EDGE_PX * 3:
            return ""
        if abs(x - r.left()) <= EDGE_PX:
            return "left"
        if abs(x - r.right()) <= EDGE_PX:
            return "right"
        return ""

    def _drag_times(self, dx: float) -> None:
        """拖动改时间：整块平移保持时长，或单独拉左/右边界。"""
        d = self._drag
        if d is None:
            return
        c = next((x for x in self.cues if x.idx == d["idx"]), None)
        if c is None:
            return
        dt = dx / self.pps if self.pps else 0.0
        if d["mode"] == "move":
            span = max(MIN_CUE, d["end0"] - d["start0"])
            ns = max(0.0, d["start0"] + dt)
            if self.duration:
                ns = min(ns, max(0.0, self.duration - span))
            c.start, c.end = ns, ns + span
        elif d["edge"] == "left":
            c.start = max(0.0, min(d["start0"] + dt, d["end0"] - MIN_CUE))
        else:
            ne = d["end0"] + dt
            if self.duration:
                ne = min(ne, self.duration)
            c.end = max(d["start0"] + MIN_CUE, ne)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        idx = self.cue_at_x(event.position().x())
        if idx:
            self.cueDoubleClicked.emit(idx)

    def wheelEvent(self, event) -> None:
        """滚轮：默认横向平移；Ctrl 缩放（锚住光标下的时间）；Shift 快一点。"""
        dy = event.angleDelta().y() or event.angleDelta().x()
        if not dy:
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoomRequested.emit(1.25 if dy > 0 else 1 / 1.25,
                                    self.sec_at(event.position().x()))
        else:
            step = dy * (2.0 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1.0)
            self.panRequested.emit(int(-step))
        event.accept()

    def contextMenuEvent(self, event) -> None:
        """右键：给这条字幕弹出快捷菜单；点在空白处就只问"从这里播"。"""
        idx = self.cue_at_x(event.pos().x())
        self.cueMenuRequested.emit(idx, event.globalPos())
        event.accept()

    def step_idx(self, delta: int) -> int:
        """←/→ 的目标：当前那条（没选中就跟播放头）往前/后挪一格，到头就停住。"""
        if not self.cues:
            return 0
        cur = self.selected or self.current or self.cues[0].idx
        i = next((k for k, c in enumerate(self.cues) if c.idx == cur), 0)
        return self.cues[min(max(0, i + delta), len(self.cues) - 1)].idx

    def keyPressEvent(self, event) -> None:
        k = event.key()
        if k in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.stepRequested.emit(-1 if k == Qt.Key.Key_Left else 1)
        elif k in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            if self.selected:
                self.playCueRequested.emit(self.selected)
        elif k == Qt.Key.Key_Space:
            self.playToggleRequested.emit()
        else:
            super().keyPressEvent(event)
            return
        event.accept()


class TimelinePage(QWidget):
    """右侧主区：大画面（浮层贴在画面下沿）+ 时间轴。"""

    cueSelected = pyqtSignal(int)        # 单击语音段：只选中 + 换浮层，不播放
    cueActivated = pyqtSignal(int)       # 双击：只播这一句
    seekRequested = pyqtSignal(float)
    undoRequested = pyqtSignal()         # 撤销上一次重译/重识
    playToggleRequested = pyqtSignal()   # 空格：播放 / 暂停
    cueMenuRequested = pyqtSignal(int, QPoint)   # 右键某一段（0 = 空白处）
    cueDragStarted = pyqtSignal(int)     # 开始拖某条：先存撤销快照
    cueTimesChanged = pyqtSignal(int)    # 拖完：起止时间变了

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("TimelinePage")
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        # 视频区：播放器由主窗口搬进来（同一个播放器，不能有两路声音）。
        # 外面套一层 host，浮层就贴在它下沿 —— 没有视频时浮层照样能编辑。
        wrap = QWidget()
        wrap_l = QVBoxLayout(wrap)
        wrap_l.setContentsMargins(12, 12, 12, 8)
        wrap_l.setSpacing(0)
        self.video_host = QWidget()
        self.video_host.setObjectName("VideoHost")
        self.video_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.video_box = QVBoxLayout(self.video_host)
        self.video_box.setContentsMargins(0, 0, 0, 0)
        self.video_box.setSpacing(0)
        # 纯音频只有 26px 控制条：用它把控制条顶在上边，别漂到画面中间
        self._tail = QWidget()
        self._tail.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self._tail.hide()
        wrap_l.addWidget(self.video_host)
        box.addWidget(wrap, 1)

        self._player: QWidget | None = None
        self.card = CueOverlay(self.video_host)
        self.card.closed.connect(self._on_card_closed)
        self.card.geometryDirty.connect(self._place_card)
        self.card.hide()

        tools = QHBoxLayout()
        tools.setContentsMargins(14, 0, 14, 4)
        tools.setSpacing(6)
        self.caption = QLabel("")            # 状态行（识别中/已译多少）；标题在面板表头
        self.caption.setObjectName("Muted")
        # 快捷说明挂在状态行上：轴上那块地方留给每句的原文/译文提示
        self.caption.setToolTip("←/→ 上一条下一条 · Enter 试听 · 空格播放/暂停 · 右键更多")
        self.progress = QLabel("")
        self.progress.setObjectName("Muted")
        self.btn_fit = QPushButton("适应")
        self.btn_fit.setObjectName("Link")
        self.btn_zoom_out = QPushButton("－")
        self.btn_zoom_out.setObjectName("Link")
        self.btn_zoom_in = QPushButton("＋")
        self.btn_zoom_in.setObjectName("Link")
        # 重译/重识会覆盖旧结果：留一根后悔药，别让人重打一遍
        self.btn_undo = QPushButton("↶ 撤销")
        self.btn_undo.setObjectName("Link")
        self.btn_undo.setVisible(False)
        for b in (self.btn_fit, self.btn_zoom_out, self.btn_zoom_in, self.btn_undo):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        tools.addWidget(self.caption)
        tools.addWidget(self.progress)
        tools.addStretch(1)
        tools.addWidget(self.btn_undo)
        tools.addWidget(self.btn_fit)
        tools.addWidget(self.btn_zoom_out)
        tools.addWidget(self.btn_zoom_in)
        box.addLayout(tools)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("TrackScroll")
        self.scroll.setWidgetResizable(False)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setFixedHeight(TRACK_H + 12)
        self.track = TimelineWidget()
        self.scroll.setWidget(self.track)
        self.track.cueClicked.connect(self._on_cue)
        self.track.cueDoubleClicked.connect(self._on_activate)
        self.track.seekRequested.connect(self._on_seek)
        self.track.stepRequested.connect(self._on_step)
        self.track.playCueRequested.connect(self._on_activate)
        self.track.playToggleRequested.connect(self.playToggleRequested)
        self.track.cueMenuRequested.connect(self.cueMenuRequested)
        self.track.zoomRequested.connect(self._zoom_at)
        self.track.panRequested.connect(self._pan)
        self.track.cueDragStarted.connect(self._drag_started)
        self.track.cueTimesChanged.connect(self._on_times_changed)
        box.addWidget(self.scroll)

        self.btn_zoom_in.clicked.connect(lambda: self._zoom_center(1.5))
        self.btn_zoom_out.clicked.connect(lambda: self._zoom_center(1 / 1.5))
        self.btn_fit.clicked.connect(self.track.fit)
        self.btn_undo.clicked.connect(self.undoRequested)
        self.card.editRequested.connect(self._on_card_edit)
        self.card.followRequested.connect(self._on_follow_requested)
        self.card.clear()
        self._follow = False              # 播放时才跟，暂停后视口听用户的
        self._pinned = 0                  # 播放中点名看的那条：卡片钉住，不跟播放跑
        self._follow_saved: bool | None = None      # 拖动时暂时关掉跟随
        # 用户刚手动滚过视口：短时间内别让播放头把视口抢回去
        self._manual = QElapsedTimer()
        self.scroll.horizontalScrollBar().actionTriggered.connect(
            lambda _a: self._manual.restart())      # 拖滚动条/滚轮（程序 setValue 不触发）

    # ---------------- 对外 ----------------

    def set_player(self, widget: QWidget) -> None:
        widget.setParent(self.video_host)
        self.video_box.addWidget(widget)
        self.video_box.addWidget(self._tail)
        self._player = widget
        self._sync_tail()
        self.card.raise_()
        self._place_card()

    def _sync_tail(self) -> None:
        """有画面就把弹簧收掉（否则会把画面挤小），纯音频才留着。"""
        self._tail.setVisible(not getattr(self._player, "has_video", False))

    def _place_card(self) -> None:
        """浮层贴在画面下沿居中；播放条在内嵌的左下角，给它让出位置。"""
        self._sync_tail()
        g = self.video_host.size()
        if g.width() < 120 or g.height() < 80:
            return
        w = min(720, max(240, g.width() - 28))
        self.card.setFixedWidth(w)
        h = min(self.card.sizeHint().height(), max(80, g.height() - 16))
        if getattr(self._player, "has_video", False):
            bottom = 44 if self.video_box.count() else 14   # 内嵌播放条占下方 34px
            y = max(6, g.height() - h - bottom)
        else:
            y = max(6, (g.height() - h) // 2)          # 纯音频：没画面，摆中间
        self.card.setGeometry((g.width() - w) // 2, y, w, h)

    def set_cues(self, cues, duration: float = 0.0, *, current: object = None) -> None:
        self.track.set_cues(cues, duration)
        done = sum(1 for c in cues if (c.translation or "").strip())
        total = len(cues)
        self.progress.setText(f"已译 {done}/{total}" if total else "")
        if not total:
            self.card.clear()
            return
        if self.card.editing:
            return                         # 用户正在改这一条，别被刷新冲掉
        idx = 0
        if current is not None:
            idx = current.idx
        elif self.track.selected:
            idx = self.track.selected
        elif self.track.current:
            idx = self.track.current
        else:
            idx = cues[0].idx
        if idx:
            self.show_cue(idx)

    def set_position(self, sec: float, *, sync_card: bool = True,
                     follow: bool = True) -> None:
        """更新播放头。sync_card=False 只挪轴、不抢当前选中的那条。

        follow=False 用于「数据刷新顺带同步一下位置」：识别/翻译过程中每 40ms
        都会刷一次，此时播放头还停在 0，若跟着滚动就会把用户正在看的后半段
        一次次拽回开头（缩放之后尤其明显）。
        """
        prev = self.track.position
        self.track.set_position(sec)
        if self.card.editing or not sync_card:
            if follow:
                self._follow_playhead()
            return
        if self._pinned and abs(sec - prev) > SEEK_JUMP:
            self._unpin()                  # 拖进度条 / 跳转：别把旧的那条钉在那儿
        cue = next((c for c in self.track.cues if c.idx == self.track.current), None)
        if cue is not None:
            if self._pinned and cue.idx != self._pinned:
                # 用户正盯着自己点的那一条：别用播放位置把它抢回去（会来回闪）
                self.card.set_frac(0.0)
                if follow:
                    self._follow_playhead()
                return
            if self._pinned:
                self._unpin()              # 播放走到这一句了，自然恢复跟随
            if cue.idx != self.card._idx:
                self.show_cue(cue.idx, reveal=False, pin=False)   # 播放自己走，别把收起的浮层顶回来
            if cue.start <= sec <= cue.end + 0.2:
                self.card.set_frac((sec - cue.start) / max(0.1, cue.end - cue.start))
            else:
                self.card.set_frac(0.0)
        if follow:
            self._follow_playhead()

    def show_cue(self, idx: int, *, editing: bool = False,
                 reveal: bool = True, pin: bool | None = None) -> None:
        """把浮层换成这一条。reveal=True 表示这次是用户自己点名要看的。

        点时间轴、点表格、←/→ 都算点名，收起过的浮层要重新露出来；播放跟到
        下一句（reveal=False）不算 —— 刚点 ✕ 收掉又弹回来会很烦。

        正在播放时点名别的一条，就把卡片钉在那一条上（pin=True）：不钉的话
        下一次位置回调又把卡片换成播放中的那句，用户点了等于白点、字幕来回闪。
        """
        if reveal:
            self.card.set_muted(False)
        if pin is None:
            pin = reveal and self._follow      # 只有播放中才需要钉
        if pin:
            self._pinned = idx
        elif reveal:
            self._pinned = 0
        self.card.set_pinned(bool(self._pinned) and self._pinned == idx)
        self.track.set_selected(idx)
        cue = next((c for c in self.track.cues if c.idx == idx), None)
        if cue is not None:
            self.card.set_cue(cue, editing=editing)

    def _unpin(self) -> None:
        """解除钉住：卡片重新跟着播放走（按钮 / 播到该句 / 跳转 / 暂停）。"""
        if not self._pinned:
            return
        self._pinned = 0
        self.card.set_pinned(False)

    def _on_follow_requested(self) -> None:
        self._unpin()
        idx = self.track.current
        if idx:
            self.show_cue(idx, reveal=False, pin=False)

    def _on_seek(self, sec: float) -> None:
        """点轴上空白处跳转：也算"回到跟着播放"，别把旧的那条钉在那儿。"""
        self._unpin()
        self.seekRequested.emit(sec)

    def _on_activate(self, idx: int) -> None:
        """双击 / Enter 试听某条：主动跳过去了，不再需要钉住。"""
        self._unpin()
        self.cueActivated.emit(idx)

    def refresh(self, idx: int) -> None:
        """这一条的数据变了（重译/重识回来）：原地刷新，编辑态保持不变。"""
        cue = next((c for c in self.track.cues if c.idx == idx), None)
        if cue is not None:
            self.card.refresh(cue)

    def hide_card(self) -> None:
        """收起浮层（换视图 / 换任务）：正在改的那条先落盘，再清空。"""
        self._unpin()
        self.card.end_edit(commit=True)
        self.card.clear()

    def follow_playhead(self, on: bool) -> None:
        self._follow = on
        if not on:
            self._unpin()        # 暂停了：松开钉子，下次播放重新跟着走

    def set_undo(self, hint: str = "") -> None:
        """有可撤销的重译/重识时才露出按钮，hint 直接当 tooltip。"""
        self.btn_undo.setVisible(bool(hint))
        if hint:
            self.btn_undo.setToolTip(hint)

    # ---------------- 内部 ----------------

    def _on_card_edit(self, idx: int) -> None:
        """点浮层本身：切到编辑态，但不挪动时间轴（用户只是想改这一条）。"""
        cue = next((c for c in self.track.cues if c.idx == idx), None)
        if cue is None:
            return
        self._pinned = 0            # 编辑态自己会挡住播放跟随，钉子用不上了
        self.track.set_selected(idx)
        self.card.begin_edit(cue)
        self.cueSelected.emit(idx)

    def _on_step(self, delta: int) -> None:
        """←/→：选中上一条/下一条并滚过去，不播放（试听交给 Enter 或双击）。"""
        idx = self.track.step_idx(delta)
        if not idx:
            return
        if self.card.editing:
            self.card.end_edit(commit=True)      # 万一还在改，先落盘再换
        self.show_cue(idx)
        cue = next((c for c in self.track.cues if c.idx == idx), None)
        if cue is not None:
            self._scroll_to(cue.start)
        self.cueSelected.emit(idx)

    def _on_cue(self, idx: int) -> None:
        """单击语音段：只选中、把浮层换成这一条。不播放，也不进编辑。

        缩放和视口一律不动：点在哪儿就停在哪儿，不会突然放大或滚到这句。
        想放大用滚轮（Ctrl 以光标为锚），想定位用双击或 Enter 试听。
        焦点留在轴上，接着按 Enter 试听、空格播放 —— 以前点一下就把焦点送进
        文本框，接着按空格会把空格敲进原文里。
        """
        cue = next((c for c in self.track.cues if c.idx == idx), None)
        if cue is None:
            return
        self.show_cue(idx)
        self.track.setFocus()
        self.cueSelected.emit(idx)

    # ---------------- 缩放 / 平移 / 拖拽时间 ----------------

    def _zoom_at(self, factor: float, anchor: float) -> None:
        """缩放但让 anchor 秒数停在视口原处，不然内容会从眼前溜走。"""
        bar = self.scroll.horizontalScrollBar()
        old_x = self.track.x_of(anchor) - bar.value()
        self.track.zoom(factor)
        bar.setValue(max(0, min(bar.maximum(), int(self.track.x_of(anchor) - old_x))))

    def _zoom_center(self, factor: float) -> None:
        """工具条上的 ＋/－：拿视口中心当锚点。"""
        bar = self.scroll.horizontalScrollBar()
        center = bar.value() + self.scroll.viewport().width() // 2
        self._zoom_at(factor, self.track.sec_at(center))

    def _pan(self, dx: int) -> None:
        bar = self.scroll.horizontalScrollBar()
        bar.setValue(max(0, min(bar.maximum(), bar.value() + dx)))
        self._manual.restart()        # 用户自己滚的，别让播放头立刻抢回来

    def _drag_started(self, idx: int) -> None:
        """拖动期间别让播放头把视口滚走，否则手感会漂。"""
        self._follow_saved = self._follow
        self._follow = False
        self.cueDragStarted.emit(idx)

    def _on_times_changed(self, idx: int) -> None:
        """拖完了：浮层时间标签跟着改，再交给主窗口落数据。"""
        cue = next((c for c in self.track.cues if c.idx == idx), None)
        if cue is None:
            return
        if getattr(self, "_follow_saved", None) is not None:
            self._follow, self._follow_saved = self._follow_saved, None
        if self.card.editing:
            self.card.end_edit(commit=True)
        if getattr(self.card, "_idx", 0) == idx:
            self.card.refresh(cue)
        else:
            self.show_cue(idx)          # 拖的和浮层不是同一条：换过来
        self.cueTimesChanged.emit(idx)

    def _on_card_closed(self) -> None:
        # 收起编辑面板，回到"跟随播放"的只读状态
        idx = self.track.selected or self.track.current
        if idx:
            self.show_cue(idx, reveal=False)   # 刚收起来的，别再自己弹回去
        self.track.setFocus()        # Esc 收起后焦点还给轴，←/→ 能立刻接着用

    def _scroll_to(self, sec: float) -> None:
        bar = self.scroll.horizontalScrollBar()
        view = self.scroll.viewport().width()
        bar.setValue(max(0, min(bar.maximum(), int(self.track.x_of(sec) - view * 0.25))))

    def _follow_playhead(self) -> None:
        """播放头在视口里、快到边缘时才轻推一格。

        跑到视口外就完全不动作：那是用户自己滚去看别处了，硬把播放头拽回
        视口反而会打断他正在看的段落（翻译、校对时最常见的操作）。
        """
        if not self._follow:
            return
        if self._pinned:
            return                     # 用户正盯着点开的那条：视口别自己跑
        bar = self.scroll.horizontalScrollBar()
        if bar.maximum() <= 0:
            return
        if self._manual.isValid() and self._manual.elapsed() < 800:
            return                     # 刚手动滚过：先让手指头说话
        view = self.scroll.viewport().width()
        x = self.track.x_of(self.track.position)
        left, right = bar.value(), bar.value() + view
        if x < left or x > right:
            return                     # 不在视口内：不强行拉回来
        if x < left + 40:
            bar.setValue(max(0, int(x - view * 0.25)))
        elif x > right - 60:
            bar.setValue(min(bar.maximum(), int(x - view * 0.4)))

    def show_playhead(self) -> None:
        """开始播放时用一次：只在播放头看不见时才滚过去，否则一按播放就跳。"""
        if self._pinned:
            return                     # 钉住某条时别把用户看的这一段滚走
        bar = self.scroll.horizontalScrollBar()
        if bar.maximum() <= 0:
            return
        self._manual.invalidate()
        view = self.scroll.viewport().width()
        x = self.track.x_of(self.track.position)
        if bar.value() <= x <= bar.value() + view:
            return
        bar.setValue(max(0, min(bar.maximum(), int(x - view * 0.3))))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.track.set_viewport_width(self.scroll.viewport().width())
        self._place_card()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # 第一次显示时 scroll 才拿到真实宽度，补一次，否则右边会留一块灰底
        QTimer.singleShot(0, lambda: self.track.set_viewport_width(
            self.scroll.viewport().width()))
        QTimer.singleShot(0, self._place_card)

    def update_card_progress(self, cue_start: float, cue_end: float, pos: float) -> None:
        span = max(0.1, cue_end - cue_start)
        self.card.set_frac((pos - cue_start) / span)
