"""执行器：截图任务的 TeX 图片改到后台池编译。

验证点：
- 任务先置 done 并立刻可看 MD/TeX，随后才提交后台编译
- 后台完成后回写 image 字段；失败只写 image_error，不动任务状态
- 任务被重试（finished_at 变化）或已手动生成（image_pending=False）时丢弃结果
"""
from __future__ import annotations

import pytest

from app import config, db, queue_runner, store
from app.engines import tex_image
from app.models import STATUS_DONE

FINISHED = "2026-10-25T16:00:00+08:00"


@pytest.fixture()
def task(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path / "workspace")
    monkeypatch.setattr(config, "INBOX_DIR", tmp_path / "workspace" / "inbox")
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "workspace" / "jobs")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "test.db")
    config.ensure_dirs()
    db.init_db()
    job_dir = config.JOBS_DIR / "shot1"
    job_dir.mkdir(parents=True)
    (job_dir / "result.tex").write_text("\\section{hi}\n", encoding="utf-8")
    created = store.create_task(
        task_id="shot1", kind="shot",
        input_path=str(job_dir / "input.png"), input_name="截图.png",
        job_dir=str(job_dir),
        params={"tier": "standard", "render_image": True})
    store.update_task(
        created.id, status=STATUS_DONE,
        result={"tex_ok": True, "image_pending": True, "image": False},
        finished_at=FINISHED)
    return store.get_task(created.id)


class _FakePool:
    def __init__(self):
        self.calls = []

    def submit(self, fn, *args):
        self.calls.append((fn, args))


def test_execute_schedules_image_after_done(task, monkeypatch):
    pool = _FakePool()
    monkeypatch.setattr(queue_runner, "_image_pool", pool)
    monkeypatch.setattr(queue_runner.shot_ocr, "convert_to_dir",
                        lambda *a, **k: {"tex_ok": True})
    # 回到 queued，走一遍完整执行
    store.update_task(task.id, status="queued", result=None, finished_at=None)

    queue_runner._execute(task.id)

    got = store.get_task(task.id)
    assert got.status == STATUS_DONE
    assert got.result["image_pending"] is True
    assert len(pool.calls) == 1
    fn, args = pool.calls[0]
    assert fn is queue_runner._render_shot_image
    assert args == (task.id, got.finished_at)


def test_execute_skips_without_flag(task, monkeypatch):
    """开关关闭时不提交后台编译。"""
    pool = _FakePool()
    monkeypatch.setattr(queue_runner, "_image_pool", pool)
    job_dir = config.JOBS_DIR / "shot2"
    job_dir.mkdir(parents=True)
    other = store.create_task(
        task_id="shot2", kind="shot",
        input_path=str(job_dir / "input.png"), input_name="截图2.png",
        job_dir=str(job_dir),
        params={"tier": "standard", "render_image": False})
    monkeypatch.setattr(queue_runner.shot_ocr, "convert_to_dir",
                        lambda *a, **k: {"tex_ok": True})

    queue_runner._execute(other.id)

    got = store.get_task(other.id)
    assert got.status == STATUS_DONE
    assert got.result.get("image_pending") is not True
    assert pool.calls == []


def test_execute_skips_without_tex(task, monkeypatch):
    pool = _FakePool()
    monkeypatch.setattr(queue_runner, "_image_pool", pool)
    monkeypatch.setattr(queue_runner.shot_ocr, "convert_to_dir",
                        lambda *a, **k: {"tex_ok": False, "tex_error": "pandoc 缺失"})
    store.update_task(task.id, status="queued", result=None, finished_at=None)

    queue_runner._execute(task.id)

    assert pool.calls == []


def test_render_writes_image(task, monkeypatch):
    seen = {}

    def fake_render(tex, job_dir):
        seen["tex"] = tex
        seen["job"] = str(job_dir)
        return {"png": "tex_image.png", "pages": 2, "width": 10, "height": 8}

    monkeypatch.setattr(tex_image, "render_to_png", fake_render)

    queue_runner._render_shot_image(task.id, FINISHED)

    assert "\\section{hi}" in seen["tex"]
    got = store.get_task(task.id)
    assert got.result["image"] is True
    assert got.result["image_pending"] is False
    assert got.result["image_pages"] == 2
    assert got.result["image_width"] == 10
    assert got.result["image_height"] == 8
    assert got.result["image_error"] == ""


def test_render_error_is_recorded(task, monkeypatch):
    def boom(*args, **kwargs):
        raise tex_image.TexImageError("xelatex 编译失败：! Undefined")

    monkeypatch.setattr(tex_image, "render_to_png", boom)

    queue_runner._render_shot_image(task.id, FINISHED)

    got = store.get_task(task.id)
    assert got.status == STATUS_DONE          # 图片失败不影响任务完成
    assert got.result["image"] is False
    assert got.result["image_pending"] is False
    assert "xelatex" in got.result["image_error"]


def test_render_missing_tex(task):
    (config.JOBS_DIR / "shot1" / "result.tex").unlink()

    queue_runner._render_shot_image(task.id, FINISHED)

    got = store.get_task(task.id)
    assert got.result["image"] is False
    assert "TeX" in got.result["image_error"]


def test_render_discards_after_retry(task, monkeypatch):
    """任务重试后 finished_at 变了，旧后台结果必须丢弃。"""
    def fail(*args, **kwargs):
        raise AssertionError("过期任务不应再编译")

    monkeypatch.setattr(tex_image, "render_to_png", fail)

    queue_runner._render_shot_image(task.id, "2026-10-25T15:00:00+08:00")
    got = store.get_task(task.id)
    assert got.result["image_pending"] is True


def test_render_skipped_when_not_pending(task, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("image_pending=False 时不应编译")

    monkeypatch.setattr(tex_image, "render_to_png", fail)
    result = dict(task.result)
    result["image_pending"] = False
    store.update_task(task.id, result=result)

    queue_runner._render_shot_image(task.id, FINISHED)


def test_finish_discards_after_manual_generate(task, monkeypatch):
    """手动生成已写好结果时，后台旧结果不得覆盖。"""
    result = dict(task.result)
    result.update({"image_pending": False, "image": True, "image_error": ""})
    store.update_task(task.id, result=result)

    queue_runner._finish_shot_image(task.id, FINISHED, error="boom")

    got = store.get_task(task.id)
    assert got.result["image"] is True
    assert got.result["image_error"] == ""


def test_finish_discards_unknown_task():
    queue_runner._finish_shot_image("no-such-task", FINISHED, error="boom")
