"""阅读站 / 分章 Markdown API 单元测试：建任务参数校验与 zip 下载。

不启动 worker；队列 submit 用桩记录调用。重活（MinerU / md_to_site）由
`tools` 下的真实端到端烟测覆盖，这里只锁路由契约。
"""
from __future__ import annotations

import zipfile
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config, db, queue_runner, store
from app.models import STATUS_DONE
from app.routes import api


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path / "workspace")
    monkeypatch.setattr(config, "INBOX_DIR", tmp_path / "workspace" / "inbox")
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "workspace" / "jobs")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "test.db")
    config.ensure_dirs()

    pdf = config.INBOX_DIR / "书.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    epub = config.INBOX_DIR / "书.epub"
    epub.write_bytes(b"PK\x03\x04")

    submitted: list[str] = []
    monkeypatch.setattr(queue_runner, "submit", submitted.append)
    monkeypatch.setattr(api, "queue_runner", queue_runner)

    db.init_db()
    app = FastAPI()
    app.include_router(api.router)
    test_client = TestClient(app)
    test_client.submitted = submitted   # type: ignore[attr-defined]
    test_client.inbox = config.INBOX_DIR  # type: ignore[attr-defined]
    return test_client


def _create_site_task(client, kind="site", title="书名",
                      zip_name="site.zip", result=None):
    task = store.create_task(
        input_path=str(client.inbox / "书.pdf"), input_name="书.pdf",
        job_dir=str(config.JOBS_DIR / "j1"),
        params={"tier": "standard", "pages": "all", "title": title}, kind=kind)
    (config.JOBS_DIR / "j1").mkdir(parents=True, exist_ok=True)
    res = {"format": "html" if kind == "site" else "md",
           "title": title, "zip": zip_name, "chapters": 3}
    if result:
        res.update(result)
    store.update_task(task.id, status=STATUS_DONE, progress=100,
                      result=res, finished_at=store.now_iso())
    return task


def test_create_site_task_defaults(client):
    for kind in ("site", "splitmd"):
        resp = client.post("/api/tasks", json={
            "input_path": str(client.inbox / "书.pdf"), "kind": kind,
            "tier": "flash", "pages": "all", "title": " 数学分析 "})
        assert resp.status_code == 200, resp.text
        task = resp.json()["task"]
        assert task["kind"] == kind
        assert task["params"]["title"] == "数学分析"
        assert task["params"]["tier"] == "flash"
        assert task["params"]["pages"] == "all"
    assert len(client.submitted) == 2


def test_create_site_task_rejects_non_pdf(client):
    resp = client.post("/api/tasks", json={
        "input_path": str(client.inbox / "书.epub"), "kind": "site"})
    assert resp.status_code == 400
    assert "PDF" in resp.json()["detail"]


def test_create_site_task_rejects_long_title(client):
    resp = client.post("/api/tasks", json={
        "input_path": str(client.inbox / "书.pdf"), "kind": "splitmd",
        "title": "书" * 121})
    assert resp.status_code == 400


def test_download_site_zip(client):
    task = _create_site_task(client, kind="site", title="数学分析")
    job_dir = Path(task.job_dir)
    with zipfile.ZipFile(job_dir / "site.zip", "w") as zf:
        zf.writestr("index.html", "<html></html>")
    resp = client.get(f"/api/tasks/{task.id}/download?artifact=zip")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    # 非 ASCII 文件名按 RFC 5987 编码在 filename* 里
    assert "数学分析_site.zip" in unquote(resp.headers["content-disposition"])
    assert resp.content[:2] == b"PK"


def test_download_splitmd_zip_default_name(client):
    task = _create_site_task(client, kind="splitmd", title="数学分析",
                             zip_name="md.zip")
    with zipfile.ZipFile(Path(task.job_dir) / "md.zip", "w") as zf:
        zf.writestr("00-目录.md", "# 目录\n")
    resp = client.get(f"/api/tasks/{task.id}/download?artifact=zip")
    assert resp.status_code == 200
    assert "数学分析_md.zip" in unquote(resp.headers["content-disposition"])


def test_download_site_rejects_other_artifact(client):
    task = _create_site_task(client)
    resp = client.get(f"/api/tasks/{task.id}/download?artifact=pdf")
    assert resp.status_code == 400


def test_download_site_missing_zip(client):
    task = _create_site_task(client)
    resp = client.get(f"/api/tasks/{task.id}/download?artifact=zip")
    assert resp.status_code == 404
