# Run everything locally without Docker (Windows). API :8000, app :5173.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path backend/.venv)) {
  python -m venv backend/.venv
  backend/.venv/Scripts/python -m pip install -r backend/requirements-dev.txt
}
if (-not (Test-Path frontend/node_modules)) { npm.cmd --prefix frontend ci }
backend/.venv/Scripts/python backend/scripts/dev.py setup
Start-Process powershell -ArgumentList '-NoExit', '-Command', "Set-Location '$PSScriptRoot/backend'; .venv/Scripts/python -m uvicorn app.main:app --port 8000 --reload --reload-dir app"
npm.cmd --prefix frontend run dev
