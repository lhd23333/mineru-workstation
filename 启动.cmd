@echo off
rem MinerU 文件工作站 启动器（source 模式：跑的就是本目录活代码，改 Python 重启生效）
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [错误] 未找到 .venv 环境，请先双击运行 安装.cmd
  pause
  exit /b 1
)
echo.
echo  MinerU 文件工作站正在启动...
echo  浏览器访问  http://127.0.0.1:8801
echo  （关闭本窗口即停止服务）
echo.
".venv\Scripts\python.exe" -m app.main
pause
