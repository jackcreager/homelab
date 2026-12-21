#!/usr/bin/env bash
# =============================================================================
# Homelab Smart Home Box — One-Command Fresh Linux Bootstrap (Ubuntu / Debian)
# =============================================================================
# Prepares a brand-new headless Linux server / mini-PC / Intel NUC in one command:
#   1. Installs git, curl, python3, and headless Docker Engine + Compose v2
#      (falls back to Ubuntu/Debian docker.io + docker-compose-v2 if needed,
#       e.g., on brand-new releases like Ubuntu 26.04 before Docker CE repos land)
#   2. Detects Snap Docker conflicts & ensures the `docker` group exists before usermod
#   3. Starts & verifies containerd + docker.socket + docker.service via systemd
#   4. Frees Port 53 from Ubuntu's systemd-resolved stub (keeping host DNS working)
#   5. Enables kernel IP forwarding for Tailscale subnet routing & clones the repo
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
  echo "This script is for Linux hosts. Use macos/homelab.command on macOS or windows/homelab.bat on Windows."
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

# 2. Headless Docker Engine + Compose v2 plugin (NO Docker Desktop, NO broken Snap Docker)
echo "==> [2/5] Checking headless Docker Engine + Compose v2..."
HAS_SNAP_DOCKER=0
if command -v snap >/dev/null 2>&1 && snap list docker >/dev/null 2>&1; then
  HAS_SNAP_DOCKER=1
  echo ""
  echo "  [WARN] Ubuntu Snap Docker ('snap list docker') is installed on this machine!"
  echo "         Snap Docker breaks bind mounts outside \$HOME, skips creating the 'docker' group,"
  echo "         and fights with APT docker.service over /var/run/docker.sock."
  if [[ -t 0 ]]; then
    read -r -p "         Remove Snap Docker now and use clean APT Docker Engine? [y/N]: " rm_snap
    if [[ "${rm_snap:-N}" =~ ^[Yy]$ ]]; then
      echo "    Stopping and removing Snap Docker..."
      ${SUDO} snap stop docker || true
      ${SUDO} snap remove docker
      HAS_SNAP_DOCKER=0
    else
      echo "    Leaving Snap Docker installed (note: containers in Snap Docker may hold ports or /var/run/docker.sock)."
    fi
  else
    echo "         To avoid conflicts, remove Snap Docker manually: sudo snap stop docker && sudo snap remove docker"
  fi
  echo ""
fi

