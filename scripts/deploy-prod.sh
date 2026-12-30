#!/bin/bash
# deploy-prod.sh - Single-command CleanPlex production deploy for this Mac Mini.
# Usage: sudo /bin/bash /Users/mnazmi/Code/Cleanplex/scripts/deploy-prod.sh [--force]
set -euo pipefail

FORCE=0
if [ "${1:-}" = "--force" ]; then
  FORCE=1
fi

SRC="/Users/mnazmi/Code/Cleanplex"
DST="/opt/cleanplex"
RUN_USER="server"
LABEL="com.homeserv.cleanplex"
DB="/Users/server/.cleanplex/cleanplex.db"

# 1. Refuse to interrupt active playback unless --force is passed.
if [ "$FORCE" -eq 0 ]; then
  ACTIVE=$(curl -fsS --max-time 3 http://127.0.0.1:7979/api/sessions 2>/dev/null || true)
  if echo "$ACTIVE" | grep -q '"session_key"'; then
    echo "ACTIVE PLAYBACK DETECTED - skipping restart (pass --force to override):"
    echo "$ACTIVE"
    exit 2
  fi
fi

# 2. Sync code and built frontend static bundle to /opt/cleanplex.
rsync -a --delete \
  --exclude '.venv' \
  --exclude '.uv' \
  --exclude '.git' \
  --exclude 'node_modules' \
  --exclude '__pycache__' \
  --exclude '.pytest_cache' \
  --exclude '.DS_Store' \
  --exclude 'review-settings-*' \
  --exclude '.claude' \
  "${SRC}/" "${DST}/"

chown -R "${RUN_USER}:staff" "${DST}"

# 3. Reinstall package cleanly into prod venv (no dependency re-resolution).
sudo -u "${RUN_USER}" -H /opt/homebrew/bin/uv pip install --no-deps --reinstall --python "${DST}/.venv/bin/python" "${DST}"

# 4. Restart CleanPlex service and wait until HTTP is up.
launchctl kickstart -k "system/${LABEL}"
for _ in $(seq 1 30); do
  curl -fsS -o /dev/null --max-time 2 http://127.0.0.1:7979/ && break
  sleep 0.5
done
sleep 2

# 5. Restore most-segments-first queue order for pending Movies (library 1).
sudo -u "${RUN_USER}" "${DST}/.venv/bin/python" -c "
import sqlite3
conn = sqlite3.connect('${DB}')
conn.row_factory = sqlite3.Row
rows = conn.execute('''
    SELECT tv.id AS tv_id, j.id AS job_id, j.title,
           COALESCE((SELECT COUNT(*) FROM segments s WHERE s.plex_guid = j.plex_guid AND s.false_positive = 0), 0) AS active_segs
    FROM title_versions tv JOIN scan_jobs j ON j.plex_guid = tv.plex_guid
    WHERE j.library_id = '1' AND tv.status = 'pending' AND j.ignored = 0 AND tv.queue_pos IS NOT NULL
    ORDER BY active_segs DESC, tv.id DESC
''').fetchall()
for idx, r in enumerate(rows, start=1):
    conn.execute('UPDATE title_versions SET queue_pos = ? WHERE id = ?', (idx, r['tv_id']))
    conn.execute('UPDATE scan_jobs SET queue_pos = ? WHERE id = ?', (idx, r['job_id']))
conn.commit()
print(f'Queue restored: {len(rows)} pending Movies (top: {[r[\"title\"] for r in rows[:3]]})')
"

echo "Deploy complete:"
curl -fsS http://127.0.0.1:7979/api/sessions/scanner-status | "${DST}/.venv/bin/python" -c "import sys,json; d=json.load(sys.stdin); print({k:d.get(k) for k in ('paused','queue_size','active_scans')})"
for id in 32 1 3 26; do
  curl -fsS -H 'Accept-Encoding: gzip' -o /dev/null -w "lib ${id} (compact+gzip): HTTP %{http_code} %{time_total}s %{size_download}B\n" --max-time 10 "http://127.0.0.1:7979/api/libraries/${id}/titles?compact=1"
done
