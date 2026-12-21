#!/usr/bin/env bash
# =============================================================================
# Homelab Smart Home Box — Unified Linux Launcher (Install / Setup / Start / Update)
# =============================================================================
# One script for everything on Linux (headless server, mini-PC, NUC, or desktop).
# Uses headless Docker Engine + Compose v2 — NO Docker Desktop required!
#
# Interactive usage (run with no arguments):
#   - Automatically installs Python 3 & Docker Engine if missing
#   - First run (no .env): launches the Setup Wizard automatically
#   - Returning user: shows a simple numbered menu (Web UI, Start, Update, Apps, Backup, Stop)
#
# Direct subcommands:
#   ./linux/homelab.sh setup    # Launch Browser Setup & Control UI (127.0.0.1:8765)
#   ./linux/homelab.sh cli      # Launch Terminal Setup Wizard
#   ./linux/homelab.sh start    # Start selected apps & wire reverse proxies
#   ./linux/homelab.sh update   # Safe update (backup -> git pull -> pull -> restart -> prune)
#   ./linux/homelab.sh apps     # Pick/toggle any of the 24 bespoke apps
#   ./linux/homelab.sh backup   # Create chmod-600 backup snapshot in ./backups/
#   ./linux/homelab.sh stop     # Stop all running containers
#   ./linux/homelab.sh status   # Show running containers & live URLs
#   ./linux/homelab.sh install  # Install/verify Python 3 & headless Docker Engine only
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STACK_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${STACK_DIR}"

ACTION=""
EXTRA_ARGS=()
HEADLESS_MODE=0
if [[ -n "${SSH_CONNECTION:-}" || -n "${SSH_TTY:-}" || ( -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ) ]]; then
  HEADLESS_MODE=1
fi

usage() {
  cat <<'EOF'
Usage: ./linux/homelab.sh [command] [options]

Commands (omit for smart auto-setup / interactive menu):
  setup | web    Launch Browser Setup & Control UI (http://127.0.0.1:8765)
  cli            Launch Terminal Setup Wizard
  start          Start selected apps & wire Nginx Proxy Manager
  update         Safe 1-step update (backup -> git pull -> pull -> restart -> prune)
  apps           Add / remove any of the 24 bespoke apps
  backup         Create a chmod-600 backup snapshot in ./backups/
  stop | down    Stop all running containers
  status         Show running containers & live URLs
  install        Check/install Python 3 & headless Docker Engine only

Options:
  --headless     Do not attempt to open a local browser (auto-detected over SSH)
  --no-backup    Skip pre-update backup when running `update`
  --no-repo      Skip `git pull` when running `update`
EOF
}

for arg in "$@"; do
  case "$arg" in
    setup|web|cli|start|update|apps|backup|stop|down|status|install)
      if [[ -z "${ACTION}" ]]; then ACTION="$arg"; else EXTRA_ARGS+=("$arg"); fi
      ;;
    --headless|--engine|--no-desktop)
      HEADLESS_MODE=1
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

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "This script is for Linux. Use macos/homelab.command on macOS or windows/homelab.bat on Windows." >&2
  exit 1
fi

ensure_prereqs() {
  local need_boot=0
  if ! command -v python3 >/dev/null 2>&1 || ! command -v docker >/dev/null 2>&1; then
    need_boot=1
  elif ! docker compose version >/dev/null 2>&1; then
    need_boot=1
  fi

  if [[ "${need_boot}" -eq 1 ]]; then
    echo "==> Missing Python 3, headless Docker Engine, or Docker Compose v2 — running linux/bootstrap.sh..."
    bash "${SCRIPT_DIR}/bootstrap.sh"
  fi

  if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files docker.service >/dev/null 2>&1 && systemctl list-unit-files docker.service | grep -q docker.service; then
    if ! systemctl is-active --quiet docker.service; then
      echo "==> Starting Docker Engine systemd service..."
      sudo systemctl enable --now docker.socket docker.service
    fi
    if systemctl is-active --quiet snap.docker.dockerd.service 2>/dev/null; then
      echo "==> [WARN] Both Snap Docker and APT docker.service are running simultaneously and conflict on /var/run/docker.sock!"
      echo "           Fix: sudo snap stop docker && sudo snap remove docker && sudo systemctl restart docker"
    fi
  fi

  if ! docker info >/dev/null 2>&1; then
    if command -v sg >/dev/null 2>&1 && id -nG "$USER" | grep -qw docker && sg docker -c "docker info >/dev/null 2>&1"; then
      echo "==> Using newly added 'docker' group via sg for this session."
    else
      echo "==> [WARN] Docker daemon is not accessible yet for user '$USER'. Check: sudo systemctl status docker"
    fi
  fi
}

