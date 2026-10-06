"""全局配置：路径常量与环境变量覆盖。

所有路径基于项目根目录推导；可用环境变量覆盖，便于开发与打包。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# 数据与工作区（运行时生成，不入 git）
DATA_DIR = Path(os.environ.get("WORKSTATION_DATA_DIR", BASE_DIR / "data"))
WORKSPACE_DIR = Path(os.environ.get("WORKSTATION_WORKSPACE_DIR", BASE_DIR / "workspace"))
INBOX_DIR = WORKSPACE_DIR / "inbox"  # 上传的源文件
JOBS_DIR = WORKSPACE_DIR / "jobs"  # 每任务一个独立目录
DB_PATH = DATA_DIR / "workstation.db"

# 服务监听（只绑本机回环）
HOST = os.environ.get("WORKSTATION_HOST", "127.0.0.1")
PORT = int(os.environ.get("WORKSTATION_PORT", "8801"))

# MinerU 本地 doclib 服务
MINERU_BASE_URL = os.environ.get("WORKSTATION_MINERU_URL", "http://127.0.0.1:15980/api/v1")
MINERU_EXE_DEFAULT = r"D:\Miniconda\envs\mineru\Scripts\mineru.exe"
MINERU_DEFAULT_TIER = os.environ.get("WORKSTATION_MINERU_TIER", "standard")

# 允许上传的扩展名（M1 以 PDF 为主，兼顾 MinerU 支持的图片）
UPLOAD_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}

# MinerU 解析档位（UI 下拉与后端校验共用同一来源）
TIERS = ("flash", "basic", "standard", "advanced")


def mineru_exe() -> str | None:
    """定位 mineru 可执行文件：显式环境变量 > 默认 conda 环境 > PATH。"""
    env = os.environ.get("WORKSTATION_MINERU_EXE")
    if env:
        return env
    if Path(MINERU_EXE_DEFAULT).exists():
        return MINERU_EXE_DEFAULT
    return shutil.which("mineru")


def ensure_dirs() -> None:
    for d in (DATA_DIR, WORKSPACE_DIR, INBOX_DIR, JOBS_DIR):
        d.mkdir(parents=True, exist_ok=True)
