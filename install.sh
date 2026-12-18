#!/usr/bin/env bash
# =============================================================================
# Homelab Smart Home Box — Universal Prerequisite Installer & Launcher
# =============================================================================
# Works across Linux (headless server/NUC/desktop) and macOS (Mac Mini headless
# or desktop) — Docker Desktop is completely OPTIONAL!
#
#   Linux : Installs headless Docker Engine + Compose v2 (NO Docker Desktop).
#   macOS : Supports existing Docker/Colima/OrbStack/Rancher, or lets you pick:
#             1) Headless Colima + Docker Engine/Compose (no GUI / no Desktop)
#             2) Docker Desktop (GUI app)
#             3) Skip Docker install (configure .env only / bring your own)
#
# Usage:
#   ./install.sh                # Check/install prereqs & open Browser Setup UI
#   ./install.sh --cli          # Same, but run the Terminal Setup Wizard
#   ./install.sh --headless     # Prefer headless Docker engine (no GUI/browser)
#   ./install.sh --engine       # Alias for --headless (Colima on macOS / Engine on Linux)
#   ./install.sh --desktop      # Prefer Docker Desktop on macOS
#   ./install.sh --apps         # Check/install prereqs, then open Bespoke App Manager
# =============================================================================

set -euo pipefail

STACK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${STACK_DIR}"

WIZARD_ARGS=("--web")
RUNTIME_PREF="auto"   # auto | engine | desktop
HEADLESS_MODE=0

# Auto-detect headless SSH sessions
if [[ -n "${SSH_CONNECTION:-}" || -n "${SSH_TTY:-}" ]]; then
  HEADLESS_MODE=1
fi

for arg in "$@"; do
  case "$arg" in
    --cli|--terminal)
      WIZARD_ARGS=()
      ;;
    --web)
      WIZARD_ARGS=("--web")
      ;;
    --headless|--engine|--colima|--no-desktop)
      RUNTIME_PREF="engine"
      HEADLESS_MODE=1
      ;;
    --desktop)
      RUNTIME_PREF="desktop"
      ;;
    --apps|--configure-only|--connect-only|--backup)
      WIZARD_ARGS=("$arg")
      ;;
    -h|--help)
      echo "Usage: ./install.sh [--web | --cli | --apps | --headless | --engine | --desktop]"
      echo "  (default)     Install missing Python/Docker runtime, start it, open Setup UI"
      echo "  --cli         Launch Terminal Setup Wizard instead of Browser UI"
      echo "  --headless    Headless mode: use Docker Engine (Linux) or Colima (macOS), no GUI"
      echo "  --engine      Same as --headless (skip Docker Desktop)"
      echo "  --desktop     Prefer Docker Desktop GUI on macOS"
      echo "  --apps        Jump straight into the Bespoke App Manager"
      exit 0
      ;;
    *)
      WIZARD_ARGS+=("$arg")
      ;;
  esac
done

OS="$(uname -s)"
ARCH="$(uname -m)"

echo "============================================================================="
echo "  Homelab Smart Home Box — Universal Prerequisite Installer"
echo "  OS: ${OS} (${ARCH}) | Mode: $([[ "${HEADLESS_MODE}" -eq 1 ]] && echo "Headless / Server" || echo "Interactive")"
echo "============================================================================="

# -----------------------------------------------------------------------------
# Linux path: Headless Docker Engine + Compose v2 via bootstrap.sh (no Desktop)
# -----------------------------------------------------------------------------
if [[ "${OS}" == "Linux" ]]; then
  NEED_BOOTSTRAP=0
  if ! command -v python3 >/dev/null 2>&1 || ! command -v docker >/dev/null 2>&1; then
    NEED_BOOTSTRAP=1
  elif ! docker compose version >/dev/null 2>&1; then
    NEED_BOOTSTRAP=1
  fi

  if [[ "${NEED_BOOTSTRAP}" -eq 1 ]]; then
    echo "==> Missing Python 3 or Docker Engine + Compose v2 — running headless bootstrap.sh..."
    bash "${STACK_DIR}/bootstrap.sh"
  else
    echo "==> [ok] Python 3 and Docker Engine + Compose v2 are already installed."
  fi

  if ! docker info >/dev/null 2>&1; then
    if command -v systemctl >/dev/null 2>&1; then
      echo "==> Starting Docker Engine service..."
      sudo systemctl start docker >/dev/null 2>&1 || true
    fi
  fi

  # Avoid opening a browser on headless Linux / SSH sessions
  if [[ "${#WIZARD_ARGS[@]}" -gt 0 && "${WIZARD_ARGS[0]}" == "--web" ]]; then
    if [[ "${HEADLESS_MODE}" -eq 1 || ( -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ) ]]; then
      WIZARD_ARGS+=("--no-browser")
      echo "==> Headless Linux detected: open http://127.0.0.1:8765 via SSH tunnel:"
      echo "    ssh -L 8765:127.0.0.1:8765 user@<SERVER-IP>"
    fi
  fi

  echo "==> Launching Homelab Setup Wizard..."
  if ! docker info >/dev/null 2>&1 && command -v sg >/dev/null 2>&1 && id -nG "$USER" | grep -qw docker; then
    exec sg docker -c "python3 '${STACK_DIR}/setup.py' ${WIZARD_ARGS[*]:-}"
  else
    exec python3 "${STACK_DIR}/setup.py" "${WIZARD_ARGS[@]}"
  fi
