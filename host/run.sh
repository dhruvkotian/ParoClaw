#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
if [[ ! -f .env ]]; then
  echo "Missing host/.env. Copy .env.example to .env and configure secrets first." >&2
  exit 1
fi
set -a
# shellcheck disable=SC1091
source .env
set +a
exec python3 app.py
