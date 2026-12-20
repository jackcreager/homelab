#!/usr/bin/env bash
# =============================================================================
# Homelab Smart Home Box — One-Command Fresh Linux Bootstrap (Ubuntu / Debian)
# =============================================================================
# Prepares a brand-new headless Linux server / mini-PC / Intel NUC in one command:
#   1. Installs git, curl, python3, and headless Docker Engine + Compose v2
#   2. Adds your user to the `docker` group
#   3. Frees Port 53 from Ubuntu's systemd-resolved stub (keeping host DNS working)
#   4. Enables kernel IP forwarding for Tailscale subnet routing
#   5. Clones https://github.com/jackcreager/homelab.git into ~/homelab
#
# Usage (from SSH on a fresh Ubuntu/Debian host):
#   curl -fsSL https://raw.githubusercontent.com/jackcreager/homelab/main/linux/bootstrap.sh | bash
#
# Auto-start the browser Web Setup Wizard right after bootstrap (pair with ssh -L 8765:127.0.0.1:8765):
#   curl -fsSL https://raw.githubusercontent.com/jackcreager/homelab/main/linux/bootstrap.sh | bash -s -- --web
# =============================================================================

set -euo pipefail

REPO_URL="${HOMELAB_REPO_URL:-https://github.com/jackcreager/homelab.git}"
INSTALL_DIR="${HOMELAB_DIR:-$HOME/homelab}"
LAUNCH_WEB=0

for arg in "$@"; do
  case "$arg" in
    --web) LAUNCH_WEB=1 ;;
    -h|--help)
      echo "Usage: linux/bootstrap.sh [--web]"
      echo "  --web   Automatically launch 'python3 setup.py --web --no-browser' after bootstrap."
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "This script is for Linux hosts. Use macos/install.command on macOS or windows/install.bat on Windows."
  exit 1
fi

SUDO=""
if [[ "$(id -u)" -ne 0 ]]; then
  if command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
  else
    echo "ERROR: Please run as root or install sudo first." >&2
    exit 1
  fi
fi

echo "============================================================================="
echo "  Homelab Smart Home Box — Fresh Linux Bootstrap (Headless Docker Engine)"
echo "============================================================================="

# 1. Base packages (Ubuntu / Debian)
if command -v apt-get >/dev/null 2>&1; then
  echo "==> [1/5] Installing base prerequisites (git, curl, python3, ca-certificates)..."
  ${SUDO} apt-get update -qq
  ${SUDO} apt-get install -y -qq git curl python3 ca-certificates
else
  echo "==> [1/5] Non-apt distro detected; ensure git, curl, and python3 are installed."
fi

# 2. Headless Docker Engine + Compose v2 plugin (NO Docker Desktop)
ADDED_DOCKER_GROUP=0
if ! command -v docker >/dev/null 2>&1; then
  echo "==> [2/5] Installing official headless Docker Engine + Compose v2 plugin..."
  curl -fsSL https://get.docker.com | ${SUDO} sh
else
  echo "==> [2/5] Docker is already installed ($(docker --version))."
fi

if command -v systemctl >/dev/null 2>&1; then
  ${SUDO} systemctl enable --now docker >/dev/null 2>&1 || true
fi

TARGET_USER="${SUDO_USER:-$USER}"
if [[ -n "${TARGET_USER}" && "${TARGET_USER}" != "root" ]]; then
  if ! id -nG "${TARGET_USER}" | grep -qw docker; then
    echo "    Adding ${TARGET_USER} to the 'docker' group..."
    ${SUDO} usermod -aG docker "${TARGET_USER}"
    ADDED_DOCKER_GROUP=1
  fi
fi

