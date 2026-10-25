"""截图接口单元测试：上传校验 / 列表过滤 / 详情 / 原图 / 删除。

只挂载 shots 路由，不启动真实 worker；队列 submit 用桩记录调用。
"""
from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config, db, store
from app.models import STATUS_DONE
from app.routes import shots

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path / "workspace")
    monkeypatch.setattr(config, "INBOX_DIR", tmp_path / "workspace" / "inbox")
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "workspace" / "jobs")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "test.db")
    config.ensure_dirs()
    db.init_db()

    submitted: list[str] = []
    monkeypatch.setattr(shots.queue_runner, "submit", submitted.append)

    app = FastAPI()
    app.include_router(shots.router)
    test_client = TestClient(app)
    test_client.submitted = submitted   # type: ignore[attr-defined]
    return test_client


def _upload(client):
    resp = client.post("/api/shots", files={
        "file": ("截图.png", PNG_BYTES, "image/png")})
    assert resp.status_code == 200, resp.text
    return resp.json()["shot"]


def _create_task(kind="parse", name="paper.pdf"):
    return store.create_task(
        input_path="C:/fake/inbox/paper.pdf", input_name=name,
        job_dir="C:/fake/jobs/x", params={"tier": "standard"}, kind=kind)


def test_upload_creates_shot_task(client):
    shot = _upload(client)
    assert shot["status"] == "queued"
    assert shot["progress"] == 0
    assert client.submitted == [shot["id"]]

    task = store.get_task(shot["id"])
    assert task.kind == "shot"
    assert task.params == {"tier": "standard", "render_image": False}
    assert task.input_name == "截图.png"
    assert Path(task.input_path).parent == config.JOBS_DIR / shot["id"]
    assert Path(task.input_path).read_bytes() == PNG_BYTES
    assert not (config.JOBS_DIR / shot["id"] / "input.part").exists()


def test_upload_rejects_unknown_content(client):
    resp = client.post("/api/shots", files={
        "file": ("x.png", b"not an image", "image/png")})
    assert resp.status_code == 400
    assert "PNG" in resp.json()["detail"]
    assert client.submitted == []
    assert list(config.JOBS_DIR.iterdir()) == []


