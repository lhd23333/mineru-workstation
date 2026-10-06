@echo off
chcp 65001 >nul
rem MinerU 文件工作站 首次安装：venv、依赖、前端资源、桌面快捷方式
rem 幂等：重复运行会跳过已存在的 venv，仅更新依赖与资源
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 python，请先安装 Python 3.10+ 并加入 PATH
  pause
  exit /b 1
)

if exist ".venv\Scripts\python.exe" (
  echo [1/4] 虚拟环境 .venv 已存在，跳过创建
) else (
  echo [1/4] 创建虚拟环境 .venv ...
  python -m venv .venv
  if errorlevel 1 ( echo [错误] venv 创建失败 & pause & exit /b 1 )
)

echo [2/4] 安装 Python 依赖（含桌面窗口，清华源）...
".venv\Scripts\python.exe" -m pip install -r requirements-desktop.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 ( echo [错误] 依赖安装失败 & pause & exit /b 1 )

echo [3/4] 下载前端资源（marked / KaTeX，需要网络）...
".venv\Scripts\python.exe" tools\fetch_vendor.py

echo [4/4] 创建桌面快捷方式 ...
powershell -NoProfile -Command "$s = New-Object -ComObject WScript.Shell; $l = $s.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\MinerU 文件工作站.lnk'); $l.TargetPath = '%~dp0启动.cmd'; $l.WorkingDirectory = '%~dp0'; $l.IconLocation = '%~dp0assets\workstation.ico,0'; $l.Description = 'MinerU 文件工作站（源码直跑）'; $l.Save()"

echo.
echo 安装完成。双击桌面「MinerU 文件工作站」或本目录 启动.cmd 即可打开应用窗口。
pause
