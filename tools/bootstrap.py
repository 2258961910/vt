#!/usr/bin/env python
"""把运行环境一次装好：建 .venv → 装 torch（按显卡选 CUDA/CPU）→ 装 requirements.txt。

装完 run_gui.bat 会直接用 .venv，不用再管环境。

    python tools/bootstrap.py               # 自动：有 NVIDIA 卡就装 CUDA 版
    python tools/bootstrap.py --cpu         # 强制 CPU 版（没显卡，或先跑起来看看）
    python tools/bootstrap.py --cuda 121    # 指定 CUDA 版本
    python tools/bootstrap.py --check       # 只打印计划，不装任何东西
    python tools/bootstrap.py --force-torch # 重装 torch（例如 CPU 版换 CUDA 版）
    python tools/bootstrap.py --mirror      # 依赖走清华源（国内网络）

需要 Python 3.11+（代码用了标准库 tomllib）。FFmpeg 不在这里装，见结束时的提示。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv"
IS_WIN = os.name == "nt"
VENV_PY = VENV / ("Scripts/python.exe" if IS_WIN else "bin/python")
REQUIREMENTS = ROOT / "requirements.txt"

TORCH_INDEX = "https://download.pytorch.org/whl/{channel}"
DEFAULT_CUDA = "128"          # 与本项目验证过的 torch 2.11+cu128 对齐
MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"


def cuda_tag(raw: str) -> str:
    """'128' / 'cu128' / '12.8' → 'cu128'。"""
    v = raw.strip().lower().replace("cu", "").replace(".", "").replace(" ", "")
    return f"cu{v or DEFAULT_CUDA}"


def label_of(channel: str) -> str:
    return "CPU 版" if channel == "cpu" else f"CUDA {channel[2:]}"


# 驱动能支持到哪一档，就装哪一档的轮子；顺序从新到旧
CHANNEL_LADDER = [("12.8", "cu128"), ("12.6", "cu126"), ("12.4", "cu124"),
                  ("12.1", "cu121"), ("11.8", "cu118")]


def _driver_cuda() -> str:
    """nvidia-smi 报的 "CUDA Version: 13.0" → "13.0"；拿不到返回空串。"""
    try:
        proc = subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    # 新版驱动写 "CUDA UMD Version: 13.4"，老版本写 "CUDA Version: 12.4"
    m = re.search(r"CUDA(?: UMD)? Version:\s*([0-9]+(?:\.[0-9]+)?)", proc.stdout or "")
    return m.group(1) if m else ""


def pick_channel(driver: str) -> str:
    """按驱动版本挑一个存在的轮子档位；驱动很新也只用 cu128（够用且验证过）。"""
    if not driver:
        return cuda_tag(DEFAULT_CUDA)
    try:
        major, _, minor = driver.partition(".")
        dv = float(f"{int(major)}.{int(minor or 0)}")
    except ValueError:
        return cuda_tag(DEFAULT_CUDA)
    for need, tag in CHANNEL_LADDER:
        if dv >= float(need):
            return tag
    return "cu118"


def say(msg: str = "") -> None:
    print(msg, flush=True)


def head(title: str) -> None:
    say(f"\n== {title}")


def fail(msg: str, code: int = 1) -> int:
    say(f"\n[失败] {msg}")
    return code


def _venv_python_works() -> bool:
    if not VENV_PY.exists():
        return False
    proc = subprocess.run([str(VENV_PY), "-c", "import sys; print(sys.version.split()[0])"],
                          capture_output=True, text=True)
    return proc.returncode == 0


def _gpu_name() -> str:
    """有 NVIDIA 卡就返回型号，没有返回空串。"""
    if not shutil.which("nvidia-smi"):
        return ""
    try:
        proc = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                              capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0:
        return ""
    names = [n.strip() for n in (proc.stdout or "").splitlines() if n.strip()]
    return names[0] if names else ""


def _torch_state() -> tuple[bool, str]:
    """返回 (是否已装, 一句话描述)。"""
    if not _venv_python_works():
        return False, "未创建虚拟环境"
    code = ("import torch;"
            "print(torch.__version__ + (' | CUDA ' + torch.version.cuda if torch.version.cuda else ' | CPU 版'))")
    proc = subprocess.run([str(VENV_PY), "-c", code], capture_output=True, text=True)
    if proc.returncode != 0:
        return False, "未安装"
    return True, (proc.stdout or "").strip() or "已安装"


def _run(cmd: list[str], what: str) -> int:
    say(f"\n$ {' '.join(cmd)}")
    try:
        return subprocess.call(cmd)
    except KeyboardInterrupt:
        say(f"\n[中断] {what} 没做完，重跑本脚本会接着装。")
        return 130


def _ensure_venv(check_only: bool) -> int:
    if _venv_python_works():
        say(f"虚拟环境已就绪: {VENV}")
        return 0
    if check_only:
        say(f"虚拟环境: 需要新建 {VENV}（用 {sys.executable}）")
        return 0
    head("创建虚拟环境 .venv")
    if VENV.exists():
        # 半成品（上次中断留下的）：只当可执行文件真的能用才保留
        say(f"{VENV} 存在但不可用，重建")
        shutil.rmtree(VENV, ignore_errors=True)
    rc = _run([sys.executable, "-m", "venv", str(VENV)], "创建虚拟环境")
    if rc != 0 or not VENV_PY.exists():
        return fail("创建虚拟环境失败。确认 base Python 自带了 venv/ensurepip，"
                    "或手动执行: python -m venv .venv")
    # venv 自带 pip；极少数精简版 Python 没有，补一次 ensurepip
    probe = subprocess.run([str(VENV_PY), "-m", "pip", "--version"], capture_output=True, text=True)
    if probe.returncode != 0:
        say("venv 里没有 pip，尝试 ensurepip 补上…")
        fix = _run([str(VENV_PY), "-m", "ensurepip", "--upgrade"], "补 pip")
        if fix != 0:
            return fail("虚拟环境里装不上 pip，请换用 python.org 的官方安装包重试。")
    return 0


def _install_torch(channel: str, force: bool, mirror: bool, check_only: bool) -> int:
    installed, desc = _torch_state()
    if installed and not force:
        say(f"torch: {desc}")
        if channel != "cpu" and "CUDA" not in desc:
            say("       ↑ 这是 CPU 版，有显卡的话建议 --force-torch 换成 CUDA 版（识别快十几倍）")
        return 0
    if channel == "cpu":
        cmd = [str(VENV_PY), "-m", "pip", "install", "--disable-pip-version-check",
               "torch>=2.4,<3"]
        if mirror:
            cmd += ["--index-url", MIRROR]
    else:
        cmd = [str(VENV_PY), "-m", "pip", "install", "--disable-pip-version-check",
               "torch>=2.4,<3", "--index-url", TORCH_INDEX.format(channel=channel)]
    if force:
        cmd.append("--force-reinstall")
    if check_only:
        say(f"torch: 将安装 {label_of(channel)}")
        say(f"        $ {' '.join(cmd)}")
        return 0

    head(f"安装 torch（{label_of(channel)}，几百 MB 到 2 GB）")
    say("这一步最慢，网速差的时候可能要十几分钟，中断了重跑会续上。")
    rc = _run(cmd, "安装 torch")
    if rc != 0:
        if channel != "cpu":
            return fail("CUDA 版 torch 装不上（这个 CUDA 版本可能没有对应轮子）。"
                        f"可以先跑: python tools/bootstrap.py --cpu")
        return fail("torch 装失败，检查网络或加 --mirror。")
    return 0


def _ascii_requirements() -> Path:
    """给 pip 一个纯 ASCII 的 requirements 副本。

    pip 用系统 locale 解码 requirements 文件，中文 Windows 上是 GBK，
    文件里只要有一个中文字节就直接 UnicodeDecodeError 崩掉。这里按 UTF-8
    读源文件、剥掉注释，另写一份 ASCII 副本；依赖行本身含非 ASCII 则报错。
    """
    try:
        text = REQUIREMENTS.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = REQUIREMENTS.read_text(encoding="utf-8", errors="replace")
    lines = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if not line.isascii():
            fail(f"{REQUIREMENTS.name} 的依赖行含非 ASCII 字符：{raw.strip()!r}")
            raise SystemExit(1)
        lines.append(line)
    tmp = ROOT / ".work" / "requirements.ascii.txt"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text("\n".join(lines) + "\n", encoding="ascii")
    return tmp


def _install_requirements(mirror: bool, check_only: bool) -> int:
    if not REQUIREMENTS.exists():
        return fail(f"缺少 {REQUIREMENTS.name}，仓库不完整。")
    req = _ascii_requirements()
    cmd = [str(VENV_PY), "-m", "pip", "install", "--disable-pip-version-check",
           "-r", str(req)]
    if mirror:
        cmd += ["--index-url", MIRROR]
    if check_only:
        say(f"依赖: 将安装 {REQUIREMENTS.name}")
        say(f"      $ {' '.join(cmd)}")
        return 0

    head("安装 requirements.txt")
    rc = _run(cmd, "安装依赖")
    if rc != 0:
        return fail("依赖安装失败。先看上面是哪一步报错；国内网络慢可加 --mirror。")
    return 0


def _verify(channel: str) -> int:
    head("验证")
    code = (
        "import importlib.metadata as md\n"
        "import PyQt6.QtWidgets, faster_whisper, numpy, torch\n"
        "def v(n):\n"
        "    try: return md.version(n)\n"
        "    except Exception: return '?'\n"
        "print(f'PyQt6        {v(\"PyQt6\")}')\n"
        "print(f'faster-whisper {v(\"faster-whisper\")}')\n"
        "print(f'numpy        {v(\"numpy\")}')\n"
        "print(f'torch        {torch.__version__}  cuda={torch.cuda.is_available()}'\n"
        "      + (f' ({torch.cuda.get_device_name(0)})' if torch.cuda.is_available() else ''))\n"
    )
    rc = subprocess.call([str(VENV_PY), "-c", code])
    if rc != 0:
        return fail("环境装完了但导入失败，把上面的报错发出来看看。")
    if channel != "cpu":
        probe = subprocess.run([str(VENV_PY), "-c",
                                "import torch; print(1 if torch.cuda.is_available() else 0)"],
                               capture_output=True, text=True)
        if (probe.stdout or "").strip() != "1":
            say("\n[提示] 装了 CUDA 版 torch，但这台机器用不上 CUDA（驱动太旧或显卡不支持）。")
            say("       识别会退回 CPU，large-v3 会非常慢。可以：")
            say("       · 升级 NVIDIA 驱动后重跑；或 · 换 medium 模型；或 · 重装成 --cpu。")
    return 0


def _report_ffmpeg() -> None:
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return
    head("还缺 FFmpeg")
    say("抽音轨靠 ffmpeg/ffprobe，它们不在 PATH 里。二选一：")
    say("  · winget install Gyan.FFmpeg      （装完重开终端）")
    say("  · 或下载后把 ffmpeg.exe 路径写进 config.toml 的 [media] ffmpeg / ffprobe")


def _next_steps() -> None:
    head("下一步")
    say("  GUI :  run_gui.bat")
    say("  CLI :  .venv\\Scripts\\python -m vt run 视频.mp4" if IS_WIN
        else "  CLI :  .venv/bin/python -m vt run 视频.mp4")
    say("  翻译需要 OpenAI 兼容接口（ollama / LM Studio / 云端 API），在 config.toml 的 [translate] 配。")
    say("  首次识别会下载 whisper 模型（large-v3 约 3 GB），之后走缓存。")


def main() -> int:
    ap = argparse.ArgumentParser(description="准备 .venv 与运行依赖")
    ap.add_argument("--cpu", action="store_true", help="强制装 CPU 版 torch")
    ap.add_argument("--cuda", default="", help=f"指定 CUDA 版本（默认 {DEFAULT_CUDA}）")
    ap.add_argument("--check", action="store_true", help="只打印计划，不安装")
    ap.add_argument("--force-torch", action="store_true", help="重装 torch")
    ap.add_argument("--mirror", action="store_true", help="pip 依赖走清华源")
    ap.add_argument("--skip-torch", action="store_true", help="跳过 torch（已有可用环境时用）")
    args = ap.parse_args()

    if sys.version_info < (3, 11):
        return fail(f"需要 Python 3.11+，当前是 {sys.version.split()[0]}。"
                    "装新版本后再跑（项目用了标准库 tomllib）。")

    gpu = _gpu_name()
    driver = _driver_cuda() if gpu else ""
    if args.cpu:
        channel = "cpu"
    elif args.cuda:
        channel = "cpu" if args.cuda.lower() == "cpu" else cuda_tag(args.cuda)
    else:
        channel = pick_channel(driver) if gpu else "cpu"

    head("计划")
    say(f"项目目录 : {ROOT}")
    say(f"引导解释器 : {sys.executable} ({sys.version.split()[0]})")
    say(f"虚拟环境 : {VENV}")
    say(f"显卡     : {gpu or '没检测到 NVIDIA 卡'}"
        + (f"（驱动支持 CUDA {driver}）" if driver else ""))
    say(f"torch    : {label_of(channel)}")
    if not args.mirror:
        say("提示     : 国内网络直连 PyPI 常常只有几十 KB/s，慢到离谱就重跑并加 --mirror")

    rc = _ensure_venv(args.check)
    if rc:
        return rc
    if not args.skip_torch:
        rc = _install_torch(channel, args.force_torch, args.mirror, args.check)
        if rc:
            return rc
    rc = _install_requirements(args.mirror, args.check)
    if rc:
        return rc
    if args.check:
        say("\n(--check 只打印计划，什么都没装)")
        return 0
    rc = _verify(channel)
    if rc:
        return rc
    _report_ffmpeg()
    _next_steps()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
