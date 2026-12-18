#!/usr/bin/env bash
# Double-click this file in macOS Finder to check/install Python & Docker Desktop
# and automatically launch the Smart Home Box Browser Setup Wizard!

STACK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${STACK_DIR}"

bash "${STACK_DIR}/install.sh" --web
STATUS=$?

if [[ "${STATUS}" -ne 0 ]]; then
  echo ""
  echo "Installer exited with code ${STATUS}."
  read -r -p "Press Enter to close this window..." _
fi
exit "${STATUS}"
