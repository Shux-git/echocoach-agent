@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  echo 使用项目虚拟环境启动...
  ".venv\Scripts\python.exe" -m uvicorn backend.main:app --reload --port 8000
) else (
  echo 未找到 .venv，使用系统 python...
  python -m uvicorn backend.main:app --reload --port 8000
)
