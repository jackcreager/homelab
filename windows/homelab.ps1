# =============================================================================
# Homelab Smart Home Box — Unified Windows Launcher (Install / Setup / Start / Update)
# =============================================================================
# One script for everything on Windows 10/11 (Desktop OR Headless WSL2 Server).
# Docker Desktop is OPTIONAL (supports Docker Desktop via winget OR headless WSL2 Ubuntu).
#
# Interactive usage (double-click windows\homelab.bat or run with no arguments):
#   - Automatically checks/installs Python 3 & your chosen Docker runtime if missing
#   - First run (no .env): launches the Browser Setup Wizard automatically
#   - Returning user: shows a simple numbered menu (Web UI, Start, Update, Apps, Backup, Stop)
#
# Direct subcommands:
#   .\windows\homelab.ps1 setup    # Launch Browser Setup & Control UI (127.0.0.1:8765)
#   .\windows\homelab.ps1 cli      # Launch Terminal Setup Wizard
#   .\windows\homelab.ps1 start    # Start selected apps & wire reverse proxies
#   .\windows\homelab.ps1 update   # Safe update (backup -> git pull -> pull -> restart -> prune)
#   .\windows\homelab.ps1 apps     # Pick/toggle any of the 24 bespoke apps
#   .\windows\homelab.ps1 backup   # Create backup snapshot in .\backups\
#   .\windows\homelab.ps1 stop     # Stop all running containers
#   .\windows\homelab.ps1 status   # Show running containers & live URLs
#   .\windows\homelab.ps1 install  # Check/install Python 3 & Docker runtime only
# =============================================================================

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$StackDir = Split-Path -Parent $ScriptDir
Set-Location $StackDir

$Action = ""
$ExtraArgs = @()
$RuntimePref = "auto"   # auto | engine | desktop
$HeadlessMode = ($null -ne $env:SSH_CONNECTION) -or ($null -ne $env:SSH_TTY)

function Show-Usage {
    Write-Host @"
Usage: .\windows\homelab.ps1 [command] [options]

Commands (omit for smart auto-setup / interactive menu):
  setup | web    Launch Browser Setup & Control UI (http://127.0.0.1:8765)
  cli            Launch Terminal Setup Wizard
  start          Start selected apps & wire Nginx Proxy Manager
  update         Safe 1-step update (backup -> git pull -> pull -> restart -> prune)
  apps           Add / remove any of the 24 bespoke apps
  backup         Create a backup snapshot in .\backups\
  stop | down    Stop all running containers
  status         Show running containers & live URLs
  install        Check/install Python 3 & Docker runtime only

Options:
  --headless     Use headless Docker Engine inside WSL2 Ubuntu (no Docker Desktop)
  --desktop      Prefer Docker Desktop GUI app
  --no-backup    Skip pre-update backup when running `update`
  --no-repo      Skip `git pull` when running `update`
"@
}

foreach ($arg in $args) {
    switch ($arg) {
        { $_ -in @("setup","web","cli","start","update","apps","backup","stop","down","status","install") } {
            if (-not $Action) { $Action = $_ } else { $ExtraArgs += $_ }
        }
        { $_ -in @("--headless","--engine","--wsl","--no-desktop") } {
            $RuntimePref = "engine"
            $HeadlessMode = $true
        }
        "--desktop" { $RuntimePref = "desktop" }
        { $_ -in @("-h","--help","help") } {
            Show-Usage
            exit 0
        }
        default { $ExtraArgs += $arg }
    }
}

function Refresh-SessionPath {
    $machinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $extra = @(
        "C:\Program Files\Docker\Docker\resources\bin",
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\Scripts"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\Scripts")
    ) | Where-Object { Test-Path $_ }
    $env:Path = ($machinePath, $userPath, ($extra -join ";")) -join ";"
}

