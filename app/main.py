"""应用装配与启动。

启动流程：建目录 -> 初始化 DB -> 标记在途任务 interrupted（不自动重放）
-> 启动任务 worker -> 提供 HTTP 服务。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import config, db, queue_runner, store
from .routes import api, pages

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
    queue_runner.start_worker()
    logger.info("MinerU 文件工作站: http://%s:%d", config.HOST, config.PORT)
    yield


app = FastAPI(title="MinerU 文件工作站", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(config.BASE_DIR / "static")),
          name="static")
app.include_router(pages.router)
app.include_router(api.router)


def main() -> None:
    import uvicorn

    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="info")


if __name__ == "__main__":
    main()
