"""MinerU 文件工作站 —— 桌面窗口版（pywebview + 系统 WebView2）。

桌面壳只负责窗口、单实例与进程生命周期，不复制任何业务逻辑（业务在 app/）。
架构范式对齐作者「朝夕」「QuizForge」两个桌面项目。

- 源码直跑：双击 启动.cmd 或运行 python desktop.py，永远运行本目录最新代码
- 单实例：具名互斥体拦双开；已有窗口时尝试提到前台，提不到则弹窗告知
- 固定端口 8802：WebView 的 localStorage 按来源隔离，端口固定前端偏好才稳定；
  与服务模式（默认 8801）互不干扰。WORKSTATION_DESKTOP_PORT 可覆盖
- 出错可见：日志落盘 data/desktop.log，无控制台时弹 MessageBox 提示
  （否则 pythonw 下启动失败就是"窗口闪一下就没了"，无从排查）

环境变量：
  WORKSTATION_DEBUG=1       打开 WebView2 开发者工具
  WORKSTATION_DESKTOP_PORT  桌面窗口端口（默认 8802）
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent

APP_TITLE = "MinerU 文件工作站"
HOST = "127.0.0.1"
DEFAULT_PORT = 8802
WINDOW_WIDTH = 1360
WINDOW_HEIGHT = 860
MIN_SIZE = (640, 480)  # 保持远小于初始尺寸：高 DPI 下取值太近会把窗口顶小
WINDOW_BG = "#f5f5f5"  # 与页面亮色 --bg 一致，压掉 WebView 首帧白闪
ICON_PATH = ROOT / "assets" / "workstation.ico"  # tools/make-icon.py 生成

# 单实例互斥体句柄必须活到进程结束，被回收就等于放开了锁
_instance_guard: object = None

logger = logging.getLogger("workstation.desktop")


def _data_dir() -> Path:
    """与 app/config.py 的 DATA_DIR 同一解析规则（此处不依赖 import 顺序）。"""
    env = os.environ.get("WORKSTATION_DATA_DIR", "").strip()
    return Path(env).resolve() if env else ROOT / "data"


def _redirect_stdio() -> None:
    """pythonw.exe 没有控制台，sys.stdout / sys.stderr 是 None。

    此时任何一句 print 都会以 AttributeError 崩掉，而崩在一个没有控制台的
    进程里，用户只会看到「窗口闪一下就没了」。先把两个流兜到文件里。
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        d = _data_dir()
        d.mkdir(parents=True, exist_ok=True)
        stream = open(d / "desktop.out.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def _setup_logging() -> None:
    """日志写 data/desktop.log；写不进去也不能让程序起不来。"""
    try:
        d = _data_dir()
        d.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(d / "desktop.log", maxBytes=512 * 1024,
                                      backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.addHandler(handler)
    except OSError:
        pass


def _alert(message: str) -> None:
    """桌面上没有终端时，出错只能靠弹窗告诉用户（明细同时已落日志）。"""
    try:
        ctypes.windll.user32.MessageBoxW(None, message, APP_TITLE, 0x10)  # MB_ICONERROR
    except Exception:
        pass


def _acquire_single_instance() -> bool:
    """Windows 具名互斥体拦双开（任务队列只允许一个进程串行消费）。

    锁本身拿不到时放行，不因为拦不住就不让人用。
    """
    global _instance_guard
    if os.name != "nt":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, "Local\\MinerUWorkstation.SingleInstance")
        if not handle:
            return True
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        _instance_guard = handle
        return True
    except Exception:
        return True


def _focus_existing_window() -> bool:
    """把已在运行的窗口提到前台（最小化的先还原）。

    提不到（窗口不可见、前台锁拒绝等）返回 False，由调用方退到弹窗提示，
    绝不静默退出——用户双击第二次，要么窗口跳出来，要么有明确交代。

    实测坑：本机 FindWindowW 按标题查不到 pywebview 窗口（返回 0，但
    EnumWindows 能正常枚举到、标题逐字符一致），故改用自行枚举匹配。
    """
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        found: list[int] = []
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _visit(hwnd, _lparam):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value == APP_TITLE:
                found.append(hwnd)
                return False  # 找到即停
            return True

        user32.EnumWindows(enum_proc(_visit), 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _start_server(port: int):
    """后台线程跑 uvicorn；主线程先绑端口，失败立刻抛 OSError。返回 Server。"""
    import uvicorn

    from app.main import app  # 延迟导入：依赖/环境问题走弹窗而不是隐形堆栈

    uv_config = uvicorn.Config(app, host=HOST, port=port, log_level="info",
                               access_log=False)  # 前端轮询频繁，关访问日志降噪
    sock = uv_config.bind_socket()
    server = uvicorn.Server(uv_config)
    threading.Thread(target=server.run, args=([sock],),
                     name="workstation-http", daemon=True).start()
    deadline = time.time() + 30.0
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("本地服务启动超时（30 秒）")
    return server


def main() -> int:
    # 先兜 stdio 再配日志：logging 的兜底处理器也写 stderr，顺序反了会在
    # pythonw 下撞上同一个 None。
    _redirect_stdio()
    _setup_logging()
    logger.info("桌面版启动，源码目录 %s", ROOT)

    if not _acquire_single_instance():
        if _focus_existing_window():
            logger.info("已有实例在运行，已把它的窗口提到前台")
        else:
            _alert("工作站已经开着一个窗口了。\n\n请到任务栏里找它；要重开就先关掉旧窗口。")
        return 0

    port = DEFAULT_PORT
    raw_port = os.environ.get("WORKSTATION_DESKTOP_PORT", "").strip()
    if raw_port:
        try:
            port = int(raw_port)
        except ValueError:
            _alert(f"WORKSTATION_DESKTOP_PORT 不是合法端口号：{raw_port!r}")
            return 1

    # 让 app/config.py 读到桌面端口：页面状态栏、启动日志与实际监听保持一致
    os.environ["WORKSTATION_PORT"] = str(port)

    try:
        import webview
    except ImportError:
        _alert("缺少桌面窗口依赖 pywebview。\n\n请先双击运行 安装.cmd。")
        return 1

    try:
        server = _start_server(port)
    except OSError:
        logger.exception("绑定 %s:%d 失败", HOST, port)
        _alert(f"启动失败：端口 {port} 被占用。\n\n"
               f"请先关闭占用该端口的程序，或设环境变量 WORKSTATION_DESKTOP_PORT 换端口。")
        return 1

    base_url = f"http://{HOST}:{port}/"
    logger.info("本地服务已就绪：%s", base_url)

    # WebView2 行为：允许浏览器式下载（"下载 .md"按钮）；外链走系统浏览器
    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    webview.create_window(APP_TITLE, base_url,
                          width=WINDOW_WIDTH, height=WINDOW_HEIGHT,
                          min_size=MIN_SIZE, background_color=WINDOW_BG,
                          text_select=True)
    try:
        webview.start(gui="edgechromium",
                      debug=os.environ.get("WORKSTATION_DEBUG", "") == "1",
                      private_mode=False,
                      storage_path=str(_data_dir() / "webview"),
                      icon=str(ICON_PATH) if ICON_PATH.is_file() else None)
    finally:
        logger.info("窗口已关闭，正在停止本地服务")
        server.should_exit = True
        for t in threading.enumerate():
            if t.name == "workstation-http":
                t.join(timeout=3)
    return 0


def _main_guarded() -> int:
    try:
        return main()
    except Exception:
        detail = traceback.format_exc()
        logger.exception("桌面版异常退出")
        last_line = detail.strip().splitlines()[-1]
        _alert(f"工作站启动时出错：\n{last_line}\n\n完整日志：{_data_dir() / 'desktop.log'}")
        return 1


if __name__ == "__main__":
    raise SystemExit(_main_guarded())
