#!/usr/bin/env bash
# One command to run the SetuHaul prototype: ./run.sh
# Creates .venv on first run, then starts the API (8080), the driver app (8501)
# and the operations app for coordinators and warehouse planners (8502).
# Ctrl-C stops all three.
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3.12}"
command -v "$PYTHON" >/dev/null 2>&1 || PYTHON=python3

[ -x .venv/bin/python ] || { echo "Creating .venv with $PYTHON..."; "$PYTHON" -m venv .venv; }
if ! .venv/bin/python -c "import fastapi, streamlit, langchain_openai, jwt, dotenv" 2>/dev/null; then
  echo "Installing requirements into .venv..."
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -r requirements.txt
fi
[ -f .env ] || cp .env.example .env

PIDS=()
cleanup() { echo; echo "Stopping..."; kill "${PIDS[@]}" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup INT TERM EXIT

.venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8080 & PIDS+=($!)
sleep 2
.venv/bin/python -m streamlit run frontend/app.py --server.port 8501 --server.headless true & PIDS+=($!)
.venv/bin/python -m streamlit run frontend/coordinator.py --server.port 8502 --server.headless true & PIDS+=($!)

cat <<'EOF'

SetuHaul is running:
  Driver app       http://localhost:8501   (sign in as DRV015, DRV007, DRV004 ...)
  Operations app   http://localhost:8502   (Coordinator or Warehouse planner, FAC-JAI-01)
  API docs         http://127.0.0.1:8080/docs
Press Ctrl-C to stop.
EOF
wait
