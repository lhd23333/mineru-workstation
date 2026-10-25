"""后台任务执行器：单 worker 线程串行执行解析 / TeX 重排 / EPUB 转换 / 缩印 /
阅读站 / 分章 Markdown 任务。

- 单线程串行：8GB 显存 + MinerU 单租户，一次只跑一个解析
- 取消：内存旗标；queued 任务被取到时直接置取消，running 任务由引擎在
  轮询点检查（最多一个轮询间隔的延迟）
- 进度与状态：引擎回调直接写 SQLite（2s 一次 UPDATE，WAL 下无压力）
- 截图任务的 TeX 图片：任务先置完成（MD/TeX 立即可看），图片在独立的单线程
  池里后台编译，完成后回写同一任务的 result
- 任何异常都收敛为任务失败，绝不崩掉 worker
"""
from __future__ import annotations

import logging
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import store
from .engines import (epub_tex, md_site, mineru_local, pdf_nup, shot_ocr,
                      tex_image, tex_reflow)
from .models import (
    ACTIVE_STATUSES,
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_RUNNING,
)

logger = logging.getLogger(__name__)

_queue: "queue.Queue[str]" = queue.Queue()
_cancel_flags: set[str] = set()
_cancel_lock = threading.Lock()
_worker: threading.Thread | None = None
# 截图 TeX → 图片：单线程串行（单张 2~5 秒，xelatex 不宜并发争用）
_image_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tex-image")


def start_worker() -> None:
    """启动 worker 线程（幂等）。"""
    global _worker
    if _worker is not None and _worker.is_alive():
        return
    _worker = threading.Thread(target=_run_loop, name="task-worker", daemon=True)
    _worker.start()
    logger.info("任务执行器已启动")


def submit(task_id: str) -> None:
    _queue.put(task_id)


def request_cancel(task_id: str) -> None:
    with _cancel_lock:
        _cancel_flags.add(task_id)


def is_cancelled(task_id: str) -> bool:
    with _cancel_lock:
        return task_id in _cancel_flags


def _run_loop() -> None:
    while True:
        task_id = _queue.get()
        try:
            _execute(task_id)
        except Exception:  # noqa: BLE001 —— 执行器兜底：绝不因单任务异常退出
            logger.exception("任务执行器异常: %s", task_id)
        finally:
            _queue.task_done()