def test_upload_rejects_oversize(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_SHOT_MB", 0)
    resp = client.post("/api/shots", files={
        "file": ("x.png", PNG_BYTES, "image/png")})
    assert resp.status_code == 413
    assert list(config.JOBS_DIR.iterdir()) == []


def test_list_only_shots(client):
    shot = _upload(client)
    _create_task(kind="parse")
    data = client.get("/api/shots").json()
    assert [s["id"] for s in data["shots"]] == [shot["id"]]


def test_detail_returns_md_and_tex(client):
    shot = _upload(client)
    job_dir = Path(store.get_task(shot["id"]).job_dir)
    (job_dir / "result.md").write_text("# 标题\n", encoding="utf-8")
    (job_dir / "result.tex").write_text("\\section{标题}\n", encoding="utf-8")
    store.update_task(shot["id"], status=STATUS_DONE, progress=100,
                      result={"elapsed_s": 3.2, "tex_ok": True,
                              "snippet": "标题", "md_chars": 5})

    data = client.get(f"/api/shots/{shot['id']}").json()
    assert data["shot"]["status"] == STATUS_DONE
    assert data["shot"]["snippet"] == "标题"
    assert data["md"] == "# 标题\n"
    assert data["tex"] == "\\section{标题}\n"


def test_detail_missing_files_return_empty(client):
    shot = _upload(client)
    data = client.get(f"/api/shots/{shot['id']}").json()
    assert data["md"] == ""
    assert data["tex"] == ""


def test_detail_rejects_non_shot(client):
    task = _create_task(kind="parse")
    assert client.get(f"/api/shots/{task.id}").status_code == 404
    assert client.get("/api/shots/nope").status_code == 404


def test_image_served(client):
    shot = _upload(client)
    resp = client.get(f"/api/shots/{shot['id']}/image")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content == PNG_BYTES


def test_delete_removes_record_and_dir(client):
    shot = _upload(client)
    job_dir = Path(store.get_task(shot["id"]).job_dir)
    store.update_task(shot["id"], status=STATUS_DONE, progress=100)

    assert client.post(f"/api/shots/{shot['id']}/delete").status_code == 200
    assert store.get_task(shot["id"]) is None
    assert not job_dir.exists()


def test_delete_rejects_active(client):
    shot = _upload(client)
    resp = client.post(f"/api/shots/{shot['id']}/delete")
    assert resp.status_code == 400
    assert store.get_task(shot["id"]) is not None


def _done_shot(client, md="# 原标题\n", tex="\\section{原标题}\n"):
    shot = _upload(client)
    job_dir = Path(store.get_task(shot["id"]).job_dir)
    (job_dir / "result.md").write_text(md, encoding="utf-8")
    (job_dir / "result.tex").write_text(tex, encoding="utf-8")
    store.update_task(shot["id"], status=STATUS_DONE, progress=100,
                      result={"elapsed_s": 1.0, "tex_ok": True,
                              "snippet": "原标题", "md_chars": len(md)})
    return shot, job_dir


def test_save_md_rewrites_file_and_summary(client):
    shot, job_dir = _done_shot(client)
    new_md = "# 新标题\n\n编辑后的正文\n"
    resp = client.post(f"/api/shots/{shot['id']}/save",
                       json={"lang": "md", "content": new_md})
    assert resp.status_code == 200, resp.text
    assert (job_dir / "result.md").read_text(encoding="utf-8") == new_md
    assert (job_dir / "result.tex").read_text(encoding="utf-8") == "\\section{原标题}\n"
    assert not (job_dir / "result.md.part").exists()

    data = client.get(f"/api/shots/{shot['id']}").json()
    assert data["md"] == new_md
    assert data["shot"]["snippet"] == "新标题"
    assert data["shot"]["md_chars"] == len(new_md)


def test_save_tex_clears_error(client):
    shot, job_dir = _done_shot(client)
    store.update_task(shot["id"], result={"tex_ok": False, "tex_error": "pandoc 缺失"})
    resp = client.post(f"/api/shots/{shot['id']}/save",
                       json={"lang": "tex", "content": "\\textbf{手改}\n"})
    assert resp.status_code == 200, resp.text
    assert (job_dir / "result.tex").read_text(encoding="utf-8") == "\\textbf{手改}\n"
    shot_data = client.get(f"/api/shots/{shot['id']}").json()["shot"]
    assert shot_data["tex_ok"] is True
    assert shot_data["tex_error"] == ""


def test_save_rejects_active(client):
    shot = _upload(client)
    resp = client.post(f"/api/shots/{shot['id']}/save",
                       json={"lang": "md", "content": "# x\n"})
    assert resp.status_code == 400
    assert "完成" in resp.json()["detail"]


def test_save_rejects_bad_input(client):
    shot, job_dir = _done_shot(client)
    url = f"/api/shots/{shot['id']}/save"
    assert client.post(url, json={"lang": "docx", "content": "x"}).status_code == 400
    assert client.post(url, json={"lang": "md", "content": "   \n"}).status_code == 400
    assert (job_dir / "result.md").read_text(encoding="utf-8") == "# 原标题\n"


def test_save_rejects_oversize(client, monkeypatch):
    shot, _ = _done_shot(client)
    monkeypatch.setattr(shots, "_MAX_SAVE_CHARS", 10)
    resp = client.post(f"/api/shots/{shot['id']}/save",
                       json={"lang": "md", "content": "x" * 11})
    assert resp.status_code == 413


def test_save_rejects_non_shot(client):
    task = _create_task(kind="parse")
    resp = client.post(f"/api/shots/{task.id}/save",
                       json={"lang": "md", "content": "x"})
    assert resp.status_code == 404


# ---------- 右键粘贴（服务端读取本机剪贴板） ----------

def test_clipboard_creates_shot(client, monkeypatch):
    monkeypatch.setattr(shots, "_clipboard_png", lambda: PNG_BYTES)
    resp = client.post("/api/shots/clipboard")
    assert resp.status_code == 200, resp.text
    shot = resp.json()["shot"]
    assert shot["status"] == "queued"
    assert client.submitted == [shot["id"]]

    task = store.get_task(shot["id"])
    assert task.kind == "shot"
    assert task.input_name.startswith("剪贴板 ")
    assert task.input_name.endswith(".png")
    assert Path(task.input_path).read_bytes() == PNG_BYTES
    assert Path(task.input_path).name == "input.png"


def test_clipboard_without_image(client, monkeypatch):
    monkeypatch.setattr(shots, "_clipboard_png", lambda: None)
    resp = client.post("/api/shots/clipboard")
    assert resp.status_code == 400
    assert "没有图片" in resp.json()["detail"]
    assert client.submitted == []
    assert list(config.JOBS_DIR.iterdir()) == []


def test_clipboard_rejects_non_image_bytes(client, monkeypatch):
    monkeypatch.setattr(shots, "_clipboard_png", lambda: b"not an image")
    resp = client.post("/api/shots/clipboard")
    assert resp.status_code == 400
    assert list(config.JOBS_DIR.iterdir()) == []


def test_clipboard_rejects_oversize(client, monkeypatch):
    monkeypatch.setattr(shots, "_clipboard_png", lambda: PNG_BYTES)
    monkeypatch.setattr(config, "MAX_SHOT_MB", 0)
    resp = client.post("/api/shots/clipboard")
    assert resp.status_code == 413
    assert list(config.JOBS_DIR.iterdir()) == []


def test_encode_png_converts_exotic_mode():
    from PIL import Image

    data = shots._encode_png(Image.new("CMYK", (8, 8)))
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(data)) as img:
        assert img.mode == "RGB"


