"""store 层单元测试：增删改查、重启标记、重试重置。

用 monkeypatch 把 config 路径重定向到 tmp_path，测试之间完全隔离。
"""
from __future__ import annotations

import pytest

from app import config, db, store
from app.models import (
    PROGRESS_CAP,
    STATUS_DONE,
    STATUS_INTERRUPTED,
    STATUS_QUEUED,
    STATUS_RUNNING,
)


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path / "workspace")
    monkeypatch.setattr(config, "INBOX_DIR", tmp_path / "workspace" / "inbox")
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "workspace" / "jobs")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "test.db")
    db.init_db()
    return tmp_path


def _create(**overrides):
    params = {
        "input_path": str(overrides.pop("input_path", "C:/fake/paper.pdf")),
        "input_name": "paper.pdf",
        "job_dir": str(overrides.pop("job_dir", "C:/fake/jobs/1")),
        "params": {"tier": "standard", "pages": "all"},
    }
    params.update(overrides)
    return store.create_task(**params)


def test_create_get_roundtrip(isolated):
    task = _create()
    assert task.status == STATUS_QUEUED
    assert task.progress == 0

    fetched = store.get_task(task.id)
    assert fetched is not None
    assert fetched.input_name == "paper.pdf"
    assert fetched.params == {"tier": "standard", "pages": "all"}


def test_list_tasks_newest_first(isolated):
    first = _create(input_name="a.pdf")
    second = _create(input_name="b.pdf")
    tasks = store.list_tasks()
    ids = [t.id for t in tasks]
    assert set(ids) == {first.id, second.id}
    # 同秒创建时按 rowid 兜底：后插入的排前面
    assert ids == [second.id, first.id]


def test_list_tasks_filters_by_kind(isolated):
    shot = _create(input_name="shot.png", kind="shot")
    parse = _create(input_name="paper.pdf")
    assert [t.id for t in store.list_tasks(kind="shot")] == [shot.id]
    assert [t.id for t in store.list_tasks(exclude_kind="shot")] == [parse.id]
    with pytest.raises(ValueError):
        store.list_tasks(kind="shot", exclude_kind="parse")


def test_list_tasks_filter_before_limit(isolated):
    """截图记录很多时，先取窗口再过滤会把文件任务挤出列表（回归用例）。"""
    parse = _create(input_name="paper.pdf")
    for i in range(3):
        _create(input_name=f"shot{i}.png", kind="shot")
    tasks = store.list_tasks(limit=1, exclude_kind="shot")
    assert [t.id for t in tasks] == [parse.id]


def test_update_fields_and_result_json(isolated):
    task = _create()
    store.update_task(task.id, status=STATUS_RUNNING, progress=42,
                      stage="解析中", started_at=store.now_iso())
    store.update_task(task.id, status=STATUS_DONE, progress=100,
                      result={"md_name": "x.md", "image_count": 3})
    fetched = store.get_task(task.id)
    assert fetched.status == STATUS_DONE
    assert fetched.progress == 100
    assert fetched.result["image_count"] == 3


def test_update_rejects_unknown_field(isolated):
    task = _create()
    with pytest.raises(ValueError):
        store.update_task(task.id, id="hacked")


def test_mark_interrupted_only_touches_active(isolated):
    active = _create(input_name="active.pdf")
    running = _create(input_name="running.pdf")
    done = _create(input_name="done.pdf")
    store.update_task(running.id, status=STATUS_RUNNING)
    store.update_task(done.id, status=STATUS_DONE, progress=100)

    count = store.mark_interrupted()
    assert count == 2
    assert store.get_task(active.id).status == STATUS_INTERRUPTED
    assert store.get_task(running.id).status == STATUS_INTERRUPTED
    assert store.get_task(done.id).status == STATUS_DONE


def test_reset_for_retry_clears_progress_and_error(isolated):
    task = _create()
    store.update_task(task.id, status="failed", error="boom", progress=17,
                      result={"partial": True}, started_at=store.now_iso(),
                      finished_at=store.now_iso())
    store.reset_for_retry(task.id)
    fetched = store.get_task(task.id)
    assert fetched.status == STATUS_QUEUED
    assert fetched.progress == 0
    assert fetched.error is None
    assert fetched.result is None
    assert fetched.started_at is None
    assert fetched.finished_at is None


def test_delete_task(isolated):
    task = _create()
    assert store.delete_task(task.id) is True
    assert store.get_task(task.id) is None
    assert store.delete_task(task.id) is False


def test_progress_cap_constant_sane():
    # 进度上限必须小于 100，保证"只有 done 才是 100"的语义
    assert 0 < PROGRESS_CAP < 100


def test_clear_stale_image_pending(isolated):
    """重启后悬挂的「图片编译中」要标成待手动生成，前端才不会一直等。"""
    pending = _create(input_name="a.png", kind="shot")
    store.update_task(pending.id, status=STATUS_DONE, progress=100,
                      result={"tex_ok": True, "image": False,
                              "image_pending": True})
    generated = _create(input_name="b.png", kind="shot")
    store.update_task(generated.id, status=STATUS_DONE, progress=100,
                      result={"tex_ok": True, "image": True,
                              "image_pending": False})
    parse = _create(input_name="c.pdf")
    store.update_task(parse.id, status=STATUS_DONE, progress=100,
                      result={"image_pending": True})   # 非截图任务不处理

    assert store.clear_stale_image_pending() == 1
    stale = store.get_task(pending.id)
    assert stale.result["image_pending"] is False
    assert "生成图片" in stale.result["image_error"]
    assert store.get_task(generated.id).result["image_pending"] is False
    assert store.get_task(parse.id).result["image_pending"] is True