function Find-RealPython {
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $exe = (& $pyLauncher.Source -3 -c "import sys; assert sys.version_info >= (3, 9); print(sys.executable)" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path $exe.Trim())) { return $exe.Trim() }
        } catch {}
    }

    foreach ($name in @("python", "python3")) {
        $cmds = Get-Command $name -All -ErrorAction SilentlyContinue
        foreach ($cmd in $cmds) {
            if ($cmd.Source -like "*\Microsoft\WindowsApps\*") { continue }
            try {
                & $cmd.Source -c "import sys; assert sys.version_info >= (3, 9)" 2>$null | Out-Null
                if ($LASTEXITCODE -eq 0) { return $cmd.Source }
            } catch {}
        }
    }

    foreach ($pattern in @((Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe"), "C:\Program Files\Python3*\python.exe")) {
        $matches = Get-Item $pattern -ErrorAction SilentlyContinue | Sort-Object FullName -Descending
        foreach ($m in $matches) {
            try {
                & $m.FullName -c "import sys; assert sys.version_info >= (3, 9)" 2>$null | Out-Null
                if ($LASTEXITCODE -eq 0) { return $m.FullName }
            } catch {}
        }
    }
    return $null
}

function Has-Winget {
    return $null -ne (Get-Command winget -ErrorAction SilentlyContinue)
}

function Run-HeadlessWslDocker {
    $wslCmd = Get-Command wsl -ErrorAction SilentlyContinue
    if (-not $wslCmd) {
        Write-Host "ERROR: WSL2 is not available on this Windows version." -ForegroundColor Red
        return $false
    }

    $distros = @()
    try {
        $raw = & wsl -l -q 2>$null
        if ($LASTEXITCODE -eq 0 -and $raw) {
            $distros = $raw | ForEach-Object { ($_ -replace "`0", "").Trim() } | Where-Object { $_ -and $_ -notlike "docker-desktop*" }
        }
    } catch {}

    if ($distros.Count -eq 0) {
        Write-Host "==> No Linux WSL2 distro installed yet. Installing Ubuntu via WSL2 (approve UAC if prompted)..." -ForegroundColor Yellow
        wsl --install -d Ubuntu
        Write-Host "    Finish the Ubuntu WSL2 setup (reboot if asked), then re-run .\windows\homelab.ps1 --headless!" -ForegroundColor Yellow
        return $true
    }

    $targetDistro = $distros[0]
    Write-Host "==> Delegating to headless Docker Engine inside WSL2 '$targetDistro' (NO Docker Desktop needed)..." -ForegroundColor Green
    $escapedPath = $StackDir -replace "\\", "/"
    $wslStackDir = (& wsl -d $targetDistro wslpath -u "$escapedPath" 2>$null).Trim()
    if (-not $wslStackDir) {
        Write-Host "ERROR: Could not map '$StackDir' into WSL2." -ForegroundColor Red
        return $false
    }

    $cmdArgs = @()
    if ($Action) { $cmdArgs += $Action }
    $cmdArgs += "--headless"
    $cmdArgs += $ExtraArgs
    $argStr = $cmdArgs -join " "
    & wsl -d $targetDistro bash -lc "cd '$wslStackDir' && bash ./linux/homelab.sh $argStr"
    exit $LASTEXITCODE
}

$script:PythonExe = $null
function Ensure-Prereqs {
    Refresh-SessionPath

    # 1. Docker runtime (Docker Desktop is OPTIONAL!)
    $dockerDesktopExe = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    $dockerCli = Get-Command docker -ErrorAction SilentlyContinue
    $daemonReady = $false
    if ($dockerCli) {
        try { docker info 2>$null | Out-Null; if ($LASTEXITCODE -eq 0) { $daemonReady = $true } } catch {}
    }

    $justInstalledDocker = $false
    if (-not $daemonReady -and -not $dockerCli -and -not (Test-Path $dockerDesktopExe)) {
        Write-Host "==> No Windows Docker runtime found yet." -ForegroundColor Yellow
        $choice = ""
        if ($RuntimePref -eq "engine") { $choice = "2" }
        elseif ($RuntimePref -eq "desktop") { $choice = "1" }
        else {
            $def = if ($HeadlessMode) { "2" } else { "1" }
            Write-Host "    Choose how to run Docker on Windows (Docker Desktop is optional!):"
            Write-Host "      1) Docker Desktop (GUI app via winget — easiest on Windows Desktop)"
            Write-Host "      2) Headless Docker Engine inside WSL2 Ubuntu (NO Docker Desktop GUI/license)"
            Write-Host "      3) Skip Docker install for now (configure .env only / bring your own runtime)"
            $choice = Read-Host "    Select [1/2/3] (default: $def)"
            if (-not $choice) { $choice = $def }
        }

        if ($choice -eq "2") {
            if (Run-HeadlessWslDocker) { exit 0 }
        } elseif ($choice -eq "1") {
            if (Has-Winget) {
                Write-Host "==> Installing Docker Desktop via winget (approve UAC if prompted)..."
                winget install --id Docker.DockerDesktop -e --source winget --accept-package-agreements --accept-source-agreements
                Refresh-SessionPath
                $dockerCli = Get-Command docker -ErrorAction SilentlyContinue
                $justInstalledDocker = $true
            }
            if (-not $dockerCli -and -not (Test-Path $dockerDesktopExe)) {
                Write-Host "    Download Docker Desktop from: https://www.docker.com/products/docker-desktop/" -ForegroundColor Yellow
                if (-not $HeadlessMode) { Start-Process "https://www.docker.com/products/docker-desktop/" }
            }
        } else {
            Write-Host "    Skipping Docker install — continuing with Python check." -ForegroundColor Yellow
        }
    }

    # 2. Python 3.9+
    $script:PythonExe = Find-RealPython
    if (-not $script:PythonExe) {
        Write-Host "==> Python 3.9+ not found." -ForegroundColor Yellow
        if (Has-Winget) {
            Write-Host "==> Installing Python 3.12 via winget..."
            winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements
            Refresh-SessionPath
            $script:PythonExe = Find-RealPython
        }
        if (-not $script:PythonExe) {
            Write-Host "ERROR: Python 3 is required. Download from https://www.python.org/downloads/windows/ (check 'Add python.exe to PATH')." -ForegroundColor Red
            if (-not $HeadlessMode) { Start-Process "https://www.python.org/downloads/windows/" }
            exit 1
        }
    }

    # 3. Start Docker Desktop if installed & stopped
    if (-not $daemonReady -and (Test-Path $dockerDesktopExe) -and -not $HeadlessMode) {
        Write-Host "==> Starting Docker Desktop... (click Accept/Finish if a first-run window appears)" -ForegroundColor Yellow
        Start-Process $dockerDesktopExe
        $waited = 0
        while ($waited -lt 120) {
            Start-Sleep -Seconds 3
            $waited += 3
            Refresh-SessionPath
            try { docker info 2>$null | Out-Null; if ($LASTEXITCODE -eq 0) { $daemonReady = $true; break } } catch {}
            Write-Host -NoNewline "."
        }
        Write-Host ""
        if ($daemonReady) {
            Write-Host "    [ok] Docker Desktop is running and ready!" -ForegroundColor Green
        } elseif ($justInstalledDocker) {
            Write-Host "    [warn] Docker Desktop may need a Windows reboot to finish WSL2 setup. You can still configure .env now." -ForegroundColor Yellow
        }
    }
}

function Is-Configured {
    $envPath = Join-Path $StackDir ".env"
    return (Test-Path $envPath) -and (Select-String -Path $envPath -Pattern '^COMPOSE_PROFILES=.+' -Quiet)
}

function Invoke-Action([string]$Act) {
    $setupPy = Join-Path $StackDir "setup.py"
    switch ($Act) {
        "install" {
            Write-Host "==> [ok] Python 3 ($($script:PythonExe)) and Docker checks complete." -ForegroundColor Green
        }
        { $_ -in @("setup","web") } {
            $wArgs = @("--web")
            if ($HeadlessMode) {
                $wArgs += "--no-browser"
                Write-Host "==> Headless SSH detected: open http://127.0.0.1:8765 via SSH tunnel." -ForegroundColor Yellow
            }
            $wArgs += $ExtraArgs
            & $script:PythonExe $setupPy @wArgs
            exit $LASTEXITCODE
        }
        "cli" {
            & $script:PythonExe $setupPy @ExtraArgs
            exit $LASTEXITCODE
        }
        "start" {
            if (-not (Is-Configured)) {
                Write-Host "==> No bespoke app selection found in .env yet — launching setup..."
                Invoke-Action "web"
                return
            }
            Write-Host "==> Starting selected Smart Home Box containers..."
            docker compose up -d --remove-orphans
            Write-Host ""
            & $script:PythonExe $setupPy --connect-only
            exit $LASTEXITCODE
        }
        "update" {
            $uArgs = @("--update") + $ExtraArgs
            & $script:PythonExe $setupPy @uArgs
            exit $LASTEXITCODE
        }
        "apps" {
            & $script:PythonExe $setupPy --apps
            exit $LASTEXITCODE
        }
        "backup" {
            & $script:PythonExe $setupPy --backup
            exit $LASTEXITCODE
        }
        { $_ -in @("stop","down") } {
            Write-Host "==> Stopping all Smart Home Box containers..."
            docker compose down
            Write-Host "==> All containers stopped." -ForegroundColor Green
        }
        "status" {
            docker compose ps
            Write-Host ""
            & $script:PythonExe $setupPy --connect-only
            exit $LASTEXITCODE
        }
    }
}

Ensure-Prereqs

if ($Action) {
    Invoke-Action $Action
    exit 0
}

# First-run experience: jump straight into Browser Setup UI automatically
if (-not (Is-Configured)) {
    Write-Host "==> First-time setup detected — launching Browser Setup Wizard..." -ForegroundColor Cyan
    Invoke-Action "web"
    exit 0
}

# Returning user: friendly numbered menu
Write-Host "=============================================================================" -ForegroundColor Cyan
Write-Host "  Homelab Smart Home Box — Windows Control Menu"
Write-Host "=============================================================================" -ForegroundColor Cyan
Write-Host "  1) Open Browser Setup & Control UI  (apps, login mode, update, backup)"
Write-Host "  2) Start / Restart My Apps          (docker compose up + wire proxies)"
Write-Host "  3) Update All Apps Safely           (backup -> git pull -> pull -> restart -> prune)"
Write-Host "  4) Add / Remove Apps                (bespoke 24-app manager)"
Write-Host "  5) Create a Safety Backup           (.\backups\ snapshot)"
Write-Host "  6) Run Terminal Setup Wizard        (reconfigure .env in terminal)"
Write-Host "  7) Stop All Apps                    (docker compose down)"
Write-Host "  8) Show Status & Live URLs          (docker compose ps + summary)"
Write-Host "  0) Exit"
Write-Host ""
$pick = Read-Host "Select an option [1-8, 0 to exit] (default: 1)"
if (-not $pick) { $pick = "1" }

switch ($pick) {
    "1" { Invoke-Action "web" }
    "2" { Invoke-Action "start" }
    "3" { Invoke-Action "update" }
    "4" { Invoke-Action "apps" }
    "5" { Invoke-Action "backup" }
    "6" { Invoke-Action "cli" }
    "7" { Invoke-Action "stop" }
    "8" { Invoke-Action "status" }
    "0" { Write-Host "Bye!" }
    default { Write-Host "Unrecognized choice: $pick" -ForegroundColor Red; exit 1 }
}