def test_clipboard_png_reads_copied_image_file(tmp_path, monkeypatch):
    pytest.importorskip("PIL")
    if os.name != "nt":
        pytest.skip("剪贴板读取仅 Windows")
    from PIL import Image

    src = tmp_path / "shot.png"
    Image.new("RGB", (4, 4), (255, 0, 0)).save(src)
    monkeypatch.setattr("PIL.ImageGrab.grabclipboard", lambda: [str(src)])
    data = shots._clipboard_png()
    assert data is not None and data.startswith(b"\x89PNG\r\n\x1a\n")


def test_clipboard_png_without_image(monkeypatch):
    pytest.importorskip("PIL")
    if os.name != "nt":
        pytest.skip("剪贴板读取仅 Windows")
    monkeypatch.setattr("PIL.ImageGrab.grabclipboard", lambda: None)
    assert shots._clipboard_png() is None


# ---------- TeX 长图（开关 / 生成 / 复制） ----------

def test_upload_passes_render_image_flag(client):
    resp = client.post("/api/shots", files={
        "file": ("截图.png", PNG_BYTES, "image/png")},
        data={"render_image": "1"})
    assert resp.status_code == 200, resp.text
    task = store.get_task(resp.json()["shot"]["id"])
    assert task.params["render_image"] is True


def test_upload_defaults_render_image_off(client):
    shot = _upload(client)
    task = store.get_task(shot["id"])
    assert task.params["render_image"] is False


def test_clipboard_accepts_render_image(client, monkeypatch):
    monkeypatch.setattr(shots, "_clipboard_png", lambda: PNG_BYTES)
    resp = client.post("/api/shots/clipboard", json={"render_image": True})
    assert resp.status_code == 200, resp.text
    task = store.get_task(resp.json()["shot"]["id"])
    assert task.params["render_image"] is True


def test_clipboard_without_body_still_works(client, monkeypatch):
    monkeypatch.setattr(shots, "_clipboard_png", lambda: PNG_BYTES)
    resp = client.post("/api/shots/clipboard")
    assert resp.status_code == 200, resp.text
    task = store.get_task(resp.json()["shot"]["id"])
    assert task.params["render_image"] is False


