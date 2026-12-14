#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
(cd backend && exec python -m uvicorn app.main:app --reload --port 8000) &
api=$!
(cd frontend && exec npm run dev) &
web=$!
trap 'kill "$api" "$web" 2>/dev/null || true' EXIT
trap 'exit 130' INT TERM
wait -n
