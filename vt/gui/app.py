"""主窗口：一个文件、一条流程、一张可校对的双语字幕表。"""

from __future__ import annotations

import bisect
import time
from pathlib import Path

from PyQt6.QtCore import QEvent, Qt, QTimer
from PyQt6.QtGui import QAction, QActionGroup, QColor, QFont, QKeySequence
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog,
                             QHBoxLayout, QHeaderView, QLabel, QMainWindow, QMenu,
                             QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                             QScrollArea, QSizePolicy, QStackedWidget, QTableWidget,
                             QTableWidgetItem, QVBoxLayout, QWidget)

from ..config import AppConfig, output_dir_for
from ..history import RunRecord, list_runs, load_run
from ..cues import Cue, render_srt
from ..media import probe
from .dpi import font as ui_font, px as ui_px
from .history import HistoryDialog
from .player import VideoPreview
from .runner import PipelineThread, ResegThread, RetransThread
from .settings import SettingsDialog
from .timeline import TimelinePage, fmt as fmt_sec
from .widgets import Divider, DropZone, FileCard, StepRow

MEDIA_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".ts", ".m4v",
             ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wmv"}

STEP_NAMES = ["音轨", "识别", "断句", "翻译", "导出"]
STAGE_STEP = {"audio": 0, "asr": 1, "segment": 2, "translate": 3, "export": 4, "done": 4}

FLAG_LABEL = {
    "long": "超长",
    "missing": "缺译",
    "repetition": "复读",
    "untranslated": "疑似未译",
    "sound": "音效",
}

AMBER = "#b45309"
FAINT = "#9aa3af"
FLASH = "#eef3fe"          # 刚到的译文闪一下，让"逐步出现"看得见


