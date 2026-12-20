#!/usr/bin/env bash
# =============================================================================
# Homelab Smart Home Box — Unified macOS Launcher (Install / Setup / Start / Update)
# =============================================================================
# One script for everything on macOS (Desktop OR Headless Mac Mini).
# Docker Desktop is OPTIONAL (supports Colima headless engine, OrbStack, or Desktop).
#
# Interactive usage (double-click macos/homelab.command or run with no arguments):
#   - Automatically checks/installs Python 3 & your chosen Docker runtime if missing
#   - First run (no .env): launches the Browser Setup Wizard automatically
#   - Returning user: shows a simple numbered menu (Web UI, Start, Update, Apps, Backup, Stop)
#
# Direct subcommands:
#   ./macos/homelab.sh setup    # Launch Browser Setup & Control UI (127.0.0.1:8765)
#   ./macos/homelab.sh cli      # Launch Terminal Setup Wizard
#   ./macos/homelab.sh start    # Start selected apps & wire reverse proxies
#   ./macos/homelab.sh update   # Safe update (backup -> git pull -> pull -> restart -> prune)
#   ./macos/homelab.sh apps     # Pick/toggle any of the 24 bespoke apps
#   ./macos/homelab.sh backup   # Create chmod-600 backup snapshot in ./backups/
#   ./macos/homelab.sh stop     # Stop all running containers
#   ./macos/homelab.sh status   # Show running containers & live URLs
#   ./macos/homelab.sh install  # Check/install Python 3 & Docker runtime only
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STACK_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${STACK_DIR}"

ACTION=""
EXTRA_ARGS=()
RUNTIME_PREF="auto"   # auto | engine | desktop
HEADLESS_MODE=0
if [[ -n "${SSH_CONNECTION:-}" || -n "${SSH_TTY:-}" ]]; then
  HEADLESS_MODE=1
fi

usage() {
  cat <<'EOF'
Usage: ./macos/homelab.sh [command] [options]

Commands (omit for smart auto-setup / interactive menu):
  setup | web    Launch Browser Setup & Control UI (http://127.0.0.1:8765)
  cli            Launch Terminal Setup Wizard
  start          Start selected apps & wire Nginx Proxy Manager
  update         Safe 1-step update (backup -> git pull -> pull -> restart -> prune)
  apps           Add / remove any of the 24 bespoke apps
  backup         Create a chmod-600 backup snapshot in ./backups/
  stop | down    Stop all running containers
  status         Show running containers & live URLs
  install        Check/install Python 3 & Docker runtime only

Options:
  --headless     Use headless Colima + Docker Engine (no Docker Desktop GUI)
  --desktop      Prefer Docker Desktop GUI app
  --no-backup    Skip pre-update backup when running `update`
  --no-repo      Skip `git pull` when running `update`
EOF
}

for arg in "$@"; do
  case "$arg" in
    setup|web|cli|start|update|apps|backup|stop|down|status|install)
      if [[ -z "${ACTION}" ]]; then ACTION="$arg"; else EXTRA_ARGS+=("$arg"); fi
      ;;
    --headless|--engine|--colima|--no-desktop)
      RUNTIME_PREF="engine"
      HEADLESS_MODE=1
      ;;
    --desktop)
      RUNTIME_PREF="desktop"
      ;;
    -h|--help|help)
      usage
      exit 0
      ;;
    *)
      EXTRA_ARGS+=("$arg")
      ;;
  esac
done

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "This script is for macOS. Use linux/homelab.sh on Linux or windows/homelab.bat on Windows." >&2
  exit 1
fi

ARCH="$(uname -m)"
export PATH="/opt/homebrew/bin:/usr/local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin:/Applications/Docker.app/Contents/Resources/bin:/Applications/OrbStack.app/Contents/MacOS/xbin:${PATH}"