fi

# -----------------------------------------------------------------------------
# macOS path: Python 3 + Optional Headless Colima OR Docker Desktop (or existing)
# -----------------------------------------------------------------------------
if [[ "${OS}" != "Darwin" ]]; then
  echo "Unsupported OS '${OS}'. On Windows, double-click install.bat or run .\\install.ps1." >&2
  exit 1
fi

export PATH="/opt/homebrew/bin:/usr/local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin:/Applications/Docker.app/Contents/Resources/bin:/Applications/OrbStack.app/Contents/MacOS/xbin:${PATH}"

ensure_homebrew() {
  if command -v brew >/dev/null 2>&1; then
    return 0
  fi
  echo ""
  echo "==> Homebrew is needed to install missing tools automatically on macOS."
  read -r -p "    Install Homebrew now? [Y/n]: " reply
  reply="${reply:-Y}"
  if [[ "${reply}" =~ ^[Yy]$ ]]; then
    echo "==> Installing Homebrew (you may be prompted for your Mac password)..."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    export PATH="/opt/homebrew/bin:/usr/local/bin:${PATH}"
    if [[ -x /opt/homebrew/bin/brew ]]; then
      eval "$(/opt/homebrew/bin/brew shellenv)"
    elif [[ -x /usr/local/bin/brew ]]; then
      eval "$(/usr/local/bin/brew shellenv)"
    fi
    return 0
  fi
  return 1
}

find_python3() {
  local cand
  for cand in /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3 "$(command -v python3 2>/dev/null || true)"; do
    if [[ -n "${cand}" && -x "${cand}" ]]; then
      if "${cand}" -c 'import sys; assert sys.version_info >= (3, 9)' >/dev/null 2>&1; then
        echo "${cand}"
        return 0
      fi
    fi
  done
  return 1
}

wire_compose_plugin() {
  # Ensure `docker compose` (v2 plugin) works with Homebrew's `docker` + `docker-compose`
  if docker compose version >/dev/null 2>&1; then
    return 0
  fi
  local dc_bin=""
  if command -v brew >/dev/null 2>&1 && [[ -x "$(brew --prefix)/opt/docker-compose/bin/docker-compose" ]]; then
    dc_bin="$(brew --prefix)/opt/docker-compose/bin/docker-compose"
  elif command -v docker-compose >/dev/null 2>&1; then
    dc_bin="$(command -v docker-compose)"
  fi
  if [[ -n "${dc_bin}" ]]; then
    mkdir -p "${HOME}/.docker/cli-plugins"
    ln -sfn "${dc_bin}" "${HOME}/.docker/cli-plugins/docker-compose"
  fi
}

install_colima_engine() {
  if ! ensure_homebrew; then
    echo "ERROR: Homebrew is required to install Colima automatically." >&2
    return 1
  fi
  echo "==> Installing headless Docker Engine via Colima (docker + docker-compose + colima)..."
  brew install docker docker-compose colima
  wire_compose_plugin
  echo "==> Starting Colima headless Docker runtime..."
  colima start --cpu 4 --memory 4 || colima start
}

# 1. Check / install Python 3.9+
echo "==> [1/3] Checking Python 3..."
PYTHON_BIN="$(find_python3 || true)"
if [[ -n "${PYTHON_BIN}" ]]; then
  echo "    [ok] Found $("${PYTHON_BIN}" --version) (${PYTHON_BIN})"
else
  echo "    Python 3.9+ not found (or only Apple's uninstalled CLT stub is present)."
  if ensure_homebrew; then
    echo "==> Installing Python 3 via Homebrew..."
    brew install python3
    PYTHON_BIN="$(find_python3 || true)"
  fi
  if [[ -z "${PYTHON_BIN}" ]]; then
    echo ""
    echo "ERROR: Python 3 is required to run the setup wizard."
    echo "       Download it from: https://www.python.org/downloads/macos/"
    [[ "${HEADLESS_MODE}" -eq 0 ]] && open "https://www.python.org/downloads/macos/" >/dev/null 2>&1 || true
    exit 1
  fi
  echo "    [ok] Installed $("${PYTHON_BIN}" --version)"
