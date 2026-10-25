"""应用装配与启动。

启动流程：建目录 -> 初始化 DB -> 标记在途任务 interrupted（不自动重放）
-> 启动任务 worker -> 提供 HTTP 服务。

源码直跑形态（原型阶段）：双击 启动.cmd 永远运行本目录最新代码，无构建步骤。
若本端口已有本工作站在运行，则直接打开浏览器并正常退出，不产生端口冲突报错。
"""
from __future__ import annotations

import logging
import os
import threading
import webbrowser
from contextlib import asynccontextmanager

import requests
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import config, db, queue_runner, store
from .routes import api, pages, shots

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    db.init_db()
    interrupted = store.mark_interrupted()
    if interrupted:
        logger.info("启动时标记 %d 个在途任务为 interrupted（不自动重放，可手动重试）",
                    interrupted)
    stale_images = store.clear_stale_image_pending()
    if stale_images:
        logger.info("启动时标记 %d 个截图任务的图片为待手动生成"
                    "（上次退出时后台编译未完成）", stale_images)
    queue_runner.start_worker()
    logger.info("MinerU 文件工作站: %s", _ui_url())
    yield


app = FastAPI(title="MinerU 文件工作站", lifespan=lifespan)


@app.middleware("http")
async def _static_cache_headers(request, call_next):
    """静态资源每次都走条件请求：源码直跑时改前端不必清缓存。"""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=str(config.BASE_DIR / "static")),
          name="static")
app.include_router(pages.router)
app.include_router(api.router)
app.include_router(shots.router)


def _ui_url() -> str:
    host = "127.0.0.1" if config.HOST in ("0.0.0.0", "::") else config.HOST
    return f"http://{host}:{config.PORT}"


def _existing_instance() -> bool:
    """探测本端口是否已有本工作站在运行（按 /api/ping 指纹识别，不误伤其他程序）。"""
    session = requests.Session()
    session.trust_env = False  # 本地回环不走系统代理（Clash 劫持会误报）
    try:
        resp = session.get(f"{_ui_url()}/api/ping", timeout=1.5)
        return (resp.status_code == 200
                and resp.json().get("app") == "mineru-workstation")
    except (requests.RequestException, ValueError):
        return False
    finally:
        session.close()


def _maybe_open_browser(delay: float = 2.0) -> None:
    """延迟打开浏览器（等服务绑定端口后）。设 WORKSTATION_NO_BROWSER=1 可禁用。"""
    if os.environ.get("WORKSTATION_NO_BROWSER"):
        return
    timer = threading.Timer(delay, webbrowser.open, args=(_ui_url(),))
    timer.daemon = True
    timer.start()


def main() -> None:
    import uvicorn

    url = _ui_url()
    if _existing_instance():
        print(f"工作站已在运行，直接打开浏览器：{url}")
        if not os.environ.get("WORKSTATION_NO_BROWSER"):
            webbrowser.open(url)
        return
    print(f"MinerU 文件工作站启动中，稍后自动打开 {url}")
    print("（自动打开浏览器可用环境变量 WORKSTATION_NO_BROWSER=1 禁用）")
    _maybe_open_browser()
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="info")


if __name__ == "__main__":
    main()
