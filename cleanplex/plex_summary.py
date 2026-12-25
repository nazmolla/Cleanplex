"""Describes a title's scan in its Plex summary and keeps that block current (#136).

The summary field is never locked (#259): the library's agent can still replace the plot. A Plex
refresh therefore wipes the block, and reconcile(), run on every library pass, puts it back.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timezone

import cleanplex.plex_client as plex_mod
from . import database as db
from . import events
from .importers._common import effective_severity
from .logger import get_logger

logger = get_logger(__name__)

# Coalesces a burst of edits (bulk deletes, a run of false-positive marks) into one write.
DEBOUNCE_S = 2.0
# reconcile() gives up for this pass after this many failed writes in a row (Plex is down or busy).
MAX_FAILURES = 3
_pending: dict[str, asyncio.Task] = {}

_SOURCE_NAMES = {"scanner": "NudeNet", "siglip": "SigLIP", "subtitles": "subtitles"}


def label_name(label: str) -> str:
    """FEMALE_BREAST_EXPOSED -> "exposed female breast"."""
    *noun, state = label.lower().split("_")
    return f"{state} {' '.join(noun)}" if noun else label.lower()


def local_time(stamp: str) -> str:
    """A SQLite UTC timestamp as local "YYYY-MM-DD HH:MM", the clock the server's owner reads."""
    try:
        parsed = datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return stamp[:16]
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M")


def duration_text(ms: int) -> str:
    """4m 12s, 1h 28m; seconds are dropped once the span is over an hour."""
    total = max(0, round(ms / 1000))
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"


def _covered_ms(segments: list[dict]) -> int:
    """Total time the segments cover, counting overlaps once (segments are sorted by start)."""
    covered = 0
    cursor = 0
    for seg in segments:
        start = max(seg["start_ms"], cursor)
        if seg["end_ms"] > start:
            covered += seg["end_ms"] - start
            cursor = seg["end_ms"]
    return covered


def describe(stats: dict) -> list[str]:
    """The lines of the Cleanplex block for one title, from db.get_summary_stats."""
    job, segments = stats["job"], stats["segments"]
    scanned = f"scanned {local_time(job['finished_at'])}" if job.get("finished_at") else "scanned"
    if not segments:
        return [f"Cleanplex scan: nothing found ({scanned})", *_review_lines(stats)]

    n = len(segments)
    lines = [f"Cleanplex scan: {n} segment{'s' if n != 1 else ''} found ({scanned})"]
    covered = _covered_ms(segments)
    runtime = int(job.get("duration_ms") or 0)
    share = f", {round(100 * covered / runtime)}% of the runtime ({duration_text(runtime)})" if runtime else ""
    lines.append(f"Flagged time: {duration_text(covered)}{share}")

    labels = Counter(
        label for seg in segments for label in dict.fromkeys(t.strip() for t in (seg["labels"] or "").split(",") if t.strip())
    )
    if labels:
        lines.append("Found: " + ", ".join(f"{label_name(lab)} ×{c}" for lab, c in labels.most_common()))
    severities = Counter(effective_severity(seg) for seg in segments)
    lines.append("Severity: " + ", ".join(f"{severities[s]} {s}" for s in ("high", "medium", "low", "minimal") if severities[s]))
    sources = Counter(_SOURCE_NAMES.get(seg["source"] or "scanner", "imported") for seg in segments)
    lines.append("From: " + ", ".join(f"{name} {c}" for name, c in sources.most_common()))
    lines.extend(_review_lines(stats))
    return lines


def _review_lines(stats: dict) -> list[str]:
    parts = []
    if stats["false_positives"]:
        n = stats["false_positives"]
        parts.append(f"{n} marked as false positive{'s' if n != 1 else ''}")
    if stats["relabeled"]:
        n = stats["relabeled"]
        parts.append(f"{n} label{'s' if n != 1 else ''} corrected")
    return [f"Reviewed: {', '.join(parts)}"] if parts else []


def block_for(stats: dict | None) -> str | None:
    """The block a title's Plex summary should carry, or None while there is no finished scan to describe."""
    if stats is None or stats["job"]["status"] != "done":
        return None
    return "\n".join(["[[CLEANPLEX]]", *describe(stats), "[[/CLEANPLEX]]"])


async def refresh_now(plex_guid: str) -> None:
    """Write the title's current description to Plex. Failure is only logged: reconcile() tries again."""
    try:
        stats = await db.get_summary_stats(plex_guid)
        block = block_for(stats)
        if block and stats["job"].get("rating_key"):
            await plex_mod.get_client().write_cleanplex_block(str(stats["job"]["rating_key"]), block)
    except Exception as exc:
        logger.warning("Could not update the Plex summary of %s: %s", plex_guid, exc)


async def _refresh_after_delay(plex_guid: str) -> None:
    await asyncio.sleep(DEBOUNCE_S)
    _pending.pop(plex_guid, None)
    await refresh_now(plex_guid)


def refresh_soon(plex_guid: str) -> None:
    """Schedule a debounced refresh; a newer call for the same title replaces a waiting one."""
    existing = _pending.pop(plex_guid, None)
    if existing and not existing.done():
        existing.cancel()
    _pending[plex_guid] = asyncio.create_task(_refresh_after_delay(plex_guid))


async def summary_loop() -> None:
    """Refresh a title's block whenever its segments change or its scan ends.

    Listening to the event bus covers every way a segment can change (delete, false positive, relabel,
    import, Hayaa, refinement) without each of them having to remember to call this module.
    """
    with events.subscribe() as queue:
        while True:
            event, data = await queue.get()
            if event in ("segments_changed", "scan_finished") and data.get("guid"):
                refresh_soon(data["guid"])


async def reconcile(client, items: list) -> int:
    """Write the block of every scanned title among *items* (one library's listing) whose summary lacks it
    or carries an old one; returns how many were written."""
    stats = await db.get_summary_stats_many([i.plex_guid for i in items])
    written = failures = 0
    for item in items:
        block = block_for(stats.get(item.plex_guid))
        if not block or block in (item.summary or ""):
            continue
        try:
            written += await client.write_cleanplex_block(item.rating_key, block)
            failures = 0
        except Exception as exc:
            logger.warning("Could not update the Plex summary of %s: %s", item.title, exc)
            failures += 1
            if failures >= MAX_FAILURES:
                break
    if written:
        logger.info("Updated the scan note in %d Plex summaries", written)
    return written