fi

# 2. Check / install Container Runtime (Docker Desktop is OPTIONAL!)
echo "==> [2/3] Checking Docker runtime..."
if docker info >/dev/null 2>&1; then
  echo "    [ok] Docker runtime is already installed and running."
  wire_compose_plugin
elif command -v colima >/dev/null 2>&1 || [[ -d "/Applications/Docker.app" ]] || [[ -d "/Applications/OrbStack.app" ]]; then
  echo "    [ok] Existing container runtime detected (will start in Step 3)."
  wire_compose_plugin
else
  echo "    No Docker runtime found yet."
  CHOICE=""
  if [[ "${RUNTIME_PREF}" == "engine" ]]; then
    CHOICE="1"
  elif [[ "${RUNTIME_PREF}" == "desktop" ]]; then
    CHOICE="2"
  else
    DEFAULT_CHOICE="1"
    [[ "${HEADLESS_MODE}" -eq 0 ]] && DEFAULT_CHOICE="1"
    echo ""
    echo "    Choose how to run Docker on macOS (Docker Desktop is optional!):"
    echo "      1) Headless Docker Engine via Colima (CLI only, lightweight, no GUI/account) [Recommended for servers]"
    echo "      2) Docker Desktop (macOS GUI app with menu-bar dashboard)"
    echo "      3) Skip Docker install for now (configure .env only / use your own runtime)"
    read -r -p "    Select [1/2/3] (default: ${DEFAULT_CHOICE}): " CHOICE
    CHOICE="${CHOICE:-${DEFAULT_CHOICE}}"
  fi

  case "${CHOICE}" in
    1)
      install_colima_engine
      ;;
    2)
      if ensure_homebrew; then
        echo "==> Installing Docker Desktop via Homebrew..."
        brew install --cask docker
        export PATH="/Applications/Docker.app/Contents/Resources/bin:${PATH}"
      else
        DMG_URL="https://desktop.docker.com/mac/main/arm64/Docker.dmg"
        [[ "${ARCH}" != "arm64" ]] && DMG_URL="https://desktop.docker.com/mac/main/amd64/Docker.dmg"
        echo "Download Docker Desktop from: ${DMG_URL}"
        [[ "${HEADLESS_MODE}" -eq 0 ]] && open "${DMG_URL}" >/dev/null 2>&1 || true
      fi
      ;;
    3)
      echo "    Skipping Docker installation — you can still configure your bespoke .env now."
      ;;
    *)
      echo "    Unrecognized choice '${CHOICE}' — skipping Docker installation."
      ;;
  esac
fi

# 3. Start whichever Docker runtime is installed (Colima, OrbStack, or Docker Desktop)
echo "==> [3/3] Checking Docker Engine daemon..."
if docker info >/dev/null 2>&1; then
  echo "    [ok] Docker daemon is running."
elif command -v colima >/dev/null 2>&1; then
  echo "    Starting Colima headless Docker runtime..."
  colima start || true
  wire_compose_plugin
elif [[ -d "/Applications/OrbStack.app" ]]; then
  echo "    Starting OrbStack..."
  open -a OrbStack >/dev/null 2>&1 || true
elif [[ -d "/Applications/Docker.app" ]]; then
  echo "    Starting Docker Desktop... (click Accept/Finish if a first-run window appears)"
  open -a Docker >/dev/null 2>&1 || true
fi

if ! docker info >/dev/null 2>&1 && (command -v colima >/dev/null 2>&1 || [[ -d "/Applications/Docker.app" ]] || [[ -d "/Applications/OrbStack.app" ]]); then
  WAITED=0
  MAX_WAIT=120
  while ! docker info >/dev/null 2>&1; do
    if [[ "${WAITED}" -ge "${MAX_WAIT}" ]]; then
      echo ""
      echo "    [warn] Docker daemon is still starting after ${MAX_WAIT}s. You can still configure your .env now."
      break
    fi
    printf "."
    sleep 2
    WAITED=$((WAITED + 2))
  done
  if docker info >/dev/null 2>&1; then
    echo ""
    echo "    [ok] Docker runtime is ready!"
  fi
fi

# 4. Kick off Setup Wizard
if [[ "${HEADLESS_MODE}" -eq 1 && "${#WIZARD_ARGS[@]}" -gt 0 && "${WIZARD_ARGS[0]}" == "--web" ]]; then
  WIZARD_ARGS+=("--no-browser")
  echo "==> Headless SSH detected: open http://127.0.0.1:8765 via SSH tunnel."
fi

echo ""
echo "==> Launching Smart Home Box Setup Wizard..."
exec "${PYTHON_BIN}" "${STACK_DIR}/setup.py" "${WIZARD_ARGS[@]}"
