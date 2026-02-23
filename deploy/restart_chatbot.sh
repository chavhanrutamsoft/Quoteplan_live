#!/usr/bin/env bash
# Restart the chatbot backend (no password if deploy/99-chatbot-nopasswd.sudoers is installed).
# Usage: ./deploy/restart_chatbot.sh   (from project root or from anywhere with full path)

set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/.."

if ! sudo -n systemctl restart chatbot 2>/dev/null; then
  echo "Running: sudo systemctl restart chatbot (you may be prompted for password)"
  sudo systemctl restart chatbot
fi
sudo systemctl status chatbot --no-pager
