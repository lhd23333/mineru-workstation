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
echo  MinerU 文件工作站正在启动，浏览器稍后自动打开...
echo  服务地址  http://127.0.0.1:8801（关闭本窗口即停止服务）
echo.
".venv\Scripts\python.exe" -m app.main
if errorlevel 1 (
  echo.
  echo [已退出] 上方如有错误信息，请截图反馈。
  pause
)
