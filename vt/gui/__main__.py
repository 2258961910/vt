"""GUI 入口：python -m vt.gui [媒体文件]

开发辅助：
  --shot 图片路径  渲染一张窗口截图后退出（用于检查布局）
  --demo          塞入假数据，方便看满屏效果
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication

from ..config import load_config
from . import dpi
from .app import MainWindow
from .style import stylesheet

DEMO = [
    (0.24, 3.90, "Good evening, and thank you for coming out tonight.",
     "晚上好，感谢各位今晚前来。"),
    (4.10, 7.20, "I never thought I would come back to this town.",
     "我从没想过还会回到这个小镇。"),
    (7.34, 10.28, "But here I am, standing in front of the old house.",
     "但此刻我就站在这栋老房子前面。"),
    (10.60, 13.40, "Nothing has changed, except everything.",
     "什么都没变，除了所有事。"),
    (14.02, 17.30, "You remember the summer we spent here, don't you?",
     "你还记得我们在这里度过的那个夏天吧？"),
    (17.62, 20.10, "The whole street used to smell like rain.",
     "整条街以前总有雨后的味道。"),
    (20.44, 23.80, "I could hear your voice from the other end of the road.",
     "我在路那头就能听见你的声音。"),
]


def seed_demo(win: MainWindow) -> None:
    """填一份像真跑完的界面，纯为看布局。"""
    from ..cues import Cue

    sample = Path(__file__).resolve().parents[2] / "samples" / "jfk.mp4"
    if sample.exists():
        win.media = sample
        win.file_card.set_file(sample, "0 分 11.0 秒 · aac 1ch")
        win.player.load(sample)          # 时间轴视图要看到画面
        win.player_gone.setVisible(True)
    else:
        win.file_card.name.setText("evening_scene_01.mp4")
        win.file_card.meta.setText("42 分 18.6 秒 · aac 2ch")

    cues = []
    for i, (s, e, src, dst) in enumerate(DEMO, 1):
        cue = Cue(i, s, e, src, dst)
        if i in (4, 7):
            cue.add_flag("long")
        cues.append(cue)
    win.cues = cues
    win._mode = "cues"          # 假装跑完了：浮层上的重译/重识该是能点的

    for i, row in enumerate(win.steps):
        note = {0: "0.8s", 1: "6.5s", 2: "0.1s", 3: "4.4s", 4: "0.0s"}[i]
        row.set_state("done", note)
        win._step_states[i] = "done"
    win.bar.setValue(100)
    win.status.setText("完成：7 条 · 用时 11.9 秒 · 2 条需检查")
    win.log.show()
    win.log_toggle.setChecked(True)
    win.log.appendPlainText("VAD: 4 段语音 / 1 个识别块，语音占比 77%")
    win.log.appendPlainText("识别完成: 2 段，用时 6.5s")
    win.log.appendPlainText("断句: 2 段 -> 7 条字幕")
    win.log.appendPlainText("翻译: 新译 7 / 缓存 0 / 跳过 0 / 失败 0")
    win.pick_table()
    win._set_running(False)
    win.btn_export.setEnabled(True)
    win.tl_page.show_cue(1)
    win.player.seek(float(DEMO[0][0]), play=False)
    win.footer.setText(f"已生成：{sample.with_suffix('.zh.srt')}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vt.gui")
    ap.add_argument("media", nargs="?", default=None)
    ap.add_argument("--shot", default=None, help="截图到指定 png 后退出")
    ap.add_argument("--demo", action="store_true")
    args = ap.parse_args(argv)

    # 缩放策略是进程级的，必须在 QApplication 之前定下来
    dpi.apply_policy()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("视频字幕翻译")
    app.setStyle("Fusion")

    root = Path(__file__).resolve().parents[2]
    cfg_path = root / "config.toml"
    cfg = load_config(str(cfg_path))

    dpi.set_scale(cfg.ui.scale)          # 0 = 跟着显示器密度自动走
    base = QFont("Microsoft YaHei UI")
    base.setPixelSize(dpi.px(13))
    app.setFont(base)
    app.setStyleSheet(stylesheet(dpi.ui_scale()))

    win = MainWindow(cfg, cfg_path)
    win.show()

    if args.demo:
        seed_demo(win)
    elif args.media:
        win.set_file(Path(args.media))

    if args.shot:
        out = Path(args.shot)
        out.parent.mkdir(parents=True, exist_ok=True)

        def grab() -> None:
            win.grab().save(str(out))
            app.quit()

        QTimer.singleShot(900 if args.demo else 400, grab)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
