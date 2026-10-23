"""截图转代码接口。

截图同样以任务形式落库（kind="shot"），复用现有队列、进度、取消与重试；
主文件任务列表按 ``exclude_kind="shot"`` 过滤，两套记录互不干扰。

安全边界：文件由服务端命名（``JOBS_DIR/<task_id>/input.<ext>``），扩展名按
magic bytes 判定而非信任文件名；图片/产物读取前都做目录包含校验。
"""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import config, queue_runner, store
from ..engines import shot_ocr
from ..models import ACTIVE_STATUSES, STATUS_DONE

router = APIRouter(prefix="/api/shots")

_MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}
_MAX_SAVE_CHARS = 2_000_000


class SaveShotPayload(BaseModel):
    lang: str      # md | tex
    content: str


def _get_shot_or_404(shot_id: str):
    task = store.get_task(shot_id)
    if task is None or task.kind != "shot":
        raise HTTPException(404, "截图记录不存在")
    return task


def _sniff_ext(head: bytes) -> str | None:
    """按文件头判定真实图片格式（剪贴板文件名不可信）。"""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


def _summary(task) -> dict:
    res = task.result or {}
    return {
        "id": task.id,
        "status": task.status,
        "progress": task.progress,
        "stage": task.stage,
        "created_at": task.created_at,
        "finished_at": task.finished_at,
        "error": task.error,
        "input_name": task.input_name,
        "snippet": res.get("snippet") or "",
        "md_chars": res.get("md_chars"),
        "tex_ok": res.get("tex_ok"),
        "tex_error": res.get("tex_error") or "",
        "elapsed_s": res.get("elapsed_s"),
    }


@router.post("")
async def create_shot(file: UploadFile = File(...)):
    task_id = uuid.uuid4().hex
    job_dir = config.JOBS_DIR / task_id
    job_dir.mkdir(parents=True, exist_ok=True)
    part = job_dir / "input.part"
    size = 0
    head = b""
    try:
        with part.open("wb") as fh:
            while chunk := await file.read(1024 * 1024):
                if not head:
                    head = chunk[:64]
                size += len(chunk)
                if size > config.MAX_SHOT_MB * 1024 * 1024:
                    raise HTTPException(
                        413, f"截图超过 {config.MAX_SHOT_MB} MB 上限")
                fh.write(chunk)
        ext = _sniff_ext(head)
        if ext is None:
            raise HTTPException(400, "仅支持 PNG / JPG / WebP 图片")
        input_path = job_dir / f"input{ext}"
        part.replace(input_path)          # .part -> 正式名，避免读到半截文件
    except HTTPException:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    except OSError as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(500, f"保存截图失败：{exc}")
    except Exception as exc:  # 客户端中断等：不留下半个任务目录
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(500, f"接收截图失败：{exc}")

    name = Path(file.filename or "").name or f"截图{ext}"
    task = store.create_task(
        task_id=task_id,
        kind="shot",
        input_path=str(input_path),
        input_name=name,
        job_dir=str(job_dir),
        params={"tier": shot_ocr.SHOT_TIER},
    )
    queue_runner.submit(task.id)
    return {"ok": True, "shot": _summary(task)}


@router.get("")
def list_shots(limit: int = 100):
    limit = max(1, min(int(limit), 500))
    return {"ok": True,
            "shots": [_summary(t) for t in
                      store.list_tasks(limit=limit, kind="shot")]}


@router.get("/{shot_id}")
def get_shot(shot_id: str):
    task = _get_shot_or_404(shot_id)
    job_dir = Path(task.job_dir)
    md_path = job_dir / "result.md"
    tex_path = job_dir / "result.tex"
    return {
        "ok": True,
        "shot": _summary(task),
        "md": md_path.read_text(encoding="utf-8") if md_path.is_file() else "",
        "tex": tex_path.read_text(encoding="utf-8") if tex_path.is_file() else "",
    }


@router.post("/{shot_id}/save")
def save_shot(shot_id: str, payload: SaveShotPayload):
    """保存编辑器里的修改：md 写 result.md，tex 写 result.tex（各自独立）。"""
    task = _get_shot_or_404(shot_id)
    if task.status != STATUS_DONE:
        raise HTTPException(400, "转换完成后才能保存修改")
    lang = (payload.lang or "").strip().lower()
    if lang not in ("md", "tex"):
        raise HTTPException(400, f"未知语言：{lang}（可选 md / tex）")
    content = payload.content or ""
    if not content.strip():
        raise HTTPException(400, "内容为空，未保存")
    if len(content) > _MAX_SAVE_CHARS:
        raise HTTPException(413, "内容过长（超过 200 万字符）")

    target = Path(task.job_dir) / ("result.md" if lang == "md" else "result.tex")
    part = target.with_suffix(target.suffix + ".part")
    part.write_text(content, encoding="utf-8")
    part.replace(target)          # 原子替换，避免预览读到半截内容

    result = dict(task.result or {})
    if lang == "md":
        result["md_chars"] = len(content)
        result["snippet"] = shot_ocr.make_snippet(content)
    else:
        result["tex_ok"] = True
        result["tex_error"] = ""
    store.update_task(shot_id, result=result)
    return {"ok": True, "shot": _summary(store.get_task(shot_id))}


@router.get("/{shot_id}/image")
def get_shot_image(shot_id: str):
    task = _get_shot_or_404(shot_id)
    base = Path(task.job_dir).resolve()
    target = Path(task.input_path).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise HTTPException(403, "非法路径")
    if not target.is_file():
        raise HTTPException(404, "原始截图缺失（可能已被清理）")
    media = _MEDIA_TYPES.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(target, media_type=media)


@router.post("/{shot_id}/delete")
def delete_shot(shot_id: str):
    task = _get_shot_or_404(shot_id)
    if task.status in ACTIVE_STATUSES:
        raise HTTPException(400, "请先终止转换再删除")
    job_dir = Path(task.job_dir).resolve()
    jobs_root = config.JOBS_DIR.resolve()
    # 只删本站点生成的任务目录，避免脏数据误删外部路径
    if job_dir != jobs_root and jobs_root in job_dir.parents:
        shutil.rmtree(job_dir, ignore_errors=True)
    store.delete_task(shot_id)
    return {"ok": True}
