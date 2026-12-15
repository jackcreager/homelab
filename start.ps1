# One-command launcher for Windows PowerShell:
# Starts all 17 core containers (plus any optional apps enabled in COMPOSE_PROFILES)
# Nginx Proxy Manager wiring + Tailscale/RustDesk status to setup.py.

$ErrorActionPreference = "Stop"
$StackDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $StackDir

Write-Host "==> Pulling/starting Smart Home Box stack..."
docker compose up -d

Write-Host ""
$Py = if (Get-Command python -ErrorAction SilentlyContinue) { "python" } elseif (Get-Command py -ErrorAction SilentlyContinue) { "py" } else { "python3" }
& $Py (Join-Path $StackDir "setup.py") --connect-only
