# vidtrans

视频 / 音频 → 双语字幕。抽音轨、识别、断句、翻译全部在本地跑：语音用 faster-whisper 识别，翻译调你自己启动的 OpenAI 兼容接口（ollama / LM Studio / llama.cpp / vLLM）。

## 功能

- 视频、音频都能进，输出双语 / 仅译文 / 仅原文的 SRT
- VAD 预扫过滤音乐段，词级时间戳断句，不会把一句话劈成两条
- 边识别边翻译，首条译文提前出来，总耗时基本不变
- 时间轴 + 画面字幕浮层校对：单击改、双击只播这一句、单条重译 / 重识 / 撤销
- 术语表保证专名一致，译文缓存让重跑不重复请求，历史记录可随时回看继续改

## 运行

前提：Windows 10/11、Python 3.11+、FFmpeg 在 `PATH` 里、一个已启动的 OpenAI 兼容翻译端点（默认连 `http://127.0.0.1:11434/v1`，即 ollama）。

```bat
git clone https://github.com/2258961910/vt.git
cd vt
setup.bat --mirror
run_gui.bat
```

`setup.bat` 建 `.venv` 并按显卡装 torch 与依赖（`--mirror` 走清华源，国内必加）；`run_gui.bat` 之后随时启动，`.venv` 不在时会自动补装。首次运行会下载 `large-v3` 模型，约 3 GB。

翻译端点、模型、目标语言在 `config.toml` 里改，最少要动这三行：

```toml
[translate]
provider = "ollama"       # ollama / lmstudio / llamacpp / vllm / custom
model = "qwen3:8b"        # 用 python -m vt ping 看有哪些
target_lang = "zh"
```

已有现成环境（装好了 torch + faster-whisper）就不用再装：

```bat
set VT_PYTHON=D:\some\venv\Scripts\python.exe
run_gui.bat
```

不开界面也能跑：

```bat
rem 输出同目录的 video.zh.srt
python -m vt run video.mp4

rem 检查翻译端点通不通
python -m vt ping
```
