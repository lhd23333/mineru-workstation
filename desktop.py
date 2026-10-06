"""MinerU 文件工作站 —— 桌面窗口版（pywebview + 系统 WebView2）。

参考 QuizForge 桌面版架构：桌面壳只负责窗口与进程生命周期，不复制业务逻辑；
业务仍由既有 FastAPI 应用提供，绑定本机随机空闲端口（不与 `python -m app.main`
等外部实例抢 8801）。

- 源码直跑：双击 启动.cmd 或运行 python desktop.py，永远运行本目录最新代码
- 单实例：窗口已开时再次启动会唤起已有窗口（Windows），不重复起服务
- 窗口关闭即整体退出（内嵌服务器线程随进程结束）

环境变量：WORKSTATION_DEBUG=1 打开 WebView2 开发者工具。
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time

import uvicorn

from app import config
from app.main import app

APP_TITLE = "MinerU 文件工作站"
WINDOW_WIDTH = 1360
WINDOW_HEIGHT = 860
MIN_SIZE = (1000, 660)


def _activate_existing_window() -> bool:
    """Windows：查找已存在的应用窗口并前置；找到返回 True。

    单实例设计：任务队列必须由一个进程串行消费（单租户 GPU），不允许多开。
    非 Windows 平台跳过此检查（可自行处理重复启动）。"""
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, APP_TITLE)
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE：最小化的窗口先还原
    user32.SetForegroundWindow(hwnd)
    return True


def _start_server() -> int:
    """在后台线程启动 uvicorn（端口 0 = 系统分配空闲端口），返回实际端口。"""
    uv_config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="info")
    sock = uv_config.bind_socket()  # 主线程先绑定：失败立刻抛错，不吞异常
    port = sock.getsockname()[1]
    server = uvicorn.Server(uv_config)
    threading.Thread(target=server.run, args=([sock],),
                     name="workstation-http", daemon=True).start()
    deadline = time.time() + 30.0
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("本地服务启动超时（30s）")
    return port


def main() -> int:
    # 单实例：已有窗口直接唤起。短暂等待后再查一次，覆盖"另一实例正在创建窗口"
    # 的启动竞态（首次正常启动只多付 0.8s）。
    if _activate_existing_window():
        print("工作站已在运行，已切换到已有窗口。")
        return 0
    time.sleep(0.8)
    if _activate_existing_window():
        print("工作站已在运行，已切换到已有窗口。")
        return 0

    import webview  # 延迟导入：UI 依赖缺失时只在启动路径报错

    port = _start_server()
    config.ensure_dirs()

    # WebView2 行为：允许浏览器式下载（"下载 .md"按钮）；外链走系统浏览器
    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    print(f"桌面窗口已启动：http://127.0.0.1:{port}/（关闭窗口即退出）")
    webview.create_window(APP_TITLE, f"http://127.0.0.1:{port}/",
                          width=WINDOW_WIDTH, height=WINDOW_HEIGHT,
                          min_size=MIN_SIZE)
    webview.start(gui="edgechromium",
                  debug=os.environ.get("WORKSTATION_DEBUG", "") == "1",
                  private_mode=False,
                  storage_path=str(config.DATA_DIR / "webview"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
