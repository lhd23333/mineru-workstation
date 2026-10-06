@echo off
chcp 65001 >nul
rem MinerU 文件工作站 启动器（源码直跑：永远运行本目录最新代码，无构建步骤）
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [错误] 未找到 .venv 环境，请先双击运行 安装.cmd
  pause
  exit /b 1
)
echo.
echo  MinerU 文件工作站正在启动桌面窗口...
echo  （本窗口保留启动日志；关闭应用窗口即退出）
echo.
".venv\Scripts\python.exe" desktop.py
if errorlevel 1 (
  echo.
  echo [已退出] 上方如有错误信息，请截图反馈。
  pause
)
