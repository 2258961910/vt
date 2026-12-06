"""界面样式：一套浅色、低对比的卡片式外观。

刻意不用渐变色和阴影 —— 桌面工具看的是信息密度，装饰越多越显得业余。
"""

FONT_SANS = '"Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif'
FONT_MONO = '"Cascadia Mono", "Consolas", monospace'

QSS = f"""
QWidget {{
    font-family: {FONT_SANS};
    font-size: 13px;
    color: #1f2328;
}}
QMainWindow, #Root {{ background: #f6f7f9; }}
QDialog {{ background: #ffffff; }}

QMenuBar {{
    background: #f6f7f9;
    border: none;
    padding: 1px 2px;
}}
QMenuBar::item {{
    padding: 3px 10px;
    background: transparent;
    border-radius: 6px;
}}
QMenuBar::item:selected {{ background: #eceef2; }}
QMenu {{
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    padding: 5px;
}}
QMenu::item {{ padding: 6px 20px 6px 12px; border-radius: 5px; }}
QMenu::item:selected {{ background: #eef3fe; color: #1f2328; }}
QMenu::item:disabled {{ color: #9aa3af; }}
QMenu::separator {{ height: 1px; background: #eceef2; margin: 5px 6px; }}
QGroupBox {{
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px 12px 6px 12px;
    font-size: 12px;
    color: #6e7681;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    background: #ffffff;
    color: #6e7681;
}}

#Card {{
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 10px;
}}

#Title {{ font-size: 15px; font-weight: 500; }}
#Subtitle, #Muted {{ color: #6e7681; font-size: 12px; }}
#SectionTitle {{ font-size: 12px; font-weight: 500; color: #6e7681; }}

QPushButton {{
    font-size: 13px;
    padding: 7px 14px;
    border-radius: 7px;
    border: 1px solid #e5e7eb;
    background: #ffffff;
}}
QPushButton:hover {{ background: #f3f4f6; }}
QPushButton:pressed {{ background: #eceef2; }}
QPushButton:disabled {{ color: #9aa3af; background: #f3f4f6; border-color: #e5e7eb; }}

QPushButton#Primary {{
    background: #2f6fed; color: #ffffff; border: 1px solid #2f6fed; font-weight: 500;
}}
QPushButton#Primary:hover {{ background: #2a63d4; border-color: #2a63d4; }}
QPushButton#Primary:disabled {{ background: #c3d0ef; border-color: #c3d0ef; color: #ffffff; }}

QPushButton#Link {{
    border: none; background: transparent; color: #2f6fed; padding: 2px 4px;
}}
QPushButton#Link:hover {{ background: #eef3fe; }}

QTableWidget {{
    background: #ffffff;
    border: none;
    gridline-color: transparent;
    selection-background-color: #eef3fe;
    selection-color: #1f2328;
    alternate-background-color: #fafbfc;
}}
QTableWidget::item {{ padding: 4px 6px; border-bottom: 1px solid #f0f1f4; }}
QHeaderView::section {{
    background: #ffffff;
    color: #6e7681;
    font-size: 12px;
    border: none;
    border-bottom: 1px solid #e5e7eb;
    padding: 8px 6px;
}}
QTableCornerButton::section {{ background: #ffffff; border: none; }}

QProgressBar {{
    background: #eceef2;
    border: none;
    border-radius: 2px;
}}
QProgressBar::chunk {{ background: #2f6fed; border-radius: 2px; }}

QPlainTextEdit#Log {{
    background: #fbfbfc;
    border: 1px solid #f0f1f4;
    border-radius: 7px;
    padding: 6px;
    color: #6e7681;
    font-family: {FONT_MONO};
    font-size: 12px;
}}

QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 7px;
    padding: 6px 9px;
    min-height: 18px;
}}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: #2f6fed;
}}
QComboBox::drop-down {{ border: none; width: 18px; }}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 0; border: none; }}
QComboBox QAbstractItemView {{
    background: #ffffff;
    border: 1px solid #e5e7eb;
    selection-background-color: #eef3fe;
    selection-color: #1f2328;
    outline: none;
}}

QCheckBox {{ spacing: 7px; }}
QCheckBox::indicator {{
    width: 15px; height: 15px;
    border: 1px solid #d0d5dd; border-radius: 4px; background: #ffffff;
}}
QCheckBox::indicator:checked {{
    background: #2f6fed; border-color: #2f6fed;
}}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #d8dce3; border-radius: 5px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: #c2c8d2; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; }}
QScrollBar::handle:horizontal {{ background: #d8dce3; border-radius: 5px; min-width: 28px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}

#PlayerView {{
    background: #0b0d10;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
}}
QScrollArea#LeftScroll, QScrollArea#LeftScroll > QWidget {{
    background: transparent;
    border: none;
}}
QScrollArea#LeftScroll QScrollBar:vertical {{ width: 8px; }}
QScrollArea#LeftScroll QScrollBar::handle:vertical {{
    background: #d8dce3; border-radius: 4px; min-height: 24px;
}}
QScrollArea#LeftScroll QScrollBar::handle:vertical:hover {{ background: #c2c8d2; }}
#VideoHost {{
    background: #0b0d10;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
}}
#PlayerDock {{
    background: rgba(9, 12, 17, 165);
    border: 1px solid rgba(255, 255, 255, 30);
    border-radius: 13px;
}}
QPushButton#PlayBtn {{
    background: transparent;
    border: none;
    border-radius: 12px;
    color: #ffffff;
    font-size: 11px;
    padding: 0;
}}
QPushButton#PlayBtn:hover {{ background: rgba(255, 255, 255, 30); }}
#PlayerTime {{ color: #e6edf6; font-size: 11px; }}

#DropZone {{
    background: #ffffff;
    border: 1px dashed #d0d5dd;
    border-radius: 12px;
}}
#DropZoneActive {{
    background: #f5f8ff;
    border: 1px dashed #2f6fed;
    border-radius: 12px;
}}
#StepName {{ color: #1f2328; }}
#StepNote {{ color: #9aa3af; font-size: 12px; }}
#Divider {{ background: #f0f1f4; }}
"""