# Install Docker Engine if /usr/bin/docker isn't installed yet (ignore /snap/bin/docker)
if [[ ! -x /usr/bin/docker ]] && ! command -v docker >/dev/null 2>&1; then
  echo "    Installing official headless Docker Engine + Compose v2..."
  if ! (curl -fsSL https://get.docker.com | ${SUDO} sh); then
    echo "    [warn] Official get.docker.com script failed (common on brand-new Ubuntu releases)."
    if command -v apt-get >/dev/null 2>&1; then
      echo "    Falling back to Ubuntu/Debian packages (docker.io + docker-compose-v2)..."
      ${SUDO} apt-get update -qq
      ${SUDO} apt-get install -y docker.io docker-compose-v2
    else
      echo "ERROR: Could not install Docker Engine automatically. Install Docker Engine + Compose v2 manually." >&2
      exit 1
    fi
  fi
elif [[ ! -x /usr/bin/docker && "${HAS_SNAP_DOCKER}" -eq 0 ]]; then
  echo "    Installing Docker Engine via apt..."
  if command -v apt-get >/dev/null 2>&1; then
    ${SUDO} apt-get update -qq
    ${SUDO} apt-get install -y docker.io docker-compose-v2
  fi
else
  echo "    Docker CLI found ($(docker --version))."
fi

# Ensure Docker Compose v2 plugin is actually installed (docker.io alone does NOT include it!)
if ! docker compose version >/dev/null 2>&1; then
  echo "    Docker Compose v2 plugin is missing — installing..."
  if command -v apt-get >/dev/null 2>&1; then
    ${SUDO} apt-get update -qq
    if ! ${SUDO} apt-get install -y docker-compose-plugin >/dev/null 2>&1; then
      ${SUDO} apt-get install -y docker-compose-v2
    fi
  fi
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "ERROR: 'docker compose' v2 is still unavailable. Install docker-compose-plugin or docker-compose-v2 and retry." >&2
  exit 1
fi
echo "    [ok] $(docker compose version)"

# Always guarantee the 'docker' group exists before calling usermod
ADDED_DOCKER_GROUP=0
${SUDO} groupadd -f docker
TARGET_USER="${SUDO_USER:-$USER}"
if [[ -n "${TARGET_USER}" && "${TARGET_USER}" != "root" ]]; then
  if ! id -nG "${TARGET_USER}" | grep -qw docker; then
    echo "    Adding ${TARGET_USER} to the 'docker' group..."
    ${SUDO} usermod -aG docker "${TARGET_USER}"
    ADDED_DOCKER_GROUP=1
  fi
fi

# Start & enable Docker service cleanly via systemd and verify daemon readiness
if command -v systemctl >/dev/null 2>&1; then
  if systemctl list-unit-files docker.service >/dev/null 2>&1 && systemctl list-unit-files docker.service | grep -q docker.service; then
    ${SUDO} systemctl unmask containerd.service docker.socket docker.service >/dev/null 2>&1 || true
    ${SUDO} systemctl daemon-reload || true
    ${SUDO} systemctl enable --now containerd.service >/dev/null 2>&1 || true
    echo "    Enabling and starting docker.socket & docker.service..."
    ${SUDO} systemctl enable --now docker.socket docker.service
  elif [[ "${HAS_SNAP_DOCKER}" -eq 1 ]]; then
    echo "    Ensuring Snap Docker daemon is running..."
    ${SUDO} snap start docker || true
  fi
fi

# Ensure socket group ownership matches `docker` group and verify daemon responds
DAEMON_READY=0
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if ${SUDO} docker info >/dev/null 2>&1; then
    DAEMON_READY=1
    break
  fi
  sleep 2
done
if [[ "${DAEMON_READY}" -eq 1 ]]; then
  echo "    [ok] Docker daemon is active and responding."
else
  echo "    [warn] Docker daemon did not respond to 'sudo docker info'. Check: sudo systemctl status docker" >&2
fi

if [[ "${HAS_SNAP_DOCKER}" -eq 1 ]] && command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet docker.service 2>/dev/null && systemctl is-active --quiet snap.docker.dockerd.service 2>/dev/null; then
  echo "    [WARN] BOTH snap.docker.dockerd.service AND docker.service are running simultaneously!"
  echo "           They conflict over /var/run/docker.sock. Run: sudo snap stop docker && sudo snap remove docker && sudo systemctl restart docker"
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
  echo "                or immediately via: newgrp docker  — or just use ./linux/homelab.sh)"
fi
echo ""
echo "  Next Step — Run the Setup Wizard:"
echo "    Recommended (auto-handles docker group in current shell):"
echo "      cd ${STACK_DIR} && ./linux/homelab.sh"
echo ""
echo "    Web UI (pair with SSH tunnel 'ssh -L 8765:127.0.0.1:8765 user@host'):"
echo "      cd ${STACK_DIR} && ./linux/homelab.sh setup"
echo "      Then open http://127.0.0.1:8765 on your laptop!"
echo "============================================================================="

if [[ "${LAUNCH_WEB}" -eq 1 ]]; then
  echo ""
  echo "==> Launching Web Setup Wizard on 127.0.0.1:8765..."
  cd "${STACK_DIR}"
  if ! docker info >/dev/null 2>&1 && command -v sg >/dev/null 2>&1 && id -nG "${TARGET_USER}" | grep -qw docker; then
    exec sg docker -c "python3 '${STACK_DIR}/setup.py' --web --no-browser"
  else
    exec python3 "${STACK_DIR}/setup.py" --web --no-browser
  fi
fi
