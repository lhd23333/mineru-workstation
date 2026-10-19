"""N 页缩印引擎：PDF → A4 每面 2/4/6 页缩印 PDF（横板课件省纸打印）。

不经 MinerU 解析（纯 PDF 拼版，无需 GPU），subprocess 调用「影印书处理」
仓库的 工具/pdf_nup.py（位置见 config.nup_script，用仓库根 .venv，pymupdf）：

    源 PDF → 每 per_sheet 页一组拼到一张 A4 竖版（行优先、等比居中、
    不旋转；等高网格版式〔用户决策 2026-10-12 回归〕，引擎另有 fit
    贴内容版式保留为可选项）→ job_dir/<stem>_nup{per_sheet}.pdf；
    per_sheet=2 → 1 列 × 2 行（上下）；4 → 2 列 × 2 行；6 → 2 列 × 3 行。
    frame=True 时给每个已填内容的格子描细黑框（默认不加），产物名改为
    <stem>_nup{per_sheet}_黑框.pdf（与无框版区分，result 与下载名同步）。

进度：解析 stdout 锚点（"[nup] 打开…"/"[i/M] 拼装…"/"[nup] 完成…"）
映射 6..88；取消：逐行检查并 taskkill 杀进程树。纯 CPU 秒级任务，小文件
进度可能直接从打开跳到完成。
"""
from __future__ import annotations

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

# 每面页数 → (列, 行)；行优先（用户决策 2026-10-12：读序 1,2 / 3,4 / 5,6）
# 2 页 = 上下两张（1 列 × 2 行），4 页 = 2×2，6 页 = 2×3（原有六页缩印）
LAYOUTS = {2: (1, 2), 4: (2, 2), 6: (2, 3)}
DEFAULT_PER_SHEET = 6
ORDER = "row"
LAYOUT = "grid"  # 等高网格（用户决策 2026-10-12 回归旧版式）；fit=行高贴合内容（引擎保留）

# 进度分段（顶层上限 PROGRESS_CAP=88，done 由执行器置 100）
_P_START = 6                    # 启动
_P_OPEN = 10                    # "[nup] 打开 …"
_P_LO, _P_HI = 14, 80           # 每面循环（[i/M] 线性段）
# 完成行 → PROGRESS_CAP

_TIMEOUT = 900.0                # 兜底超时（秒级任务，此处仅防病态输入卡死）

_OPEN_RE = re.compile(
    r"\[nup\] 打开 .+?：(\d+) 页，每面 (\d+)×(\d+)（(行|列)优先）→ (\d+) 面")
# "[nup] 完成 → <路径>（N 页 → M 面，X.Xs）"
_DONE_RE = re.compile(r"\[nup\] 完成 → (.+?)（(\d+) 页 → (\d+) 面，([\d.]+)s）")
_SHEET_RE = re.compile(r"^\[(\d+)/(\d+)\] 拼装")


class PdfNupError(RuntimeError):
    """缩印失败。消息面向用户，可直接进任务错误栏。"""


class PdfNupCancelled(RuntimeError):
    """用户取消了缩印任务。"""


