#!/usr/bin/env bash
# Start APKverse (Linux/macOS). First run creates .venv and installs deps.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
fi
echo "APKverse (private) -> http://localhost:8799  (Ctrl+C to stop)"
exec .venv/bin/python -m uvicorn apkverse.main:app --host 127.0.0.1 --port 8799
