"""截图转代码接口。

截图同样以任务形式落库（kind="shot"），复用现有队列、进度、取消与重试；
主文件任务列表按 ``exclude_kind="shot"`` 过滤，两套记录互不干扰。

安全边界：文件由服务端命名（``JOBS_DIR/<task_id>/input.<ext>``），扩展名按
magic bytes 判定而非信任文件名；图片/产物读取前都做目录包含校验。
"""
from __future__ import annotations

import io
import os
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Body, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import config, queue_runner, store
from ..engines import shot_ocr, tex_image
from ..models import ACTIVE_STATUSES, STATUS_DONE

router = APIRouter(prefix="/api/shots")

_MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}
_MAX_SAVE_CHARS = 2_000_000

# 右键粘贴：剪贴板可能被其他程序短暂占用（OpenClipboard 失败），重试几次
_CLIPBOARD_TRIES = 3
_CLIPBOARD_RETRY_S = 0.05
_CLIPBOARD_FILE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

# 手动生成图片串行化：连点多次时不并发跑 xelatex
_image_lock = threading.Lock()


class SaveShotPayload(BaseModel):
    lang: str      # md | tex
    content: str


class ClipboardPayload(BaseModel):
    render_image: bool = False   # 是否在转换完成后把 TeX 编译成长图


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


def _register_shot(job_dir: Path, input_path: Path, name: str,
                   render_image: bool = False):
    """截图文件已落盘后统一建任务并送入队列。"""
    task = store.create_task(
        task_id=job_dir.name,
        kind="shot",
        input_path=str(input_path),
        input_name=name,
        job_dir=str(job_dir),
        params={"tier": shot_ocr.SHOT_TIER,
                "render_image": bool(render_image)},
    )
    queue_runner.submit(task.id)
    return task


def _encode_png(img) -> bytes:
    """剪贴板位图统一转 PNG（浏览器上传链路只认 PNG/JPG/WebP 文件头）。"""
    if img.mode not in ("RGB", "RGBA", "L", "LA", "P"):
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _clipboard_png() -> bytes | None:
    """读取本机剪贴板中的图片并编码为 PNG；剪贴板没有图片返回 None。

    浏览器的 contextmenu 事件不携带剪贴板数据，右键粘贴只能由本机服务代读。
    支持位图（截图工具常用）与复制的图片文件路径（资源管理器）。
    """
    try:
        from PIL import Image, ImageGrab
    except ImportError as exc:
        raise HTTPException(503, "服务端缺少 Pillow，无法读取剪贴板图片") from exc
    if os.name != "nt":
        raise HTTPException(501, "右键粘贴剪贴板图片目前仅支持 Windows")

    grabbed = None
    last_exc: OSError | None = None
    for _ in range(_CLIPBOARD_TRIES):
        try:
            grabbed = ImageGrab.grabclipboard()
            break
        except OSError as exc:          # 剪贴板被别的程序占用
            last_exc = exc
            time.sleep(_CLIPBOARD_RETRY_S)
    if last_exc is not None and grabbed is None:
        raise HTTPException(503, f"读取剪贴板失败：{last_exc}")
    if grabbed is None:
        return None

    items = grabbed if isinstance(grabbed, list) else [grabbed]
    for item in items:
        try:
            if isinstance(item, Image.Image):
                return _encode_png(item)
            path = Path(item)
            if path.suffix.lower() not in _CLIPBOARD_FILE_EXTS:
                continue
            with Image.open(path) as img:
                return _encode_png(img)
        except (OSError, ValueError, TypeError):
            continue                         # 个别无效项跳过，继续找下一个
    return None


def _copy_png_to_clipboard(path: Path) -> None:
    """把 PNG 写入本机系统剪贴板（CF_DIB）。

    浏览器 Clipboard API 不可用时由前端回退调用；仅本机服务 + Windows 有意义。
    """
    if os.name != "nt":
        raise HTTPException(501, "复制图片到剪贴板目前仅支持 Windows")
    try:
        from PIL import Image
    except ImportError as exc:
        raise HTTPException(503, "服务端缺少 Pillow，无法复制图片") from exc
    import ctypes
    from ctypes import wintypes

    with Image.open(path) as img:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "BMP")
    dib = buf.getvalue()[14:]          # 去掉 BITMAPFILEHEADER，其余即 CF_DIB

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    # 64 位句柄必须显式声明 restype，默认 c_int 会截断指针
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p

    last_exc: OSError | None = None
    for _ in range(_CLIPBOARD_TRIES):
        if not user32.OpenClipboard(None):
            last_exc = OSError("剪贴板被其他程序占用")
            time.sleep(_CLIPBOARD_RETRY_S)
            continue
        try:
            user32.EmptyClipboard()
            hmem = kernel32.GlobalAlloc(0x0002, len(dib))   # GMEM_MOVEABLE
            if not hmem:
                raise OSError("内存分配失败")
            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                kernel32.GlobalFree(hmem)
                raise OSError("锁定内存失败")
            ctypes.memmove(ptr, dib, len(dib))
            kernel32.GlobalUnlock(hmem)
            if not user32.SetClipboardData(8, hmem):        # CF_DIB
                kernel32.GlobalFree(hmem)
                raise OSError("写入剪贴板失败")
            return
        finally:
            user32.CloseClipboard()
    raise HTTPException(503, f"复制图片到剪贴板失败：{last_exc}")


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
        "image": bool(res.get("image")),
        "image_error": res.get("image_error") or "",
        "image_pages": res.get("image_pages"),
        "elapsed_s": res.get("elapsed_s"),
    }


