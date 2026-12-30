#!/bin/bash
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd /Users/mnazmi/Code/Cleanplex

echo "=== 1. Backend pytest ==="
.venv/bin/pytest -q \
  tests/integration/test_routes_segments.py \
  tests/unit/test_mkv_segments.py \
  tests/unit/test_frontdoor.py \
  tests/integration/test_stream_proxy.py

echo "=== 2. Frontend Vitest ==="
cd /Users/mnazmi/Code/Cleanplex/frontend
npm test

echo "=== 3. Frontend build ==="
npm run build

echo "=== 4. Git commit ==="
cd /Users/mnazmi/Code/Cleanplex
git add \
  cleanplex/database.py \
  cleanplex/web/app.py \
  cleanplex/web/routes/segments.py \
  tests/integration/test_routes_segments.py \
  frontend/src/pages/Browse.tsx \
  frontend/src/__tests__/pages/Browse.test.tsx \
  scripts/verify-and-build.sh

if ! git diff --cached --quiet; then
  git commit -m "perf(browse): gzip API, compact titles payload, lazy actor photos, progressive load"
fi
git log -2 --oneline
git status --short