def short_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    m = int(sec // 60)
    return f"{m:02d}:{sec - m * 60:04.1f}"


class MainWindow(QMainWindow):
    def __init__(self, cfg: AppConfig, cfg_path: Path):
        super().__init__()
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.media: Path | None = None
        self.cues: list[Cue] = []
        self.result = None
        self.thread: PipelineThread | None = None
        self._filling = False
        self._started_at = 0.0
        self._step_states = ["pending"] * len(STEP_NAMES)

        # 流式展示状态：preview(识别中原文) -> cues(原文就位) -> 译文逐批填入
        self._mode = "idle"
        self._translating = False
        self._translate_expected = False
        self._asr_running = False        # 识别还在跑：计数文案说"识别中"
        self._partial_n = 0              # 识别中已攒下的原始段数（时间轴视图不建表，得自己数）
        self._flash_rows: set[int] = set()
        self._frontier: int | None = None
        self._retrans: RetransThread | None = None
        self._reseg: ResegThread | None = None
        self._undo: dict | None = None   # 上一次重译/重识前的样子，给"撤销"用
        self._chain = False              # 重识->自动重译是一条链，撤销只记一次
        self._dirty_edits: set[int] = set()   # 手改/重译过、还没导出的条号
        self._taskdir: Path | None = None     # 音轨 audio.wav 所在的运行任务目录
        self._language = ""                   # 整片识别出的语言，局部重识要用
        self._view = "timeline"               # timeline：大画面+时间轴；table：字幕表
        self._tl_dirty = False
        self._running = False
        self._playing_idx: int | None = None
        self._player_on = False
        self._seg_mode = False        # 单句试听：播完就停，别跟表格抢滚动
        self._recent_runs: list[RunRecord] = []
        self._can_edit = False
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.setInterval(650)
        self._flash_timer.timeout.connect(self._clear_flash)
        # 时间轴重绘合并：识别中每批译文都会来，几十毫秒攒一次就够
        self._tl_timer = QTimer(self)
        self._tl_timer.setSingleShot(True)
        self._tl_timer.setInterval(40)
        self._tl_timer.timeout.connect(self._sync_timeline)

        self.setWindowTitle("视频字幕翻译")
        self.resize(ui_px(1180), ui_px(790))   # 略高于 760：字号放大后左栏不至于挤到出滚动条
        self.setMinimumSize(ui_px(1040), ui_px(660))
        self.setAcceptDrops(True)

        self._build()
        self._set_running(False)
        self._history_hint()

    def _history_hint(self) -> None:
        """没选文件时提一句"上次的还在"，省得每次重新导入。"""
        try:
            runs = list_runs(self.cfg, limit=1)
        except OSError:
            return
        if not runs:
            return
        rec = runs[0]
        # 页脚比左栏状态条宽得多，长片名在这里才放得下
        self.footer.setText(f"上次翻译：{rec.title}（{rec.time_text} · {rec.cues} 条）"
                            f" · 菜单「文件 → 最近翻译」可直接打开")

    # ---------------- 界面搭建 ----------------

    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(12)

        self._build_menu()
        outer.addWidget(self._build_header())

        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self._build_left(), 0)
        body.addWidget(self._build_right(), 1)
        outer.addLayout(body, 1)
        self.set_view("timeline")        # 默认主视图：大画面 + 时间轴

    def _build_menu(self) -> None:
        """菜单栏很轻：打开媒体、最近翻译、全部历史。"""
        bar = self.menuBar()
        bar.setNativeMenuBar(False)      # 交给 QSS 画，跟窗口一个色系
        file_menu = bar.addMenu("文件")

        act_open = QAction("打开媒体…", self)
        act_open.setShortcut(QKeySequence("Ctrl+O"))
        act_open.triggered.connect(self.pick_file)
        file_menu.addAction(act_open)

        self.recent_menu = file_menu.addMenu("最近翻译")
        self.recent_menu.setToolTipsVisible(True)
        self.recent_menu.aboutToShow.connect(self.refresh_recent)

        act_hist = QAction("历史记录…", self)
        act_hist.setShortcut(QKeySequence("Ctrl+H"))
        act_hist.triggered.connect(self.open_history)
        file_menu.addAction(act_hist)

        file_menu.addSeparator()
        act_quit = QAction("退出", self)
        act_quit.setShortcut(QKeySequence("Ctrl+Q"))
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_quit)

        run_menu = bar.addMenu("运行")
        act_run = QAction("开始 / 继续", self)
        act_run.setShortcut(QKeySequence("Ctrl+R"))
        act_run.triggered.connect(lambda: self.start())
        run_menu.addAction(act_run)
        self._act_cancel = QAction("取消", self)
        self._act_cancel.setEnabled(False)
        self._act_cancel.triggered.connect(self.cancel)
        run_menu.addAction(self._act_cancel)
        run_menu.addSeparator()
        # 同样参数重跑默认复用上次识别结果（改过模型/VAD 会自动失效）；
        # 想真的从头再听一遍就用这一条
        act_force = QAction("强制重新识别（忽略上次结果）", self)
        act_force.triggered.connect(lambda: self.start(force_asr=True))
        run_menu.addAction(act_force)

        view_menu = bar.addMenu("视图")
        group = QActionGroup(self)
        group.setExclusive(True)
        self._act_timeline = QAction("时间轴视图", self)
        self._act_timeline.setCheckable(True)
        self._act_timeline.setShortcut(QKeySequence("Ctrl+1"))
        self._act_timeline.setChecked(True)
        self._act_timeline.triggered.connect(lambda: self.set_view("timeline"))
        self._act_table = QAction("字幕表格", self)
        self._act_table.setCheckable(True)
        self._act_table.setShortcut(QKeySequence("Ctrl+2"))
        self._act_table.triggered.connect(lambda: self.set_view("table"))
        group.addAction(self._act_timeline)
        group.addAction(self._act_table)
        view_menu.addAction(self._act_timeline)
        view_menu.addAction(self._act_table)

    # ---------------- 历史记录 ----------------

    def refresh_recent(self) -> None:
        """菜单展开时才扫目录，保证列表跟磁盘一致。"""
        menu = self.recent_menu
        menu.clear()
        try:
            self._recent_runs = list_runs(self.cfg, limit=12)
        except OSError:
            self._recent_runs = []
        if not self._recent_runs:
            act = menu.addAction("还没有记录")
            act.setEnabled(False)
            return
        for rec in self._recent_runs:
            act = menu.addAction(rec.label)
            act.setToolTip(f"{rec.rundir}\n{rec.note}" if rec.note else str(rec.rundir))
            act.setEnabled(rec.available)
            act.triggered.connect(lambda _c=False, r=rec: self.open_record(r))
        menu.addSeparator()
        menu.addAction("全部记录…", self.open_history)

    def open_history(self) -> None:
        if self._running:
            self.status.setText("任务还在跑，先取消再看历史")
            return
        # 先问一次：选完记录再问"要不要丢掉手改"会显得反复
        if not self._confirm_drop_edits("打开别的记录", "仍然打开"):
            return
        dlg = HistoryDialog(self.cfg, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.picked:
            self.open_record(dlg.picked, confirm=False)

    def open_record(self, rec: RunRecord, confirm: bool = True) -> None:
        """从历史恢复一条：只读结果，不重跑识别和翻译。"""
        if self._running or self._retrans or self._reseg:
            self.status.setText("任务还在跑，先取消再看历史")
            return
        if confirm and not self._confirm_drop_edits("打开别的记录", "仍然打开"):
            return
        try:
            restored = load_run(rec)
        except (OSError, ValueError, FileNotFoundError) as e:
            self.status.setText(f"打不开这条历史：{e}")
            return
        self._apply_restore(rec, restored)

    def _apply_restore(self, rec: RunRecord, restored) -> None:
        video = restored.video
        self.tl_page.hide_card()          # 先把上一份的手改落回旧的 cues，再整份换掉
        self.media = video
        self.result = None
        self.cues = list(restored.cues)
        self._mode = "cues"
        self._translating = False
        self._translate_expected = False
        self._asr_running = False
        self._frontier = None
        self._playing_idx = None
        self._seg_mode = False
        self._retrans = None
        self._flash_rows.clear()
        self._taskdir = rec.taskdir       # 局部重识要用任务目录里的 audio.wav
        self._language = restored.language or self._language
        self._partial_n = 0
        self._undo = None
        self._chain = False
        self.only_src.setChecked(not rec.translated)   # 只有原文的记录本来就该只识别
        self._clear_dirty()
        self.tl_page.set_undo("")
        self._reset_steps()
        self._set_running(False)
        self.btn_cancel.setEnabled(True)
        self.bar.setValue(100)

        if video is not None:
            self.file_card.set_file(video, self._record_meta(rec))
        else:
            self.file_card.name.setText(rec.title)
            self.file_card.meta.setText("原视频不在此路径，只能看字幕")
            self.file_card.thumb.clear()
            self.file_card.thumb.setText("视频缺失")
        self.player.load(video)
        self.player_gone.setVisible(self._view == "timeline")

        for i, row in enumerate(self.steps):
            row.set_state("done", "")
            self._step_states[i] = "done"
        if rec.translated:
            self.steps[3].set_state("done", "已译")
        else:
            self.steps[3].set_state("skipped", "未译")
            self._step_states[3] = "skipped"

        self.btn_export.setEnabled(True)
        self.table_title.setText("字幕")
        self._allow_edit(True)
        self.pick_table()
        self.only_flagged.setChecked(False)
        self.only_flagged.setEnabled(any(c.flags for c in self.cues))
        self._sync_row_actions()

        when = rec.full_time_text or "历史"
        extra = "" if video is not None else " · 原视频缺失，只能看字幕"
        self.status.setText(f"已载入历史：{when} · {len(self.cues)} 条{extra}")
        self.footer.setText(f"历史记录：{rec.output or rec.source}")
        self.log.appendPlainText(f"载入历史：{rec.rundir}")
        if rec.note:
            self.log.appendPlainText(f"  {rec.note}")

    @staticmethod
    def _record_meta(rec: RunRecord) -> str:
        bits = []
        if rec.duration:
            m = int(rec.duration // 60)
            bits.append(f"{m} 分 {int(rec.duration - m * 60)} 秒")
        if rec.language:
            bits.append(f"{rec.language} → {rec.target_lang}" if rec.translated
                        else rec.language)
        if rec.cues:
            bits.append(f"{rec.cues} 条")
        return "  ·  ".join(bits)

    def _build_header(self) -> QWidget:
        bar = QWidget()
        row = QHBoxLayout(bar)
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(10)

        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("视频字幕翻译")
        title.setObjectName("Title")
        sub = QLabel("本地识别 · 调用你指定的翻译模型 · 输出双语 SRT")
        sub.setObjectName("Subtitle")
        titles.addWidget(title)
        titles.addWidget(sub)
        row.addLayout(titles)
        row.addStretch(1)

        self.btn_pick = QPushButton("选择文件")
        self.btn_pick.clicked.connect(self.pick_file)
        self.btn_start = QPushButton("开始")
        self.btn_start.setObjectName("Primary")
        self.btn_start.clicked.connect(self.start)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self.cancel)
        self.btn_settings = QPushButton("设置")
        self.btn_settings.clicked.connect(self.open_settings)

        self.only_src = QCheckBox("只识别")
        self.only_src.setToolTip("先看识别质量：产出原文 SRT，不调用翻译接口")

        row.addWidget(self.btn_pick)
        row.addWidget(self.btn_settings)
        row.addWidget(self.only_src)
        row.addWidget(self.btn_cancel)
        row.addWidget(self.btn_start)
        return bar

    def _build_left(self) -> QWidget:
        card = QWidget()
        card.setObjectName("Card")
        card.setFixedWidth(ui_px(304))
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 12, 8, 12)
        box.setSpacing(10)

        # 上半部分（文件卡 + 播放器 + 流程）放进滚动区：笔记本 768 高的屏幕上
        # 直接排会挤到重叠，宁可出个滚动条也不让文件名压到画面上
        inner = QWidget()
        ibox = QVBoxLayout(inner)
        ibox.setContentsMargins(0, 0, 6, 0)
        ibox.setSpacing(10)

        self.file_card = FileCard()
        ibox.addWidget(self.file_card)
        # 内嵌播放器：点字幕行就跳到那句，边看边核对；音频文件自动隐藏。
        # 播放器只有一个实例，切到时间轴视图时整个搬到右侧大画面里。
        self.player = VideoPreview()
        self.player.position.connect(self.on_player_position)
        self.player.playing.connect(self.on_player_playing)
        self.player_slot = QWidget()
        self.player_slot.setSizePolicy(QSizePolicy.Policy.Preferred,
                                       QSizePolicy.Policy.Fixed)
        self.player_slot_box = QVBoxLayout(self.player_slot)
        self.player_slot_box.setContentsMargins(0, 0, 0, 0)
        self.player_slot_box.setSpacing(0)
        self.player_slot_box.addWidget(self.player)
        self.player_gone = QLabel("视频在主视图里播放")
        self.player_gone.setObjectName("Muted")
        self.player_gone.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.player_gone.setVisible(False)
        self.player_slot_box.addWidget(self.player_gone)
        ibox.addWidget(self.player_slot)
        ibox.addWidget(Divider())

        head = QLabel("流程")
        head.setObjectName("SectionTitle")
        ibox.addWidget(head)

        self.steps = []
        for name in STEP_NAMES:
            row = StepRow(name)
            self.steps.append(row)
            ibox.addWidget(row)

        self.bar = QProgressBar()
        self.bar.setFixedHeight(ui_px(4))
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        ibox.addWidget(self.bar)

        self.status = QLabel("等待选择文件")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        ibox.addWidget(self.status)
        ibox.addStretch(1)

        self.left_scroll = QScrollArea()
        self.left_scroll.setObjectName("LeftScroll")
        self.left_scroll.setWidgetResizable(True)
        self.left_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.left_scroll.setWidget(inner)
        self.left_scroll.viewport().setAutoFillBackground(False)
        self.left_scroll.viewport().setStyleSheet("background: transparent;")
        box.addWidget(self.left_scroll, 2)   # 日志展开时也别把流程挤没

        # 日志固定在底部：跟上面一起滚会变成"滚动条里套滚动条"
        box.addWidget(Divider())
        self.log_toggle = QPushButton("日志")
        self.log_toggle.setObjectName("Link")
        self.log_toggle.setCheckable(True)
        self.log_toggle.toggled.connect(self._toggle_log)
        log_row = QHBoxLayout()
        log_row.setContentsMargins(0, 0, 6, 0)
        log_row.addStretch(1)
        log_row.addWidget(self.log_toggle)
        box.addLayout(log_row)

        self.log = QPlainTextEdit()
        self.log.setObjectName("Log")
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(ui_px(118))
        self.log.setMaximumHeight(ui_px(200))      # 展开时别把上面的流程和画面挤没
        self.log.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        self.log.document().setMaximumBlockCount(600)
        self.log.hide()
        box.addWidget(self.log)
        return card

    def _build_right(self) -> QWidget:
        card = QWidget()
        card.setObjectName("Card")
        box = QVBoxLayout(card)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        self.tl_page = TimelinePage()      # 先建主视图：表头要取浮层上的按钮

        head = QWidget()
        hrow = QHBoxLayout(head)
        hrow.setContentsMargins(14, 12, 14, 10)
        hrow.setSpacing(10)

        self.table_title = QLabel("字幕")
        self.table_title.setStyleSheet("font-size:13px; font-weight:500;")
        self.count = QLabel("")
        self.count.setObjectName("Muted")
        # 手改过但还没导出：让"屏幕上的字幕"和"磁盘上的 SRT"的差别看得见
        self.dirty = QLabel("")
        self.dirty.setStyleSheet(f"color:{AMBER}; font-size:11px;")
        self.dirty.setToolTip("这些条已经改过，但还没导出成 SRT")
        self.dirty.setVisible(False)
        hrow.addWidget(self.table_title)
        hrow.addWidget(self.count)
        hrow.addWidget(self.dirty)
        self.hint = QLabel("单击试听 · 双击重听 · F2 改")
        self.hint.setObjectName("Muted")
        self.hint.setStyleSheet("font-size:11px;")
        self.hint.setToolTip("表格里：单击一行试听这一句、双击再听一遍、"
                            "F2 改译文、右键可重译/重识/撤销")
        hrow.addWidget(self.hint)
        hrow.addStretch(1)

        self.only_flagged = QCheckBox("只看需检查")
        self.only_flagged.setEnabled(False)
        self.only_flagged.toggled.connect(lambda _v: self.fill_table())
        self.fmt = QComboBox()
        self.fmt.addItem("双语", "dual")
        self.fmt.addItem("仅译文", "zh")
        self.fmt.addItem("仅原文", "src")
        # 这是"导出成什么"，跟当前是时间轴还是表格无关，所以两个视图都留着
        self.fmt.setToolTip("导出 SRT 的格式：双语 / 仅译文 / 仅原文")
        self.btn_export = QPushButton("导出 SRT")
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self.export)
        # 重识/重译跟着"当前这一句"走，放在画面浮层上，表头只留导出
        self.btn_reseg = self.tl_page.card.btn_reseg
        self.btn_retrans = self.tl_page.card.btn_retrans
        hrow.addWidget(self.only_flagged)
        hrow.addWidget(self.fmt)
        hrow.addWidget(self.btn_export)
        box.addWidget(head)
        box.addWidget(Divider())

        self.stack = QStackedWidget()
        self.drop = DropZone()
        self.table = self._build_table()
        self.tl_page.cueSelected.connect(self.on_timeline_select)
        self.tl_page.cueActivated.connect(self.play_cue_index)
        self.tl_page.seekRequested.connect(self.seek_to)
        self.tl_page.undoRequested.connect(self.undo_last)
        self.tl_page.playToggleRequested.connect(self.toggle_play)
        self.tl_page.cueMenuRequested.connect(self.on_timeline_menu)
        self.tl_page.cueDragStarted.connect(self.on_cue_drag_started)
        self.tl_page.cueTimesChanged.connect(self.on_cue_times_changed)
        self.tl_page.card.saved.connect(self.on_card_saved)
        self.tl_page.card.retranslateRequested.connect(self.retranslate_current)
        self.tl_page.card.resegmentRequested.connect(self.resegment_current)
        self._drop_page = self._wrap(self.drop, 14)
        self.stack.addWidget(self._drop_page)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.tl_page)
        box.addWidget(self.stack, 1)
        box.addWidget(Divider())
        self.footer = QLabel("尚未生成字幕")
        self.footer.setObjectName("Muted")
        self.footer.setContentsMargins(14, 8, 14, 10)
        self.footer.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.footer)
        return card

    def _wrap(self, widget: QWidget, margin: int) -> QWidget:
        holder = QWidget()
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(margin, margin, margin, margin)
        lay.addWidget(widget)
        return holder

    def _build_table(self) -> QTableWidget:
        t = QTableWidget(0, 4)
        t.setHorizontalHeaderLabels(["#", "时间", "原文", "译文（F2 编辑）"])
        for i in range(4):
            item = t.horizontalHeaderItem(i)
            align = (Qt.AlignmentFlag.AlignCenter if i == 0
                     else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            item.setTextAlignment(align)
        t.verticalHeader().setVisible(False)
        t.setShowGrid(False)
        t.setAlternatingRowColors(False)
        t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        t.setEditTriggers(QTableWidget.EditTrigger.EditKeyPressed)
        t.setWordWrap(True)
        t.setVerticalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(True)
        t.setColumnWidth(0, 44)
        t.setColumnWidth(1, 152)
        t.verticalHeader().setDefaultSectionSize(ui_px(34))
        t.itemChanged.connect(self.on_item_changed)
        t.cellClicked.connect(self.on_cell_clicked)
        t.cellDoubleClicked.connect(self.on_cell_double_clicked)
        t.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        t.customContextMenuRequested.connect(self.on_table_menu)
        # F2 固定编辑译文列：点的是原文列时，Qt 自己的 F2 会因该列只读而没反应
        t.installEventFilter(self)
        t.itemSelectionChanged.connect(self._sync_row_actions)
        return t

    def eventFilter(self, obj, event) -> bool:
        """F2 直接编辑译文列，不管当前点在哪一列。"""
        if (obj is getattr(self, "table", None)
                and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_F2):
            self.edit_current()
            return True
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_columns()

    def _fit_columns(self) -> None:
        """原文给 45%、译文给 55%：读的时候看译文更多，原文够对照就行。"""
        if not hasattr(self, "table"):
            return
        avail = self.table.viewport().width() - 44 - 156
        if avail < 240:
            return
        # 最后一列自动铺满，所以只定原文列；否则两列都定宽会在右边留白
        self.table.setColumnWidth(2, int(avail * 0.46))

    # ---------------- 交互 ----------------

    def _toggle_log(self, on: bool) -> None:
        self.log.setVisible(on)

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.btn_start.setEnabled(not running and self.media is not None)
        self.btn_pick.setEnabled(not running)
        self.btn_settings.setEnabled(not running)
        self.only_src.setEnabled(not running)
        self.btn_cancel.setVisible(running)
        self._act_cancel.setEnabled(running)
        self.btn_retrans.setEnabled(not running and self._selected_cue() is not None)
        self.btn_reseg.setEnabled(not running and self._selected_cue() is not None
                                  and self._audio_for() is not None)
        if not running:
            self.btn_start.setText("开始")

    def pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择视频或音频", str(self.media.parent if self.media else Path.home()),
            "媒体文件 (*.mp4 *.mkv *.mov *.avi *.webm *.flv *.ts *.m4v "
            "*.wav *.mp3 *.m4a *.aac *.flac *.ogg *.opus *.wmv);;所有文件 (*)")
        if path:
            self.set_file(Path(path))

    def set_file(self, path: Path) -> None:
        if self._running or self._retrans or self._reseg:
            self.status.setText("任务还在跑，等它结束再换文件")
            return
        if not self._confirm_drop_edits("换文件", "仍然换"):
            return
        self.tl_page.hide_card()          # 旧字幕的手改先落盘（随后整份丢弃，但别留着脏状态）
        self.media = path
        self.cues = []
        self.result = None
        self._taskdir = None
        self._language = ""
        self.file_card.set_file(path, "读取媒体信息…")
        self.status.setText("就绪，点“开始”")
        self.bar.setValue(0)
        self._reset_steps()
        self.table.setRowCount(0)
        self.count.setText("")
        self.only_flagged.setEnabled(False)
        self.btn_export.setEnabled(False)
        self._mode = "idle"
        self._translating = False
        self._translate_expected = False
        self._asr_running = False
        self._partial_n = 0
        self._frontier = None
        self._playing_idx = None
        self._seg_mode = False
        self._undo = None
        self._chain = False
        self.table_title.setText("字幕")
        self._allow_edit(True)
        self.player.load(path)
        self.player_gone.setVisible(self._view == "timeline")
        self.tl_page.set_cues([], 0)
        self.tl_page.caption.setText("")
        self.tl_page.set_undo("")
        self._clear_dirty()
        if self._view == "timeline":
            self.stack.setCurrentWidget(self.tl_page)
        self.btn_retrans.setEnabled(False)

        try:
            info = probe(path, self.cfg.media.ffprobe)
            self.file_card.meta.setText(
                f"{info.duration/60:.0f} 分 {info.duration%60:04.1f} 秒 · "
                f"{info.audio_codec} {info.channels}ch")
            if info.audio_streams == 0:
                self.status.setText("这个文件没有音轨")
            self.tl_page.track.set_duration(float(info.duration or 0))
        except Exception:
            self.file_card.meta.setText("无法读取媒体信息")
        self._set_running(False)
        self._show_output_target()

    def _show_output_target(self) -> None:
        """点完文件就把“成品会落在哪”写出来，别让人猜。"""
        if not self.media:
            self.footer.setText("尚未生成字幕")
            return
        out = output_dir_for(self.cfg, self.media) / (
            f"{self.media.stem}.{self.cfg.translate.target_lang}.srt")
        note = "" if out.parent == self.media.parent else "（设置里改了输出目录）"
        self.footer.setText(f"字幕将保存到：{out} {note}".rstrip())

    def _reset_steps(self) -> None:
        for row in self.steps:
            row.set_state("pending")
        self._step_states = ["pending"] * len(STEP_NAMES)

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.cfg, self.cfg.root, self)
        dlg.exec()
        if self.cfg.asr.device == "cpu":
            self.status.setText("识别将走 CPU，会明显变慢")
        if not self.cues:
            self._show_output_target()

    def start(self, force_asr: bool = False) -> None:
        if not self.media:
            self.pick_file()
            return
        if self.thread and self.thread.isRunning():
            return
        if self._retrans or self._reseg:
            self.status.setText("等这一条重译/重识完成再开始，别让两条任务抢同一份字幕")
            return
        # 重跑会整表换新（识别也会复用上次的结果），手改就白改了：先问一声
        if self.cues and not self._confirm_drop_edits("重新开始", "仍然开始"):
            return

        translate = not self.only_src.isChecked()
        self.tl_page.hide_card()          # 浮层里没保存的改动先落盘，再整表换新
        self.cues = []
        self.table.setRowCount(0)
        self.count.setText("")
        self.only_flagged.setChecked(False)
        self.only_flagged.setEnabled(False)
        self.btn_export.setEnabled(False)
        self._reset_steps()
        self.bar.setValue(0)
        self.stack.setCurrentWidget(self.tl_page if self._view == "timeline" else self.table)
        self.tl_page.set_cues([], 0)
        self.tl_page.caption.setText("")
        self.tl_page.set_undo("")
        self._clear_dirty()
        self.status.setText("准备中…")
        self.footer.setText(f"处理中：{self.media.name if self.media else ''}")
        self._started_at = time.monotonic()

        self._mode = "idle"
        self._translating = False
        self._translate_expected = translate
        self._asr_running = True          # 流水线一开跑，表格就在长
        self._partial_n = 0
        self._frontier = None
        self._flash_rows.clear()
        self._undo = None
        self._chain = False
        self.table_title.setText("字幕")
        self._allow_edit(False)
        self._set_running(True)
        self.player.pause()

        # 复用上次识别结果：参数指纹一致才会命中，改了模型/VAD 自然重听；
        # 只识别跑过一遍再点开始翻译，就不用再等一次识别
        reuse = not force_asr
        if reuse:
            self.log.appendPlainText("识别：若参数与上次一致，直接复用上次结果")
        self.thread = PipelineThread(self.cfg, self.media, translate=translate,
                                     reuse_asr=reuse)
        self.thread.log.connect(self.on_log)
        self.thread.prog.connect(self.on_progress)
        self.thread.partial.connect(self.on_partial)
        self.thread.cues_append.connect(self.on_cues_append)
        self.thread.cues_ready.connect(self.on_cues_ready)
        self.thread.rows_ready.connect(self.on_rows_ready)
        self.thread.done.connect(self.on_done)
        self.thread.failed.connect(self.on_failed)
        self.thread.start()

    def cancel(self) -> None:
        if self.thread and self.thread.isRunning():
            self.thread.cancel()
            self.status.setText("正在取消…")
            self.btn_cancel.setEnabled(False)

    # ---------------- 流水线回调 ----------------

    def on_log(self, msg: str) -> None:
        text = msg.rstrip()
        if not text:
            return
        self.log.appendPlainText(text)

    def on_progress(self, stage: str, done: float, total: float) -> None:
        idx = STAGE_STEP.get(stage)
        if idx is None:
            return
        if stage == "translate":
            self._translating = True
        for i in range(idx):
            if self._step_states[i] == "pending":
                self.steps[i].set_state("done")
                self._step_states[i] = "done"
        pct = 0 if stage == "done" else int(done * 100 / total) if total > 0 else 0
        if stage != "done":
            self.steps[idx].set_state("running", f"{pct}%")
            self._step_states[idx] = "running"
            self.bar.setValue(pct)
        label = {0: "抽取音轨", 1: "识别", 2: "重新断句", 3: "翻译", 4: "写入字幕"}[idx]
        if stage == "translate":
            self.status.setText(f"{label}  {int(done)}/{int(total)} 条")
        elif stage == "asr":
            self.status.setText(f"{label}  {pct}%  ({done/60:.1f}/{total/60:.1f} 分钟)")
        else:
            self.status.setText(f"{label}  {pct}%")

    def on_partial(self, rows) -> None:
        """识别中：每跑完一块，就把刚识别出的原文追加进表里。"""
        if not rows or self._mode == "cues":
            return
        if self._mode != "preview":
            self._mode = "preview"
            self.table_title.setText("识别中 · 原始文本（未断句）")
            if self._view == "table":
                self.stack.setCurrentWidget(self.table)
        if self._view == "timeline":
            self._partial_n += len(rows)
            self.tl_page.caption.setText(
                f"识别中 · 已出 {self._partial_n} 段原始文本，断句后铺到轴上")
            return
        follow = self._at_bottom()
        start = self.table.rowCount()
        self._filling = True
        try:
            self.table.setRowCount(start + len(rows))
            for i, row in enumerate(rows):
                self._fill_row(start + i, row, preview=True)
                self.table.item(start + i, 0).setText(str(start + i + 1))
                self._fit_row(start + i, cap=52)
        finally:
            self._filling = False
        self._partial_n = start + len(rows)
        self.count.setText(f"识别中 · 已出 {self._partial_n} 段")
        if follow:
            self.table.scrollToBottom()

    def on_cues_ready(self, rows) -> None:
        """断句完成：整表换成正式字幕条，译文列先挂"翻译中…"。"""
        # 边识别边翻译时表里已经有内容了：别把人正在看的位置滚回顶部
        keep = None
        if self._mode == "cues" and self.table.rowCount():
            keep = self.table.verticalScrollBar().value()
        self._mode = "cues"
        self._translating = self._translate_expected
        self._asr_running = False          # 识别+断句完成，条数不会再涨
        self._partial_n = 0
        self.cues = [Cue(idx=r.idx, start=r.start, end=r.end, text=r.text,
                         translation=r.translation, flags=list(r.flags)) for r in rows]
        self.table_title.setText("字幕")
        self.tl_page.caption.setText("")
        self._frontier = None
        self.pick_table()
        if keep:
            self.table.verticalScrollBar().setValue(keep)
        else:
            self.table.scrollToTop()
        self.footer.setText("正在翻译…" if self._translate_expected else "正在写入字幕…")
        self._update_count()

    def on_cues_append(self, rows) -> None:
        """边识别边翻译：新定稿的几句接在表尾，不等整片识别完。"""
        if not rows:
            return
        if self._mode != "cues":
            # 从"识别中·原始文本"切到正式字幕：未断句的预览行整批丢掉
            self._mode = "cues"
            self._translating = self._translate_expected
            self.table_title.setText("字幕")
            self.cues = []
            self.table.setRowCount(0)
            self.tl_page.caption.setText("")
            if self._view == "table":
                self.stack.setCurrentWidget(self.table)
            self._fit_columns()
            self._touch_timeline()
        follow = self._at_bottom()
        start = self.table.rowCount()
        self._filling = True
        try:
            self.table.setRowCount(start + len(rows))
            for i, row in enumerate(rows):
                cue = Cue(idx=row.idx, start=row.start, end=row.end, text=row.text,
                          translation=row.translation, flags=list(row.flags))
                self.cues.append(cue)
                self._fill_row(start + i, cue)
                self._fit_row(start + i)
        finally:
            self._filling = False
        self._update_count()
        self._touch_timeline()
        if follow:
            self.table.scrollToBottom()
            self._frontier = self.table.rowCount() - 1

    def on_rows_ready(self, rows) -> None:
        """一批译文到货：只改这几行，不重建整表（否则滚动位置会跳）。"""
        if not rows or not self.cues:
            return
        by_idx = {c.idx: c for c in self.cues}
        for row in rows:
            cue = by_idx.get(row.idx)
            if cue is None:
                continue
            cue.translation = row.translation
            cue.flags = list(row.flags)
        if self.only_flagged.isChecked():
            self.fill_table()
            self._update_count()
            self._touch_timeline()
            return

        pos = {c.idx: i for i, c in enumerate(self.visible_cues())}
        self._filling = True
        try:
            for row in rows:
                r = pos.get(row.idx)
                if r is None or r >= self.table.rowCount():
                    continue
                item = self.table.item(r, 3)
                if item is None:
                    continue
                item.setText(row.translation or self._pending_label(False))
                if row.flags:
                    names = "、".join(FLAG_LABEL.get(f, f) for f in row.flags)
                    item.setForeground(QColor(AMBER))
                    item.setToolTip(f"需检查：{names}\n{row.translation}")
                    head = self.table.item(r, 0)
                    if head is not None:
                        head.setForeground(QColor(AMBER))
                else:
                    item.setForeground(QColor("#1f2328"))
                    item.setToolTip(row.translation)
                if row.translation:
                    item.setBackground(QColor(FLASH))
                    self._flash_rows.add(r)
                # 只有真的会折行才重算行高：整表重排一次要几十毫秒，多数行不值得
                if len(item.text()) * 13 > self.table.columnWidth(3) - 18:
                    self._fit_row(r)
        finally:
            self._filling = False
        if self._flash_rows:
            self._flash_timer.start()
        self._update_count()
        self._touch_timeline()

        last = pos.get(rows[-1].idx)
        if last is not None:
            self._follow_frontier(last)

    def _follow_frontier(self, r: int) -> None:
        """译文在往下长。只有"当前进度还在视野里"时才跟着滚，
        用户主动往上翻看时不要抢滚动条。"""
        if self._frontier is None or self._row_visible(self._frontier):
            self.table.scrollTo(self.table.model().index(r, 3),
                                QAbstractItemView.ScrollHint.EnsureVisible)
        self._frontier = r

    def _at_bottom(self) -> bool:
        bar = self.table.verticalScrollBar()
        return bar.value() >= bar.maximum() - 24

    def on_done(self, res) -> None:
        self.result = res
        self._taskdir = res.taskdir
        self._language = res.language or self._language
        if not self.cues:
            self.cues = list(res.cues)      # 没有流式事件兜底；有的话保留（可能已手工改过）
        self._translating = False
        self._asr_running = False
        self._partial_n = 0
        self._mode = "cues"
        self.tl_page.caption.setText("")
        self._allow_edit(True)
        keys = ["audio", "asr", "segment", "translate", None]
        skipping = not (self.thread and self.thread.translate)
        for i, row in enumerate(self.steps):
            if self._step_states[i] == "failed":
                continue
            if i == 3 and skipping:
                row.set_state("skipped", "跳过")
                self._step_states[i] = "skipped"
                continue
            key = keys[i]
            note = f"{res.timings[key]:.1f}s" if key and key in res.timings else ""
            row.set_state("done", note)
            self._step_states[i] = "done"
        self.bar.setValue(100)
        elapsed = time.monotonic() - self._started_at
        self._set_running(False)
        self.btn_cancel.setEnabled(True)
        self.btn_export.setEnabled(bool(self.cues))
        self.pick_table()
        self._sync_row_actions()
        flagged = sum(1 for c in self.cues if c.flags)
        self.status.setText(f"完成：{len(self.cues)} 条 · 用时 {elapsed:.1f} 秒"
                            + (f" · {flagged} 条需检查" if flagged else ""))
        same_dir = res.output.parent == (res.video.parent if res.video else res.output.parent)
        self.footer.setText(f"已生成：{res.output}"
                            + ("" if same_dir else "（设置里改了输出目录）"))
        log_path = res.workdir / "run.log"
        self.log.appendPlainText(f"本次运行目录：{res.workdir}")
        self.log.appendPlainText(f"日志已保存：{log_path}")
        task = res.taskdir.name if res.taskdir else res.workdir.name
        self.log.appendPlainText(f"查看日志：python -m vt log \"{task}\" --tail 60")

    def on_failed(self, msg: str, cancelled: bool) -> None:
        self._set_running(False)
        self.btn_cancel.setEnabled(True)
        self._translating = False
        self._asr_running = False
        self._partial_n = 0
        self.tl_page.caption.setText("")
        self._allow_edit(True)
        self._update_count()
        if cancelled:
            for i, st in enumerate(self._step_states):
                if st == "running":
                    self.steps[i].set_state("skipped", "取消")
            self.status.setText("已取消")
            if self.cues:
                self.btn_export.setEnabled(True)     # 已译部分别浪费，允许先导出
                self.footer.setText(f"已取消：已有 {len(self.cues)} 条，可先导出")
            return
        self.status.setText(f"失败：{msg[:80]}")
        self.bar.setValue(0)
        if self.cues:
            self.btn_export.setEnabled(True)
            self.footer.setText(f"中断：已有 {len(self.cues)} 条，可先导出")
        for i, st in enumerate(self._step_states):
            if st == "running":
                self.steps[i].set_state("failed", "失败")
        self.log.show()
        self.log_toggle.setChecked(True)

    # ---------------- 播放与核对 ----------------

    def _cue_at_row(self, row: int) -> Cue | None:
        rows = self.visible_cues()
        return rows[row] if 0 <= row < len(rows) else None

    def _cue_of(self, idx: int | None) -> Cue | None:
        """浮层按钮带过来的编号优先，否则用当前选中。"""
        if idx:
            return next((c for c in self.cues if c.idx == idx), None)
        return self._selected_cue()

    def _selected_cue(self) -> Cue | None:
        if self._view == "timeline":
            idx = self.tl_page.track.selected
            if not idx:
                return None
            return next((c for c in self.cues if c.idx == idx), None)
        row = self.table.currentRow()
        return self._cue_at_row(row) if row >= 0 else None

    def _row_of_cue(self, idx: int) -> int | None:
        for r, cue in enumerate(self.visible_cues()):
            if cue.idx == idx:
                return r
        return None

    def _sync_row_actions(self) -> None:
        busy = bool(self._retrans) or bool(self._reseg) or self._running
        has_row = self._selected_cue() is not None and self._mode == "cues"
        self.btn_retrans.setEnabled(has_row and not busy)
        self.btn_reseg.setEnabled(has_row and not busy and self._audio_for() is not None)
        # 单条重译/重识在跑时先别让人点"开始"，两条任务会抢同一份字幕
        self.btn_start.setEnabled(not busy and self.media is not None)

    def on_cell_clicked(self, row: int, _col: int) -> None:
        """点哪一行，就只播这一句（播完自动停），方便一条条核对。"""
        cue = self._cue_at_row(row)
        if cue is None:
            return
        self._sync_row_actions()
        if not self.media:
            return
        self._playing_idx = cue.idx
        self._seg_mode = True
        self.player.play_segment(cue.start, cue.end)
        self.tl_page.show_cue(cue.idx)
        if not self._running:
            span = max(0.1, cue.end - cue.start)
            self.status.setText(f"试听第 {cue.idx} / {len(self.cues)} 条 · "
                                f"{span:.1f}s，播完自动停")

    # ---------------- 时间轴视图 ----------------

    def on_timeline_select(self, idx: int) -> None:
        """点时间轴上的语音段：只选中并换浮层，不播放（回车试听、空格播放）。"""
        cue = next((c for c in self.cues if c.idx == idx), None)
        if cue is None:
            return
        self._sync_row_actions()
        if not self._running:
            self.status.setText(f"第 {idx} 条 · 回车试听 / 空格播放 · "
                                f"点浮层或右键可改")

    def on_card_saved(self, idx: int, text: str, translation: str) -> None:
        """浮层里手动改完原文/译文：写回数据，表格和时间轴跟着变。"""
        cue = next((c for c in self.cues if c.idx == idx), None)
        if cue is None:
            return
        old_src = cue.text
        old_tr = cue.translation
        cue.text = text
        cue.translation = translation
        if translation and "missing" in cue.flags:
            cue.flags.remove("missing")
        if old_src != text or old_tr != translation:
            self._mark_dirty(idx)
        row = self._row_of_cue(idx)
        if row is not None:
            self._filling = True
            try:
                src = self.table.item(row, 2)
                if src is not None:
                    src.setText(text)
                    src.setToolTip(text)
                dst = self.table.item(row, 3)
                if dst is not None:
                    dst.setText(translation)
                    dst.setToolTip(translation)
                    dst.setForeground(QColor(AMBER if cue.flags else "#1f2328"))
                self._fit_row(row)
            finally:
                self._filling = False
        self._touch_timeline()
        self._update_count()
        if old_src != text or old_tr != translation:
            # 手改盖在重译结果上，就不该还能"撤销重译"把这份手改一起冲掉
            self._undo = None
            self._sync_undo()
        if old_src != text:
            self.log.appendPlainText(f"手改 #{idx}: {old_src[:40]} → {text[:40]}")
        self.status.setText(f"第 {idx} 条已保存")

    def play_cue_index(self, idx: int) -> None:
        """双击语音段：只播这一句（单击是编辑，不播放）。"""
        cue = next((c for c in self.cues if c.idx == idx), None)
        if cue is None:
            return
        self._sync_row_actions()
        if not self.media:
            return
        self._playing_idx = cue.idx
        self._seg_mode = True
        self.player.play_segment(cue.start, cue.end)
        if not self._running:
            span = max(0.1, cue.end - cue.start)
            self.status.setText(f"第 {cue.idx} 条 · {span:.1f}s · 播完自动停")

    def seek_to(self, sec: float) -> None:
        """点时间轴空白处：跳到那个时间点接着看。"""
        if not self.media:
            return
        self._playing_idx = None
        self._seg_mode = False
        self.player.seek(sec, play=True)

    def set_view(self, name: str) -> None:
        """切换主视图：时间轴（默认）或字幕表格。播放器跟着搬，声音只有一路。"""
        name = "table" if name == "table" else "timeline"
        if name == self._view and self.stack.currentWidget() in (self.table, self.tl_page):
            return
        self._view = name
        table_mode = name == "table"
        if name == "timeline":
            self.tl_page.set_player(self.player)
            self.player.set_compact(False)
            self.player_gone.setVisible(bool(self.media))
        else:
            self.tl_page.hide_card()      # 浮层要藏起来了：先把这一条存下，并退出编辑态
            self.player_slot_box.insertWidget(0, self.player)
            self.player.set_compact(True)
            self.player_gone.setVisible(False)
        # 表头那排按钮是给表格用的，编辑视图下只留跟"当前句"有关的
        self._sync_header_text()
        self.only_flagged.setVisible(table_mode)
        self._act_timeline.setChecked(name == "timeline")
        self._act_table.setChecked(table_mode)
        if self.cues or self._mode != "idle":
            self.pick_table()
        else:
            self.stack.setCurrentWidget(self._drop_page)
            # 还没选文件：表头就别写"实时编辑"了，_sync_header_text 已回到中性文案

    def _duration(self) -> float:
        d = 0.0
        if self.result is not None and getattr(self.result, "info", None) is not None:
            d = float(self.result.info.duration or 0)
        if d <= 0:
            media_ms = self.player.player.duration()
            if media_ms > 0:
                d = media_ms / 1000.0
        if self.cues:
            d = max(d, self.cues[-1].end)
        return d

    def _touch_timeline(self) -> None:
        """数据变了：攒 40ms 再重绘，别让识别中的每批都刷一遍整条轴。"""
        if self._view == "timeline":
            self._tl_timer.start()

    def _sync_timeline(self) -> None:
        self._fit_columns()
        self.tl_page.set_cues(self.cues, self._duration())
        # 只是把播放头对准当前时间：识别/翻译里每 40ms 刷一次，跟随滚动会把
        # 用户正在翻看的后半段一次次拽回开头。真正的跟随交给播放位置回调。
        self.tl_page.set_position(self.player.player.position() / 1000.0,
                                  follow=False)
        self._sync_row_actions()

    def on_cell_double_clicked(self, row: int, _col: int) -> None:
        """双击 = 再听一遍这一句。

        双击的第一下已经触发试听，若再让 Qt 弹编辑框，试听就被打断了；
        况且连点两下本来就是"这句没听清，再来一遍"。改译文按 F2 / 右键。
        """
        if self._cue_at_row(row) is not None:
            self.on_cell_clicked(row, _col)

    def on_table_menu(self, at) -> None:
        """右键：试听 / 编辑译文 / 重新翻译这一条。"""
        row = self.table.rowAt(at.y())
        cue = self._cue_at_row(row) if row >= 0 else None
        if cue is None:
            return
        self.table.selectRow(row)
        menu = QMenu(self)
        menu.addAction("试听这一句", lambda: self.on_cell_clicked(row, 2))
        act_edit = menu.addAction("编辑译文", self.edit_current)
        act_edit.setEnabled(self._can_edit)
        act_retrans = menu.addAction("重新翻译这一条", self.retranslate_current)
        act_retrans.setEnabled(not self._running and self._retrans is None)
        act_reseg = menu.addAction("重新识别这一句（局部）", self.resegment_current)
        act_reseg.setEnabled(not self._running and self._retrans is None
                             and self._reseg is None and self._audio_for() is not None)
        if self._undo:
            menu.addSeparator()
            act_undo = menu.addAction(f"撤销刚才的{self._undo['kind']}", self.undo_last)
            act_undo.setEnabled(self._undo["idx"] == cue.idx)
        menu.exec(self.table.viewport().mapToGlobal(at))

    def on_timeline_menu(self, idx: int, pos) -> None:
        """时间轴上右键：动作和表格里那套一致，不用先切回表格视图。"""
        menu = QMenu(self)
        if not idx:                     # 空白处：只给一个播/停
            menu.addAction("播放 / 暂停", self.toggle_play)
            menu.exec(pos)
            return
        cue = next((c for c in self.cues if c.idx == idx), None)
        if cue is None:
            return
        if self.tl_page.card.editing:   # 别把正在改的那条冲掉
            self.tl_page.card.end_edit(commit=True)
        self.tl_page.show_cue(idx)      # 先选中：下面每个动作都按这条走
        self.on_timeline_select(idx)
        busy = bool(self._retrans) or bool(self._reseg) or self._running
        menu.addAction("试听这一句", lambda: self.play_cue_index(idx))
        act_edit = menu.addAction("编辑原文 / 译文",
                                  lambda: self.tl_page.show_cue(idx, editing=True))
        # 浮层编辑跟表格的编辑触发器无关：有字幕、没在跑就能改
        act_edit.setEnabled(self._mode == "cues" and not busy)
        act_retrans = menu.addAction("重新翻译这一条",
                                     lambda: self.retranslate_current(idx))
        act_retrans.setEnabled(not busy)
        act_reseg = menu.addAction("重新识别这一句（局部）",
                                   lambda: self.resegment_current(idx))
        act_reseg.setEnabled(not busy and self._audio_for() is not None)
        if self._undo:
            menu.addSeparator()
            act_undo = menu.addAction(f"撤销刚才的{self._undo['kind']}", self.undo_last)
            act_undo.setEnabled(self._undo["idx"] == idx)
        menu.exec(pos)

    def toggle_play(self) -> None:
        """空格：播放 / 暂停（浮层输入框有焦点时不会走到这里）。"""
        if not self.media:
            return
        self.player.toggle()

    def edit_current(self) -> None:
        """键盘 F2 之外的编辑入口：进编辑态，光标落到译文列。"""
        row = self.table.currentRow()
        if row < 0 or not self._can_edit:
            return
        item = self.table.item(row, 3)
        if item is not None:
            self.table.editItem(item)

    def on_cue_drag_started(self, idx: int) -> None:
        """时间轴上开拖之前先拍快照：拖歪了还能一键回到原位。"""
        cue = next((c for c in self.cues if c.idx == idx), None)
        if cue is not None:
            self._remember(cue, "调整时间")

    def on_cue_times_changed(self, idx: int) -> None:
        """拖完松手：表格时间列、浮层、脏标记一起更新。"""
        cue = next((c for c in self.cues if c.idx == idx), None)
        if cue is None:
            return
        u = self._undo
        if (u and u["idx"] == idx
                and abs(u["start"] - cue.start) < 0.005
                and abs(u["end"] - cue.end) < 0.005):
            self._undo = None            # 又拖回原样，等于没改
            self._sync_undo()
        else:
            self._mark_dirty(idx)
            self._sync_undo()
        row = self._row_of_cue(idx)
        if row is not None:
            self._filling = True
            try:
                self._fill_row(row, cue)
                self._fit_row(row)
            finally:
                self._filling = False
        self._sync_header_text()
        self._update_count()
        self.status.setText(f"第 {idx} 条时间改为 {fmt_sec(cue.start)} – "
                            f"{fmt_sec(cue.end)}（{cue.end - cue.start:.1f}s）")

    def on_player_playing(self, playing: bool) -> None:
        self._player_on = playing
        self.player.set_play_label(playing)
        # 只在播放时让视口跟着播放头走；暂停后用户翻到哪里就停在哪里
        self.tl_page.follow_playhead(playing)
        if playing:
            self.tl_page.show_playhead()      # 看不见播放头才滚过去，看得见就别动
        if not playing:
            self._playing_idx = None      # 暂停后就别再抢选中行
            # 单句播完（窗口已解除）才退出试听态；seek 引起的瞬时暂停不算
            self._seg_mode = self.player.segment_active

    def on_player_position(self, sec: float) -> None:
        """播放时把当前那句选中，眼睛不用在表和画面之间来回找。"""
        self.tl_page.set_position(sec)        # 播放头和详情进度：试听时也得跟着动
        if not self._player_on or self._filling or not self.cues:
            return
        if self._seg_mode:
            # 单句试听时位置会从旧处跳到这句，跟着走会把表格甩到别行
            return
        if self.table.state() == QAbstractItemView.State.EditingState:
            return
        cue = self._cue_at_time(sec)
        if cue is None or cue.idx == self._playing_idx:
            return
        self._playing_idx = cue.idx
        row = self._row_of_cue(cue.idx)
        if row is None:
            return
        self.table.selectRow(row)
        if not self._row_visible(row):
            self.table.scrollTo(self.table.model().index(row, 3),
                                QAbstractItemView.ScrollHint.PositionAtCenter)

    def _cue_at_time(self, sec: float) -> Cue | None:
        starts = [c.start for c in self.cues]
        i = bisect.bisect_right(starts, sec) - 1
        if i < 0:
            return None
        cue = self.cues[i]
        if sec <= cue.end + 0.3:
            return cue
        return cue if i == len(self.cues) - 1 else None

    # ---------------- 局部重识 ----------------

    def _audio_for(self) -> Path | None:
        """局部重识的前提：整片音轨还在。识别时抽的 audio.wav 放在任务目录里。"""
        cands = [self.result.audio if self.result else None,
                 (self._taskdir / "audio.wav") if self._taskdir else None]
        for cand in cands:
            if cand and Path(cand).exists():
                return Path(cand)
        return None

    def _next_cue_start(self, cue: Cue) -> float | None:
        """裁剪止点不能越过下一句，否则会把别人的话音听进来。"""
        return next((c.start for c in self.cues if c.start > cue.start + 1e-3), None)

    def _reseg_language(self) -> str:
        """整片识别出的语言最准，其次配置；都没有就让模型自己判。"""
        return (self._language
                or (getattr(self.result, "language", "") if self.result else "")
                or self.cfg.asr.language or "auto")

    def resegment_current(self, idx: int | None = None) -> None:
        """只重听选中这一句。整片的识别结果、时间轴其它部分都不动。"""
        cue = self._cue_of(idx)
        if cue is None or self._mode != "cues":
            self.status.setText("先在表里选一行")
            return
        if self._reseg or self._retrans or self._running:
            return
        audio = self._audio_for()
        if audio is None:
            self.status.setText("找不到音轨缓存（audio.wav）：先完整跑一次，才能局部重识")
            return
        self.player.pause()
        lang = self._reseg_language()
        self._reseg = ResegThread(self.cfg, cue, audio, lang,
                                  workdir=audio.parent / "redo",
                                  next_start=self._next_cue_start(cue), parent=self)
        self._reseg.ok.connect(self.on_reseg_ok)
        self._reseg.failed.connect(self.on_reseg_failed)
        self._reseg.finished.connect(self.on_reseg_finished)
        self._reseg.start()
        self.btn_reseg.setText("重识中…")
        self.btn_reseg.setEnabled(False)
        self.tl_page.card.set_busy("重识中…改完的原文会自动保存，回来再改译文")
        self.status.setText(f"重识第 {cue.idx} 条…（只裁这一句单独识别）")

    def on_reseg_finished(self) -> None:
        self._reseg = None
        self.btn_reseg.setText("重识")
        self.tl_page.card.set_busy("")
        self._sync_row_actions()

    def on_reseg_ok(self, idx: int, text: str, start: float, end: float) -> None:
        cue = next((c for c in self.cues if c.idx == idx), None)
        if cue is None:
            return
        self._remember(cue, "重识")
        old = cue.text
        cue.text, cue.start, cue.end = text, start, end
        cue.flags = []          # 原文换了，旧的"漏译/过长"标记就不再成立
        self._mark_dirty(idx)
        want_translate = not self.only_src.isChecked()

        row = self._row_of_cue(idx)
        if row is not None:
            self._filling = True
            try:
                tm = self.table.item(row, 1)
                if tm is not None:
                    tm.setText(f"{short_ts(start)} → {short_ts(end)}")
                src = self.table.item(row, 2)
                if src is not None:
                    src.setText(text)
                    src.setToolTip(text)
                head = self.table.item(row, 0)
                if head is not None:
                    head.setForeground(QColor("#1f2328"))
                dst = self.table.item(row, 3)
                if dst is not None:
                    dst.setText("翻译中…" if want_translate else "—")
                    dst.setForeground(QColor(FAINT))
                    dst.setToolTip("")
                    dst.setBackground(QColor(FLASH))
                    self._flash_rows.add(row)
                self._fit_row(row)
            finally:
                self._filling = False
            self._flash_timer.start()
            self.table.selectRow(row)

        cue.translation = ""    # 旧译文对应的是听错的那句，留着会误导
        self._update_count()
        self.log.appendPlainText(f"重识 #{idx}: {old[:40]} → {text[:40]}")
        shaky = len(old) >= 6 and len(text) < len(old) * 0.5
        note = "，正在重译" if want_translate else ""
        if shaky:
            note += " · 比原文短很多，可能没听全（F2 可改）"
        self.tl_page.refresh(idx)
        self._sync_undo()
        self.status.setText(f"第 {idx} 条已重识：{text[:32]}{note}")
        if want_translate:
            self._chain = True       # 跟着自动重译算同一次改动，撤销只记一份
            self.retranslate_current(idx)

    def on_reseg_failed(self, idx: int, msg: str) -> None:
        self.status.setText(f"第 {idx} 条重识失败：{msg[:80]}")
        self.log.appendPlainText(f"重识失败 #{idx}: {msg}")

    # ---------------- 单条重译 ----------------

    def retranslate_current(self, idx: int | None = None) -> None:
        cue = self._cue_of(idx)
        if cue is None:
            self.status.setText("先在表里选一行")
            return
        if self._retrans or self._running:
            return
        src = (self.cfg.translate.source_lang or "auto").lower()
        if src in ("", "auto"):
            src = (getattr(self.result, "language", "") if self.result else "") or "auto"
        self._retrans = RetransThread(self.cfg, cue, self.cues, src, hard=True, parent=self)
        self._retrans.ok.connect(self.on_retrans_ok)
        self._retrans.failed.connect(self.on_retrans_failed)
        self._retrans.finished.connect(self.on_retrans_finished)
        self._retrans.start()
        self.btn_retrans.setText("重译中…")
        self.btn_retrans.setEnabled(False)
        self.tl_page.card.set_busy("重译中…回来就自动填上")
        self.status.setText(f"重译第 {cue.idx} 条…（{src} → {self.cfg.translate.target_lang}）")

    def on_retrans_finished(self) -> None:
        self._retrans = None
        self._chain = False
        self.btn_retrans.setText("重译")
        self.tl_page.card.set_busy("")
        self._sync_row_actions()

    def on_retrans_ok(self, idx: int, text: str, flags) -> None:
        cue = next((c for c in self.cues if c.idx == idx), None)
        if cue is None:
            return
        self._remember(cue, "重译")
        cue.translation = text
        cue.flags = list(flags)
        self._mark_dirty(idx)
        row = self._row_of_cue(idx)
        if row is not None:
            self._filling = True
            try:
                item = self.table.item(row, 3)
                if item is not None:
                    item.setText(text)
                    if cue.flags:
                        names = "、".join(FLAG_LABEL.get(f, f) for f in cue.flags)
                        item.setForeground(QColor(AMBER))
                        item.setToolTip(f"需检查：{names}\n{text}")
                    else:
                        item.setForeground(QColor("#1f2328"))
                        item.setToolTip(text)
                    item.setBackground(QColor(FLASH))
                    self._flash_rows.add(row)
                head = self.table.item(row, 0)
                if head is not None:
                    head.setForeground(QColor(AMBER) if cue.flags else QColor("#1f2328"))
                self._fit_row(row)
            finally:
                self._filling = False
            self._flash_timer.start()
            self.table.selectRow(row)
        self.tl_page.refresh(idx)
        self._sync_undo()
        if self.only_flagged.isChecked():
            self.fill_table()          # 标记清掉了就该从"只看需检查"里消失
        self._sync_row_actions()
        self._update_count()
        if cue.flags:
            names = "、".join(FLAG_LABEL.get(f, f) for f in cue.flags)
            self.status.setText(f"第 {idx} 条已重译 · 仍需检查：{names}")
        else:
            self.status.setText(f"第 {idx} 条已重译：{text[:32]}")

    def on_retrans_failed(self, idx: int, msg: str) -> None:
        self.status.setText(f"第 {idx} 条重译失败：{msg[:80]}")
        self.log.appendPlainText(f"重译失败 #{idx}: {msg}")

    # ---------------- 撤销 ----------------

    def _remember(self, cue: Cue, kind: str) -> None:
        """存一份"改之前"的样子。重识->自动重译算一次操作，只记第一份。"""
        if self._chain:
            return
        self._undo = {"kind": kind, "idx": cue.idx, "text": cue.text,
                      "translation": cue.translation, "flags": list(cue.flags),
                      "start": cue.start, "end": cue.end}

    def _sync_undo(self) -> None:
        u = self._undo
        if not u:
            self.tl_page.set_undo("")
            return
        self.tl_page.set_undo(f"撤销刚才的{u['kind']}（第 {u['idx']} 条恢复原样）")

    def undo_last(self) -> None:
        """重译/重识覆盖了旧结果：一键找回，省得重新手打。"""
        u = self._undo
        if not u:
            return
        cue = next((c for c in self.cues if c.idx == u["idx"]), None)
        self._undo = None
        self._chain = False
        self._sync_undo()
        if cue is None:
            self.status.setText("这一条已经不在了，撤销不了")
            return
        cue.text, cue.translation = u["text"], u["translation"]
        cue.flags, cue.start, cue.end = list(u["flags"]), u["start"], u["end"]
        row = self._row_of_cue(cue.idx)
        if row is not None:
            self._filling = True
            try:
                self._fill_row(row, cue)
                self._fit_row(row)
            finally:
                self._filling = False
        self.tl_page.set_cues(self.cues, self._duration())
        self.tl_page.refresh(cue.idx)
        if self.only_flagged.isChecked():
            self.fill_table()
        self._update_count()
        self.status.setText(f"已撤销刚才的{u['kind']}：第 {cue.idx} 条恢复原样")
        self.log.appendPlainText(f"撤销{u['kind']} #{cue.idx}")

    # ---------------- 表格 ----------------

    def pick_table(self) -> None:
        """切到主区域并填数据：时间轴视图不建表，只把 cues 交给时间轴。"""
        self._fit_columns()
        self.only_flagged.setEnabled(bool(self.cues) and any(c.flags for c in self.cues))
        self.fill_table()        # 表格始终跟 cues 同步，切过去就能直接看
        self._sync_header_text()
        if self._view == "timeline":
            self.tl_page.set_cues(self.cues, self._duration())
            # 只挪播放头：切回视图别把用户刚才选中的那条顶掉，
            # 也别把他之前滚到的位置换成播放头所在的片段
            self.tl_page.set_position(self.player.player.position() / 1000.0,
                                      sync_card=False, follow=False)
            self._sync_row_actions()
            self.stack.setCurrentWidget(self.tl_page)
            return
        self.stack.setCurrentWidget(self.table)

    def _sync_header_text(self) -> None:
        """表头标题/操作提示跟着视图和内容走（别只在切视图那一刻设一次）。"""
        if self._view == "table":
            self.table_title.setText("字幕")
            self.hint.setText("单击试听 · 双击重听 · F2 改")
        elif self.cues or self._mode != "idle":
            self.table_title.setText("实时编辑")
            self.hint.setText("单击改 · 双击试听")
        else:
            self.table_title.setText("字幕")
            self.hint.setText("")

    def fill_table(self) -> None:
        self._filling = True
        rows = self.visible_cues()
        self.table.setRowCount(len(rows))
        for r, cue in enumerate(rows):
            self._fill_row(r, cue)
        self._filling = False
        self._fit_columns()
        self.table.resizeRowsToContents()
        self._clamp_heights(range(len(rows)), cap=76)
        self._update_count()

    def _clamp_heights(self, rows, cap: int = 76) -> None:
        """长句给两行高度，但不让超长原文撑满整屏（全文看 tooltip / 双击）。"""
        for r in rows:
            if 0 <= r < self.table.rowCount():
                h = self.table.rowHeight(r)
                if h > cap:
                    self.table.setRowHeight(r, cap)
                elif h < ui_px(34):
                    self.table.setRowHeight(r, ui_px(34))

    def _fit_row(self, r: int, cap: int = 76) -> None:
        if 0 <= r < self.table.rowCount():
            self.table.resizeRowToContents(r)
            self._clamp_heights((r,), cap=cap)

    def _fill_row(self, r: int, cue, preview: bool = False) -> None:
        """渲染一行。preview=True 时是识别中的原始段落：灰、斜、未编号。"""
        idx = QTableWidgetItem(str(cue.idx))
        idx.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        idx.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

        tm = QTableWidgetItem(f"{short_ts(cue.start)} → {short_ts(cue.end)}")
        tm.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        tm.setForeground(QColor("#5f6772"))
        tm.setFont(ui_font(12, family="Consolas"))

        src = QTableWidgetItem(cue.text)
        src.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        src.setToolTip(cue.text)

        dst = QTableWidgetItem(cue.translation or self._pending_label(preview))
        dst.setData(Qt.ItemDataRole.UserRole, cue.idx)
        dst.setToolTip(cue.translation)
        if preview:
            font = src.font()
            font.setItalic(True)
            src.setFont(font)
            src.setForeground(QColor(FAINT))
            idx.setForeground(QColor(FAINT))
            dst.setForeground(QColor(FAINT))
        elif not cue.translation:
            dst.setForeground(QColor(FAINT))
        if cue.flags:
            dst.setForeground(QColor(AMBER))
            names = "、".join(FLAG_LABEL.get(f, f) for f in cue.flags)
            dst.setToolTip(f"需检查：{names}" + (f"\n{cue.translation}" if cue.translation else ""))
            idx.setForeground(QColor(AMBER))

        self.table.setItem(r, 0, idx)
        self.table.setItem(r, 1, tm)
        self.table.setItem(r, 2, src)
        self.table.setItem(r, 3, dst)

    def _pending_label(self, preview: bool) -> str:
        if preview:
            return "识别中…"
        if not self._translate_expected:
            return "—"
        return "翻译中…" if self._translating else "（未译）"

    def _allow_edit(self, on: bool) -> None:
        """跑的时候禁掉单元格编辑，否则译文填回来会盖掉用户刚改的字。

        编辑入口只留 F2 和双击（双击在 on_cell_double_clicked 里自己判断，
        避免"连点两下试听"被 Qt 当成进入编辑）。
        """
        self._can_edit = on
        if on:
            self.table.setEditTriggers(QTableWidget.EditTrigger.EditKeyPressed)
        else:
            self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)

    def _mark_dirty(self, idx: int) -> None:
        self._dirty_edits.add(int(idx))
        self.dirty.setText(f"● {len(self._dirty_edits)} 条手改")
        self.dirty.setVisible(True)

    def _clear_dirty(self) -> None:
        self._dirty_edits.clear()
        self.dirty.setVisible(False)

    def _update_count(self) -> None:
        total = len(self.cues)
        if not total:
            self.count.setText("")
            return
        done = sum(1 for c in self.cues if c.translation)
        flagged = sum(1 for c in self.cues if c.flags)
        # 识别还没结束：条数会继续涨，别写成"共 N 条"让人以为到头了
        text = f"识别中 · 已出 {total} 条" if self._asr_running else f"共 {total} 条"
        if self._translate_expected:
            text += f" · 已译 {done}"
        if flagged:
            text += f" · {flagged} 条需检查"
        self.count.setText(text)

    def _clear_flash(self) -> None:
        self._filling = True
        try:
            for r in self._flash_rows:
                item = self.table.item(r, 3)
                if item is not None:
                    item.setData(Qt.ItemDataRole.BackgroundRole, None)
        finally:
            self._filling = False
        self._flash_rows.clear()

    def _row_visible(self, r: int) -> bool:
        if r < 0 or r >= self.table.rowCount():
            return False
        rect = self.table.visualRect(self.table.model().index(r, 3))
        return self.table.viewport().rect().intersects(rect)

    def visible_cues(self) -> list[Cue]:
        if self.only_flagged.isChecked():
            return [c for c in self.cues if c.flags]
        return self.cues

    def on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != 3:
            return
        cue_idx = item.data(Qt.ItemDataRole.UserRole)
        text = item.text().strip()
        hit = False
        for cue in self.cues:
            if cue.idx == cue_idx:
                cue.translation = text
                if "missing" in cue.flags and text:
                    cue.flags.remove("missing")
                hit = True
                break
        if not hit:
            return
        self._mark_dirty(cue_idx)
        # 手改完：行高跟着字走，计数和"只看需检查"也跟着变，别等下次刷新
        self._fit_row(item.row())
        self._update_count()
        self._touch_timeline()
        if self.only_flagged.isChecked():
            self.fill_table()

    # ---------------- 导出 ----------------

    def export(self) -> None:
        if not self.cues:
            self.status.setText("还没有字幕可导出")
            return
        self.tl_page.card.commit()      # 浮层里刚改的字先落盘，导出的才是屏幕上那份
        fmt = self.fmt.currentData()
        stem = self.media.stem if self.media else "subtitles"
        suffix = {"dual": f"{stem}.{self.cfg.translate.target_lang}.srt",
                  "zh": f"{stem}.{self.cfg.translate.target_lang}.only.srt",
                  "src": f"{stem}.src.srt"}[fmt]
        base = (output_dir_for(self.cfg, self.media) if self.media else Path.home())
        default = str(base / suffix)
        path, _ = QFileDialog.getSaveFileName(self, "导出字幕", default, "SRT (*.srt)")
        if not path:
            return

        cues = self.cues
        if fmt == "src":
            cues = [Cue(c.idx, c.start, c.end, c.text) for c in self.cues]
            text = render_srt(cues, include_original=True, wrap=self.cfg.subtitle.wrap)
        elif fmt == "zh":
            text = render_srt(cues, include_original=False, wrap=self.cfg.subtitle.wrap)
        else:
            text = render_srt(cues, include_original=True, order="orig_first",
                              wrap=self.cfg.subtitle.wrap)
        Path(path).write_text(text, encoding="utf-8")

        # 导完了把"导的是什么"说清楚：格式下拉在时间轴视图里也常驻，
        # 但用户未必注意当前选的是哪一种
        label = {"dual": "双语", "zh": "仅译文", "src": "仅原文"}[fmt]
        missing = sum(1 for c in self.cues if not (c.translation or "").strip())
        note = ""
        if missing and fmt == "dual":
            note = f"，{missing} 条没译文（按原文写出）"
        elif missing and fmt == "zh":
            note = f"，{missing} 条没译文（按原文补）"
        self.status.setText(f"已导出 {Path(path).name} · {label}"
                            f" · {len(self.cues)} 条{note}")
        self._clear_dirty()

    # ---------------- 拖放 ----------------

    def dragEnterEvent(self, event) -> None:
        if any(Path(u.toLocalFile()).suffix.lower() in MEDIA_EXT
               for u in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.suffix.lower() in MEDIA_EXT:
                self.set_file(path)
                break

    def _confirm_drop_edits(self, info: str, go_label: str) -> bool:
        """手改还没导出就要重跑/换片/关窗：先问一句，别默默丢掉。"""
        if not self._dirty_edits:
            return True
        n = len(self._dirty_edits)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("还有手改没导出")
        box.setText(f"有 {n} 条改过但还没导出成 SRT。")
        box.setInformativeText(f"{info}会丢掉这些改动；"
                             "导出后磁盘上的字幕才跟屏幕上的一致。")
        btn_exp = box.addButton("导出…", QMessageBox.ButtonRole.AcceptRole)
        btn_go = box.addButton(go_label, QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_exp)
        box.exec()
        if box.clickedButton() is btn_exp:
            self.export()
            return not self._dirty_edits      # 保存对话框里点了取消，就别往下走
        return box.clickedButton() is btn_go

    def closeEvent(self, event) -> None:
        self.tl_page.card.commit()      # 浮层里正改着的那条先算进字幕，再问要不要导出
        if not self._confirm_drop_edits("退出", "直接退出"):
            event.ignore()
            return
        self.player.player.stop()
        if self._reseg and self._reseg.isRunning():
            self._reseg.wait(3000)
        if self._retrans and self._retrans.isRunning():
            self._retrans.wait(3000)    # 线程还在跑就退，Qt 会在析构时直接崩
        if self.thread and self.thread.isRunning():
            self.thread.cancel()
            self.thread.wait(3000)
        super().closeEvent(event)
