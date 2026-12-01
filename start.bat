@echo off
chcp 65001 >nul
title money-trace-ai
cd /d "%~dp0"

REM 1. 找 Python：优先仓库内 .venv，其次共享 venv，最后系统 python
set "PY=python"
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if exist "D:\pycharm\PyCharmMiscProject\project1\.venv\Scripts\python.exe" set "PY=D:\pycharm\PyCharmMiscProject\project1\.venv\Scripts\python.exe"

REM 2. 数据目录和备份目录，不存在就建
if not exist "data" mkdir "data"
if not exist "data\backup" mkdir "data\backup"

REM 3. 启动前先备份一次（SQLite 正确备份方式，不是 copy）
"%PY%" -c "import sqlite3,datetime,pathlib; p=pathlib.Path('data/ledger.db'); p.exists() and (lambda s,d: (s.backup(d), d.close(), s.close()))(sqlite3.connect(str(p)), sqlite3.connect('data/backup/ledger-'+datetime.datetime.now().strftime('%%Y%%m%%d-%%H%%M%%S')+'.db'))"

REM 4. 启动前检查端口；Windows 下 SO_REUSEADDR 会让两个实例静默共存
"%PY%" "%~dp0tools\check_port.py" 8000
if errorlevel 1 (
  echo.
  echo 端口 8000 已被占用，未启动新实例。请关掉旧窗口或改用其他端口。
  pause >nul
  exit /b 1
)

REM 5. 后台等 /api/health 就绪再打开浏览器，最多等 30 秒
start "" "%PY%" "%~dp0tools\wait_health.py" "http://127.0.0.1:8000"

REM 6. 前台启动服务（必须单 worker，AI 模式切换是进程内全局态）；关掉这个窗口就是停服务
"%PY%" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1

echo.
echo 服务已退出，按任意键关闭窗口。
pause >nul
