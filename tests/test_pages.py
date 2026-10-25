"""页面模板测试：静态资源版本号（避免 WebView2 复用旧前端）。

背景：源码直跑时改 shot.js 后，桌面版 WebView2 曾继续用缓存里的旧脚本，
表现为「图片」标签一直是灰色不可用、开关点击不生效。页面现在给所有静态
资源 URL 加 mtime+size 查询串，并由中间件补 Cache-Control: no-cache。
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes import pages


def test_static_url_has_version():
    url = pages.static_url("js/shot.js")
    assert url.startswith("/static/js/shot.js?v=")
    assert not url.endswith("=0")


def test_static_url_missing_file():
    assert pages.static_url("nope.js") == "/static/nope.js?v=0"


def test_shots_page_uses_versioned_assets():
    app = FastAPI()
    app.include_router(pages.router)
    html = TestClient(app).get("/shots").text
    assert "?v=" in html
    assert "/static/js/shot.js?v=" in html
    assert 'id="render-image-input"' in html
    assert 'data-lang="image"' in html
