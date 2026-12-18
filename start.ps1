# Smart Home Box — Launch & Connect Script (Windows PowerShell)
# Auto-delegates to install.ps1 if Python 3 or Docker isn't installed yet!

$ErrorActionPreference = "Stop"
$StackDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $StackDir

$HasDocker = $null -ne (Get-Command docker -ErrorAction SilentlyContinue)
$PyCmd = Get-Command py -ErrorAction SilentlyContinue
if (-not $PyCmd) {
    $PyCmd = Get-Command python -All -ErrorAction SilentlyContinue | Where-Object { $_.Source -notlike "*\Microsoft\WindowsApps\*" } | Select-Object -First 1
}

if (-not $HasDocker -or -not $PyCmd) {
    Write-Host "==> Missing Python 3 or Docker — running automatic prerequisite installer..."
    & (Join-Path $StackDir "install.ps1") @args
    exit $LASTEXITCODE
}

$EnvPath = Join-Path $StackDir ".env"
if (-not (Test-Path $EnvPath) -or -not (Select-String -Path $EnvPath -Pattern '^COMPOSE_PROFILES=.+' -Quiet)) {
    Write-Host "==> No bespoke app selection found in .env yet — launching setup wizard..."
    if ($PyCmd.Name -eq "py.exe") { & $PyCmd.Source -3 (Join-Path $StackDir "setup.py") } else { & $PyCmd.Source (Join-Path $StackDir "setup.py") }
    exit $LASTEXITCODE
}

Write-Host "==> Pulling/starting selected Smart Home Box containers..."
docker compose up -d --remove-orphans

Write-Host ""
if ($PyCmd.Name -eq "py.exe") { & $PyCmd.Source -3 (Join-Path $StackDir "setup.py") --connect-only } else { & $PyCmd.Source (Join-Path $StackDir "setup.py") --connect-only }
