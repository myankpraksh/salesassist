# Starts SalesAssist on this computer, then open http://localhost:8000/d/34
# Usage: powershell -ExecutionPolicy Bypass -File scripts\run_local.ps1
# Needs .env (copy .env.example) and: gcloud auth application-default login
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
if (-not (Test-Path .env)) { throw "Copy .env.example to .env and set your project ID." }
uv sync
Write-Host "Open http://localhost:8000/d/34   (Ctrl+C stops the server)"
uv run python -m uvicorn app.fast_api_app:app --host 127.0.0.1 --port 8000
