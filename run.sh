#!/usr/bin/env bash
# Starts the Mazda Portal Comparison Agent on macOS / Linux.
# First run creates .venv, installs pinned dependencies and downloads the Chromium build Playwright needs.
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
if [ ! -d .venv ]; then
  echo "Creating virtual environment..."
  "$PYTHON" -m venv .venv
fi

if ! .venv/bin/python -c "import fastapi, uvicorn, playwright, langdetect, PIL, openpyxl" 2>/dev/null; then
  echo "Installing dependencies..."
  .venv/bin/python -m pip install -r requirements.txt
fi

if ! ls "$HOME/Library/Caches/ms-playwright"/chromium-* >/dev/null 2>&1 && ! ls "$HOME/.cache/ms-playwright"/chromium-* >/dev/null 2>&1; then
  echo "Downloading Chromium for Playwright..."
  .venv/bin/python -m playwright install chromium
fi

echo "Dashboard URL is printed below (first free port from 8110)."
exec .venv/bin/python app.py
