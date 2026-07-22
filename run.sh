#!/usr/bin/env bash
set -euo pipefail

if [[ ! -x ".venv/bin/python" ]]; then
  echo "The virtual environment is missing. Create it and install requirements first."
  exit 1
fi

if [[ ! -f ".env" ]]; then
  echo ".env is missing. Copy .env.example to .env and add your API key."
  exit 1
fi

exec .venv/bin/python app.py
