#!/usr/bin/env bash
# Smart Home Box — Launch & Connect Script (macOS / Linux)
# Auto-delegates to install.sh if Python 3 or Docker isn't installed yet!

set -euo pipefail
STACK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${STACK_DIR}"

if ! command -v docker >/dev/null 2>&1 || ! command -v python3 >/dev/null 2>&1; then
  echo "==> Missing Python 3 or Docker — running automatic prerequisite installer..."
  exec bash "${STACK_DIR}/install.sh" "$@"
fi

if [[ ! -f "${STACK_DIR}/.env" ]] || ! grep -qE '^COMPOSE_PROFILES=.+' "${STACK_DIR}/.env"; then
  echo "==> No bespoke app selection found in .env yet — launching setup wizard..."
  exec python3 "${STACK_DIR}/setup.py"
fi

echo "==> Pulling/starting selected Smart Home Box containers..."
docker compose up -d --remove-orphans

echo ""
python3 "${STACK_DIR}/setup.py" --connect-only
