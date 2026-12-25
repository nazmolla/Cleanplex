"""Remove the old Cleanplex scan block from Plex summaries and unlock them (issue #259).

Cleanplex used to write a "[[CLEANPLEX]]" block into each scanned title's Plex summary, and that write
locked the field, so the library's agent could no longer update the plot. This script finds every movie and
episode that still carries the block, writes the summary back without it, unlocks the field and asks Plex to
refresh the item, so the agent fills the plot in again.

    python scripts/remove-plex-summary-blocks.py --dry-run
    python scripts/remove-plex-summary-blocks.py --limit 3            # try a few first
    python scripts/remove-plex-summary-blocks.py --rating-key 75020   # one item
    python scripts/remove-plex-summary-blocks.py                      # everything

The Plex URL and token come from the Cleanplex database ($CLEANPLEX_DATA/cleanplex.db, ~/.cleanplex otherwise),
as for the server. Every original summary is saved first to a JSON file (--backup), keyed by rating key.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

from cleanplex import database as db
from cleanplex.config import Config
from cleanplex.plex_client import PlexClient

# Pause between items so a large library's refreshes do not flood Plex and its agents at once.
PAUSE_S = 0.2


async def _run(args: argparse.Namespace) -> None:
    db.set_db_path(args.db)
    config = await Config.load()
    if not config.is_configured():
        raise SystemExit(f"{args.db}: Plex is not configured")
    client = PlexClient(config.plex_url, config.plex_token)

    found = await client.find_cleanplex_summaries()
    if args.rating_key:
        found = [f for f in found if f["rating_key"] in set(args.rating_key)]
    if args.limit:
        found = found[: args.limit]
    print(f"{len(found)} item(s) carry a Cleanplex block")
    if args.dry_run:
        for item in found[:20]:
            print(f"  {item['rating_key']}  {item['title']}")
        return

    backup = Path(args.backup or f"plex-summary-blocks-{time.strftime('%Y%m%d-%H%M%S')}.json")
    previous = json.loads(backup.read_text()) if backup.exists() else {}
    previous.update({f["rating_key"]: f for f in found})
    backup.write_text(json.dumps(previous, ensure_ascii=False, indent=1))
    print(f"Original summaries saved to {backup}")

    done = failed = 0
    for item in found:
        try:
            await client.remove_cleanplex_summary(item, refresh=not args.no_refresh)
            done += 1
        except Exception as exc:
            failed += 1
            print(f"  failed {item['rating_key']} {item['title']}: {exc}")
        await asyncio.sleep(PAUSE_S)
    print(f"Cleaned {done}, failed {failed}")


def main() -> None:
    default = Path(os.environ.get("CLEANPLEX_DATA", Path.home() / ".cleanplex")) / "cleanplex.db"
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=default, help=f"Cleanplex database (default: {default})")
    parser.add_argument("--dry-run", action="store_true", help="list what would change and exit")
    parser.add_argument("--limit", type=int, help="clean at most this many items")
    parser.add_argument("--rating-key", action="append", help="clean only this item (repeatable)")
    parser.add_argument("--backup", help="JSON file for the original summaries (added to if it exists)")
    parser.add_argument("--no-refresh", action="store_true", help="unlock and clean without refreshing metadata")
    args = parser.parse_args()
    if not args.db.exists():
        parser.error(f"database not found: {args.db}")
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
