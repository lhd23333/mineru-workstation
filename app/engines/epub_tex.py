"""EPUB → TeX/PDF 引擎：直接调用「影印书处理」仓库的 epub_to_tex.py。

不经 MinerU 解析（EPUB 本身是结构化 HTML），subprocess 调用（不复制代码；
位置见 config.epub_to_tex_script）：

    1. epub_to_tex.py 走读 spine → 组装 ctexbook LaTeX              进度 8..60
       → job_dir/book.tex + job_dir/images/（插图 + 封面）
    2. xelatex ×2（工具内置，cwd=job_dir）                          72..88
       → job_dir/book.pdf（+ book.aux/.log/.out/.toc 中间物）

产物：book.tex + book.pdf + images/。epub.json 记录产物清单与统计（作为任务
result；**不含 mode 键**——下载路由据 mode 区分 book/perpage，EPUB 线固定 book）。

取消：逐行检查并 taskkill 杀进程树；两遍 xelatex 期间工具内 capture_output
无输出行，取消于该遍结束后生效（与 tex_reflow 的 xelatex 阶段语义一致）。
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

from .. import config
from ..models import PROGRESS_CAP
from .photo_scan import _kill_tree, _report, _tail

logger = logging.getLogger(__name__)

# 进度分段（顶层上限 PROGRESS_CAP=88，done 由执行器置 100）
_P_START = 6                       # 启动（读取 EPUB / 解包）
_P_PARSE_LO, _P_PARSE_HI = 8, 60   # 正文转换（[i/n] 线性段）
_P_TEX_DONE = 64                   # "完成: ...book.tex"
_P_XELATEX1 = 72                   # "xelatex 第 1 遍…"
_P_XELATEX2 = 82                   # "xelatex 第 2 遍…"
_P_PDF = PROGRESS_CAP              # "PDF: …（x MB）"

_TIMEOUT = 4 * 3600.0              # 整书（千页级）兜底

# 工具回显的生效书名/作者："  标题: X | 作者: Y"
# 注意必须用「标题[:：]」冒号锚定——统计行「  标题 335 | 脚注 1897…」也以
# 「标题」开头，startswith 会误判。
_META_RE = re.compile(r"标题[:：]\s*(.*?)\s*\|\s*作者[:：]\s*(.*)$")


class EpubTexError(RuntimeError):
    """EPUB 转换失败。消息面向用户，可直接进任务错误栏。"""


class EpubTexCancelled(RuntimeError):
    """用户取消了 EPUB 转换任务。"""


def convert_to_dir(epub_path, job_dir, *, title=None, author=None, limit: int = 0,
                   progress_cb=None, cancel_check=None) -> dict:
    """EPUB → book.tex + book.pdf（+ images/）；返回产物汇总 dict。

    progress_cb(percent, stage) 报告进度（0..100，本引擎内部刻度，
    由调用方映射到任务总进度）；cancel_check() 返回 True 时抛 EpubTexCancelled。
    limit 仅调试用（只转前 N 个 spine 文件），不暴露给 API。
    """
    epub_path = Path(epub_path).resolve()
    job_dir = Path(job_dir).resolve()
    job_dir.mkdir(parents=True, exist_ok=True)
    if epub_path.suffix.lower() != ".epub":
        raise EpubTexError("EPUB 转换仅支持 .epub 文件")
    py = config.scan2tex_python()
    script = config.epub_to_tex_script()
    if py is None or script is None:
        raise EpubTexError(
            "未找到 EPUB 转换工具链（需影印书处理仓库的 工具/epub_to_tex.py "
            "与仓库根 .venv）。请检查路径，或用环境变量 "
            "WORKSTATION_SCAN2TEX_DIR 指定仓库根目录")
    xelatex = config.xelatex_exe()
    # 工具对 --xelatex 传入值盲信（路径不存在会抛栈），这里显式预检
    if xelatex is None or not Path(xelatex).is_file():
        raise EpubTexError(
            "未找到 xelatex（EPUB 需编译 PDF）。请安装 MiKTeX / TeX Live，"
            "或用环境变量 WORKSTATION_XELATEX 指定 xelatex.exe 路径")

    _report(progress_cb, _P_START, "读取 EPUB 并生成 LaTeX")
    # -u 无缓冲：工具自身不 flush，管道下不加 -u 进度会在结尾一次性涌出
    cmd = [py, "-u", str(script), str(epub_path), "-o", str(job_dir),
           "--xelatex", xelatex]
    if (title or "").strip():
        cmd += ["--title", title.strip()]
    if (author or "").strip():
        cmd += ["--author", author.strip()]
    if limit:
        cmd += ["--limit", str(int(limit))]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    kwargs: dict = {}
    if os.name == "nt":
        # 无窗口 + 低于正常优先级：整书编译满载也不抢前台
        kwargs["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | 0x00004000)
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(job_dir), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", env=env, **kwargs)
    except OSError as exc:
        raise EpubTexError(f"无法启动 epub_to_tex.py：{exc}") from exc

    started = time.time()
    tail: list[str] = []
    meta_title = ""
    meta_author = ""
    files_total = 0
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = (line or "").rstrip()
            if not line:
                continue
            tail.append(line)
            tail = tail[-15:]
            if cancel_check is not None and cancel_check():
                _kill_tree(proc)
                raise EpubTexCancelled("EPUB 转换已取消")
            if time.time() - started > _TIMEOUT:
                _kill_tree(proc)
                raise EpubTexError(f"EPUB 转换超时（>{int(_TIMEOUT / 3600)} 小时）")
            match = _META_RE.search(line)
            if match:
                meta_title, meta_author = match.group(1), match.group(2)
                continue
            hit = _match_line(line)
            if hit is not None:
                pct, stage, files_in_line = hit
                if files_in_line:
                    files_total = files_in_line
                _report(progress_cb, pct, stage)
        rc = proc.wait(timeout=60.0)
    finally:
        if proc.poll() is None:
            _kill_tree(proc)

    if rc != 0:
        raise EpubTexError(_friendly_error(rc, tail))
    tex = job_dir / "book.tex"
    pdf = job_dir / "book.pdf"
    if not tex.is_file():
        raise EpubTexError(f"LaTeX 源码缺失（book.tex）：{_tail(tail)}")
    if not pdf.is_file():
        raise EpubTexError(f"PDF 产物缺失（book.pdf）：{_tail(tail)}")

    images_dir = job_dir / "images"
    images = ([p.name for p in images_dir.glob("*") if p.is_file()]
              if images_dir.is_dir() else [])
    cover = [n for n in images if n.startswith("_cover")]
    summary = {
        "title": meta_title or (title or "").strip() or epub_path.stem,
        "author": meta_author or (author or "").strip() or None,
        "pdf": "book.pdf",
        "tex": "book.tex",
        "pages": _read_pages(job_dir / "book.log"),
        "image_count": len(images) - len(cover),
        "has_cover": bool(cover),
        "files": files_total,
        "elapsed_s": round(time.time() - started, 1),
    }
    (job_dir / "epub.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _report(progress_cb, _P_PDF, f"EPUB 转换完成（{summary['pages']} 页）")
    return summary


# ---------- 内部辅助 ----------

def _match_line(line: str) -> tuple[int, str, int] | None:
    """把工具 stdout 一行映射为 (percent, stage, files_total)；无锚点返回 None。

    files_total 仅在 [i/n] 行有值（其他锚点回传 0，调用方自行忽略）。
    """
    match = re.search(r"\[(\d+)/(\d+)\]", line)  # 行首有两个空格，不能 ^\[
    if match:
        idx, count = int(match.group(1)), int(match.group(2))
        pct = _P_PARSE_LO + int((_P_PARSE_HI - _P_PARSE_LO) * idx / max(1, count))
        return pct, f"转换正文：第 {idx}/{count} 个文件", count
    if line.strip().startswith("完成:"):
        return _P_TEX_DONE, "LaTeX 源码已生成，开始编译", 0
    if "xelatex 第 1 遍" in line:
        return _P_XELATEX1, "xelatex 编译第 1 遍（整书较慢，请耐心）", 0
    if "xelatex 第 2 遍" in line:
        return _P_XELATEX2, "xelatex 编译第 2 遍（整书较慢，请耐心）", 0
    if line.strip().startswith("PDF:"):
        return _P_PDF, "PDF 编译完成", 0
    return None


def _read_pages(log_path: Path) -> int:
    """从 xelatex 日志读页数（工具不打印页数）：Output written on book.pdf (N pages。"""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    match = re.search(r"Output written on [^(]*\((\d+)\s+pages?", text)
    return int(match.group(1)) if match else 0


def _friendly_error(rc: int, tail: list[str]) -> str:
    joined = " | ".join(tail)
    if "BadZipFile" in joined:
        return "无法读取 EPUB（文件可能损坏，或不是有效的 EPUB 文件）"
    return f"EPUB 转换失败（退出码 {rc}）：{_tail(tail)}"
