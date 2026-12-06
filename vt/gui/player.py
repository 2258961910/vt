"""内嵌播放器：点字幕行只播那一句，边看边核对译文。

用 QtMultimedia 而不是另起 ffplay —— 独立窗口抢焦点，核对时来回切太难受。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QRectF, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                             QVBoxLayout, QWidget)

from ..playback import SegmentWindow
from .dpi import px as ui_px

VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".ts", ".m4v", ".wmv"}

VIEW_H = 140        # 左栏小窗的画面高：宽 276，16:9 正好
BAR_H = 26          # 纯音频：只留一条内嵌控制条的高度
FULL_H = VIEW_H


def fmt_time(sec: float) -> str:
    sec = max(0.0, float(sec))
    m = int(sec // 60)
    return f"{m:02d}:{sec - m * 60:04.1f}"


def is_video(path: Path | None) -> bool:
    return bool(path) and Path(path).suffix.lower() in VIDEO_EXT


class VideoSurface(QWidget):
    """自己画每一帧，而不是用 QVideoWidget。

    两个原因：QVideoWidget 是 GPU 表面，截图抓不到（做界面回归全靠黑块）；
    另外它的黑边跟卡片圆角对不上，自己画反而干净。
    """

    clicked = pyqtSignal()          # 点画面 = 播/暂停（按钮之外的常规操作）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PlayerView")
        self.setMinimumHeight(ui_px(96))
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._frame: QImage | None = None
        self._dock: QWidget | None = None
        self.sink = QVideoSink(self)
        self.sink.videoFrameChanged.connect(self._on_frame)

    def _on_frame(self, frame) -> None:
        img = frame.toImage()
        if not img.isNull():
            # 有些平台给的帧带 devicePixelRatio，留着会让等比缩放算错、画面被拉扁
            img.setDevicePixelRatio(1.0)
            self._frame = img
            self.update()

    def set_dock(self, widget: QWidget) -> None:
        """播放/停止按钮挂在画面上，不占版面。"""
        self._dock = widget
        widget.setParent(self)
        self._place_dock()
        widget.show()

    def _place_dock(self) -> None:
        d = self._dock
        if d is None:
            return
        hint = d.sizeHint()
        h = min(max(hint.height(), 24), max(24, self.height() - 8))
        w = min(max(hint.width(), 80), max(80, self.width() - 16))
        y = min(max(2, self.height() - h - 7), max(2, self.height() - h - 2))
        d.setGeometry(8, y, w, h)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_dock()

    def mousePressEvent(self, event) -> None:
        """点画面播/暂停：比找那个 24px 的按钮省事。"""
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            return
        super().mousePressEvent(event)

    def clear(self) -> None:
        self._frame = None
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0b0d10"))
        if self._frame is not None and not self._frame.isNull():
            img = self._frame
            iw, ih = max(1, img.width()), max(1, img.height())
            # 自己算等比缩放，别让 QImage 的 devicePixelRatio 把画面拉扁
            scale = min(self.width() / iw, self.height() / ih)
            w, h = int(iw * scale), int(ih * scale)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.drawImage(QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h), img)


class VideoPreview(QWidget):
    """小播放器：载入媒体、单句试听、当前播放位置回报给表格。"""

    position = pyqtSignal(float)      # 秒
    playing = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Player")
        self.media_path: Path | None = None
        self.has_video = False
        self._pending_ms: int | None = None
        self._pending_play = False
        self._warming = False
        # 单句试听的终点闸门：越过就自动暂停，免得一直播下去
        self._seg = SegmentWindow()
        self._stop_timer = QTimer(self)
        self._stop_timer.setSingleShot(True)
        self._stop_timer.timeout.connect(self._on_stop_timeout)

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)

        self.view = VideoSurface()
        self.view.clicked.connect(self.toggle)
        # 左栏宽度有限，宁可让日志收缩，也别把画面挤出去
        self._compact = True
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(ui_px(FULL_H))
        box.addWidget(self.view, 1)

        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.9)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoSink(self.view.sink)
        self.player.positionChanged.connect(self._on_position)
        self.player.playbackStateChanged.connect(
            lambda st: self.playing.emit(st == QMediaPlayer.PlaybackState.PlayingState))
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.errorOccurred.connect(self._on_error)

        # 播放/停止按钮内嵌在画面上，不再占下方一行
        self.dock = QWidget()
        self.dock.setObjectName("PlayerDock")
        self.dock.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        dl = QHBoxLayout(self.dock)
        dl.setContentsMargins(6, 0, 10, 0)
        dl.setSpacing(6)
        self.btn_play = QPushButton("▶")
        self.btn_play.setObjectName("PlayBtn")
        self.btn_play.setFixedSize(ui_px(24), ui_px(24))
        self.btn_play.setToolTip("播放 / 暂停")
        self.btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play.clicked.connect(self.toggle)
        self.time = QLabel("00:00.0 / 00:00.0")
        self.time.setObjectName("PlayerTime")
        dl.addWidget(self.btn_play)
        dl.addWidget(self.time)
        self.view.set_dock(self.dock)

        self.setVisible(False)

    # ---------------- 载入 ----------------

    def set_compact(self, compact: bool) -> None:
        """紧凑（左栏小窗）或展开（主视图大画面）。同一个播放器，只是换尺寸。"""
        self._compact = compact
        self._refresh_size()

    def _refresh_size(self) -> None:
        # 纯音频没有画面，即使在大视图里也只留一条内嵌控制条
        audio_only = self.media_path is not None and not self.has_video
        if self._compact or audio_only:
            h = ui_px(VIEW_H) if self.has_video else ui_px(BAR_H)
            self.view.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            self.view.setMinimumHeight(h)
            self.view.setMaximumHeight(h)
            self.view.setFixedHeight(h)
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            self.setFixedHeight(h)
        else:
            self.view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.view.setMinimumHeight(ui_px(120))
            self.view.setMaximumHeight(16777215)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.setMinimumHeight(ui_px(200))
            self.setMaximumHeight(16777215)
        self.view.setVisible(self.media_path is not None)
        self.updateGeometry()

    def load(self, path: Path | None) -> None:
        """视频带画面；音频只留播放条（也能按句试听）。"""
        path = Path(path) if path else None
        if path is None or not path.exists():
            self.clear()
            return
        self.media_path = path
        self.setVisible(True)
        self._reset_pending()
        self._seg.disarm()
        self._stop_timer.stop()
        self.has_video = is_video(path)
        self.view.clear()
        self._refresh_size()
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.time.setText(f"00:00.0 / {fmt_time(self.player.duration() / 1000)}")

    def _warm_frame(self) -> None:
        """Qt 在纯暂停状态不解码画面：静音播一下，让首帧上屏，再停住。

        加载完（LoadedMedia）才调，否则 play 太早，解码还没开始就被 pause 了。
        """
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            return
        self._warming = True
        self.audio.setMuted(True)
        self.player.play()
        QTimer.singleShot(400, self._end_warm)

    def _end_warm(self) -> None:
        if not self._warming:
            return
        self._warming = False
        self.player.pause()
        self.player.setPosition(0)
        self.audio.setMuted(False)

    def _cancel_warm(self) -> None:
        """用户自己按了播放/跳转：别再自动 pause 打断他。"""
        if self._warming:
            self._warming = False
            self.audio.setMuted(False)

    def clear(self) -> None:
        self._warming = False
        self.player.stop()
        self.player.setSource(QUrl())
        self.view.clear()
        self.media_path = None
        self.has_video = False
        self._reset_pending()
        self._seg.disarm()
        self._stop_timer.stop()
        self.setVisible(False)

    # ---------------- 播放控制 ----------------

    @property
    def segment_active(self) -> bool:
        """是否正在"只播这一句"的模式里。"""
        return self._seg.active

    def set_play_label(self, playing: bool) -> None:
        self.btn_play.setText("❚❚" if playing else "▶")
        self.btn_play.setToolTip("暂停" if playing else "播放")

    def toggle(self) -> None:
        """手动播放/暂停：解除单句限制，按用户自己的意思连续播。"""
        self._cancel_warm()
        self._seg.disarm()
        self._stop_timer.stop()
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def play_segment(self, start_sec: float, end_sec: float) -> None:
        """只播 [start, end] 这一句，播完自动停；连点会直接重设窗口。"""
        if not self.media_path:
            return
        self._cancel_warm()
        start_ms, end_ms = self._seg.arm(start_sec, end_sec)
        # 位置上报再稀疏，也不能让整片播下去：多等 1.5s 就强制收尾
        self._stop_timer.start(max(0, end_ms - start_ms) + 1500)
        self._seek_to(start_ms, play=True)

    def seek(self, sec: float, play: bool = True) -> None:
        """跳到某秒（连续播，不限终点）。媒体还没 Loaded 时先记下来。"""
        self._cancel_warm()
        self._seg.disarm()
        self._stop_timer.stop()
        self._seek_to(max(0, int(sec * 1000)), play)

    def pause(self) -> None:
        self._seg.disarm()
        self._stop_timer.stop()
        self._pending_play = False
        self.player.pause()

    # ---------------- 内部 ----------------

    def _reset_pending(self) -> None:
        self._pending_ms = None
        self._pending_play = False

    def _seek_to(self, ms: int, play: bool) -> None:
        status = self.player.mediaStatus()
        if status in (QMediaPlayer.MediaStatus.NoMedia,
                      QMediaPlayer.MediaStatus.LoadingMedia):
            self._pending_ms = ms
            self._pending_play = self._pending_play or play
            return
        self.player.setPosition(ms)
        if play:
            self.player.play()

    def _on_stop_timeout(self) -> None:
        if not self._seg.active:
            return
        self._seg.disarm()
        self._pending_play = False    # 还没 Loaded 就被收尾了：别再接着整片播
        self.player.pause()

    def _on_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status in (QMediaPlayer.MediaStatus.LoadedMedia,
                      QMediaPlayer.MediaStatus.BufferedMedia):
            dur = self.player.duration() / 1000
            if dur > 0:
                self.time.setText(f"{fmt_time(self.player.position() / 1000)} / {fmt_time(dur)}")
            if self._pending_ms is not None:
                self.player.setPosition(self._pending_ms)
                self._pending_ms = None
            if self._pending_play:
                self._pending_play = False
                self.player.play()
            elif self.has_video and self.view._frame is None:
                self._warm_frame()

    def _on_position(self, ms: int) -> None:
        self.time.setText(f"{fmt_time(ms / 1000)} / "
                          f"{fmt_time(self.player.duration() / 1000)}")
        self.position.emit(ms / 1000.0)
        if self._seg.feed(ms):
            self._seg.disarm()
            self._stop_timer.stop()
            self.player.pause()

    def _on_error(self, _err, msg: str) -> None:
        self.time.setText("无法预览这个文件")
        self.view.setToolTip(msg)
