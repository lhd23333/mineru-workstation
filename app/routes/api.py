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
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import config, queue_runner, store
from ..engines import mineru_local
from ..models import ACTIVE_STATUSES, STATUS_DONE, STOPPED_STATUSES

router = APIRouter(prefix="/api")

_MAX_UPLOAD_MB = 500
_PAGES_RE = re.compile(r"^[\d,\-\srR]+$")


class CreateTaskPayload(BaseModel):
    input_path: str
    tier: str | None = None
    pages: str | None = None


class ServerActionPayload(BaseModel):
    action: str  # start / stop / restart


def _get_or_404(task_id: str):
    task = store.get_task(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    return task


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

    tier = (payload.tier or config.MINERU_DEFAULT_TIER).strip().lower()
    if tier not in config.TIERS:
        raise HTTPException(400, f"未知解析档位：{tier}（可选 {', '.join(config.TIERS)}）")
    pages = (payload.pages or "all").strip() or "all"
    if pages != "all" and not _PAGES_RE.fullmatch(pages):
        raise HTTPException(400, f"页码范围格式不正确：{pages}（示例：1-5,8，或 all）")

    task_id = uuid.uuid4().hex
    job_dir = config.JOBS_DIR / task_id
    task = store.create_task(
        task_id=task_id,
        input_path=str(input_path),
        input_name=input_path.name,
        job_dir=str(job_dir),
        params={"tier": tier, "pages": pages},
    )
    queue_runner.submit(task.id)
    return {"ok": True, "task": task.to_dict()}


@router.get("/tasks/status")
def tasks_status(all: int = 0):
    limit = 1000 if all else 50
    groups: dict[str, list] = {"active": [], "done": [], "stopped": []}
    for task in store.list_tasks(limit=limit):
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
def download_task(task_id: str):
    task = _get_or_404(task_id)
    md_path = Path(task.job_dir) / "result.md"
    if not md_path.is_file():
        raise HTTPException(404, "产物文件缺失")
    name = (task.result or {}).get("md_name") or md_path.name
    return FileResponse(md_path, filename=name, media_type="text/markdown")


# ---------- MinerU 服务 ----------

@router.get("/mineru/status")
def mineru_status():
    return {"ok": True, **mineru_local.probe_server()}


@router.post("/mineru/server")
def mineru_server_action(payload: ServerActionPayload):
    result = mineru_local.server_action(payload.action.strip().lower())
    return {"ok": result["ok"], "detail": result["detail"],
            **mineru_local.probe_server()}
