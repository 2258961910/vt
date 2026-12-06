"""设置对话框：只放 MVP 阶段真正会调的参数，写进 config.local.toml。

不动 config.toml —— 那份带注释，是给人手改的。界面改的东西落在覆盖层，
启动时叠加在上面，两边互不踩。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QAbstractSpinBox, QComboBox, QDialog, QDialogButtonBox,
                             QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
                             QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                             QPushButton, QSpinBox, QVBoxLayout, QWidget)

from ..client import ApiError, OpenAICompatClient
from ..config import PROVIDER_PRESETS, AppConfig
from ..translator import builtin_prompt

TARGET_LANGS = [("中文", "zh"), ("English", "en"), ("日本語", "ja"), ("한국어", "ko")]

# 源语言：auto 交给识别结果，其余写死（同时用于 ASR 语言和提示词里的 A）
SOURCE_LANGS = [
    ("自动识别", "auto"), ("日语", "ja"), ("英语", "en"), ("中文", "zh"),
    ("韩语", "ko"), ("法语", "fr"), ("德语", "de"), ("西班牙语", "es"),
    ("俄语", "ru"), ("泰语", "th"), ("越南语", "vi"), ("葡萄牙语", "pt"),
]

LOCAL_FILE = "config.local.toml"


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) else str(v)
    s = (str(v).replace("\\", "\\\\").replace('"', '\\"')
         .replace("\r", "").replace("\n", "\\n").replace("\t", "\\t"))
    return f'"{s}"'


def save_local(cfg: AppConfig, path: Path) -> None:
    """只写翻译/识别两段里界面管得到的键。"""
    t, a = cfg.translate, cfg.asr
    lines = [
        "# 由界面写入，覆盖 config.toml 里的同名字段。",
        "# 想手改长期配置请改 config.toml；删掉本文件即恢复。",
        "",
        "[translate]",
        f"provider = {_toml_value(t.provider)}",
        f"api_base = {_toml_value(t.api_base)}",
        f"model = {_toml_value(t.model)}",
        f"target_lang = {_toml_value(t.target_lang)}",
        f"source_lang = {_toml_value(t.source_lang)}",
        f"system_prompt = {_toml_value(t.system_prompt or '')}",
        f"batch_size = {_toml_value(int(t.batch_size))}",
        "",
        "[asr]",
        f"language = {_toml_value(a.language)}",
        f"model = {_toml_value(a.model)}",
        f"device = {_toml_value(a.device)}",
        f"compute_type = {_toml_value(a.compute_type)}",
        f"vad_threshold = {_toml_value(float(a.vad_threshold))}",
        # 界面里改不了、但可能手写在 config.local.toml 里的两条：保存时原样带回去，
        # 否则点一次"确定"就会丢，模型缓存路径一丢就得重新下 3 GB
        f"python = {_toml_value(a.python or '')}",
        f"hf_home = {_toml_value(a.hf_home or '')}",
        "",
        "[media]",
        f"output_dir = {_toml_value(cfg.media.output_dir or 'auto')}",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


class SettingsDialog(QDialog):
    def __init__(self, cfg: AppConfig, root: Path, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.root = root
        self.setWindowTitle("设置")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 14)
        outer.setSpacing(14)

        # —— 翻译 ——
        tr_box = QGroupBox("翻译（调用本机的兼容 OpenAI 接口）")
        tr_form = QFormLayout(tr_box)
        tr_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        tr_form.setHorizontalSpacing(12)
        tr_form.setVerticalSpacing(10)

        self.provider = QComboBox()
        for name in PROVIDER_PRESETS:
            self.provider.addItem(name, name)
        idx = self.provider.findData(cfg.translate.provider)
        self.provider.setCurrentIndex(max(0, idx))

        self.api_base = QLineEdit(cfg.translate.api_base or
                                  PROVIDER_PRESETS.get(cfg.translate.provider, ""))
        self.api_base.setPlaceholderText("http://127.0.0.1:11434/v1")

        self.model = QComboBox()
        self.model.setEditable(True)
        if cfg.translate.model:
            self.model.addItem(cfg.translate.model)
        self.model.setCurrentText(cfg.translate.model)

        probe = QPushButton("探测")
        probe.setToolTip("请求 /v1/models，列出该端点已加载的模型")
        probe.clicked.connect(self.probe_models)
        model_row = QWidget()
        mrow = QHBoxLayout(model_row)
        mrow.setContentsMargins(0, 0, 0, 0)
        mrow.setSpacing(8)
        mrow.addWidget(self.model, 1)
        mrow.addWidget(probe)

        self.source = QComboBox()
        self.source.setEditable(True)      # 也允许直接敲语言代码
        for label, code in SOURCE_LANGS:
            self.source.addItem(f"{label}（{code}）", code)
        s_idx = self.source.findData(cfg.translate.source_lang)
        self.source.setCurrentIndex(max(0, s_idx))
        self.source.setToolTip("auto = 用识别的语言；指定后 ASR 只识别该语言，"
                               "提示词里的 A 也用它")

        self.target = QComboBox()
        for label, code in TARGET_LANGS:
            self.target.addItem(f"{label}（{code}）", code)
        t_idx = self.target.findData(cfg.translate.target_lang)
        self.target.setCurrentIndex(max(0, t_idx))

        self.batch = QSpinBox()
        self.batch.setRange(1, 30)
        self.batch.setValue(int(cfg.translate.batch_size))
        self.batch.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.batch.setToolTip("一次请求打包多少条字幕。越大越省请求，但容易错行")

        tr_form.addRow("端点类型", self.provider)
        tr_form.addRow("接口地址", self.api_base)
        tr_form.addRow("模型", model_row)
        tr_form.addRow("源语言", self.source)
        tr_form.addRow("目标语言", self.target)
        tr_form.addRow("每批条数", self.batch)
        outer.addWidget(tr_box)

        # —— 提示词 ——
        prompt_box = QGroupBox("提示词（留空使用内置模板）")
        pv = QVBoxLayout(prompt_box)
        pv.setContentsMargins(12, 10, 12, 10)
        pv.setSpacing(8)

        self.prompt = QPlainTextEdit()
        self.prompt.setPlaceholderText(
            "可留空。占位符：{source_lang} {target_lang}（语言名）、"
            "{source_lang_code} {target_lang_code}（代码）")
        self.prompt.setMinimumHeight(96)
        self.prompt.setPlainText(cfg.translate.system_prompt or "")
        pv.addWidget(self.prompt)

        prow = QHBoxLayout()
        prow.setContentsMargins(0, 0, 0, 0)
        prow.setSpacing(8)
        load_btn = QPushButton("载入内置模板")
        load_btn.setObjectName("Link")
        load_btn.clicked.connect(self.load_builtin_prompt)
        clear_btn = QPushButton("清空（用内置）")
        clear_btn.setObjectName("Link")
        clear_btn.clicked.connect(self.prompt.clear)
        self.prompt_note = QLabel("")
        self.prompt_note.setObjectName("Muted")
        prow.addWidget(load_btn)
        prow.addWidget(clear_btn)
        prow.addStretch(1)
        prow.addWidget(self.prompt_note)
        pv.addLayout(prow)
        outer.addWidget(prompt_box)

        # —— 识别 ——
        asr_box = QGroupBox("识别")
        asr_form = QFormLayout(asr_box)
        asr_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        asr_form.setHorizontalSpacing(12)
        asr_form.setVerticalSpacing(10)

        self.asr_model = QComboBox()
        self.asr_model.setEditable(True)
        for name in ("large-v3", "large-v3-turbo", "medium", "small"):
            self.asr_model.addItem(name)
        self.asr_model.setCurrentText(cfg.asr.model)

        self.device = QComboBox()
        self.device.addItem("CUDA（显卡）", "cuda")
        self.device.addItem("CPU", "cpu")
        self.device.setCurrentIndex(max(0, self.device.findData(cfg.asr.device)))

        self.vad = QDoubleSpinBox()
        self.vad.setRange(0.2, 0.9)
        self.vad.setSingleStep(0.05)
        self.vad.setDecimals(2)
        self.vad.setValue(float(cfg.asr.vad_threshold))
        self.vad.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.vad.setToolTip("人声判定阈值。BGM 重的片子调到 0.6 更稳，代价是漏掉轻声台词")

        asr_form.addRow("模型", self.asr_model)
        asr_form.addRow("设备", self.device)
        asr_form.addRow("VAD 阈值", self.vad)
        outer.addWidget(asr_box)

        # —— 输出 ——
        out_box = QGroupBox("字幕输出")
        out_form = QFormLayout(out_box)
        out_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        out_form.setHorizontalSpacing(12)
        out_form.setVerticalSpacing(10)

        self.out_dir = QLineEdit()
        self.out_dir.setPlaceholderText("留空 = 跟视频同一个目录（默认）")
        cur = (cfg.media.output_dir or "").strip()
        self.out_dir.setText("" if cur.lower() in ("auto", "same", "video") else cur)
        self.out_dir.setToolTip("默认写在视频旁边：<视频目录>/<片名>.zh.srt。"
                                "填绝对路径可统一收到一处，相对路径按项目目录算")
        browse = QPushButton("浏览…")
        browse.setObjectName("Link")
        browse.clicked.connect(self.pick_out_dir)
        drow = QHBoxLayout()
        drow.setContentsMargins(0, 0, 0, 0)
        drow.setSpacing(8)
        drow.addWidget(self.out_dir, 1)
        drow.addWidget(browse)
        out_form.addRow("目录", drow)
        outer.addWidget(out_box)

        self.hint = QLabel("设置写入 config.local.toml，覆盖 config.toml 的同名字段。")
        self.hint.setObjectName("Muted")
        outer.addWidget(self.hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("Primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

        # 提示词那一块高度不固定，按内容自适应，别顶掉分组标题
        from PyQt6.QtWidgets import QApplication
        h = self.sizeHint().height()
        screen = QApplication.primaryScreen()
        if screen:
            h = min(h, screen.availableGeometry().height() - 80)
        self.resize(600, max(660, h + 10))
        self.setFocus()

    def probe_models(self) -> None:
        base = (self.api_base.text().strip() or
                PROVIDER_PRESETS.get(self.provider.currentData(), ""))
        if not base:
            self.hint.setText("先填接口地址")
            return
        try:
            client = OpenAICompatClient(base, "not-needed", timeout=5, retries=0)
            models = client.list_models()
        except ApiError as e:
            self.hint.setText(f"连不上：{e}")
            return
        if not models:
            self.hint.setText("该端点没有返回模型列表")
            return
        current = self.model.currentText()
        self.model.clear()
        self.model.addItems(models)
        self.model.setCurrentText(current if current in models else models[0])
        self.hint.setText(f"发现 {len(models)} 个模型，已填入第一个可用项")

    def load_builtin_prompt(self) -> None:
        self.prompt.setPlainText(builtin_prompt(self.target.currentData()))
        self.prompt_note.setText("已载入当前目标语言的模板，可继续改")

    def pick_out_dir(self) -> None:
        start = self.out_dir.text().strip() or str(Path.home())
        d = QFileDialog.getExistingDirectory(self, "字幕输出目录", start)
        if d:
            self.out_dir.setText(d)

    def apply_to(self, cfg: AppConfig) -> None:
        cfg.translate.provider = self.provider.currentData()
        cfg.translate.api_base = self.api_base.text().strip()
        cfg.translate.model = self.model.currentText().strip()
        cfg.translate.target_lang = self.target.currentData()
        src = self.source.currentData()
        if not src:      # 用户手敲了语言代码（下拉框可编辑）
            text = self.source.currentText().strip()
            src = (text.rsplit("（", 1)[-1].rstrip("）") if "（" in text else text) or "auto"
        cfg.translate.source_lang = src
        cfg.asr.language = src          # 识别与提示词共用同一个 A
        cfg.translate.system_prompt = self.prompt.toPlainText().strip()
        cfg.translate.batch_size = int(self.batch.value())
        cfg.asr.model = self.asr_model.currentText().strip()
        cfg.asr.device = self.device.currentData()
        cfg.asr.compute_type = "float16" if cfg.asr.device == "cuda" else "int8"
        cfg.asr.vad_threshold = float(self.vad.value())
        # 留空 = auto，字幕写在视频旁边
        cfg.media.output_dir = self.out_dir.text().strip() or "auto"

    def accept(self) -> None:
        self.apply_to(self.cfg)
        save_local(self.cfg, self.root / LOCAL_FILE)
        super().accept()
