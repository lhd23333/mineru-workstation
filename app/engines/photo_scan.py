"""黑白扫描化预处理引擎：PDF → 逐页拍照线处理（final3 链路）→ 扫描化 PDF。

subprocess 调用「影印书处理」仓库的 工具/photo2scan.py（用其扫描化实验 .venv，
见 config.photo_scan_python），对 PDF 逐页执行：
  方向归一（抽样 ≤8 页投票，整本统一无损旋转）→ L1（deskew + 透视/bbox 兜底）
  → 黑白扫描化（背景除法 + OTSU）→ 拼装扫描化 PDF。

产物：job_dir/<stem>_scan.pdf（替代原 PDF 作为 TeX 重排后续步骤的输入）。

进度：流式解析 photo2scan 的 stdout（[pdf]/[probe]/[i/n] 行）映射到 0..100；
取消：读到下一行输出时检查，杀进程树（方向判定阶段子进程无中途输出，
取消在该阶段结束后生效）；CPU 占用由 photo2scan 内部限制（P2S_THREADS，
默认 4 线程 + 低于正常优先级）。
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from pathlib import Path

from .. import config

logger = logging.getLogger(__name__)

_TIMEOUT = 6 * 3600.0        # 整书扫描化兜底超时（数百页 × 每页若干秒）
_CANCEL_KILL_WAIT = 30.0     # 取消后等待 taskkill 完成的上限


class PhotoScanError(RuntimeError):
    """黑白扫描化预处理失败。消息面向用户，可直接进任务错误栏。"""


class PhotoScanCancelled(RuntimeError):
    """用户取消了预处理。"""


def preprocess_pdf(input_pdf, job_dir, *, progress_cb=None, cancel_check=None) -> Path:
    """PDF → 黑白扫描化 PDF；返回扫描化 PDF 路径。

    progress_cb(percent, stage) 报告进度（0..100，本引擎内部刻度，
    由调用方映射到任务总进度）；cancel_check() 返回 True 时抛 PhotoScanCancelled。
    """
    input_pdf = Path(input_pdf).resolve()
    job_dir = Path(job_dir).resolve()
    job_dir.mkdir(parents=True, exist_ok=True)
    py = config.photo_scan_python()
    script = config.photo_scan_script()
    if py is None or script is None:
        raise PhotoScanError(
            "未找到「黑白扫描化」工具链（需影印书处理仓库的 工具/photo2scan.py "
            "与 调研/扫描化实验/.venv）。请检查路径，或用环境变量 "
            "WORKSTATION_SCAN2TEX_DIR 指定仓库根目录")

    cmd = [py, "-u", str(script), str(input_pdf),
           "--out-dir", str(job_dir), "--clean"]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env.setdefault("P2S_THREADS", "4")  # photo2scan 的 CPU 限制（默认 4 线程）
    kwargs: dict = {}
    if os.name == "nt":
        # 无窗口 + 低于正常优先级：满载也不抢前台
        kwargs["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | 0x00004000)
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(job_dir), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", env=env, **kwargs)
    except OSError as exc:
        raise PhotoScanError(f"无法启动 photo2scan：{exc}") from exc

    started = time.time()
    tail: list[str] = []
    total_pages = 0
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = (line or "").rstrip()
            if not line:
                continue
            tail.append(line)
            tail = tail[-12:]
            if cancel_check is not None and cancel_check():
                _kill_tree(proc)
                raise PhotoScanCancelled("预处理已取消")
            if time.time() - started > _TIMEOUT:
                _kill_tree(proc)
                raise PhotoScanError(
                    f"黑白扫描化超时（>{int(_TIMEOUT / 3600)} 小时）")
            match = re.search(r"\[pdf\] 拆页 (\d+) 页", line)
            if match:
                total_pages = int(match.group(1))
                _report(progress_cb, 8, f"扫描化：已拆页 {total_pages} 页")
                continue
            if line.startswith("[probe]"):
                _report(progress_cb, 18, "扫描化：方向判定")
                continue
            match = re.match(r"^\[(\d+)/(\d+)\]", line)
            if match:
                idx, count = int(match.group(1)), int(match.group(2))
                pct = 20 + int(65 * idx / max(1, count))
                _report(progress_cb, pct, f"扫描化：第 {idx}/{count} 页")
                continue
            if line.startswith("[pdf] 拼装"):
                _report(progress_cb, 90, "扫描化：拼装 PDF")
                continue
        rc = proc.wait(timeout=60.0)
    finally:
        if proc.poll() is None:
            _kill_tree(proc)

    if rc != 0:
        raise PhotoScanError(
            f"黑白扫描化失败（退出码 {rc}）：{_tail(tail)}")
    out_pdf = job_dir / f"{input_pdf.stem}_scan.pdf"
    if not out_pdf.is_file():
        raise PhotoScanError(
            f"扫描化输出缺失（{out_pdf.name}）：{_tail(tail)}")
    _report(progress_cb, 100,
            f"扫描化完成（{total_pages} 页，{time.time() - started:.0f}s）")
    return out_pdf


# ---------- 内部辅助 ----------

def _report(progress_cb, percent: int, stage: str) -> None:
    if progress_cb is not None:
        progress_cb(max(0, min(100, int(percent))), stage)


def _kill_tree(proc: subprocess.Popen) -> None:
    """杀 photo2scan 及其子进程树（其内部还会起 orient/geom/scanify 子进程）。"""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=_CANCEL_KILL_WAIT)
        else:
            proc.kill()
    except Exception:  # noqa: BLE001 —— 尽力而为，不掩盖上层异常
        logger.warning("清理 photo2scan 进程树失败（pid=%s）", proc.pid)


def _tail(lines: list[str], chars: int = 300) -> str:
    squeezed = " | ".join(" ".join(line.split()) for line in lines)
    return squeezed[-chars:]
