"""界面样式：一套浅色、低对比的卡片式外观。

刻意不用渐变色和阴影 —— 桌面工具看的是信息密度，装饰越多越显得业余。

所有尺寸都过 ``p()``（= dpi.px）算，字号、内边距、圆角、滚动条宽度跟着显示器
密度一起变。写死 px 的话，4K/200% 上会出现「字变大了、行高没变」的错位。
"""

FONT_SANS = '"Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif'
FONT_MONO = '"Cascadia Mono", "Consolas", monospace'

INK = "#1f2328"
MUTED = "#5f6772"        # 次要文字。原来的 #6e7681 在高分屏上偏灰，读着费劲
FAINT = "#7b8494"        # 更淡一档：占位符、单位
LINE = "#e5e7eb"


def stylesheet(scale: float = 1.0) -> str:
    """按缩放系数生成 QSS。scale=1.0 就是设计稿的原始尺寸。"""

    def p(v: float) -> int:
        return max(1, int(round(v * scale)))

    return f"""
QWidget {{
    font-family: {FONT_SANS};
    font-size: {p(13)}px;
    color: {INK};
}}
QMainWindow, #Root {{ background: #f6f7f9; }}
QDialog {{ background: #ffffff; }}

QMenuBar {{
    background: #f6f7f9;
    border: none;
    padding: {p(1)}px {p(2)}px;
}}
QMenuBar::item {{
    padding: {p(3)}px {p(10)}px;
    background: transparent;
    border-radius: {p(6)}px;
}}
QMenuBar::item:selected {{ background: #eceef2; }}
QMenu {{
    background: #ffffff;
    border: 1px solid {LINE};
    border-radius: {p(8)}px;
    padding: {p(5)}px;
}}
QMenu::item {{ padding: {p(6)}px {p(20)}px {p(6)}px {p(12)}px; border-radius: {p(5)}px; }}
QMenu::item:selected {{ background: #eef3fe; color: {INK}; }}
QMenu::item:disabled {{ color: {FAINT}; }}
QMenu::separator {{ height: 1px; background: #eceef2; margin: {p(5)}px {p(6)}px; }}
QGroupBox {{
    border: 1px solid {LINE};
    border-radius: {p(8)}px;
    margin-top: {p(12)}px;
    padding: {p(12)}px {p(12)}px {p(6)}px {p(12)}px;
    font-size: {p(12)}px;
    color: {MUTED};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: {p(10)}px;
    padding: 0 {p(4)}px;
    background: #ffffff;
    color: {MUTED};
}}

#Card {{
    background: #ffffff;
    border: 1px solid {LINE};
    border-radius: {p(10)}px;
}}

#Title {{ font-size: {p(15)}px; font-weight: 500; }}
#Subtitle, #Muted {{ color: {MUTED}; font-size: {p(12)}px; }}
#SectionTitle {{ font-size: {p(12)}px; font-weight: 500; color: {MUTED}; }}

QPushButton {{
    font-size: {p(13)}px;
    padding: {p(7)}px {p(14)}px;
    border-radius: {p(7)}px;
    border: 1px solid {LINE};
    background: #ffffff;
}}
QPushButton:hover {{ background: #f3f4f6; }}
QPushButton:pressed {{ background: #eceef2; }}
QPushButton:disabled {{ color: {FAINT}; background: #f3f4f6; border-color: {LINE}; }}

QPushButton#Primary {{
    background: #2f6fed; color: #ffffff; border: 1px solid #2f6fed; font-weight: 500;
}}
QPushButton#Primary:hover {{ background: #2a63d4; border-color: #2a63d4; }}
QPushButton#Primary:disabled {{ background: #c3d0ef; border-color: #c3d0ef; color: #ffffff; }}

QPushButton#Link {{
    border: none; background: transparent; color: #2f6fed;
    padding: {p(2)}px {p(4)}px;
}}
QPushButton#Link:hover {{ background: #eef3fe; }}

QTableWidget {{
    background: #ffffff;
    border: none;
    gridline-color: transparent;
    selection-background-color: #eef3fe;
    selection-color: {INK};
    alternate-background-color: #fafbfc;
}}
QTableWidget::item {{ padding: {p(4)}px {p(6)}px; border-bottom: 1px solid #f0f1f4; }}
QHeaderView::section {{
    background: #ffffff;
    color: {MUTED};
    font-size: {p(12)}px;
    border: none;
    border-bottom: 1px solid {LINE};
    padding: {p(8)}px {p(6)}px;
}}
QTableCornerButton::section {{ background: #ffffff; border: none; }}

QProgressBar {{
    background: #eceef2;
    border: none;
    border-radius: {p(2)}px;
}}
QProgressBar::chunk {{ background: #2f6fed; border-radius: {p(2)}px; }}

QPlainTextEdit#Log {{
    background: #fbfbfc;
    border: 1px solid #f0f1f4;
    border-radius: {p(7)}px;
    padding: {p(6)}px;
    color: {MUTED};
    font-family: {FONT_MONO};
    font-size: {p(12)}px;
}}

QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
    background: #ffffff;
    border: 1px solid {LINE};
    border-radius: {p(7)}px;
    padding: {p(6)}px {p(9)}px;
    min-height: {p(18)}px;
}}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: #2f6fed;
}}
QComboBox::drop-down {{ border: none; width: {p(18)}px; }}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 0; border: none; }}
QComboBox QAbstractItemView {{
    background: #ffffff;
    border: 1px solid {LINE};
    selection-background-color: #eef3fe;
    selection-color: {INK};
    outline: none;
}}

QCheckBox {{ spacing: {p(7)}px; }}
QCheckBox::indicator {{
    width: {p(15)}px; height: {p(15)}px;
    border: 1px solid #d0d5dd; border-radius: {p(4)}px; background: #ffffff;
}}
QCheckBox::indicator:checked {{
    background: #2f6fed; border-color: #2f6fed;
}}

QScrollBar:vertical {{ background: transparent; width: {p(10)}px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #d8dce3; border-radius: {p(5)}px; min-height: {p(28)}px; }}
QScrollBar::handle:vertical:hover {{ background: #c2c8d2; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{ background: transparent; height: {p(10)}px; }}
QScrollBar::handle:horizontal {{ background: #d8dce3; border-radius: {p(5)}px; min-width: {p(28)}px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}

#PlayerView {{
    background: #0b0d10;
    border: 1px solid {LINE};
    border-radius: {p(8)}px;
}}
QScrollArea#LeftScroll, QScrollArea#LeftScroll > QWidget {{
    background: transparent;
    border: none;
}}
QScrollArea#LeftScroll QScrollBar:vertical {{ width: {p(8)}px; }}
QScrollArea#LeftScroll QScrollBar::handle:vertical {{
    background: #d8dce3; border-radius: {p(4)}px; min-height: {p(24)}px;
}}
QScrollArea#LeftScroll QScrollBar::handle:vertical:hover {{ background: #c2c8d2; }}
#VideoHost {{
    background: #0b0d10;
    border: 1px solid {LINE};
    border-radius: {p(8)}px;
}}
#PlayerDock {{
    background: rgba(9, 12, 17, 165);
    border: 1px solid rgba(255, 255, 255, 30);
    border-radius: {p(13)}px;
}}
QPushButton#PlayBtn {{
    background: transparent;
    border: none;
    border-radius: {p(12)}px;
    color: #ffffff;
    font-size: {p(11)}px;
    padding: 0;
}}
QPushButton#PlayBtn:hover {{ background: rgba(255, 255, 255, 30); }}
#PlayerTime {{ color: #e6edf6; font-size: {p(11)}px; }}

#DropZone {{
    background: #ffffff;
    border: 1px dashed #d0d5dd;
    border-radius: {p(12)}px;
}}
#DropZoneActive {{
    background: #f5f8ff;
    border: 1px dashed #2f6fed;
    border-radius: {p(12)}px;
}}
#StepName {{ color: {INK}; }}
#StepNote {{ color: {FAINT}; font-size: {p(12)}px; }}
#Divider {{ background: #f0f1f4; }}
"""
