@echo off
chcp 65001 >nul
rem MinerU 文件工作站 启动器（源码直跑：永远运行本目录最新代码，无构建步骤）
rem 双击后本窗口一闪即退（应用转入后台运行），桌面窗口独立出现；
rem 若启动失败会弹出错误提示框，明细见 data\desktop.log。
rem 排障时可改用命令：.venv\Scripts\python.exe desktop.py
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
  echo [错误] 未找到 .venv 环境，请先双击运行 安装.cmd
  pause
  exit /b 1
)

start "" ".venv\Scripts\pythonw.exe" "desktop.py"
exit /b 0
