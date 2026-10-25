"""截图 TeX 片段 → PNG 长图。

链路：xelatex（ctex 中文 article）编译片段 → MiKTeX 自带 pdftoppm 逐页转
PNG → Pillow 裁掉页边白边后竖向拼接为一张长图。

不引入新的 Python 依赖：xelatex / pdftoppm 都来自本机 MiKTeX；图片合成用
已经在 requirements 里的 Pillow。产物固定为任务目录下的 ``tex_image.png``
（原子替换），编译中间件留在 ``<任务目录>/tex_image/`` 便于排查。

失败语义：图片是可选产物，编译失败不应让截图任务失败——调用方捕获
``TexImageError`` 后把消息写进 meta 的 ``image_error`` 即可。
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path

from PIL import Image

from .. import config

OUTPUT_NAME = "tex_image.png"
BUILD_DIR = "tex_image"

DPI = 200                    # 长图清晰度；A4 一页约 1654 px 宽
_MAX_PAGES = 40              # 异常片段（整本书）不把内存吃光
_MAX_PIXELS = 120_000_000    # 拼接后像素上限，超过则等比缩小
_MARGIN_PX = 24              # 长图四周留白
_PAGE_GAP_PX = 16            # 页与页之间的间隔
_TRIM_PAD_PX = 4             # 裁白边时保留的一点余量
_WHITE_LEVEL = 246           # 像素亮度高于它视为页边空白

_XELATEX_TIMEOUT = 120.0
_PDFTOPPM_TIMEOUT = 60.0

_PREAMBLE = r"""\documentclass[12pt]{article}
\usepackage[a4paper,margin=15mm]{geometry}
\usepackage{ctex}
\usepackage{amsmath,amssymb}
\usepackage{graphicx}
\usepackage{longtable,booktabs}
\usepackage{hyperref}
\usepackage[normalem]{ulem}
\setcounter{secnumdepth}{0}
\setlength{\parindent}{0pt}
\pagestyle{empty}
% pandoc 3.x 给无标题长表格输出 {\def\LTcaptype{none}...}，新版 longtable 会
% 直接 \refstepcounter{none}；补一个占位计数器，否则报 No counter 'none' defined
\newcounter{none}
% 文本模式里的希腊字母（识别结果常见 π、θ）交给中文字体渲染，避免缺字
\xeCJKDeclareCharClass{CJK}{"0370 -> "03FF, "2460 -> "24FF}
\begin{document}
"""

_ERROR_LINE_RE = re.compile(r"(?m)^! .*$")
_PAGE_FILE_RE = re.compile(r"^page-(\d+)\.png$")

# 同一时刻只允许一个编译：产物固定写在任务目录，后台编译与「重新生成」若并发
# 会互相清空 build 目录。串行化代价可忽略（单张 2~5 秒）。
_RENDER_LOCK = threading.Lock()


class TexImageError(RuntimeError):
    """TeX 片段编译成图片失败。消息面向用户，可直接展示。"""


class TexImageCancelled(RuntimeError):
    """用户取消了图片生成。"""


def _check_cancel(cancel_check) -> None:
    if cancel_check is not None and cancel_check():
        raise TexImageCancelled("任务已取消")


def _run(args: list[str], cwd: Path, timeout: float) -> tuple[int, str]:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            args, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", env=env,
            timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired:
        raise TexImageError(
            f"子命令超时（{int(timeout)}s）：{Path(args[0]).name}") from None
    except OSError as exc:
        raise TexImageError(
            f"子命令无法启动：{Path(args[0]).name}（{exc}）") from exc
    return proc.returncode, proc.stdout or ""


def _build_document(tex: str) -> str:
    """包成可编译文档；片段末尾统一补 \\end{document}。"""
    body = (tex or "").strip()
    if not body:
        raise TexImageError("TeX 片段为空，无法编译")
    return _PREAMBLE + body + "\n\\end{document}\n"


def _trim_white(img: Image.Image) -> Image.Image:
    """裁掉页面四周的白边；全白页原样返回。"""
    mask = img.convert("L").point(lambda v: 255 if v < _WHITE_LEVEL else 0)
    bbox = mask.getbbox()
    if bbox is None:
        return img
    left, top, right, bottom = bbox
    return img.crop((
        max(0, left - _TRIM_PAD_PX),
        max(0, top - _TRIM_PAD_PX),
        min(img.width, right + _TRIM_PAD_PX),
        min(img.height, bottom + _TRIM_PAD_PX),
    ))


def _compose(pages: list[Image.Image]) -> Image.Image:
    """把各页居中竖排成一张长图（白底），并限制总像素。"""
    width = max(p.width for p in pages) + 2 * _MARGIN_PX
    height = (sum(p.height for p in pages)
              + _PAGE_GAP_PX * (len(pages) - 1) + 2 * _MARGIN_PX)
    if width * height > _MAX_PIXELS:
        scale = (_MAX_PIXELS / (width * height)) ** 0.5
        width = max(1, int(width * scale))
        height = max(1, int(height * scale))
        pages = [p.resize((max(1, int(p.width * scale)),
                           max(1, int(p.height * scale))), Image.LANCZOS)
                 for p in pages]
        gap = max(1, int(_PAGE_GAP_PX * scale))
        margin = max(1, int(_MARGIN_PX * scale))
    else:
        gap, margin = _PAGE_GAP_PX, _MARGIN_PX
    canvas = Image.new("RGB", (width, height), "white")
    y = margin
    for page in pages:
        canvas.paste(page, ((width - page.width) // 2, y))
        y += page.height + gap
    return canvas


def _error_detail(output: str) -> str:
    """从 xelatex 输出里取第一条错误，压成一行给用户看。"""
    errors = _ERROR_LINE_RE.findall(output)
    if errors:
        return " ".join(errors[0].split())
    squeezed = " ".join((output or "").split())
    return squeezed[-300:] or "无输出"


def render_to_png(
    tex: str,
    job_dir,
    *,
    cancel_check=None,
    dpi: int = DPI,
) -> dict:
    """编译 TeX 片段并生成 ``tex_image.png``；返回图片信息 dict。

    失败抛 ``TexImageError``（消息可直接展示）；取消抛 ``TexImageCancelled``。
    编译过程串行化：同一时刻只处理一张（见 ``_RENDER_LOCK``）。
    """
    with _RENDER_LOCK:
        return _render_to_png(
            tex, job_dir, cancel_check=cancel_check, dpi=dpi)


def _render_to_png(
    tex: str,
    job_dir,
    *,
    cancel_check=None,
    dpi: int = DPI,
) -> dict:
    job_dir = Path(job_dir).resolve()
    job_dir.mkdir(parents=True, exist_ok=True)
    xelatex = config.xelatex_exe()
    if xelatex is None:
        raise TexImageError(
            "未找到 xelatex（需要 MiKTeX / TeX Live）。"
            "请安装并加入 PATH，或用环境变量 WORKSTATION_XELATEX 指定")
    pdftoppm = config.pdftoppm_exe()
    if pdftoppm is None:
        raise TexImageError(
            "未找到 pdftoppm（MiKTeX 自带）。"
            "请检查 MiKTeX 安装，或用环境变量 WORKSTATION_PDFTOPPM 指定")

    _check_cancel(cancel_check)
    started = time.time()
    build_dir = job_dir / BUILD_DIR
    build_dir.mkdir(parents=True, exist_ok=True)
    for stale in build_dir.iterdir():
        if stale.is_file():
            stale.unlink(missing_ok=True)

    doc_tex = build_dir / "doc.tex"
    doc_tex.write_text(_build_document(tex), encoding="utf-8")

    # cwd 用任务目录：片段里的 \includegraphics{images/...} 是相对结果目录的
    rc, out = _run(
        [xelatex, "-interaction=nonstopmode", "-halt-on-error",
         f"-output-directory={build_dir}", str(doc_tex)],
        cwd=job_dir, timeout=_XELATEX_TIMEOUT)
    _check_cancel(cancel_check)
    doc_pdf = build_dir / "doc.pdf"
    if rc != 0 or not doc_pdf.is_file():
        raise TexImageError(f"xelatex 编译失败：{_error_detail(out)}")
    missing_chars = out.count("Missing character")

    rc, out = _run(
        [pdftoppm, "-png", "-r", str(int(dpi)), str(doc_pdf), "page"],
        cwd=build_dir, timeout=_PDFTOPPM_TIMEOUT)
    if rc != 0:
        raise TexImageError(f"PDF 转图片失败：{_error_detail(out)}")

    page_files = sorted(
        (p for p in build_dir.iterdir() if _PAGE_FILE_RE.match(p.name)),
        key=lambda p: int(_PAGE_FILE_RE.match(p.name).group(1)))
    if not page_files:
        raise TexImageError("PDF 转图片失败：没有生成任何页面")
    if len(page_files) > _MAX_PAGES:
        raise TexImageError(
            f"内容过长（{len(page_files)} 页），超过 {_MAX_PAGES} 页上限；"
            "请分段截图后重试")

    pages: list[Image.Image] = []
    try:
        for path in page_files:
            with Image.open(path) as img:
                pages.append(_trim_white(img.convert("RGB")))
        canvas = _compose(pages)
        target = job_dir / OUTPUT_NAME
        part = target.with_suffix(".png.part")
        canvas.save(part, "PNG", optimize=True)
        part.replace(target)
    finally:
        for page in pages:
            page.close()

    _check_cancel(cancel_check)
    return {
        "png": OUTPUT_NAME,
        "pages": len(page_files),
        "width": canvas.width,
        "height": canvas.height,
        "missing_chars": missing_chars,
        "elapsed_s": round(time.time() - started, 1),
    }