# 3. Free Port 53 from systemd-resolved (so Pi-hole can bind :53 cleanly)
echo "==> [3/5] Checking Port 53 (systemd-resolved stub listener)..."
if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet systemd-resolved; then
  DROPIN_DIR="/etc/systemd/resolved.conf.d"
  DROPIN_FILE="${DROPIN_DIR}/99-homelab-pihole.conf"
  if [[ ! -f "${DROPIN_FILE}" ]] || ! grep -q "DNSStubListener=no" "${DROPIN_FILE}"; then
    echo "    Disabling systemd-resolved stub listener via ${DROPIN_FILE}..."
    ${SUDO} mkdir -p "${DROPIN_DIR}"
    printf "[Resolve]\nDNSStubListener=no\n" | ${SUDO} tee "${DROPIN_FILE}" >/dev/null
    if [[ -f /run/systemd/resolve/resolv.conf ]]; then
      ${SUDO} ln -sf /run/systemd/resolve/resolv.conf /etc/resolv.conf
    fi
    ${SUDO} systemctl restart systemd-resolved
    echo "    Port 53 is now free for Pi-hole."
  else
    echo "    systemd-resolved stub listener is already disabled."
  fi
else
  echo "    systemd-resolved not active — no Port 53 conflict."
fi

# 4. Enable IP forwarding for Tailscale subnet routing
echo "==> [4/5] Enabling kernel IP forwarding (/etc/sysctl.d/99-tailscale.conf)..."
SYSCTL_FILE="/etc/sysctl.d/99-tailscale.conf"
if [[ ! -f "${SYSCTL_FILE}" ]]; then
  printf "net.ipv4.ip_forward = 1\nnet.ipv6.conf.all.forwarding = 1\n" | ${SUDO} tee "${SYSCTL_FILE}" >/dev/null
fi
${SUDO} sysctl -p "${SYSCTL_FILE}" >/dev/null 2>&1 || true

# 5. Clone or detect homelab repo
echo "==> [5/5] Setting up homelab repository..."
if [[ -f "./docker-compose.yml" && -f "./setup.py" ]]; then
  STACK_DIR="$(pwd)"
  echo "    Using existing repository in ${STACK_DIR}"
elif [[ -f "../docker-compose.yml" && -f "../setup.py" ]]; then
  STACK_DIR="$(cd .. && pwd)"
  echo "    Using existing repository in ${STACK_DIR}"
elif [[ -d "${INSTALL_DIR}/.git" ]]; then
  STACK_DIR="${INSTALL_DIR}"
  echo "    Repository already exists at ${STACK_DIR} (updating)..."
  git -C "${STACK_DIR}" pull --ff-only || true
else
  STACK_DIR="${INSTALL_DIR}"
  echo "    Cloning ${REPO_URL} -> ${STACK_DIR}..."
  git clone "${REPO_URL}" "${STACK_DIR}"
fi

echo ""
echo "============================================================================="
echo "  Bootstrap Complete!"
echo "============================================================================="
echo "  Repo folder : ${STACK_DIR}"
if [[ "${ADDED_DOCKER_GROUP}" -eq 1 ]]; then
  echo "  Note        : Added ${TARGET_USER} to 'docker' group (active in new SSH logins,"
  echo "                or immediately via: newgrp docker)"
fi
echo ""
echo "  Next Step — Run the Setup Wizard:"
echo "    Web UI (recommended via SSH tunnel 'ssh -L 8765:127.0.0.1:8765 user@host'):"
echo "      cd ${STACK_DIR} && python3 setup.py --web --no-browser"
echo "      Then open http://127.0.0.1:8765 on your laptop!"
echo ""
echo "    Terminal UI (works directly over plain SSH):"
echo "      cd ${STACK_DIR} && python3 setup.py"
echo "============================================================================="

if [[ "${LAUNCH_WEB}" -eq 1 ]]; then
  echo ""
  echo "==> Launching Web Setup Wizard on 127.0.0.1:8765..."
  cd "${STACK_DIR}"
  if [[ "${ADDED_DOCKER_GROUP}" -eq 1 ]] && command -v sg >/dev/null 2>&1; then
    exec sg docker -c "python3 '${STACK_DIR}/setup.py' --web --no-browser"
  else
    exec python3 "${STACK_DIR}/setup.py" --web --no-browser
  fi
fi