def test_tex_image_served(client):
    shot, job_dir = _done_shot(client)
    (job_dir / "tex_image.png").write_bytes(PNG_BYTES)
    resp = client.get(f"/api/shots/{shot['id']}/tex-image")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["cache-control"] == "no-store"
    assert resp.content == PNG_BYTES


def test_tex_image_missing(client):
    shot, _ = _done_shot(client)
    assert client.get(f"/api/shots/{shot['id']}/tex-image").status_code == 404


def test_detail_reports_image(client):
    shot, job_dir = _done_shot(client)
    (job_dir / "tex_image.png").write_bytes(PNG_BYTES)
    store.update_task(shot["id"], result={"image": True, "image_pages": 2,
                                         "image_width": 120, "image_height": 80})
    data = client.get(f"/api/shots/{shot['id']}").json()
    assert data["image"]["url"].endswith("/tex-image")
    assert data["image"]["pages"] == 2
    assert data["shot"]["image"] is True


def test_generate_tex_image_endpoint(client, monkeypatch):
    shot, job_dir = _done_shot(client)
    calls = []

    def fake_render(tex, job, **kwargs):
        calls.append((tex, Path(job)))
        (Path(job) / "tex_image.png").write_bytes(PNG_BYTES)
        return {"png": "tex_image.png", "pages": 1, "width": 100, "height": 60}

    monkeypatch.setattr(shots.tex_image, "render_to_png", fake_render)

    resp = client.post(f"/api/shots/{shot['id']}/tex-image")
    assert resp.status_code == 200, resp.text
    assert calls and calls[0][0].startswith("\\section")
    assert calls[0][1] == job_dir
    data = resp.json()
    assert data["shot"]["image"] is True
    assert data["image"]["width"] == 100


def test_generate_tex_image_requires_done(client):
    shot = _upload(client)
    assert client.post(f"/api/shots/{shot['id']}/tex-image").status_code == 400


def test_save_tex_invalidates_image(client):
    shot, job_dir = _done_shot(client)
    (job_dir / "tex_image.png").write_bytes(PNG_BYTES)
    store.update_task(shot["id"], result={"tex_ok": True, "image": True})
    resp = client.post(f"/api/shots/{shot['id']}/save",
                       json={"lang": "tex", "content": "\\textbf{新}\n"})
    assert resp.status_code == 200
    assert not (job_dir / "tex_image.png").exists()
    assert resp.json()["shot"]["image"] is False


def test_copy_image_requires_file(client):
    shot, _ = _done_shot(client)
    assert client.post(f"/api/shots/{shot['id']}/tex-image/copy").status_code == 404


def test_summary_reports_image_pending(client):
    """MD/TeX 已完成、图片后台编译中：列表与详情都要带 image_pending。"""
    shot, _ = _done_shot(client)
    store.update_task(shot["id"], result={
        "tex_ok": True, "image": False, "image_pending": True,
        "image_error": ""})
    data = client.get(f"/api/shots/{shot['id']}").json()
    assert data["shot"]["image_pending"] is True
    assert data["shot"]["image"] is False
    listed = client.get("/api/shots").json()["shots"]
    assert listed[0]["image_pending"] is True


def test_generate_tex_image_clears_pending(client, monkeypatch):
    shot, job_dir = _done_shot(client)
    store.update_task(shot["id"], result={
        "tex_ok": True, "image": False, "image_pending": True})

    def fake_render(tex, job, **kwargs):
        (Path(job) / "tex_image.png").write_bytes(PNG_BYTES)
        return {"png": "tex_image.png", "pages": 1, "width": 100, "height": 60}

    monkeypatch.setattr(shots.tex_image, "render_to_png", fake_render)
    resp = client.post(f"/api/shots/{shot['id']}/tex-image")
    assert resp.status_code == 200, resp.text
    assert resp.json()["shot"]["image_pending"] is False
