@echo off
chcp 65001 >nul
rem MinerU 文件工作站 首次安装：创建独立 venv、装依赖、下载前端资源
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 python，请先安装 Python 3.10+ 并加入 PATH
  pause
  exit /b 1
)
echo [1/3] 创建虚拟环境 .venv ...
python -m venv .venv
if errorlevel 1 ( echo [错误] venv 创建失败 & pause & exit /b 1 )
echo [2/3] 安装 Python 依赖（清华源）...
".venv\Scripts\python.exe" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 ( echo [错误] 依赖安装失败 & pause & exit /b 1 )
echo [3/3] 下载前端资源（marked / KaTeX，需要网络）...
".venv\Scripts\python.exe" tools\fetch_vendor.py
echo.
echo 安装完成。双击 启动.cmd 即可使用（默认 http://127.0.0.1:8801）。
pause
