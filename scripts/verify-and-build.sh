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
  cleanplex/frame_extractor.py \
  cleanplex/web/routes/segments.py \
  cleanplex/web/routes/thumbnails.py \
  tests/integration/test_routes_segments.py \
  frontend/src/api/client.ts \
  frontend/src/components/HoverPreview.tsx \
  frontend/src/components/browse/SafeImg.tsx \
  frontend/src/components/browse/SegmentRow.tsx \
  frontend/src/components/browse/SegmentCard.tsx \
  frontend/src/components/browse/TitleSegments.tsx \
  frontend/src/components/browse/SegmentsView.tsx \
  frontend/src/i18n/en.ts \
  frontend/src/i18n/ar.ts \
  frontend/src/__tests__/pages/Browse.test.tsx \
  frontend/src/__tests__/components/HoverPreview.test.tsx \
  scripts/deploy-prod.sh \
  scripts/verify-and-build.sh

if ! git diff --cached --quiet; then
  git commit -m "perf(browse): fast segment loading, stream-copy previews, and mobile quick loop"
fi
git log -2 --oneline
git status --short
