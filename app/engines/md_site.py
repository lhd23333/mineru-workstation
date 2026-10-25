"""阅读站 / 分章 Markdown 引擎：MinerU 解析 → 阅读友好版.md → 静态站点或分章 md。

subprocess 调用「影印书处理」工具链（不复制代码；位置见 config.scan2tex_dir）：

    1. MinerU 解析（复用 MineruLocalClient）                     进度 2..60
       → job_dir/result.json + images/
    2. json_to_readable.py --crop-images（按 bbox 从 PDF 裁图）   60..66
       → job_dir/阅读友好版.md + images/图X.Y.png
    3. md_to_site.py                                              66..88
       fmt=html → job_dir/site/（index.html + chNN.html + assets/ + images/）
       fmt=md   → job_dir/md/（00-目录.md + 每章一页 + images/）
    4. 打包 zip（站点或分章目录的顶层内容），作为下载产物

产物：<job_dir>/site.zip 或 md.zip；site.json 记录摘要（同时作为任务 result）。
取消：解析阶段由 MineruLocalClient 轮询点检查；裁图/生成之间显式检查点。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

from .. import config
from ..models import PROGRESS_CAP
from . import mineru_local
from .tex_reflow import find_result_json

logger = logging.getLogger(__name__)

# 进度分段（顶层上限 PROGRESS_CAP=88，done 由执行器置 100）
_P_PARSE_LO, _P_PARSE_HI = 2, 60
_P_CROP = 66
_P_BUILD = 70

_TIMEOUT_CROP = 1800.0
_TIMEOUT_SITE = 900.0

FORMATS = ("html", "md")


class SiteBuildError(RuntimeError):
    """阅读站 / 分章 md 生成失败。消息面向用户，可直接进任务错误栏。"""


class SiteBuildCancelled(RuntimeError):
    """用户取消了阅读站 / 分章 md 任务。"""


def build_to_dir(
    input_path,
    job_dir,
    *,
    fmt: str = "html",
    tier: str | None = None,
    pages: str = "all",
    title: str | None = None,
    progress_cb=None,
    cancel_check=None,
) -> dict:
    """全流程生成：返回产物清单 dict（同时写入 job_dir/site.json）。

    fmt=html 产出静态阅读站（每章一页 + 侧栏目录），fmt=md 产出分章 Markdown
    （供 MarkText 打开文件夹阅读）。progress_cb(percent, stage) 报告 0..88；
    cancel_check() 返回 True 时抛 SiteBuildCancelled。
    """
    input_path = Path(input_path).resolve()
    job_dir = Path(job_dir).resolve()
    job_dir.mkdir(parents=True, exist_ok=True)
    started = time.time()

    if not input_path.is_file():
        raise SiteBuildError(f"文件不存在：{input_path}")
    if input_path.suffix.lower() != ".pdf":
        raise SiteBuildError("阅读站 / 分章 Markdown 仅支持 PDF 文件")
    fmt = (fmt or "html").strip().lower()
    if fmt not in FORMATS:
        raise SiteBuildError(f"未知输出格式：{fmt}")

    scan_root = config.scan2tex_dir()
    py = config.scan2tex_python()
    if scan_root is None or py is None:
        raise SiteBuildError(
            "未找到「影印书处理」工具链（需仓库内的 工具/json_to_tex.py 与 .venv）。"
            "请检查路径，或用环境变量 WORKSTATION_SCAN2TEX_DIR 指定仓库根目录")
    site_script = scan_root / "工具" / "md_to_site.py"
    if not site_script.is_file():
        raise SiteBuildError(f"未找到阅读站工具：{site_script}")

    # 1) MinerU 解析（引擎内部 0..88 线性映射到 2..60）
    def parse_cb(percent: int, stage: str) -> None:
        _report(progress_cb, _lerp(percent, _P_PARSE_LO, _P_PARSE_HI), stage)

    client = mineru_local.MineruLocalClient(tier=tier)
    meta = client.parse_to_dir(
        input_path, job_dir, page_range=pages or "all",
        progress_cb=parse_cb, cancel_check=cancel_check)
    _check_cancel(cancel_check)
    result_json = find_result_json(job_dir, meta)

    # 2) 从原 PDF 裁剪插图并生成阅读友好版 md
    _report(progress_cb, _P_CROP, "裁剪插图并生成阅读友好版 Markdown")
    rc, out = _run(
        [py, str(scan_root / "工具" / "json_to_readable.py"), str(result_json),
         "--pdf", str(input_path), "--crop-images"],
        cwd=job_dir, timeout=_TIMEOUT_CROP)
    if rc != 0:
        raise SiteBuildError(f"阅读友好版生成失败（退出码 {rc}）：{_tail(out)}")
    md_path = job_dir / "阅读友好版.md"
    if not md_path.is_file():
        raise SiteBuildError(f"未找到阅读友好版 Markdown：{md_path.name}")
    images_exported = _grep_int(out, r"图片导出\s*(\d+)\s*张")
    _check_cancel(cancel_check)

    # 3) 生成站点或分章 markdown
    title_s = (title or "").strip() or input_path.stem
    out_dir = job_dir / ("site" if fmt == "html" else "md")
    if out_dir.exists():
        shutil.rmtree(out_dir)  # 重试任务时清掉上次残留
    args = [py, str(site_script), str(md_path), "--title", title_s]
    if fmt == "html":
        _report(progress_cb, _P_BUILD, "生成分章阅读站（pandoc 渲染 + KaTeX 资源）")
        args += ["--out", str(out_dir), "--katex-dir",
                 str(config.BASE_DIR / "static" / "vendor" / "katex")]
    else:
        _report(progress_cb, _P_BUILD, "拆分章节 Markdown")
        args += ["--split-md", str(out_dir), "--no-site"]
    rc, out = _run(args, cwd=job_dir, timeout=_TIMEOUT_SITE)
    if rc != 0:
        raise SiteBuildError(f"生成失败（退出码 {rc}）：{_tail(out)}")
    _check_cancel(cancel_check)

    # 4) 打包（zip 顶层即 index.html / 00-目录.md 等，下载后直接解压使用）
    _report(progress_cb, PROGRESS_CAP, "打包产物")
    zip_name = "site.zip" if fmt == "html" else "md.zip"
    zip_path = job_dir / zip_name
    file_count, zip_bytes = _zip_dir(out_dir, zip_path)

    if fmt == "html":
        chapters = len(list(out_dir.glob("ch[0-9][0-9].html")))
    else:
        chapters = len([p for p in out_dir.glob("*.md") if p.name != "00-目录.md"])

    summary = {
        "format": fmt,
        "title": title_s,
        "zip": zip_name,
        "zip_mb": round(zip_bytes / 1048576, 1),
        "files": file_count,
        "chapters": chapters,
        "images_exported": images_exported,
        "parse": {key: meta.get(key) for key in
                  ("sha256", "tier", "image_count", "elapsed_s")},
        "elapsed_s": round(time.time() - started, 1),
    }
    (job_dir / "site.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _report(progress_cb, PROGRESS_CAP,
            f"完成（{chapters} 章，{summary['elapsed_s']}s）")
    return summary


# ---------- 内部辅助 ----------

def _zip_dir(src_dir: Path, zip_path: Path) -> tuple[int, int]:
    """把目录内容（不含目录本身）打成 zip；返回 (文件数, 字节数)。"""
    if not src_dir.is_dir():
        raise SiteBuildError(f"产物目录不存在：{src_dir}")
    count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as zf:
        for p in sorted(src_dir.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(src_dir).as_posix())
                count += 1
    if count == 0:
        raise SiteBuildError("产物目录为空，未生成任何文件")
    return count, zip_path.stat().st_size


def _report(progress_cb, percent: int, stage: str) -> None:
    if progress_cb is not None:
        progress_cb(max(0, min(100, int(percent))), stage)


def _check_cancel(cancel_check) -> None:
    if cancel_check is not None and cancel_check():
        raise SiteBuildCancelled("任务已取消")


def _lerp(percent: int, lo: int, hi: int) -> int:
    """把解析引擎的 0..PROGRESS_CAP 进度线性映射到 [lo, hi]。"""
    ratio = max(0, min(PROGRESS_CAP, int(percent))) / PROGRESS_CAP
    return lo + int((hi - lo) * ratio)


def _grep_int(text: str, pattern: str) -> int | None:
    match = re.search(pattern, text)
    return int(match.group(1)) if match else None


def _tail(text: str, chars: int = 300) -> str:
    squeezed = " ".join((text or "").split())
    return squeezed[-chars:]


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
        raise SiteBuildError(
            f"子命令超时（{int(timeout)}s）：{Path(args[0]).name}") from None
    except OSError as exc:
        raise SiteBuildError(
            f"子命令无法启动：{Path(args[0]).name}（{exc}）") from exc
    return proc.returncode, proc.stdout or ""