ensure_homebrew() {
  if command -v brew >/dev/null 2>&1; then return 0; fi
  echo ""
  echo "==> Homebrew is needed to install missing tools automatically on macOS."
  read -r -p "    Install Homebrew now? [Y/n]: " reply
  reply="${reply:-Y}"
  if [[ "${reply}" =~ ^[Yy]$ ]]; then
    echo "==> Installing Homebrew (you may be prompted for your Mac password)..."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    export PATH="/opt/homebrew/bin:/usr/local/bin:${PATH}"
    if [[ -x /opt/homebrew/bin/brew ]]; then eval "$(/opt/homebrew/bin/brew shellenv)"; fi
    if [[ -x /usr/local/bin/brew ]]; then eval "$(/usr/local/bin/brew shellenv)"; fi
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
  if docker compose version >/dev/null 2>&1; then return 0; fi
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

PYTHON_BIN=""
ensure_prereqs() {
  # 1. Python 3.9+
  PYTHON_BIN="$(find_python3 || true)"
  if [[ -z "${PYTHON_BIN}" ]]; then
    echo "==> Python 3.9+ not found (or only Apple's uninstalled CLT stub is present)."
    if ensure_homebrew; then
      echo "==> Installing Python 3 via Homebrew..."
      brew install python3
      PYTHON_BIN="$(find_python3 || true)"
    fi
    if [[ -z "${PYTHON_BIN}" ]]; then
      echo "ERROR: Python 3 is required. Download from: https://www.python.org/downloads/macos/" >&2
      [[ "${HEADLESS_MODE}" -eq 0 ]] && open "https://www.python.org/downloads/macos/" >/dev/null 2>&1 || true
      exit 1
    fi
  fi

  # 2. Docker runtime (Colima headless, OrbStack, or Docker Desktop — all optional!)
  if docker info >/dev/null 2>&1; then
    wire_compose_plugin
    return 0
  fi

  if ! command -v colima >/dev/null 2>&1 && [[ ! -d "/Applications/Docker.app" ]] && [[ ! -d "/Applications/OrbStack.app" ]]; then
    echo "==> No Docker runtime found yet on macOS."
    local choice=""
    if [[ "${RUNTIME_PREF}" == "engine" ]]; then
      choice="1"
    elif [[ "${RUNTIME_PREF}" == "desktop" ]]; then
      choice="2"
    else
      echo "    Choose how to run Docker (Docker Desktop is optional!):"
      echo "      1) Headless Docker Engine via Colima (CLI only, lightweight, no GUI/account)"
      echo "      2) Docker Desktop (macOS GUI app with menu-bar dashboard)"
      echo "      3) Skip Docker install for now (configure .env only / bring your own runtime)"
      read -r -p "    Select [1/2/3] (default: 1): " choice
      choice="${choice:-1}"
    fi

    case "${choice}" in
      1)
        if ensure_homebrew; then
          echo "==> Installing headless Docker Engine via Colima (docker + docker-compose + colima)..."
          brew install docker docker-compose colima
          wire_compose_plugin
          colima start --cpu 4 --memory 4 || colima start
        fi
        ;;
      2)
        if ensure_homebrew; then
          echo "==> Installing Docker Desktop via Homebrew..."
          brew install --cask docker
          export PATH="/Applications/Docker.app/Contents/Resources/bin:${PATH}"
        else
          local dmg="https://desktop.docker.com/mac/main/arm64/Docker.dmg"
          [[ "${ARCH}" != "arm64" ]] && dmg="https://desktop.docker.com/mac/main/amd64/Docker.dmg"
          echo "Download Docker Desktop from: ${dmg}"
          [[ "${HEADLESS_MODE}" -eq 0 ]] && open "${dmg}" >/dev/null 2>&1 || true
        fi
        ;;
      *)
        echo "    Skipping Docker install — continuing with Python tools."
        ;;
    esac
  fi

  # 3. Start existing runtime if stopped
  if ! docker info >/dev/null 2>&1; then
    if command -v colima >/dev/null 2>&1; then
      echo "==> Starting Colima headless Docker runtime..."
      colima start || true
      wire_compose_plugin
    elif [[ -d "/Applications/OrbStack.app" ]]; then
      echo "==> Starting OrbStack..."
      open -a OrbStack >/dev/null 2>&1 || true
    elif [[ -d "/Applications/Docker.app" ]]; then
      echo "==> Starting Docker Desktop... (click Accept/Finish if a first-run window opens)"
      open -a Docker >/dev/null 2>&1 || true
    fi

    if command -v colima >/dev/null 2>&1 || [[ -d "/Applications/Docker.app" ]] || [[ -d "/Applications/OrbStack.app" ]]; then
      local waited=0
      while ! docker info >/dev/null 2>&1; do
        if [[ "${waited}" -ge 120 ]]; then
          echo ""
          echo "    [warn] Docker is still starting after 120s — you can still configure .env now."
          break
        fi
        printf "."
        sleep 2
        waited=$((waited + 2))
      done
      if docker info >/dev/null 2>&1; then echo ""; echo "    [ok] Docker runtime is ready!"; fi
    fi
  fi
}

