"""历史记录对话框：一列运行记录，双击就恢复到主界面。"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout,
                             QHeaderView, QLabel, QPushButton, QTableWidget,
                             QTableWidgetItem, QVBoxLayout)

from ..config import AppConfig
from ..history import RunRecord, list_runs


class HistoryDialog(QDialog):
    """列最近跑过的任务。只读，不做删除 —— 文件删了记录自然消失。"""

    def __init__(self, cfg: AppConfig, parent=None):
        super().__init__(parent)
        self.setWindowTitle("历史记录")
        self.setObjectName("HistoryDialog")
        self.resize(680, 460)
        self.cfg = cfg
        self.records: list[RunRecord] = list_runs(cfg, limit=200)
        self.picked: RunRecord | None = None

        box = QVBoxLayout(self)
        box.setContentsMargins(18, 16, 18, 14)
        box.setSpacing(10)

        title = QLabel("历史记录")
        title.setObjectName("Title")
        box.addWidget(title)

        root = cfg.resolve_path(cfg.media.workdir)
        summary = (f"{len(self.records)} 条记录 · 来自 {root}" if self.records
                   else f"还没有记录 —— 跑完一次就会出现在这里（{root}）")
        sub = QLabel(summary)
        sub.setObjectName("Muted")
        sub.setToolTip(str(root))
        box.addWidget(sub)

        self.table = QTableWidget(0, 5)
        self.table.setObjectName("HistoryTable")
        self.table.setHorizontalHeaderLabels(["时间", "片名", "条数", "语言", "状态"])
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 108)
        self.table.setColumnWidth(2, 64)
        self.table.setColumnWidth(3, 88)
        self.table.setColumnWidth(4, 100)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.doubleClicked.connect(lambda _i: self._accept())
        self.table.itemSelectionChanged.connect(self._sync)
        box.addWidget(self.table, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_folder = QPushButton("打开所在文件夹")
        self.btn_folder.clicked.connect(self._open_folder)
        self.btn_ok = QPushButton("打开")
        self.btn_ok.setObjectName("Primary")
        self.btn_ok.clicked.connect(self._accept)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.reject)
        row.addWidget(self.btn_folder)
        row.addStretch(1)
        row.addWidget(btn_close)
        row.addWidget(self.btn_ok)
        box.addLayout(row)

        self._fill()
        self._sync()

    # ---------------- 内部 ----------------

    def _fill(self) -> None:
        self.table.setRowCount(len(self.records))
        for r, rec in enumerate(self.records):
            when = QTableWidgetItem(rec.time_text)
            when.setForeground(QColor("#6e7681"))
            name = QTableWidgetItem(rec.title)
            name.setToolTip(f"{rec.rundir}\n{rec.note}" if rec.note else str(rec.rundir))
            count = QTableWidgetItem(str(rec.cues or "—"))
            count.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            lang = QTableWidgetItem(
                f"{rec.language or '—'} → {rec.target_lang}" if rec.translated
                else (rec.language or "—"))
            lang.setForeground(QColor("#6e7681"))
            lang.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            state = QTableWidgetItem(rec.state_text)
            state.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            state.setForeground(QColor("#1a7f37") if rec.translated else QColor("#6e7681"))
            if not rec.available:
                name.setForeground(QColor("#9aa3af"))
            for col, item in enumerate((when, name, count, lang, state)):
                self.table.setItem(r, col, item)

    def _selected(self) -> RunRecord | None:
        row = self.table.currentRow()
        return self.records[row] if 0 <= row < len(self.records) else None

    def _sync(self) -> None:
        rec = self._selected()
        ok = rec is not None and rec.available
        self.btn_ok.setEnabled(ok)
        self.btn_folder.setEnabled(rec is not None)

    def _accept(self) -> None:
        rec = self._selected()
        if rec is None or not rec.available:
            return
        self.picked = rec
        self.accept()

    def _open_folder(self) -> None:
        rec = self._selected()
        folder = rec.rundir if rec else self.cfg.resolve_path(self.cfg.media.workdir)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(folder))))
