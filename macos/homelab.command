#!/usr/bin/env bash
# Double-click this file in macOS Finder!
# First run: checks/installs Python & Docker (Colima or Desktop) and opens Setup UI.
# Returning user: opens a simple menu to Start, Update, Backup, or Manage Apps.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bash "${SCRIPT_DIR}/homelab.sh"
STATUS=$?

echo ""
read -r -p "Done (exit ${STATUS}). Press Enter to close this window..." _
exit "${STATUS}"
