"""小块可复用控件：步骤行、文件卡片、拖放区。"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QSizePolicy,
                             QVBoxLayout, QWidget)

from .dpi import px as ui_px

STATE_COLORS = {
    "pending": "#c6ccd6",
    "running": "#2f6fed",
    "done": "#15803d",
    "failed": "#dc2626",
    "skipped": "#c6ccd6",
}
STATE_MARKS = {
    "pending": "○",
    "running": "●",
    "done": "●",
    "failed": "×",
    "skipped": "○",
}


class StepRow(QWidget):
    """一行流程状态：圆点 + 名称 + 右侧耗时/备注。"""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(ui_px(26))
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.dot = QLabel(STATE_MARKS["pending"])
        self.dot.setFixedWidth(ui_px(14))
        self.dot.setStyleSheet(
            f"color:{STATE_COLORS['pending']}; font-size:{ui_px(12)}px;")
        self.name = QLabel(name)
        self.name.setObjectName("StepName")
        self.note = QLabel("")
        self.note.setObjectName("StepNote")
        self.note.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.dot)
        row.addWidget(self.name)
        row.addStretch(1)
        row.addWidget(self.note)
        self.set_state("pending")

    def set_state(self, state: str, note: str = "") -> None:
        self.dot.setText(STATE_MARKS.get(state, "○"))
        self.dot.setStyleSheet(
            f"color:{STATE_COLORS.get(state, '#c6ccd6')}; font-size:{ui_px(12)}px;")
        self.note.setText(note)
        muted = "#1f2328" if state in ("running", "done") else "#9aa3af"
        self.name.setStyleSheet(f"color:{muted};")


class FileCard(QWidget):
    """左侧任务卡片：缩略图 + 文件名 + 媒体信息。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(False)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)

        self.thumb = QLabel()
        self.thumb.setFixedHeight(ui_px(96))
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb.setStyleSheet(
            "background:#f0f2f5; border-radius:8px; color:#7b8494;"
            f" font-size:{ui_px(12)}px;")
        self.thumb.setText("未选择文件")
        box.addWidget(self.thumb)

        self.name = QLabel("—")
        self.name.setWordWrap(True)
        self.name.setStyleSheet("font-size:13px; font-weight:500;")
        box.addWidget(self.name)

        self.meta = QLabel("")
        self.meta.setObjectName("Muted")
        self.meta.setWordWrap(True)
        box.addWidget(self.meta)

    def set_file(self, path: Path, meta: str = "") -> None:
        self.name.setText(path.name)
        self.meta.setText(meta)
        self.load_thumb(path)

    def clear(self) -> None:
        self.name.setText("—")
        self.meta.setText("")
        self.thumb.clear()
        self.thumb.setText("未选择文件")

    def load_thumb(self, path: Path) -> None:
        """抽一帧当缩略图；失败就退回文件名标签，不阻塞。"""
        self.thumb.setText("生成缩略图…")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "thumb.png"
                subprocess.run(
                    ["ffmpeg", "-y", "-loglevel", "error", "-ss", "3", "-i", str(path),
                     "-frames:v", "1", "-vf", "scale=320:-2", str(out)],
                    capture_output=True, timeout=25,
                )
                if out.exists():
                    pix = QPixmap(str(out))
                    if not pix.isNull():
                        self.thumb.setPixmap(pix.scaledToHeight(
                            96, Qt.TransformationMode.SmoothTransformation))
                        self.thumb.setText("")
                        return
        except Exception:
            pass
        self.thumb.setText(path.suffix.lstrip(".").upper() or "FILE")


class DropZone(QWidget):
    """空状态：大号拖放区。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DropZone")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAcceptDrops(False)
        box = QVBoxLayout(self)
        box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.setSpacing(8)

        icon = QLabel("＋")
        icon.setStyleSheet("color:#c6ccd6; font-size:32px;")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel("把视频或音频拖到这里")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size:14px; font-weight:500;")

        sub = QLabel("支持 mp4 / mkv / mov / avi / wav / m4a / mp3，也可以点击“选择文件”")
        sub.setObjectName("Muted")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)

        box.addWidget(icon)
        box.addWidget(title)
        box.addWidget(sub)

    def set_active(self, active: bool) -> None:
        self.setObjectName("DropZoneActive" if active else "DropZone")
        self.style().unpolish(self)
        self.style().polish(self)


class Divider(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Divider")
        self.setFixedHeight(1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(1)


def hline_pad(width: int = 0) -> QSize:
    return QSize(width, 1)
