#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo "Creating virtual environment and installing dependencies..."
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
  .venv/bin/playwright install chromium
fi

echo "Starting SiteSentinel QA (http://127.0.0.1:8000) and Demo Site (http://127.0.0.1:8001)..."
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
