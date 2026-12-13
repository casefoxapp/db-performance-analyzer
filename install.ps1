# One-step install / upgrade on Windows (Docker Desktop):  powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Error 'Docker Desktop is not installed. Get it from https://www.docker.com/products/docker-desktop/'
}
docker info *> $null
if ($LASTEXITCODE -ne 0) { Write-Error 'Docker is installed but not running. Start Docker Desktop and try again.' }
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
$port = (Select-String -Path .env -Pattern '^DPA_PORT=(\d+)' | ForEach-Object { $_.Matches[0].Groups[1].Value } | Select-Object -First 1)
if (-not $port) { $port = '9191' }
Write-Host 'Building and starting Database Performance Analyzer...'
docker compose up -d --build dpa
if ($LASTEXITCODE -ne 0) { Write-Error 'docker compose failed. See the output above.' }
Write-Host -NoNewline 'Waiting for the app'
for ($i = 0; $i -lt 60; $i++) {
    try { Invoke-RestMethod "http://localhost:$port/api/health" -TimeoutSec 2 | Out-Null; $ok = $true; break } catch { Write-Host -NoNewline '.'; Start-Sleep 2 }
}
Write-Host ''
if (-not $ok) { Write-Error 'The app did not start. Check: docker compose logs dpa' }
Write-Host "Ready: http://localhost:$port  (the first visitor creates the administrator account)"
Start-Process "http://localhost:$port"
