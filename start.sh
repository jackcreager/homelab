#!/usr/bin/env bash
# One-command launcher for macOS & Linux:
# Starts all 17 core containers (plus any optional apps enabled in COMPOSE_PROFILES)
# Nginx Proxy Manager wiring + Tailscale/RustDesk status to setup.py.

set -euo pipefail
STACK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${STACK_DIR}"

echo "==> Pulling/starting Smart Home Box stack..."
docker compose up -d

echo ""
python3 "${STACK_DIR}/setup.py" --connect-only
