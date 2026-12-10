#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if [[ ! -x .venv/bin/uvicorn ]]; then
  printf '%s\n' 'Set up the environment first. See README.md for the three setup commands.'
  exit 1
fi
settings=()
if [[ -f .env ]]; then
  settings=(--env-file .env)
fi
exec .venv/bin/uvicorn marico.app:create_app --factory --host 127.0.0.1 --port "${PORT:-8765}" "${settings[@]}"
