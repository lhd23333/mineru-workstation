"""页面路由（Jinja 模板）。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from .. import config, store

router = APIRouter()
templates = Jinja2Templates(directory=str(config.BASE_DIR / "templates"))


def static_url(path: str) -> str:
    """静态资源 URL 带文件版本号，避免 WebView2 / 浏览器继续用旧缓存。

    源码直跑形态下改完前端无需重新打包，但静态资源没有内容哈希；用
    mtime+size 做查询串即可让改过的文件在下次加载时必然重新拉取。
    """
    target = config.BASE_DIR / "static" / path
    try:
        st = target.stat()
        version = f"{int(st.st_mtime)}-{st.st_size}"
    except OSError:
        version = "0"
    return f"/static/{path}?v={version}"


templates.env.globals["static_url"] = static_url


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