is_configured() {
  [[ -f "${STACK_DIR}/.env" ]] && grep -qE '^COMPOSE_PROFILES=.+' "${STACK_DIR}/.env"
}

do_action() {
  local act="$1"
  case "${act}" in
    install)
      echo "==> [ok] Python 3 (${PYTHON_BIN}) and Docker checks complete."
      ;;
    setup|web)
      local web_args=("--web")
      if [[ "${HEADLESS_MODE}" -eq 1 ]]; then
        web_args+=("--no-browser")
        echo "==> Headless SSH detected: open http://127.0.0.1:8765 via SSH tunnel."
      fi
      if [[ "${#EXTRA_ARGS[@]}" -gt 0 ]]; then
        "${PYTHON_BIN}" "${STACK_DIR}/setup.py" "${web_args[@]}" "${EXTRA_ARGS[@]}"
      else
        "${PYTHON_BIN}" "${STACK_DIR}/setup.py" "${web_args[@]}"
      fi
      ;;
    cli)
      if [[ "${#EXTRA_ARGS[@]}" -gt 0 ]]; then
        "${PYTHON_BIN}" "${STACK_DIR}/setup.py" "${EXTRA_ARGS[@]}"
      else
        "${PYTHON_BIN}" "${STACK_DIR}/setup.py"
      fi
      ;;
    start)
      if ! is_configured; then
        echo "==> No bespoke app selection found in .env yet — launching setup..."
        do_action "web"
        return
      fi
      echo "==> Starting selected Smart Home Box containers..."
      docker compose up -d --remove-orphans
      echo ""
      "${PYTHON_BIN}" "${STACK_DIR}/setup.py" --connect-only
      ;;
    update)
      if [[ "${#EXTRA_ARGS[@]}" -gt 0 ]]; then
        "${PYTHON_BIN}" "${STACK_DIR}/setup.py" --update "${EXTRA_ARGS[@]}"
      else
        "${PYTHON_BIN}" "${STACK_DIR}/setup.py" --update
      fi
      ;;
    apps)
      "${PYTHON_BIN}" "${STACK_DIR}/setup.py" --apps
      ;;
    backup)
      "${PYTHON_BIN}" "${STACK_DIR}/setup.py" --backup
      ;;
    stop|down)
      echo "==> Stopping all Smart Home Box containers..."
      docker compose down
      echo "==> All containers stopped."
      ;;
    status)
      docker compose ps
      echo ""
      "${PYTHON_BIN}" "${STACK_DIR}/setup.py" --connect-only
      ;;
  esac
}

ensure_prereqs

if [[ -n "${ACTION}" ]]; then
  do_action "${ACTION}"
  exit 0
fi

# First-run experience: jump straight into Browser Setup UI automatically
if ! is_configured; then
  echo "==> First-time setup detected — launching Browser Setup Wizard..."
  do_action "web"
  exit 0
fi

# Returning user: friendly numbered menu
echo "============================================================================="
echo "  Homelab Smart Home Box — macOS Control Menu"
echo "============================================================================="
echo "  1) Open Browser Setup & Control UI  (apps, login mode, update, backup)"
echo "  2) Start / Restart My Apps          (docker compose up + wire proxies)"
echo "  3) Update All Apps Safely           (backup -> git pull -> pull -> restart -> prune)"
echo "  4) Add / Remove Apps                (bespoke 24-app manager)"
echo "  5) Create a Safety Backup           (./backups/ snapshot)"
echo "  6) Run Terminal Setup Wizard        (reconfigure .env in terminal)"
echo "  7) Stop All Apps                    (docker compose down)"
echo "  8) Show Status & Live URLs          (docker compose ps + summary)"
echo "  0) Exit"
echo ""
read -r -p "Select an option [1-8, 0 to exit] (default: 1): " menu_choice
menu_choice="${menu_choice:-1}"

case "${menu_choice}" in
  1) do_action "web" ;;
  2) do_action "start" ;;
  3) do_action "update" ;;
  4) do_action "apps" ;;
  5) do_action "backup" ;;
  6) do_action "cli" ;;
  7) do_action "stop" ;;
  8) do_action "status" ;;
  0) echo "Bye!" ;;
  *) echo "Unrecognized choice: ${menu_choice}" >&2; exit 1 ;;
esac