def _image_info(task) -> dict | None:
    """详情页用的图片信息；图片文件不存在时返回 None。"""
    job_dir = Path(task.job_dir)
    if not (job_dir / tex_image.OUTPUT_NAME).is_file():
        return None
    res = task.result or {}
    return {
        "url": f"/api/shots/{task.id}/tex-image",
        "pages": res.get("image_pages"),
        "width": res.get("image_width"),
        "height": res.get("image_height"),
    }


@router.post("")
async def create_shot(file: UploadFile = File(...),
                      render_image: bool = Form(False)):
    """上传截图建任务；render_image 控制完成后是否把 TeX 编译成长图。"""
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
    task = _register_shot(job_dir, input_path, name, render_image)
    return {"ok": True, "shot": _summary(task)}


@router.post("/clipboard")
def create_shot_from_clipboard(
        payload: ClipboardPayload | None = Body(default=None)):
    """右键粘贴：直接取本机系统剪贴板里的图片建任务。

    服务只绑 127.0.0.1，读的是与浏览器同机的剪贴板，等价于用户手动 Ctrl+V。
    """
    render_image = bool(payload.render_image) if payload else False
    data = _clipboard_png()
    if data is None:
        raise HTTPException(400, "剪贴板里没有图片")
    if len(data) > config.MAX_SHOT_MB * 1024 * 1024:
        raise HTTPException(413, f"截图超过 {config.MAX_SHOT_MB} MB 上限")
    ext = _sniff_ext(data[:64])
    if ext is None:
        raise HTTPException(400, "剪贴板图片格式不受支持")

    task_id = uuid.uuid4().hex
    job_dir = config.JOBS_DIR / task_id
    job_dir.mkdir(parents=True, exist_ok=True)
    input_path = job_dir / f"input{ext}"
    try:
        input_path.write_bytes(data)
    except OSError as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(500, f"保存截图失败：{exc}")

    name = f"剪贴板 {datetime.now():%H-%M-%S}{ext}"
    task = _register_shot(job_dir, input_path, name, render_image)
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
        "image": _image_info(task),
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
        # TeX 变了旧图片就作废：前端会提示用「生成图片」重新编译
        (Path(task.job_dir) / tex_image.OUTPUT_NAME).unlink(missing_ok=True)
        result["image"] = False
        result["image_error"] = ""
        result["image_pages"] = None
        result["image_width"] = None
        result["image_height"] = None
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


@router.get("/{shot_id}/tex-image")
def get_shot_tex_image(shot_id: str):
    """返回编译好的 TeX 长图 PNG。"""
    task = _get_shot_or_404(shot_id)
    target = Path(task.job_dir) / tex_image.OUTPUT_NAME
    if not target.is_file():
        raise HTTPException(404, "图片尚未生成")
    return FileResponse(target, media_type="image/png",
                        headers={"Cache-Control": "no-store"})


@router.post("/{shot_id}/tex-image")
def create_shot_tex_image(shot_id: str):
    """手动把当前 result.tex 编译成长图（开关关闭时也可临时生成）。"""
    task = _get_shot_or_404(shot_id)
    if task.status != STATUS_DONE:
        raise HTTPException(400, "转换完成后才能生成图片")
    tex_path = Path(task.job_dir) / "result.tex"
    tex = tex_path.read_text(encoding="utf-8") if tex_path.is_file() else ""
    if not tex.strip():
        raise HTTPException(400, "没有 TeX 片段可编译")
    if not _image_lock.acquire(timeout=60):
        raise HTTPException(503, "图片生成排队中，请稍后重试")
    try:
        try:
            image = tex_image.render_to_png(tex, task.job_dir)
        except tex_image.TexImageError as exc:
            raise HTTPException(500, f"图片生成失败：{exc}")
    finally:
        _image_lock.release()

    result = dict(task.result or {})
    result.update({
        "image": True,
        "image_error": "",
        "image_pages": image.get("pages"),
        "image_width": image.get("width"),
        "image_height": image.get("height"),
    })
    store.update_task(shot_id, result=result)
    task = store.get_task(shot_id)
    return {"ok": True, "shot": _summary(task), "image": _image_info(task)}


@router.post("/{shot_id}/tex-image/copy")
def copy_shot_tex_image(shot_id: str):
    """把已生成的图片写入系统剪贴板（浏览器 Clipboard API 不可用时回退）。"""
    task = _get_shot_or_404(shot_id)
    target = Path(task.job_dir) / tex_image.OUTPUT_NAME
    if not target.is_file():
        raise HTTPException(404, "图片尚未生成")
    _copy_png_to_clipboard(target)
    return {"ok": True}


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
