# One-command demo: start everything, load the sample day, reconcile it.
#   powershell -ExecutionPolicy Bypass -File scripts\demo.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

Write-Host "Starting Postgres, Redis, API and worker..." -ForegroundColor Cyan
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { throw "docker compose failed. Is Docker Desktop running?" }

Write-Host "Waiting for the API to become healthy..." -ForegroundColor Cyan
$healthy = $false
for ($i = 0; $i -lt 60; $i++) {
    try {
        $h = Invoke-RestMethod -Uri "http://localhost:8000/health" -TimeoutSec 2
        if ($h.status -eq "ok") { $healthy = $true; break }
    } catch { }
    Start-Sleep -Seconds 2
}
if (-not $healthy) { throw "API did not become healthy. Check: docker compose logs api" }

Write-Host "Importing sample data and running reconciliation..." -ForegroundColor Cyan
docker compose exec -T api python -m app.demo
if ($LASTEXITCODE -ne 0) { throw "demo seeding failed" }

Write-Host ""
Write-Host "Done. Start the UI in another window:" -ForegroundColor Green
Write-Host "  cd frontend; npm install; npm run dev"
Write-Host "Then open http://localhost:5173"