def impose_to_dir(input_pdf, job_dir, *, per_sheet: int = DEFAULT_PER_SHEET,
                  frame: bool = False, progress_cb=None,
                  cancel_check=None) -> dict:
    """PDF → job_dir/<stem>_nup{per_sheet}.pdf；返回产物汇总 dict。

    per_sheet=每面页数（2 / 4 / 6，默认 6），决定网格 1×2 / 2×2 / 2×3。
    frame=True 时给每个已填内容的格子描细黑框（默认不加），产物名改为
    <stem>_nup{per_sheet}_黑框.pdf。
    progress_cb(percent, stage) 报告进度（0..100，本引擎内部刻度，
    由调用方映射到任务总进度）；cancel_check() 返回 True 时抛 PdfNupCancelled。
    """
    input_pdf = Path(input_pdf).resolve()
    job_dir = Path(job_dir).resolve()
    job_dir.mkdir(parents=True, exist_ok=True)
    if input_pdf.suffix.lower() != ".pdf":
        raise PdfNupError("缩印仅支持 PDF 文件")
    try:
        cols, rows = LAYOUTS[int(per_sheet)]
    except (KeyError, TypeError, ValueError):
        raise PdfNupError(
            f"不支持的每面页数：{per_sheet}（可选 2 / 4 / 6）") from None
    py = config.scan2tex_python()
    script = config.nup_script()
    if py is None or script is None:
        raise PdfNupError(
            "未找到缩印工具链（需影印书处理仓库的 工具/pdf_nup.py "
            "与仓库根 .venv）。请检查路径，或用环境变量 "
            "WORKSTATION_SCAN2TEX_DIR 指定仓库根目录")

    _report(progress_cb, _P_START, "启动缩印")
    # -u 无缓冲：工具自身不 flush，管道下不加 -u 进度会在结尾一次性涌出
    cmd = [py, "-u", str(script), str(input_pdf), "--out-dir", str(job_dir),
           "--cols", str(cols), "--rows", str(rows), "--order", ORDER,
           "--layout", LAYOUT]   # 显式声明，不依赖引擎默认值
    if frame:
        cmd.append("--frame")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    kwargs: dict = {}
    if os.name == "nt":
        # 无窗口 + 低于正常优先级
        kwargs["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | 0x00004000)
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(job_dir), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", env=env, **kwargs)
    except OSError as exc:
        raise PdfNupError(f"无法启动 pdf_nup.py：{exc}") from exc

    started = time.time()
    tail: list[str] = []
    pdf_name = ""
    pages = sheets = 0
    tool_elapsed = 0.0
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = (line or "").rstrip()
            if not line:
                continue
            tail.append(line)
            tail = tail[-12:]
            if cancel_check is not None and cancel_check():
                _kill_tree(proc)
                raise PdfNupCancelled("缩印已取消")
            if time.time() - started > _TIMEOUT:
                _kill_tree(proc)
                raise PdfNupError(
                    f"缩印超时（>{int(_TIMEOUT / 60)} 分钟）")
            match = _DONE_RE.search(line)
            if match:
                pdf_name = Path(match.group(1)).name
                pages, sheets = int(match.group(2)), int(match.group(3))
                tool_elapsed = float(match.group(4))
            hit = _match_line(line)
            if hit is not None:
                _report(progress_cb, *hit)
        rc = proc.wait(timeout=60.0)
    finally:
        if proc.poll() is None:
            _kill_tree(proc)

    if rc != 0:
        raise PdfNupError(_friendly_error(rc, tail))
    out_pdf = job_dir / pdf_name if pdf_name else None
    if out_pdf is None or not out_pdf.is_file():
        cands = sorted(job_dir.glob("*_nup*.pdf"))
        if not cands:
            raise PdfNupError(f"缩印产物缺失：{_tail(tail)}")
        out_pdf = cands[-1]
    if frame and not out_pdf.stem.endswith("_黑框"):
        # 黑框版改名区分（工具只认 _nup{N}.pdf；replace 覆盖式重命名，
        # 重试场景下同名旧产物直接被替换）
        renamed = out_pdf.with_name(out_pdf.stem + "_黑框" + out_pdf.suffix)
        out_pdf.replace(renamed)
        out_pdf = renamed
    elapsed = round(time.time() - started, 1)
    _report(progress_cb, PROGRESS_CAP,
            f"缩印完成（{pages} 页 → {sheets} 面，{elapsed:.0f}s）")
    return {"pdf": out_pdf.name, "pages": pages, "sheets": sheets,
            "per_sheet": int(per_sheet), "cols": cols, "rows": rows,
            "frame": bool(frame),
            "elapsed_s": elapsed, "tool_elapsed_s": tool_elapsed}


# ---------- 内部辅助 ----------

def _match_line(line: str) -> tuple[int, str] | None:
    """把工具 stdout 一行映射为 (percent, stage)；无锚点返回 None。"""
    match = _SHEET_RE.match(line)
    if match:
        idx, count = int(match.group(1)), int(match.group(2))
        pct = _P_LO + int((_P_HI - _P_LO) * idx / max(1, count))
        return pct, f"缩印：第 {idx}/{count} 面"
    match = _OPEN_RE.search(line)
    if match:
        return _P_OPEN, f"缩印：{match.group(1)} 页 → {match.group(5)} 面"
    if line.strip().startswith("[nup] 完成"):
        return PROGRESS_CAP, "缩印完成"
    return None


def _friendly_error(rc: int, tail: list[str]) -> str:
    joined = " | ".join(tail)
    if "已加密" in joined:
        return "无法缩印：PDF 已加密，请先用无密码版本"
    if "FileNotFoundError" in joined or "输入文件不存在" in joined:
        return "无法缩印：源文件不存在"
    return f"缩印失败（退出码 {rc}）：{_tail(tail)}"
