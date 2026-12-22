#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -f "secrets.enc.env" ]; then
  echo "Error: secrets.enc.env not found. See README.md for SOPS setup." >&2
  exit 1
fi

sudo SOPS_AGE_KEY_FILE=/etc/sops/age/keys.txt \
  sops exec-env secrets.enc.env \
  "docker compose up -d --build"

echo "notableau-lite is running on http://127.0.0.1:8003"
