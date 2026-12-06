"""视频上的浮层：当前这句的原文 + 译文，以及点中语音段后的编辑面板。

两副面孔、一个控件：
- 跟随模式（播放时）：只有三行，`#编号 · 时间 · 状态` + 原文 + 译文，压在画面下沿，
  不挡视线也不占版面；
- 编辑模式（点时间轴上的语音段）：原文和译文都能直接改，下面给「保存 / 重译 / 重识」。
  重译按改过的原文走，所以点按钮前会先把改动提交上去。

浮层由播放器负责摆位置（VideoPreview._place_overlay），自己只管内容和高度。
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit,
                             QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from .dpi import font as ui_font, px as ui_px

BG = QColor(11, 15, 22, 216)
BORDER = QColor(255, 255, 255, 34)
INK = "#eef2f8"
DIM = "#a9b8cc"
OK = "#3fcf92"
WARN = "#f0a350"

QSS = f"""
QWidget#CueOverlay {{ background: transparent; }}
QLabel#OvTag {{ color: #86b6ff; }}
QLabel#OvWhen {{ color: {DIM}; }}
QLabel#OvState {{ color: {DIM}; }}
QLabel#OvCap {{ color: #7e90a8; }}
QLabel#OvSrc {{ color: {DIM}; }}
QLabel#OvTr {{ color: {INK}; }}
QLabel#OvTip {{ color: #7e90a8; }}
QPlainTextEdit#OvEdit {{
    background: rgba(255, 255, 255, 22);
    border: 1px solid rgba(255, 255, 255, 44);
    border-radius: 6px;
    color: {INK};
    padding: 3px 6px;
    selection-background-color: #2f6fed;
}}
QPlainTextEdit#OvEdit:focus {{ border-color: #4a86f7; }}
QPushButton#OvBtn {{
    color: {INK};
    background: rgba(255, 255, 255, 20);
    border: 1px solid rgba(255, 255, 255, 46);
    border-radius: 6px;
    padding: 4px 12px;
}}
QPushButton#OvBtn:hover {{ background: rgba(255, 255, 255, 42); }}
QPushButton#OvBtn:disabled {{ color: rgba(238, 242, 248, 80); border-color: rgba(255,255,255,22); }}
QPushButton#OvPrimary {{ background: #2f6fed; border: 1px solid #2f6fed; font-weight: 500; }}
QPushButton#OvPrimary:hover {{ background: #2a63d4; }}
QPushButton#OvPrimary:disabled {{ background: rgba(47,111,237,90); border-color: transparent; }}
QPushButton#OvClose {{ color: {DIM}; border: none; background: transparent; padding: 0 4px; }}
QPushButton#OvClose:hover {{ color: #ffffff; background: rgba(255,255,255,26); border-radius: 5px; }}
QPushButton#OvFollow {{ color: #86b6ff; border: none; background: transparent; padding: 0 2px; }}
QPushButton#OvFollow:hover {{ color: #ffffff; }}
"""


def fmt(sec: float) -> str:
    sec = max(0.0, float(sec))
    m = int(sec // 60)
    return f"{m:02d}:{sec - m * 60:04.1f}"


def _font(size: float, bold: bool = False) -> QFont:
    """按像素字号取，跟着显示器密度缩放（见 dpi.py）。"""
    return ui_font(size, bold=bold)


class CueOverlay(QWidget):
    """画面下沿的当前句卡片 / 编辑面板。"""

    saved = pyqtSignal(int, str, str)          # 编号、原文、译文
    retranslateRequested = pyqtSignal(int)
    resegmentRequested = pyqtSignal(int)
    editRequested = pyqtSignal(int)            # 跟随模式下点卡片：打开这一段来改
    closed = pyqtSignal()
    followRequested = pyqtSignal()             # 点「跟随播放」：别盯着选中的那条，回到播放位置
    geometryDirty = pyqtSignal()               # 高度变了：让播放器重新摆一下

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("CueOverlay")
        self.setStyleSheet(QSS)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._idx = 0
        self._editing = False
        self._dirty = False
        self._loading = False
        self._muted = False        # 用户手动收起过：别让播放位置又把它弹出来
        self._pinned = False       # 播放中点开了别的一条：卡片钉住，不跟着播放跑
        self._frac = 0.0
        self._src_raw = ""
        self._tr_raw = ""
        self._full_src = ""
        self._full_tr = ""

        # 12 / 11 / 11 / 13 / 14 px ≈ 原 9 / 8.5 / 8 / 9.5 / 10.5 pt，
        # 换成像素是为了缩放后不出现 .5 像素的字
        self._f_tag = _font(12, True)
        self._f_when = _font(11)
        self._f_cap = _font(11)
        self._f_src = _font(13)
        self._f_tr = _font(14)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 9, 14, 10)
        root.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.tag = QLabel("#–")
        self.tag.setObjectName("OvTag")
        self.tag.setFont(self._f_tag)
        self.when = QLabel("")
        self.when.setObjectName("OvWhen")
        self.when.setFont(self._f_when)
        self.state = QLabel("")
        self.state.setObjectName("OvState")
        self.state.setFont(self._f_when)
        self.tip = QLabel("点这里或时间轴上的语音段可编辑")
        self.tip.setObjectName("OvTip")
        self.tip.setFont(self._f_cap)
        # 钉住别的一条时露出这个：一键回到"跟着播放走"
        self.btn_follow = QPushButton("跟随播放")
        self.btn_follow.setObjectName("OvFollow")
        self.btn_follow.setFont(self._f_cap)
        self.btn_follow.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_follow.setToolTip("回到正在播放的那一句")
        self.btn_follow.clicked.connect(self.followRequested.emit)
        self.btn_follow.hide()
        self.btn_close = QPushButton("✕")
        self.btn_close.setObjectName("OvClose")
        self.btn_close.setFixedSize(ui_px(20), ui_px(18))
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setToolTip("收起；点任意一段或按 ←/→ 再打开")
        head.addWidget(self.tag)
        head.addWidget(self.when)
        head.addWidget(self.state)
        head.addStretch(1)
        head.addWidget(self.btn_follow)
        head.addWidget(self.tip)
        head.addWidget(self.btn_close)
        root.addLayout(head)

        # ---- 跟随模式：只读两行，压住画面下沿 ----
        self._follow = QWidget(self)
        grid = QGridLayout(self._follow)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        cap_src = QLabel("ASR")
        cap_tr = QLabel("译文")
        for cap in (cap_src, cap_tr):
            cap.setObjectName("OvCap")
            cap.setFont(self._f_cap)
        self.lab_src = QLabel("")
        self.lab_src.setObjectName("OvSrc")
        self.lab_src.setFont(self._f_src)
        self.lab_src.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.lab_tr = QLabel("")
        self.lab_tr.setObjectName("OvTr")
        self.lab_tr.setFont(self._f_tr)
        self.lab_tr.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        grid.addWidget(cap_src, 0, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(self.lab_src, 0, 1)
        grid.addWidget(cap_tr, 1, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(self.lab_tr, 1, 1)
        grid.setColumnStretch(1, 1)
        root.addWidget(self._follow)

        # ---- 编辑模式：两个输入框 + 三个按钮 ----
        self._edit = QWidget(self)
        eb = QVBoxLayout(self._edit)
        eb.setContentsMargins(0, 0, 0, 0)
        eb.setSpacing(4)
        self.ed_src = QPlainTextEdit()
        self.ed_src.setObjectName("OvEdit")
        self.ed_src.setFixedHeight(ui_px(42))
        self.ed_src.setPlaceholderText("ASR 识别出的原文")
        self.ed_tr = QPlainTextEdit()
        self.ed_tr.setObjectName("OvEdit")
        self.ed_tr.setFixedHeight(ui_px(42))
        self.ed_tr.setPlaceholderText("译文")
        for ed in (self.ed_src, self.ed_tr):
            ed.setFont(self._f_src)
            ed.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            ed.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            ed.installEventFilter(self)      # 输入框会自己吃掉 Esc，见 eventFilter
        for cap_text, ed in (("ASR", self.ed_src), ("译文", self.ed_tr)):
            line = QHBoxLayout()
            line.setSpacing(8)
            cap = QLabel(cap_text)
            cap.setObjectName("OvCap")
            cap.setFont(self._f_cap)
            cap.setFixedWidth(ui_px(28))
            line.addWidget(cap, 0, Qt.AlignmentFlag.AlignTop)
            line.addWidget(ed, 1)
            eb.addLayout(line)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        self.btn_save = QPushButton("保存")
        self.btn_save.setObjectName("OvPrimary")
        self.btn_save.setToolTip("写回这一条（Ctrl+S），切到别的段也会自动保存")
        self.btn_retrans = QPushButton("重译")
        self.btn_retrans.setObjectName("OvBtn")
        self.btn_retrans.setToolTip("按当前设置重译这一条，用的是改过的原文")
        self.btn_reseg = QPushButton("重识")
        self.btn_reseg.setObjectName("OvBtn")
        self.btn_reseg.setToolTip("只把这一句的音频重新识别一遍（不动整片）")
        self.btn_reseg.setEnabled(False)
        for b in (self.btn_save, self.btn_retrans, self.btn_reseg):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hint = QLabel("改完按 Ctrl+S / 点保存")
        self.hint.setObjectName("OvTip")
        self.hint.setFont(self._f_cap)
        btns.addWidget(self.btn_save)
        btns.addWidget(self.btn_retrans)
        btns.addWidget(self.btn_reseg)
        btns.addSpacing(4)
        btns.addWidget(self.hint)
        btns.addStretch(1)
        eb.addLayout(btns)
        root.addWidget(self._edit)
        self._edit.setVisible(False)

        self.btn_save.clicked.connect(self.commit)
        self.btn_retrans.clicked.connect(self._on_retrans)
        self.btn_reseg.clicked.connect(self._on_reseg)
        self.btn_close.clicked.connect(self._on_close)
        self.ed_src.textChanged.connect(self._on_edited)
        self.ed_tr.textChanged.connect(self._on_edited)

        self.setFixedWidth(600)
        self.setVisible(False)

    # ---------------- 状态 ----------------

    @property
    def editing(self) -> bool:
        return self._editing

    @property
    def has_content(self) -> bool:
        return self._idx > 0

    # ---------------- 数据 ----------------

    def set_cue(self, cue, *, editing: bool | None = None) -> None:
        """换成另一条（播放跟随 / 点段打开）。有没保存的改动就先落盘。"""
        want = self._editing if editing is None else bool(editing)
        if self._editing and self._dirty:
            self.commit()                  # 换条 / 切回只读前，别丢改动
        if want != self._editing:
            self._apply_mode(want)
        self._cue = cue
        self._idx = cue.idx
        self._src_raw = (cue.text or "").strip()
        self._tr_raw = (cue.translation or "").strip()
        self._full_src = self._src_raw
        self._full_tr = self._tr_raw or "（这一条还没译出来）"

        self.tag.setText(f"#{cue.idx}")
        self.when.setText(f"{fmt(cue.start)} – {fmt(cue.end)}  ·  {cue.end - cue.start:.1f}s")
        self._set_state(cue)
        self._elide()
        if self._editing:
            self._load_editors()
        self.setVisible(not self._muted or self._editing)
        self.geometryDirty.emit()

    def clear(self) -> None:
        self._idx = 0
        self._cue = None
        self._editing = False
        self._dirty = False
        self._muted = False
        self._pinned = False
        self.btn_follow.hide()
        self._frac = 0.0
        self._src_raw = ""
        self._tr_raw = ""
        self._full_src = ""
        self._full_tr = ""
        self.tag.setText("#–")
        self.when.setText("")
        self.state.setText("")
        self.lab_src.setText("还没有识别结果")
        self.lab_tr.setText("导入视频后，这里会跟着时间轴显示当前这一句")
        self._apply_mode(False)
        self.setVisible(False)

    def refresh(self, cue) -> None:
        """同一条的数据变了（重译 / 重识回来了）：原地更新，保持编辑态。"""
        if cue is None or cue.idx != self._idx:
            return
        self.set_cue(cue, editing=self._editing)

    def begin_edit(self, cue) -> None:
        self._muted = False
        self.set_pinned(False)          # 编辑时不再钉住：改完就回到跟随
        self.set_cue(cue, editing=True)
        self.ed_tr.setFocus()
        self.ed_tr.selectAll()

    def end_edit(self, *, commit: bool = True) -> None:
        if commit:
            self.commit()
        else:
            self._dirty = False
        self._apply_mode(False)
        self.geometryDirty.emit()

    def set_busy(self, note: str = "") -> None:
        """重译/重识在跑：先锁住输入框，免得回来的结果盖掉正在打的字。"""
        busy = bool(note)
        for ed in (self.ed_src, self.ed_tr):
            ed.setReadOnly(busy)
        self.btn_save.setEnabled(not busy)
        self.hint.setText(note or "改完按 Ctrl+S / 点保存")

    def set_muted(self, on: bool = True) -> None:
        """收起浮层（跟随模式下点 ✕）。

        收起后连"播放跟到下一句"都不再冒出来 —— 否则刚收掉又弹回，等于没关。
        只有明确选中某一条（点时间轴、点表格、←/→）才重新露出来，那条路径走
        ``TimelinePage.show_cue(reveal=True)``。
        """
        self._muted = bool(on)
        if self._muted:
            self.hide()
            return
        if self._idx and not self._editing:
            self.show()
            self.geometryDirty.emit()

    def set_pinned(self, on: bool = True) -> None:
        """播放中点开了别的一条：卡片钉在那一条上，播放自己走也不换。

        钉住时露出「跟随播放」，点它（或播放真的走到这一句）就解除，见
        ``TimelinePage``。
        """
        self._pinned = bool(on)
        self.btn_follow.setVisible(self._pinned and not self._editing)
        self.tip.setVisible(not self._pinned and not self._editing)
        self.geometryDirty.emit()

    def _apply_mode(self, editing: bool) -> None:
        self._editing = editing
        self._edit.setVisible(editing)
        self._follow.setVisible(not editing)
        self.tip.setVisible(not editing and not self._pinned)
        self.btn_follow.setVisible(not editing and self._pinned)
        self.btn_close.setVisible(True)
        # 跟随模式下整张卡片就是个"改这一条"的按钮，给个手型光标提示能点
        self.setCursor(Qt.CursorShape.ArrowCursor if editing
                       else Qt.CursorShape.PointingHandCursor)
        self.setToolTip("" if editing else "点一下改这一条的原文和译文")
        self.geometryDirty.emit()

    def _load_editors(self) -> None:
        self._loading = True
        try:
            self.ed_src.setPlainText(self._src_raw)
            self.ed_tr.setPlainText(self._tr_raw)
            self.ed_tr.setPlaceholderText("这里填译文，留空表示还没译")
        finally:
            self._loading = False
        self._dirty = False

    def _set_state(self, cue) -> None:
        if cue.flags:
            self.state.setText("需检查")
            self.state.setStyleSheet(f"color:{WARN};")
        elif self._tr_raw:
            self.state.setText("已译")
            self.state.setStyleSheet(f"color:{OK};")
        else:
            self.state.setText("待译")
            self.state.setStyleSheet(f"color:{DIM};")

    def _elide(self) -> None:
        w = max(120, self.width() - 28 - 34)
        self.lab_src.setText(QFontMetrics(self._f_src).elidedText(
            self._full_src, Qt.TextElideMode.ElideRight, w))
        self.lab_tr.setText(QFontMetrics(self._f_tr).elidedText(
            self._full_tr, Qt.TextElideMode.ElideRight, w))
        self.lab_src.setToolTip(self._full_src)
        self.lab_tr.setToolTip(self._full_tr)

    def set_frac(self, frac: float) -> None:
        frac = min(1.0, max(0.0, float(frac)))
        if abs(frac - self._frac) > 0.004 or (frac in (0.0, 1.0) and frac != self._frac):
            self._frac = frac
            self.update()

    # ---------------- 编辑 ----------------

    def _on_edited(self) -> None:
        if self._loading:
            return
        self._dirty = True

    def commit(self) -> None:
        """把两个输入框写回去。没改动就不打扰。"""
        if not self._editing or not self._idx:
            return
        src = self.ed_src.toPlainText().strip()
        tr = self.ed_tr.toPlainText().strip()
        if not self._dirty and src == self._src_raw and tr == self._tr_raw:
            return
        self._dirty = False
        self._src_raw, self._tr_raw = src, tr
        self._full_src = src
        self._full_tr = tr or "（这一条还没译出来）"
        self.saved.emit(self._idx, src, tr)

    def _on_retrans(self) -> None:
        if not self._idx:
            return
        self.commit()                      # 重译用的是改过的原文
        self.retranslateRequested.emit(self._idx)

    def _on_reseg(self) -> None:
        if not self._idx:
            return
        self.resegmentRequested.emit(self._idx)

    def _on_close(self) -> None:
        if self._editing:
            self.end_edit()
        else:
            # 跟随模式下的 ✕：先收起来，别挡画面；再明确选中哪一条就回来
            self.set_muted(True)
        self.closed.emit()

    # ---------------- 绘制 ----------------

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setPen(QPen(BORDER, 1))
        p.setBrush(BG)
        p.drawRoundedRect(r, 10, 10)
        if self._frac > 0:
            y = self.height() - 4.5
            w = self.width() - 28
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 46))
            p.drawRoundedRect(QRectF(14, y, w, 2.5), 1.2, 1.2)
            p.setBrush(QColor(OK))
            p.drawRoundedRect(QRectF(14, y, max(2.5, w * self._frac), 2.5), 1.2, 1.2)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def eventFilter(self, obj, event) -> bool:
        """输入框里的 Esc 收不到：QPlainTextEdit 把键事件吃掉，不会冒到父控件。

        Ctrl+S / Ctrl+Enter 能冒上去（文本控件不处理它们），Esc 不行，只能在这里补。
        """
        if (self._editing
                and obj in (self.ed_src, self.ed_tr)
                and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape):
            self._on_close()
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape and self._editing:
            self._on_close()
            return
        if (event.key() in (Qt.Key.Key_S, Qt.Key.Key_Return)
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.commit()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        """跟随模式下整张卡片可以点：直接打开这一条来改，别让人去找时间轴上的小方块。"""
        if (not self._editing and self._idx
                and event.button() == Qt.MouseButton.LeftButton):
            self.editRequested.emit(self._idx)
            return
        super().mousePressEvent(event)
