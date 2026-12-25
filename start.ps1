# English Coach 启动脚本：uvicorn backend.main:app --reload --port 8000
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

if (Test-Path -LiteralPath ".venv\Scripts\python.exe") {
    Write-Host "使用项目虚拟环境启动，服务地址 http://localhost:8000"
    & ".venv\Scripts\python.exe" -m uvicorn backend.main:app --reload --port 8000
} else {
    Write-Host "未找到 .venv，使用系统 python，服务地址 http://localhost:8000"
    python -m uvicorn backend.main:app --reload --port 8000
}
