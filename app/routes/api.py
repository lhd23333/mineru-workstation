"""JSON API 路由。

约定：单任务动作走 ``/api/tasks/<id>/<action>``；状态轮询独立成 ``/status``；
所有错误返回可读中文消息（面向用户，直接进界面 toast 或任务错误栏）。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import config, queue_runner, store
from ..engines import mineru_local, pdf_nup
from ..models import ACTIVE_STATUSES, STATUS_DONE, STOPPED_STATUSES

router = APIRouter(prefix="/api")

_MAX_UPLOAD_MB = 500
_PAGES_RE = re.compile(r"^[\d,\-\srR]+$")


class CreateTaskPayload(BaseModel):
    input_path: str
    tier: str | None = None
    pages: str | None = None
    kind: str | None = None        # parse（默认，Markdown 解析）| tex（电子书 TeX 重排）
                                   # | epub（EPUB → TeX/PDF）| nup（缩印）
                                   # | site（阅读站 HTML）| splitmd（分章 Markdown）
    tex_mode: str | None = None    # tex 任务：book（整体重排，默认）| perpage（逐页重排）
    toc_columns: int | None = None  # tex 任务：目录栏数 1=单栏（默认）/ 2=双栏
    title: str | None = None       # tex / epub / site / splitmd 任务：书名（可选）
    author: str | None = None      # tex / epub 任务：作者（可选）
    cover_path: str | None = None  # tex 任务：封面图（须为上传目录内的图片，可选）
    photo_scan: bool | None = None  # tex 任务：启用黑白扫描化预处理（仅 PDF，可选）
    frame: bool | None = None       # nup 任务：给每个小格描细黑框（可选，默认不加）
    per_sheet: int | None = None    # nup 任务：每面页数 2 / 4 / 6（可选，默认 6）


class ServerActionPayload(BaseModel):
    action: str  # start / stop / restart


def _get_or_404(task_id: str):
    task = store.get_task(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    return task


def _validate_tex_params(payload: CreateTaskPayload, input_path: Path) -> dict:
    """校验 tex 任务参数并归一化。返回写入 params 的 dict。"""
    if input_path.suffix.lower() != ".pdf":
        raise HTTPException(400, "电子书 TeX 重排仅支持 PDF 文件")
    tex_mode = (payload.tex_mode or "book").strip().lower()
    if tex_mode not in config.TEX_MODES:
        raise HTTPException(
            400, f"未知重排模式：{tex_mode}（可选 {', '.join(config.TEX_MODES)}）")
    toc_columns = 1 if payload.toc_columns is None else int(payload.toc_columns)
    if toc_columns not in config.TOC_COLUMNS:
        cols = ", ".join(map(str, config.TOC_COLUMNS))
        raise HTTPException(400, f"未知目录栏数：{toc_columns}（可选 {cols}）")
    title = (payload.title or "").strip()
    author = (payload.author or "").strip()
    if len(title) > 120 or len(author) > 120:
        raise HTTPException(400, "书名 / 作者过长（各限 120 字以内）")
    cover_path = (payload.cover_path or "").strip()
    if cover_path:
        cover = Path(cover_path).resolve()
        try:
            cover.relative_to(config.INBOX_DIR.resolve())
        except ValueError:
            raise HTTPException(400, "封面图必须来自工作区上传目录（请通过界面选择）")
        if not cover.is_file():
            raise HTTPException(400, f"封面图不存在：{cover.name}")
        if cover.suffix.lower() not in config.COVER_EXTENSIONS:
            exts = ", ".join(sorted(config.COVER_EXTENSIONS))
            raise HTTPException(
                400, f"封面图格式不支持 {cover.suffix or '(无扩展名)'}"
                     f"（可选：{exts}）")
        cover_path = str(cover)
    return {"mode": tex_mode, "toc_columns": toc_columns, "title": title,
            "author": author, "cover_path": cover_path,
            "photo_scan": bool(payload.photo_scan)}


def _validate_nup_params(payload: CreateTaskPayload, input_path: Path) -> dict:
    """校验 nup（缩印）任务参数并归一化。返回写入 params 的 dict。

    per_sheet=每面页数 2 / 4 / 6（默认 6）：2 → 1 列 × 2 行，4 → 2×2，
    6 → 2×3，均行优先；frame=给每格描细黑框（界面勾选，默认不加）。
    per_sheet/cols/rows/frame 落档供任务列表与将来留口。
    """
    if input_path.suffix.lower() != ".pdf":
        raise HTTPException(400, "缩印仅支持 PDF 文件")
    per_sheet = (pdf_nup.DEFAULT_PER_SHEET if payload.per_sheet is None
                 else int(payload.per_sheet))
    if per_sheet not in pdf_nup.LAYOUTS:
        raise HTTPException(
            400, f"不支持的每面页数：{per_sheet}（可选 2 / 4 / 6）")
    cols, rows = pdf_nup.LAYOUTS[per_sheet]
    return {"per_sheet": per_sheet, "cols": cols, "rows": rows,
            "frame": bool(payload.frame)}


def _validate_epub_params(payload: CreateTaskPayload, input_path: Path) -> dict:
    """校验 epub 任务参数并归一化。返回写入 params 的 dict。

    epub 线不经 MinerU 解析，与解析档位 / 页码范围无关；书名 / 作者留空
    时由 epub_to_tex.py 使用 EPUB 自带 dc:title / dc:creator。
    """
    if input_path.suffix.lower() != ".epub":
        raise HTTPException(400, "EPUB 转换仅支持 .epub 文件")
    title = (payload.title or "").strip()
    author = (payload.author or "").strip()
    if len(title) > 120 or len(author) > 120:
        raise HTTPException(400, "书名 / 作者过长（各限 120 字以内）")
    return {"title": title, "author": author}


def _validate_site_params(payload: CreateTaskPayload, input_path: Path) -> dict:
    """校验阅读站 / 分章 Markdown 任务参数：仅 PDF，书名可选（默认取文件名）。"""
    if input_path.suffix.lower() != ".pdf":
        raise HTTPException(400, "阅读站 / 分章 Markdown 仅支持 PDF 文件")
    title = (payload.title or "").strip()
    if len(title) > 120:
        raise HTTPException(400, "书名过长（限 120 字以内）")
    return {"title": title}


# ---------- 基础 ----------

@router.get("/ping")
def ping():
    """轻量存活指纹：启动器据此识别"本工作站已在运行"，避免重复实例抢端口。"""
    return {"ok": True, "app": "mineru-workstation", "port": config.PORT}


# ---------- 上传 ----------

@router.post("/upload")
async def upload(file: UploadFile = File(...)):
    name = Path(file.filename or "").name  # 去路径成分，防目录穿越
    if not name:
        raise HTTPException(400, "文件名为空")
    ext = Path(name).suffix.lower()
    if ext not in config.UPLOAD_EXTENSIONS:
        exts = ", ".join(sorted(config.UPLOAD_EXTENSIONS))
        raise HTTPException(400, f"不支持的文件类型 {ext or '(无扩展名)'}（支持：{exts}）")
    dest = config.INBOX_DIR / name
    if dest.exists():
        dest = config.INBOX_DIR / f"{int(time.time())}_{name}"
    size = 0
    try:
        with dest.open("wb") as fh:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > _MAX_UPLOAD_MB * 1024 * 1024:
                    raise HTTPException(413, f"文件超过 {_MAX_UPLOAD_MB} MB 上限")
                fh.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    return {"ok": True, "path": str(dest), "name": dest.name, "size": size}


# ---------- 任务 ----------

@router.post("/tasks")
def create_task(payload: CreateTaskPayload):
    raw_path = (payload.input_path or "").strip()
    if not raw_path:
        raise HTTPException(400, "缺少输入文件路径")
    input_path = Path(raw_path).resolve()
    # 安全边界：只接受上传目录（inbox）内的文件，防任意路径读取
    try:
        input_path.relative_to(config.INBOX_DIR.resolve())
    except ValueError:
        raise HTTPException(400, "只接受工作区上传目录内的文件（请先通过界面拖入）")
    if not input_path.is_file():
        raise HTTPException(400, f"文件不存在：{input_path.name}")

    kind = (payload.kind or "parse").strip().lower()
    if kind not in ("parse", "tex", "epub", "nup", "site", "splitmd"):
        raise HTTPException(400, f"未知任务类型：{kind}")
    if kind == "nup":
        # 缩印线不经 MinerU 解析：不校验也不落 tier/pages
        params: dict = _validate_nup_params(payload, input_path)
    elif kind == "epub":
        # EPUB 线不经 MinerU 解析：不校验也不落 tier/pages（params 仅书名/作者）
        params = _validate_epub_params(payload, input_path)
    else:
        tier = (payload.tier or config.MINERU_DEFAULT_TIER).strip().lower()
        if tier not in config.TIERS:
            raise HTTPException(400, f"未知解析档位：{tier}（可选 {', '.join(config.TIERS)}）")
        pages = (payload.pages or "all").strip() or "all"
        if pages != "all" and not _PAGES_RE.fullmatch(pages):
            raise HTTPException(400, f"页码范围格式不正确：{pages}（示例：1-5,8，或 all）")
        params = {"tier": tier, "pages": pages}
        if kind == "tex":
            params.update(_validate_tex_params(payload, input_path))
        elif kind in ("site", "splitmd"):
            params.update(_validate_site_params(payload, input_path))
        elif input_path.suffix.lower() == ".epub":
            # 防呆：上传目录已有 .epub 后，API 直调 parse 也给出明确指引
            raise HTTPException(400, "EPUB 文件请选择「EPUB → TeX/PDF」输出模式")

    task_id = uuid.uuid4().hex
    job_dir = config.JOBS_DIR / task_id
    task = store.create_task(
        task_id=task_id,
        kind=kind,
        input_path=str(input_path),
        input_name=input_path.name,
        job_dir=str(job_dir),
        params=params,
    )
    queue_runner.submit(task.id)
    return {"ok": True, "task": task.to_dict()}


@router.get("/tasks/status")
def tasks_status(all: int = 0):
    limit = 1000 if all else 50
    groups: dict[str, list] = {"active": [], "done": [], "stopped": []}
    # 截图任务（kind=shot）有自己的历史面板，不混进文件任务列表
    for task in store.list_tasks(limit=limit, exclude_kind="shot"):
        item = task.to_dict()
        if task.status in ACTIVE_STATUSES:
            groups["active"].append(item)
        elif task.status == STATUS_DONE:
            groups["done"].append(item)
        elif task.status in STOPPED_STATUSES:
            groups["stopped"].append(item)
    return {"ok": True, **groups,
            "counts": {key: len(value) for key, value in groups.items()}}


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: str):
    task = _get_or_404(task_id)
    if task.status not in ACTIVE_STATUSES:
        raise HTTPException(400, f"任务不在进行中（当前：{task.status}），无法终止")
    queue_runner.request_cancel(task_id)
    return {"ok": True}


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: str):
    task = _get_or_404(task_id)
    if task.status in ACTIVE_STATUSES:
        raise HTTPException(400, "任务仍在进行中，无需重试")
    if not Path(task.input_path).is_file():
        raise HTTPException(400, "源文件已不存在（可能被移动或删除）")
    store.reset_for_retry(task_id)
    queue_runner.submit(task_id)
    return {"ok": True, "task": store.get_task(task_id).to_dict()}


@router.post("/tasks/{task_id}/delete")
def delete_task(task_id: str):
    task = _get_or_404(task_id)
    if task.status in ACTIVE_STATUSES:
        raise HTTPException(400, "请先终止任务再删除")
    store.delete_task(task_id)
    return {"ok": True, "note": "任务记录已删除；产物文件保留在任务目录"}


@router.post("/tasks/{task_id}/reveal")
def reveal_task(task_id: str):
    task = _get_or_404(task_id)
    job_dir = Path(task.job_dir)
    if not job_dir.is_dir():
        raise HTTPException(400, "任务目录不存在")
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", str(job_dir)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(job_dir)])
        else:
            subprocess.Popen(["xdg-open", str(job_dir)])
    except OSError as exc:
        raise HTTPException(500, f"打开目录失败：{exc}")
    return {"ok": True}


@router.get("/tasks/{task_id}/preview")
def preview_task(task_id: str):
    task = _get_or_404(task_id)
    if task.status != STATUS_DONE:
        raise HTTPException(400, "任务尚未完成，暂无预览")
    md_path = Path(task.job_dir) / "result.md"
    if not md_path.is_file():
        raise HTTPException(404, "产物文件缺失（可能已被清理）")
    return {"ok": True, "md": md_path.read_text(encoding="utf-8"),
            "meta": task.result or {}}


@router.get("/tasks/{task_id}/file/{rel_path:path}")
def job_file(task_id: str, rel_path: str):
    """读取任务目录内的产物文件（预览图片等）；带目录穿越防护。"""
    task = _get_or_404(task_id)
    base = Path(task.job_dir).resolve()
    target = (base / rel_path).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise HTTPException(403, "非法路径")
    if not target.is_file():
        raise HTTPException(404, "文件不存在")
    return FileResponse(target)


@router.get("/tasks/{task_id}/download")
def download_task(task_id: str, artifact: str = ""):
    task = _get_or_404(task_id)
    if task.kind == "nup":
        return _download_nup_artifact(task, artifact or "pdf")
    if task.kind in ("tex", "epub"):
        return _download_book_artifact(task, artifact or "pdf")
    if task.kind in ("site", "splitmd"):
        return _download_site_artifact(task, artifact or "zip")
    md_path = Path(task.job_dir) / "result.md"
    if not md_path.is_file():
        raise HTTPException(404, "产物文件缺失")
    name = (task.result or {}).get("md_name") or md_path.name
    return FileResponse(md_path, filename=name, media_type="text/markdown")


def _download_site_artifact(task, artifact: str):
    """阅读站 / 分章 md 产物下载：仅 zip（站点或分章目录的顶层内容）。"""
    if artifact != "zip":
        raise HTTPException(400, f"未知产物类型：{artifact}（可选 zip）")
    job_dir = Path(task.job_dir)
    res = task.result or {}
    default_name = "site.zip" if task.kind == "site" else "md.zip"
    target = job_dir / (res.get("zip") or default_name)
    if not target.is_file():
        raise HTTPException(404, "产物压缩包缺失")
    base = _safe_stem(res.get("title") or Path(task.input_name).stem)
    suffix = "_site" if task.kind == "site" else "_md"
    return FileResponse(target, filename=f"{base}{suffix}.zip",
                        media_type="application/zip")


def _safe_stem(text: str) -> str:
    """书名 → 可做下载文件名的安全词干（去路径分隔符与 Windows 非法字符）。"""
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", text or "").strip("._")
    return cleaned or "book"


def _download_book_artifact(task, artifact: str):
    """TeX 类产物下载（tex 重排 / EPUB 转换）：pdf（成书）/ tex（源码）/ zip（逐页片段包）。

    EPUB 线 result 不含 mode 键，天然走 book 分支（book.pdf / book.tex）。
    """
    job_dir = Path(task.job_dir)
    res = task.result or {}
    mode = res.get("mode") or task.params.get("mode") or "book"
    base = _safe_stem(res.get("title") or Path(task.input_name).stem)
    if artifact == "pdf":
        target = job_dir / ("book.pdf" if mode == "book" else "perpage/main.pdf")
        if not target.is_file():
            raise HTTPException(404, "PDF 产物缺失")
        return FileResponse(target, filename=f"{base}.pdf",
                            media_type="application/pdf")
    if artifact == "tex":
        target = job_dir / ("book.tex" if mode == "book" else "perpage/main.tex")
        if not target.is_file():
            raise HTTPException(404, "TeX 源码缺失")
        suffix = "book" if mode == "book" else "main"
        return FileResponse(target, filename=f"{base}-{suffix}.tex",
                            media_type="text/plain")
    if artifact == "zip":
        if mode != "perpage":
            raise HTTPException(400, "片段压缩包仅适用于逐页重排结果")
        files = sorted((job_dir / "perpage").glob("*.tex"))
        if not files:
            raise HTTPException(404, "逐页片段文件缺失")
        zip_path = job_dir / "perpage_src.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for frag in files:
                zf.write(frag, frag.name)
        return FileResponse(zip_path, filename=f"{base}-perpage-src.zip",
                            media_type="application/zip")
    raise HTTPException(400, f"未知产物类型：{artifact}（可选 pdf / tex / zip）")


def _download_nup_artifact(task, artifact: str):
    """缩印产物下载：仅 pdf（result["pdf"] 记录产物文件名，回退扫目录）。"""
    if artifact != "pdf":
        raise HTTPException(400, f"未知产物类型：{artifact}（可选 pdf）")
    job_dir = Path(task.job_dir)
    fname = (task.result or {}).get("pdf") or ""
    target = job_dir / fname if fname else None
    if target is None or not target.is_file():
        cands = sorted(job_dir.glob("*_nup*.pdf"))
        if not cands:
            raise HTTPException(404, "缩印产物缺失")
        target = cands[-1]
    return FileResponse(target, filename=target.name,
                        media_type="application/pdf")


# ---------- MinerU 服务 ----------

@router.get("/mineru/status")
def mineru_status():
    return {"ok": True, **mineru_local.probe_server()}


@router.post("/mineru/server")
def mineru_server_action(payload: ServerActionPayload):
    result = mineru_local.server_action(payload.action.strip().lower())
    return {"ok": result["ok"], "detail": result["detail"],
            **mineru_local.probe_server()}
