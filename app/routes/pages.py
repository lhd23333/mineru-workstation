"""页面路由（Jinja 模板）。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from .. import config, store

router = APIRouter()
templates = Jinja2Templates(directory=str(config.BASE_DIR / "templates"))


@router.get("/")
def index(request: Request):
    # 首屏防闪：任务列表内联进模板，前端先画一屏，再交给轮询增量更新
    tasks = [t.to_dict() for t in
             store.list_tasks(limit=100, exclude_kind="shot")]
    return templates.TemplateResponse(request, "index.html", {
        "page": "files",
        "tiers": config.TIERS,
        "default_tier": config.MINERU_DEFAULT_TIER,
        "bootstrap_tasks": tasks,
        "host": config.HOST,
        "port": config.PORT,
    })


@router.get("/shots")
def shots_page(request: Request):
    return templates.TemplateResponse(request, "shot.html", {
        "page": "shots",
        "host": config.HOST,
        "port": config.PORT,
    })