def _execute(task_id: str) -> None:
    task = store.get_task(task_id)
    if task is None:
        return

    # 排队期间被取消：直接落终态，不启动解析
    if is_cancelled(task_id):
        store.update_task(task_id, status=STATUS_CANCELLED, stage="已取消",
                          finished_at=store.now_iso())
        with _cancel_lock:
            _cancel_flags.discard(task_id)
        return

    store.update_task(task_id, status=STATUS_RUNNING, progress=2,
                      stage="启动中", started_at=store.now_iso())
    try:
        def progress_cb(percent: int, stage: str) -> None:
            store.update_task(task_id, progress=percent, stage=stage)

        def cancel_check() -> bool:
            return is_cancelled(task_id)

        if task.kind == "tex":
            result = tex_reflow.reflow_to_dir(
                task.input_path,
                task.job_dir,
                tier=task.params.get("tier"),
                pages=task.params.get("pages", "all"),
                mode=task.params.get("mode", "book"),
                title=task.params.get("title"),
                author=task.params.get("author"),
                cover_path=task.params.get("cover_path"),
                toc_columns=task.params.get("toc_columns", 1),
                use_photo_scan=bool(task.params.get("photo_scan", False)),
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        elif task.kind == "epub":
            result = epub_tex.convert_to_dir(
                task.input_path,
                task.job_dir,
                title=task.params.get("title"),
                author=task.params.get("author"),
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        elif task.kind == "nup":
            result = pdf_nup.impose_to_dir(
                task.input_path,
                task.job_dir,
                per_sheet=int(task.params.get(
                    "per_sheet", pdf_nup.DEFAULT_PER_SHEET)),
                frame=bool(task.params.get("frame", False)),
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        elif task.kind == "shot":
            result = shot_ocr.convert_to_dir(
                task.input_path,
                task.job_dir,
                tier=task.params.get("tier", shot_ocr.SHOT_TIER),
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        elif task.kind in ("site", "splitmd"):
            result = md_site.build_to_dir(
                task.input_path,
                task.job_dir,
                fmt="html" if task.kind == "site" else "md",
                tier=task.params.get("tier"),
                pages=task.params.get("pages", "all"),
                title=task.params.get("title"),
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        elif task.kind == "parse":
            client = mineru_local.MineruLocalClient(tier=task.params.get("tier"))
            result = client.parse_to_dir(
                task.input_path,
                task.job_dir,
                page_range=task.params.get("pages", "all"),
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        else:
            raise ValueError(f"未知任务类型：{task.kind}")
        finished = store.now_iso()
        # 截图任务：先完成并展示 MD/TeX，图片交给后台池（失败不影响任务完成）
        schedule_image = (
            task.kind == "shot"
            and bool(task.params.get("render_image"))
            and bool(result.get("tex_ok")))
        if schedule_image:
            result.update({"image_pending": True, "image": False,
                           "image_error": ""})
        store.update_task(task_id, status=STATUS_DONE, progress=100,
                          stage="完成", result=result, finished_at=finished)
        if schedule_image:
            _image_pool.submit(_render_shot_image, task_id, finished)
        logger.info("任务完成: %s (%s)", task_id, task.input_name)
    except (epub_tex.EpubTexCancelled, pdf_nup.PdfNupCancelled,
            md_site.SiteBuildCancelled):
        # 本地链路，进程树已杀掉，无服务端缓存语义
        store.update_task(task_id, status=STATUS_CANCELLED, stage="已取消",
                          finished_at=store.now_iso())
        logger.info("任务被取消: %s", task_id)
    except (mineru_local.MineruCancelled, tex_reflow.TexReflowCancelled):
        # 服务端任务可能仍在解析——保留缓存，重试会直接命中
        store.update_task(
            task_id, status=STATUS_CANCELLED,
            stage="已取消（服务端可能仍在解析，重试会命中缓存）",
            finished_at=store.now_iso())
        logger.info("任务被取消: %s", task_id)
    except Exception as exc:  # noqa: BLE001 —— 失败进任务栏，不崩 worker
        logger.exception("任务失败: %s", task_id)
        store.update_task(task_id, status=STATUS_FAILED, error=str(exc),
                          finished_at=store.now_iso())
    finally:
        with _cancel_lock:
            _cancel_flags.discard(task_id)


def _render_shot_image(task_id: str, finished_at: str) -> None:
    """任务完成后在后台把 ``result.tex`` 编译成长图（不阻塞队列）。"""
    task = store.get_task(task_id)
    if task is None or task.finished_at != finished_at:
        return                      # 期间被删除或重试：本轮结果作废
    if not (task.result or {}).get("image_pending"):
        return                      # 已手动生成 / TeX 已改，不必再编译
    job_dir = Path(task.job_dir)
    try:
        tex = (job_dir / "result.tex").read_text(encoding="utf-8")
    except OSError as exc:
        _finish_shot_image(task_id, finished_at,
                           error=f"读取 TeX 片段失败：{exc}")
        return
    if not tex.strip():
        _finish_shot_image(task_id, finished_at, error="没有可编译的 TeX 片段")
        return
    try:
        image = tex_image.render_to_png(tex, job_dir)
    except tex_image.TexImageError as exc:
        _finish_shot_image(task_id, finished_at, error=str(exc))
    except Exception as exc:  # noqa: BLE001 —— 后台线程兜底，异常写回任务
        logger.exception("TeX 图片编译异常: %s", task_id)
        _finish_shot_image(task_id, finished_at, error=f"图片编译失败：{exc}")
    else:
        logger.info("TeX 图片已生成: %s (%sx%s)", task_id,
                    image.get("width"), image.get("height"))
        _finish_shot_image(task_id, finished_at, image=image)


def _finish_shot_image(task_id: str, finished_at: str, *,
                       image: dict | None = None, error: str = "") -> None:
    """把图片结果写回任务；期间任务被重试/删除则丢弃。"""
    task = store.get_task(task_id)
    if task is None or task.finished_at != finished_at:
        return
    result = dict(task.result or {})
    if not result.get("image_pending"):
        return                      # 期间已手动生成或保存了新 TeX：丢弃本轮
    result["image_pending"] = False
    if image:
        result.update({
            "image": True,
            "image_error": "",
            "image_pages": image.get("pages"),
            "image_width": image.get("width"),
            "image_height": image.get("height"),
        })
    else:
        result.update({"image": False, "image_error": error})
    store.update_task(task_id, result=result)
