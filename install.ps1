# =============================================================================
# Homelab Smart Home Box — Universal Windows Prerequisite Installer & Launcher
# =============================================================================
# Works on Windows 10/11 desktop OR headless/SSH servers — Docker Desktop is OPTIONAL!
#   1. Checks for a real Python 3.9+ (ignoring Windows' fake Store alias stub)
#      and installs Python 3.12 via winget if missing
#   2. Detects an existing Docker runtime, OR lets you choose:
#        1) Docker Desktop (GUI app via winget — easiest on Windows Desktop)
#        2) Headless Docker Engine inside WSL2 (NO Docker Desktop GUI/license)
#        3) Skip Docker install (configure .env only / bring your own runtime)
#   3. Starts Docker and launches the Setup Wizard (`setup.py --web` by default)
#
# Usage:
#   Double-click install.bat, OR run in PowerShell:
#     .\install.ps1              # Interactive prereq check & Browser Setup UI
#     .\install.ps1 --cli        # Launch Terminal Setup Wizard instead
#     .\install.ps1 --headless   # Prefer headless WSL2 Docker Engine (no Desktop/browser)
#     .\install.ps1 --desktop    # Prefer Docker Desktop GUI
#     .\install.ps1 --apps       # Jump straight into the Bespoke App Manager
# =============================================================================

$ErrorActionPreference = "Stop"
$StackDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $StackDir

$WizardArgs = @("--web")
$RuntimePref = "auto"   # auto | engine | desktop
$HeadlessMode = ($null -ne $env:SSH_CONNECTION) -or ($null -ne $env:SSH_TTY)

