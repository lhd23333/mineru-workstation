"""电子书 TeX 重排引擎：MinerU 解析 → 裁图 → 生成 LaTeX → xelatex 编译。

subprocess 调用「影印书处理」仓库的工具链（不复制代码；位置见 config.scan2tex_dir）：

    0. （可选）黑白扫描化预处理：photo2scan.py 逐页（方向归一→L1→二值）   进度 2..20
       → job_dir/<stem>_scan.pdf（勾选后替换 input_path，后续步骤全部基于它）
    1. MinerU 解析（复用 MineruLocalClient）                    进度 2..55 / 22..55
       → job_dir/result.json（分批解析时由分片合并出 result_merged.json）
       + images/（doclib 原位图，辅产物）
    2. json_to_readable.py --crop-images（按 bbox 从（扫描化）PDF 裁图） 55..58
       → images/ 下「图X.Y.png」（json_to_tex 引用的命名）
    3. json_to_tex.py（生成整书 tex；整体 / 逐页两种模式）        58..62
    4. xelatex ×2（编译 PDF）                                   62..88

产物：整体模式 book.tex + book.pdf；逐页模式 perpage/（pNNNN.tex 片段 + _preamble.tex
+ main.tex）+ perpage/main.pdf。reflow.json 记录产物清单与统计（作为任务 result）。

取消：解析阶段由 MineruLocalClient 的轮询点检查；扫描化阶段由 photo_scan 逐行
检查并杀进程树；各步骤之间有显式检查点（其余子命令本身较短，不打断运行中的
子进程）。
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
from . import mineru_local, photo_scan

logger = logging.getLogger(__name__)

# 进度分段（顶层上限 PROGRESS_CAP=88，done 由执行器置 100）
_P_PREP_LO, _P_PREP_HI = 2, 20     # 黑白扫描化预处理（可选项）
_P_PARSE_LO, _P_PARSE_HI = 2, 55   # 默认解析段
_P_PARSE_LO_PS = 22                # 勾选扫描化时的解析段起点（终点同上）
_P_IMAGES = 58
_P_TEX = 62
_P_COMPILE1 = 68
_P_COMPILE2 = 78

# 子命令超时（秒）：裁图对整书（数百页）较慢，放宽；tex 生成与编译远超实际耗时即可
_TIMEOUT_CROP = 1800.0
_TIMEOUT_TEX = 1200.0
_TIMEOUT_XELATEX = 1800.0


class TexReflowError(RuntimeError):
    """TeX 重排失败。消息面向用户，可直接进任务错误栏。"""


class TexReflowCancelled(RuntimeError):
    """用户取消了 TeX 重排任务。"""


def reflow_to_dir(
    input_path,
    job_dir,
    *,
    tier: str | None = None,
    pages: str = "all",
    mode: str = "book",
    title: str | None = None,
    author: str | None = None,
    cover_path: str | None = None,
    toc_columns: int = 1,
    use_photo_scan: bool = False,
    progress_cb=None,
    cancel_check=None,
) -> dict:
    """全流程重排：返回产物清单 dict（同时写入 job_dir/reflow.json）。

    progress_cb(percent, stage) 报告进度（0..PROGRESS_CAP）；
    cancel_check() 返回 True 时抛 TexReflowCancelled。
    """
    input_path = Path(input_path).resolve()
    job_dir = Path(job_dir).resolve()
    job_dir.mkdir(parents=True, exist_ok=True)
    started = time.time()

    if not input_path.is_file():
        raise TexReflowError(f"文件不存在：{input_path}")
    if input_path.suffix.lower() != ".pdf":
        raise TexReflowError("电子书 TeX 重排仅支持 PDF 文件")
    mode = (mode or "book").strip().lower()
    if mode not in config.TEX_MODES:
        raise TexReflowError(f"未知重排模式：{mode}")
    toc_columns = int(toc_columns)
    if toc_columns not in config.TOC_COLUMNS:
        raise TexReflowError(f"未知目录栏数：{toc_columns}")

    scan_root = config.scan2tex_dir()
    py = config.scan2tex_python()
    if scan_root is None or py is None:
        raise TexReflowError(
            "未找到「影印书处理」工具链（需仓库内的 工具/json_to_tex.py 与 .venv）。"
            "请检查路径，或用环境变量 WORKSTATION_SCAN2TEX_DIR 指定仓库根目录")
    xelatex = config.xelatex_exe()
    if xelatex is None:
        raise TexReflowError(
            "未找到 xelatex（需要 MiKTeX / TeX Live）。"
            "请安装并加入 PATH，或用环境变量 WORKSTATION_XELATEX 指定")

    # 0) 可选：黑白扫描化预处理（产出扫描化 PDF 替换 input_path，后续全部基于它）
    if use_photo_scan:
        _report(progress_cb, _P_PREP_LO,
                "黑白扫描化预处理（逐页处理，整书较慢，请耐心）")
        try:
            input_path = photo_scan.preprocess_pdf(
                input_path, job_dir,
                progress_cb=lambda p, s: _report(
                    progress_cb, _lerp(p, _P_PREP_LO, _P_PREP_HI), s),
                cancel_check=cancel_check)
        except photo_scan.PhotoScanCancelled:
            raise TexReflowCancelled("任务已取消") from None
        _check_cancel(cancel_check)

    # 1) MinerU 解析：引擎内部 0..88 线性映射（勾选扫描化时 22..55，否则 2..55）
    parse_lo = _P_PARSE_LO_PS if use_photo_scan else _P_PARSE_LO

    def parse_cb(percent: int, stage: str) -> None:
        _report(progress_cb, _lerp(percent, parse_lo, _P_PARSE_HI), stage)

    client = mineru_local.MineruLocalClient(tier=tier)
    meta = client.parse_to_dir(
        input_path, job_dir, page_range=pages or "all",
        progress_cb=parse_cb, cancel_check=cancel_check)
    _check_cancel(cancel_check)
    result_json = find_result_json(job_dir, meta)

    # 2) 从原 PDF 裁剪插图（产出 images/图X.Y.png，供 json_to_tex 引用）
    _report(progress_cb, _P_IMAGES, "裁剪插图（页数多时较慢，请耐心）")
    rc, out = _run(
        [py, str(scan_root / "工具" / "json_to_readable.py"), str(result_json),
         "--pdf", str(input_path), "--crop-images"],
        cwd=job_dir, timeout=_TIMEOUT_CROP)
    if rc != 0:
        raise TexReflowError(f"插图导出失败（退出码 {rc}）：{_tail(out)}")
    images_exported = _grep_int(out, r"图片导出\s*(\d+)\s*张")
    _check_cancel(cancel_check)

    # 3) 生成 LaTeX 源码
    _report(progress_cb, _P_TEX, "生成 LaTeX 源码")
    title_s = (title or "").strip() or input_path.stem
    args = [py, str(scan_root / "工具" / "json_to_tex.py"), str(result_json),
            "--title", title_s]
    if (author or "").strip():
        args += ["--author", author.strip()]
    if cover_path:
        args += ["--cover-image", str(cover_path)]
    if toc_columns == 2:
        # 仅双栏显式传参：旧版工具链（不认该参数）下默认单栏路径仍能跑
        args += ["--toc-columns", "2"]
    if mode == "book":
        args += ["-o", str(job_dir / "book.tex")]
        compile_dir, compile_target = job_dir, "book.tex"
    else:
        args += ["--per-page-dir", str(job_dir / "perpage")]
        compile_dir, compile_target = job_dir / "perpage", "main.tex"
    rc, out = _run(args, cwd=job_dir, timeout=_TIMEOUT_TEX)
    if rc != 0:
        raise TexReflowError(f"生成 LaTeX 源码失败（退出码 {rc}）：{_tail(out)}")
    _check_cancel(cancel_check)

    # 4) xelatex ×2（第二次产出最终页码与目录）
    _report(progress_cb, _P_COMPILE1, "编译 PDF（1/2）")
    rc1, _ = _run([xelatex, "-interaction=nonstopmode", compile_target],
                  cwd=compile_dir, timeout=_TIMEOUT_XELATEX)
    if rc1 != 0:
        logger.warning("xelatex 第一次编译非零退出（%s），以第二次结果为准", rc1)
    _report(progress_cb, _P_COMPILE2, "编译 PDF（2/2）")
    rc, out = _run([xelatex, "-interaction=nonstopmode", compile_target],
                   cwd=compile_dir, timeout=_TIMEOUT_XELATEX)
    errors = re.findall(r"(?m)^! .*$", out)
    if errors or rc != 0:
        first = errors[0] if errors else _tail(out)
        raise TexReflowError(f"xelatex 编译报错（{len(errors)} 处）：{first}")
    pages_n = _grep_int(out, r"Output written on .*?\((\d+)\s+pages?")
    if not pages_n:
        raise TexReflowError(f"编译未产出 PDF（未见 Output written 行）：{_tail(out)}")
    missing = out.count("Missing character")

    # 5) 汇总（reflow.json 与任务 result 同一份）
    summary = {
        "mode": mode,
        "toc_columns": toc_columns,
        "photo_scan": bool(use_photo_scan),
        "title": title_s,
        "author": (author or "").strip() or None,
        "has_cover": bool(cover_path),
        "pdf": "book.pdf" if mode == "book" else "perpage/main.pdf",
        "tex": "book.tex" if mode == "book" else "perpage/main.tex",
        "pages": pages_n,
        "missing_chars": missing,
        "images_exported": images_exported,
        "parse": {key: meta.get(key) for key in
                  ("sha256", "tier", "image_count", "elapsed_s")},
        "elapsed_s": round(time.time() - started, 1),
    }
    if mode == "perpage":
        summary["perpage_count"] = len(list((job_dir / "perpage").glob("p[0-9]*.tex")))
    (job_dir / "reflow.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _report(progress_cb, PROGRESS_CAP,
            f"完成（{pages_n} 页，{summary['elapsed_s']}s）")
    return summary


# ---------- 内部辅助 ----------

def _report(progress_cb, percent: int, stage: str) -> None:
    if progress_cb is not None:
        progress_cb(max(0, min(100, int(percent))), stage)


def _check_cancel(cancel_check) -> None:
    if cancel_check is not None and cancel_check():
        raise TexReflowCancelled("任务已取消")


def _lerp(percent: int, lo: int, hi: int) -> int:
    """把解析引擎的 0..PROGRESS_CAP 进度线性映射到 [lo, hi]。"""
    ratio = max(0, min(PROGRESS_CAP, int(percent))) / PROGRESS_CAP
    return lo + int((hi - lo) * ratio)


def _grep_int(text: str, pattern: str) -> int | None:
    match = re.search(pattern, text)
    return int(match.group(1)) if match else None


def _tail(text: str, chars: int = 300) -> str:
    """压缩空白、截尾——做错误摘要用。"""
    squeezed = " ".join((text or "").split())
    return squeezed[-chars:]


def _run(args: list[str], cwd: Path, timeout: float) -> tuple[int, str]:
    """跑子命令，合并 stdout/stderr 返回 (退出码, 输出)。启动/超时失败抛 TexReflowError。"""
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
        raise TexReflowError(
            f"子命令超时（{int(timeout)}s）：{Path(args[0]).name}") from None
    except OSError as exc:
        raise TexReflowError(
            f"子命令无法启动：{Path(args[0]).name}（{exc}）") from exc
    return proc.returncode, proc.stdout or ""


def find_result_json(job_dir: Path, meta: dict) -> Path:
    """定位 MinerU 结构化 JSON：优先 result.json，单分片兼容，多分片自动合并。"""
    primary = job_dir / "result.json"
    if primary.is_file():
        return primary
    files = [job_dir / name for name in (meta.get("json_files") or [])
             if (job_dir / name).is_file()]
    if len(files) == 1:
        return files[0]
    if not files:
        raise TexReflowError(
            "未取得 MinerU 结构化 JSON（doclib 缓存中没有该文档的结构化数据），"
            "无法进入 TeX 重排。请更换解析档位后重试")
    return _merge_shard_jsons(files, job_dir, meta)


def _merge_shard_jsons(files: list[Path], job_dir: Path, meta: dict) -> Path:
    """把分批解析产出的页段 JSON 合并成一份整书结构（docvortex.middle）。

    分批解析时 doclib 每批落一份 JSON，page_idx 是全书全局页码（见
    mineru_local._copy_doclib_json），因此按 page_idx 排序拼接 pages 即可还原
    整书——跨分片边界的两页关系（章名配对、跨页图合并）也因此与整书解析一致。
    下游 json_to_readable.py / json_to_tex.py 本就按 page_idx 排序消费 pages，
    无需改动。合并结果写 result_merged.json，分片保持原样供诊断。
    """
    base: dict | None = None
    pages: dict[int, dict] = {}
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TexReflowError(
                f"页段 JSON 读取失败（{path.name}）：{exc}") from exc
        if data.get("schema") != "docvortex.middle":
            raise TexReflowError(
                f"页段 JSON 结构不支持合并（{path.name}："
                f"schema={data.get('schema')!r}）")
        if base is None:
            base = data
        for page in data.get("pages") or []:
            page_idx = page.get("page_idx")
            if not isinstance(page_idx, int):
                continue
            if page_idx in pages:
                raise TexReflowError(
                    f"页段 JSON 存在重叠页（{path.name} 的 page_idx={page_idx}），"
                    "无法合并后重排")
            pages[page_idx] = page
    if not pages:
        raise TexReflowError("页段 JSON 中没有页面数据，无法进入 TeX 重排")
    total = meta.get("total_pages")
    if isinstance(total, int) and len(pages) < total:
        logger.warning("合并后仅 %d 页（全书 %d 页），重排结果可能缺页",
                       len(pages), total)
    merged = {
        "metadata": base.get("metadata") or {},
        "extensions": base.get("extensions") or {},
        "pages": [pages[idx] for idx in sorted(pages)],
        "is_full_document": True,
        "schema": "docvortex.middle",
        "schema_version": base.get("schema_version"),
    }
    out = job_dir / "result_merged.json"
    out.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
    logger.info("分批解析：已合并 %d 个页段 JSON → %s（%d 页）",
                len(files), out.name, len(pages))
    return out