_shell_join() {
  local out="" arg
  for arg in "$@"; do
    out+="$(printf '%q ' "$arg")"
  done
  printf '%s' "${out% }"
}

run_py() {
  if ! docker info >/dev/null 2>&1 && command -v sg >/dev/null 2>&1 && id -nG "$USER" | grep -qw docker; then
    local cmd
    cmd="$(_shell_join python3 "${STACK_DIR}/setup.py" "$@")"
    sg docker -c "${cmd}"
  else
    python3 "${STACK_DIR}/setup.py" "$@"
  fi
}

run_compose() {
  if ! docker info >/dev/null 2>&1 && command -v sg >/dev/null 2>&1 && id -nG "$USER" | grep -qw docker; then
    local cmd
    cmd="$(_shell_join docker compose "$@")"
    sg docker -c "${cmd}"
  else
    docker compose "$@"
  fi
}

is_configured() {
  [[ -f "${STACK_DIR}/.env" ]] && grep -qE '^COMPOSE_PROFILES=.+' "${STACK_DIR}/.env"
}

do_action() {
  local act="$1"
  case "${act}" in
    install)
      echo "==> [ok] Python 3 and headless Docker Engine + Compose v2 are ready."
      ;;
    setup|web)
      local web_args=("--web")
      if [[ "${HEADLESS_MODE}" -eq 1 ]]; then
        web_args+=("--no-browser")
        echo "==> Headless Linux detected: open http://127.0.0.1:8765 via SSH tunnel:"
        echo "    ssh -L 8765:127.0.0.1:8765 user@<SERVER-IP>"
      fi
      if [[ "${#EXTRA_ARGS[@]}" -gt 0 ]]; then
        run_py "${web_args[@]}" "${EXTRA_ARGS[@]}"
      else
        run_py "${web_args[@]}"
      fi
      ;;
    cli)
      if [[ "${#EXTRA_ARGS[@]}" -gt 0 ]]; then
        run_py "${EXTRA_ARGS[@]}"
      else
        run_py
      fi
      ;;
    start)
      if ! is_configured; then
        echo "==> No bespoke app selection found in .env yet — launching setup..."
        do_action "cli"
        return
      fi
      echo "==> Starting selected Smart Home Box containers..."
      run_compose up -d --remove-orphans
      echo ""
      run_py --connect-only
      ;;
    update)
      if [[ "${#EXTRA_ARGS[@]}" -gt 0 ]]; then
        run_py --update "${EXTRA_ARGS[@]}"
      else
        run_py --update
      fi
      ;;
    apps)
      run_py --apps
      ;;
    backup)
      run_py --backup
      ;;
    stop|down)
      echo "==> Stopping all Smart Home Box containers..."
      run_compose down
      echo "==> All containers stopped."
      ;;
    status)
      run_compose ps
      echo ""
      run_py --connect-only
      ;;
  esac
}

ensure_prereqs

if [[ -n "${ACTION}" ]]; then
  do_action "${ACTION}"
  exit 0
fi

# First-run experience: jump straight into Setup Wizard when .env isn't configured yet
if ! is_configured; then
  echo "==> First-time setup detected — launching Setup Wizard..."
  if [[ "${HEADLESS_MODE}" -eq 1 ]]; then
    echo "    1) Browser Setup UI (recommended with ssh -L 8765:127.0.0.1:8765)"
    echo "    2) Terminal Setup Wizard (works directly over plain SSH)"
    read -r -p "    Choose [1/2] (default: 1): " first_pick
    if [[ "${first_pick:-1}" == "2" ]]; then
      do_action "cli"
    else
      do_action "web"
    fi
  else
    do_action "web"
  fi
  exit 0
fi

# Returning user: friendly numbered menu
echo "============================================================================="
echo "  Homelab Smart Home Box — Linux Control Menu"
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