foreach ($arg in $args) {
    switch ($arg) {
        "--cli"            { $WizardArgs = @() }
        "--terminal"       { $WizardArgs = @() }
        "--web"            { $WizardArgs = @("--web") }
        "--headless"       { $RuntimePref = "engine"; $HeadlessMode = $true }
        "--engine"         { $RuntimePref = "engine"; $HeadlessMode = $true }
        "--wsl"            { $RuntimePref = "engine"; $HeadlessMode = $true }
        "--no-desktop"     { $RuntimePref = "engine"; $HeadlessMode = $true }
        "--desktop"        { $RuntimePref = "desktop" }
        "--apps"           { $WizardArgs = @("--apps") }
        "--configure-only" { $WizardArgs = @("--configure-only") }
        "--connect-only"   { $WizardArgs = @("--connect-only") }
        "--backup"         { $WizardArgs = @("--backup") }
        "-h" {
            Write-Host "Usage: .\install.ps1 [--web | --cli | --apps | --headless | --engine | --desktop]"
            exit 0
        }
        "--help" {
            Write-Host "Usage: .\install.ps1 [--web | --cli | --apps | --headless | --engine | --desktop]"
            exit 0
        }
        default { $WizardArgs += $arg }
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
            if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path $exe.Trim())) {
                return $exe.Trim()
            }
        } catch {}
    }

    foreach ($name in @("python", "python3")) {
        $cmds = Get-Command $name -All -ErrorAction SilentlyContinue
        foreach ($cmd in $cmds) {
            if ($cmd.Source -like "*\Microsoft\WindowsApps\*") { continue }
            try {
                & $cmd.Source -c "import sys; assert sys.version_info >= (3, 9)" 2>$null | Out-Null
                if ($LASTEXITCODE -eq 0) {
                    return $cmd.Source
                }
            } catch {}
        }
    }

    $globPaths = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe"),
        "C:\Program Files\Python3*\python.exe"
    )
    foreach ($pattern in $globPaths) {
        $matches = Get-Item $pattern -ErrorAction SilentlyContinue | Sort-Object FullName -Descending
        foreach ($m in $matches) {
            try {
                & $m.FullName -c "import sys; assert sys.version_info >= (3, 9)" 2>$null | Out-Null
                if ($LASTEXITCODE -eq 0) {
                    return $m.FullName
                }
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
        Write-Host ""
        Write-Host "    WSL2 Ubuntu setup initiated. If Windows asks to reboot or create a Linux username," -ForegroundColor Yellow
        Write-Host "    finish that step and re-run .\install.ps1 --headless!" -ForegroundColor Yellow
        return $true
    }

    $targetDistro = $distros[0]
    Write-Host "==> Using headless Docker Engine inside WSL2 distro '$targetDistro' (NO Docker Desktop needed)..." -ForegroundColor Green
    $escapedPath = $StackDir -replace "\\", "/"
    $wslStackDir = (& wsl -d $targetDistro wslpath -u "$escapedPath" 2>$null).Trim()
    if (-not $wslStackDir) {
        Write-Host "ERROR: Could not map '$StackDir' into WSL2." -ForegroundColor Red
        return $false
    }

    $flagStr = if ($WizardArgs.Count -gt 0) { $WizardArgs -join " " } else { "--cli" }
    & wsl -d $targetDistro bash -lc "cd '$wslStackDir' && bash ./install.sh --headless $flagStr"
    exit $LASTEXITCODE
}

Write-Host "=============================================================================" -ForegroundColor Cyan
Write-Host "  Homelab Smart Home Box — Universal Windows Prerequisite Installer"
Write-Host "=============================================================================" -ForegroundColor Cyan

Refresh-SessionPath

# -----------------------------------------------------------------------------
# 1. Check / Install Docker Runtime (Docker Desktop is OPTIONAL!)
# -----------------------------------------------------------------------------
Write-Host "`n==> [1/3] Checking Docker runtime..."
$DockerDesktopExe = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
$DockerCli = Get-Command docker -ErrorAction SilentlyContinue
$DaemonReady = $false
if ($DockerCli) {
    try {
        docker info 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { $DaemonReady = $true }
    } catch {}
}

$JustInstalledDocker = $false
if ($DaemonReady) {
    Write-Host "    [ok] Docker runtime is already installed and running." -ForegroundColor Green
} elseif ($DockerCli -or (Test-Path $DockerDesktopExe)) {
    Write-Host "    [ok] Docker is installed (will check/start daemon in Step 3)." -ForegroundColor Green
} else {
    Write-Host "    No Windows Docker runtime found yet." -ForegroundColor Yellow
    $choice = ""
    if ($RuntimePref -eq "engine") {
        $choice = "2"
    } elseif ($RuntimePref -eq "desktop") {
        $choice = "1"
    } else {
        $defaultChoice = if ($HeadlessMode) { "2" } else { "1" }
        Write-Host ""
        Write-Host "    Choose how to run Docker on Windows (Docker Desktop is optional!):"
        Write-Host "      1) Docker Desktop (GUI app via winget — easiest on Windows Desktop)"
        Write-Host "      2) Headless Docker Engine inside WSL2 Ubuntu (NO Docker Desktop GUI/license)"
        Write-Host "      3) Skip Docker install for now (configure .env only / bring your own runtime)"
        $choice = Read-Host "    Select [1/2/3] (default: $defaultChoice)"
        if (-not $choice) { $choice = $defaultChoice }
    }

    if ($choice -eq "2") {
        if (Run-HeadlessWslDocker) { exit 0 }
    } elseif ($choice -eq "1") {
        if (Has-Winget) {
            Write-Host "==> Installing Docker Desktop via winget (approve the Windows UAC prompt if shown)..."
            winget install --id Docker.DockerDesktop -e --source winget --accept-package-agreements --accept-source-agreements
            Refresh-SessionPath
            $DockerCli = Get-Command docker -ErrorAction SilentlyContinue
            $JustInstalledDocker = $true
        }
        if (-not $DockerCli -and -not (Test-Path $DockerDesktopExe)) {
            Write-Host "    Download Docker Desktop from: https://www.docker.com/products/docker-desktop/" -ForegroundColor Yellow
            if (-not $HeadlessMode) { Start-Process "https://www.docker.com/products/docker-desktop/" }
        }
    } else {
        Write-Host "    Skipping Docker installation — continuing to Python check & .env setup." -ForegroundColor Yellow
    }
}

# -----------------------------------------------------------------------------
# 2. Check / Install Python 3.9+
# -----------------------------------------------------------------------------
Write-Host "`n==> [2/3] Checking Python 3..."
$PythonExe = Find-RealPython
if ($PythonExe) {
    $pyVer = & $PythonExe --version 2>&1
    Write-Host "    [ok] Found $pyVer ($PythonExe)" -ForegroundColor Green
} else {
    Write-Host "    Python 3.9+ not found." -ForegroundColor Yellow
    if (Has-Winget) {
        Write-Host "==> Installing Python 3.12 via Windows Package Manager (winget)..."
        winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements
        Refresh-SessionPath
        $PythonExe = Find-RealPython
    }
    if (-not $PythonExe) {
        Write-Host ""
        Write-Host "ERROR: Python 3 is required to run the setup wizard." -ForegroundColor Red
        Write-Host "       Download from: https://www.python.org/downloads/windows/"
        Write-Host "       IMPORTANT: Check 'Add python.exe to PATH' during install, then re-run install.bat!" -ForegroundColor Yellow
        if (-not $HeadlessMode) { Start-Process "https://www.python.org/downloads/windows/" }
        exit 1
    }
    $pyVer = & $PythonExe --version 2>&1
    Write-Host "    [ok] Installed $pyVer ($PythonExe)" -ForegroundColor Green
}

# -----------------------------------------------------------------------------
# 3. Start Docker Desktop if Installed & Not Yet Running
# -----------------------------------------------------------------------------
Write-Host "`n==> [3/3] Checking Docker Engine daemon..."
if (-not $DaemonReady -and $DockerCli) {
    try {
        docker info 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { $DaemonReady = $true }
    } catch {}
}

if ($DaemonReady) {
    Write-Host "    [ok] Docker daemon is running." -ForegroundColor Green
} elseif ((Test-Path $DockerDesktopExe) -and -not $HeadlessMode) {
    Write-Host "    Starting Docker Desktop... (if a first-run window opens, click Accept / Finish)" -ForegroundColor Yellow
    Start-Process $DockerDesktopExe
    $waited = 0
    $maxWait = 120
    while ($waited -lt $maxWait) {
        Start-Sleep -Seconds 3
        $waited += 3
        Refresh-SessionPath
        try {
            docker info 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) {
                $DaemonReady = $true
                break
            }
        } catch {}
        Write-Host -NoNewline "."
    }
    Write-Host ""
    if ($DaemonReady) {
        Write-Host "    [ok] Docker Desktop is running and ready!" -ForegroundColor Green
    } else {
        Write-Host "    [warn] Docker Desktop is still starting (or needs a reboot to finish WSL2 setup)." -ForegroundColor Yellow
        if ($JustInstalledDocker) {
            Write-Host "           Reboot if Windows asks, then re-run install.bat. You can still configure .env now!" -ForegroundColor Yellow
        }
    }
} else {
    Write-Host "    [info] No local Docker daemon active yet — you can still configure your bespoke .env now." -ForegroundColor Yellow
}

# -----------------------------------------------------------------------------
# 4. Kick off Setup Wizard
# -----------------------------------------------------------------------------
if ($HeadlessMode -and $WizardArgs.Count -gt 0 -and $WizardArgs[0] -eq "--web") {
    $WizardArgs += "--no-browser"
    Write-Host "==> Headless SSH detected: open http://127.0.0.1:8765 via SSH tunnel." -ForegroundColor Yellow
}

Write-Host "`n==> Launching Smart Home Box Setup Wizard..." -ForegroundColor Cyan
& $PythonExe (Join-Path $StackDir "setup.py") @WizardArgs
exit $LASTEXITCODE
