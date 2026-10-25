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
JOBS_DIR = WORKSPACE_DIR / "jobs"  # 每任务一个独立目录（截图任务同样落在这里）
DB_PATH = DATA_DIR / "workstation.db"

# 服务监听（只绑本机回环）
HOST = os.environ.get("WORKSTATION_HOST", "127.0.0.1")
PORT = int(os.environ.get("WORKSTATION_PORT", "8801"))

# MinerU 本地 doclib 服务
MINERU_BASE_URL = os.environ.get("WORKSTATION_MINERU_URL", "http://127.0.0.1:15980/api/v1")
MINERU_EXE_DEFAULT = r"D:\Miniconda\envs\mineru\Scripts\mineru.exe"
MINERU_DEFAULT_TIER = os.environ.get("WORKSTATION_MINERU_TIER", "standard")

# 允许上传的扩展名（MinerU 支持 PDF/图片；.epub 走 EPUB → TeX/PDF 直排线）
UPLOAD_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".epub"}

# 截图转代码：单张截图大小上限（格式按文件头判定，见 routes/shots.py）
MAX_SHOT_MB = 30

# MinerU 解析档位（UI 下拉与后端校验共用同一来源）
TIERS = ("flash", "basic", "standard", "advanced")

# ---------- 电子书 TeX 重排（subprocess 调用「影印书处理」仓库工具链） ----------

# 工具链仓库根目录（含 工具/json_to_tex.py 与自带 .venv）；环境变量可覆盖
SCAN2TEX_DIR_DEFAULT = r"D:\data\学习\清华\课程资料\大二上\个人项目\影印书处理"
# 重排模式：book=整体重排 / perpage=逐页重排（UI 下拉与后端校验共用同一来源）
TEX_MODES = ("book", "perpage")
# 目录栏数：1=单栏（默认）/ 2=双栏（UI 下拉与后端校验共用同一来源）
TOC_COLUMNS = (1, 2)
# 封面图允许的格式（与 json_to_tex.py 的 _COVER_EXTS 一致）
COVER_EXTENSIONS = {".png", ".jpg", ".jpeg", ".pdf"}
XELATEX_EXE_DEFAULT = (
    r"C:\Users\Lenovo\AppData\Local\Programs\MiKTeX\miktex\bin\x64\xelatex.exe")
# MiKTeX 自带的 pdftoppm（PDF → PNG，截图 TeX 出图用）
PDFTOPPM_EXE_DEFAULT = (
    r"C:\Users\Lenovo\AppData\Local\Programs\MiKTeX\miktex\bin\x64\pdftoppm.exe")

# ---------- 截图转代码：Markdown → LaTeX 片段（pandoc） ----------
PANDOC_EXE_DEFAULT = r"C:\Users\Lenovo\AppData\Local\Pandoc\pandoc.exe"


def mineru_exe() -> str | None:
    """定位 mineru 可执行文件：显式环境变量 > 默认 conda 环境 > PATH。"""
    env = os.environ.get("WORKSTATION_MINERU_EXE")
    if env:
        return env
    if Path(MINERU_EXE_DEFAULT).exists():
        return MINERU_EXE_DEFAULT
    return shutil.which("mineru")


def scan2tex_dir() -> Path | None:
    """定位「影印书处理」仓库：显式环境变量 > 默认路径；无效返回 None。"""
    env = os.environ.get("WORKSTATION_SCAN2TEX_DIR")
    root = Path(env) if env else Path(SCAN2TEX_DIR_DEFAULT)
    return root if (root / "工具" / "json_to_tex.py").is_file() else None


def scan2tex_python() -> str | None:
    """影印书处理仓库自带 venv 解释器（fitz 等依赖装在这里，不能换别的 python）。"""
    root = scan2tex_dir()
    if root is None:
        return None
    py = root / ".venv" / "Scripts" / "python.exe"
    return str(py) if py.is_file() else None


def photo_scan_script() -> Path | None:
    """「黑白扫描化」预处理入口（工具/photo2scan.py）；仓库无效时 None。"""
    root = scan2tex_dir()
    if root is None:
        return None
    script = root / "工具" / "photo2scan.py"
    return script if script.is_file() else None


def epub_to_tex_script() -> Path | None:
    """EPUB → TeX/PDF 工具入口（工具/epub_to_tex.py）；仓库无效时 None。

    该工具 import 同目录 json_to_tex.py，故直接复用 scan2tex_dir() 的探针
    （探针本身即检查 工具/json_to_tex.py 存在）。
    """
    root = scan2tex_dir()
    if root is None:
        return None
    script = root / "工具" / "epub_to_tex.py"
    return script if script.is_file() else None


def nup_script() -> Path | None:
    """缩印工具入口（工具/pdf_nup.py）；仓库无效时 None。"""
    root = scan2tex_dir()
    if root is None:
        return None
    script = root / "工具" / "pdf_nup.py"
    return script if script.is_file() else None


def photo_scan_python() -> str | None:
    """photo2scan 专用解释器（扫描化实验 .venv：cv2 + rapidocr + pymupdf）。

    注意与 scan2tex_python 是两套环境：TeX 工具链在仓库根 .venv，
    拍照线链路在 调研/扫描化实验/.venv。
    """
    root = scan2tex_dir()
    if root is None:
        return None
    py = root / "调研" / "扫描化实验" / ".venv" / "Scripts" / "python.exe"
    return str(py) if py.is_file() else None


def xelatex_exe() -> str | None:
    """定位 xelatex：显式环境变量 > 默认 MiKTeX 路径 > PATH。"""
    env = os.environ.get("WORKSTATION_XELATEX")
    if env:
        return env
    if Path(XELATEX_EXE_DEFAULT).exists():
        return XELATEX_EXE_DEFAULT
    return shutil.which("xelatex")


def pdftoppm_exe() -> str | None:
    """定位 pdftoppm（PDF → PNG，截图 TeX 出图用）：环境变量 > xelatex 同目录 >
    默认 MiKTeX 路径 > PATH。"""
    env = os.environ.get("WORKSTATION_PDFTOPPM")
    if env:
        return env
    xelatex = xelatex_exe()
    if xelatex:
        sibling = Path(xelatex).with_name("pdftoppm.exe")
        if sibling.is_file():
            return str(sibling)
    if Path(PDFTOPPM_EXE_DEFAULT).exists():
        return PDFTOPPM_EXE_DEFAULT
    return shutil.which("pdftoppm")


def pandoc_exe() -> str | None:
    """定位 pandoc（截图转代码的 TeX 片段生成）：环境变量 > 默认路径 > PATH。"""
    env = os.environ.get("WORKSTATION_PANDOC")
    if env:
        return env
    if Path(PANDOC_EXE_DEFAULT).exists():
        return PANDOC_EXE_DEFAULT
    return shutil.which("pandoc")


def ensure_dirs() -> None:
    for d in (DATA_DIR, WORKSPACE_DIR, INBOX_DIR, JOBS_DIR):
        d.mkdir(parents=True, exist_ok=True)
