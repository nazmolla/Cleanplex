"""The Cleanplex block in a title's Plex summary (#136)."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from cleanplex import database as db
from cleanplex import plex_summary
from cleanplex.plex_client import PlexClient

pytestmark = pytest.mark.usefixtures("setup_db")


@pytest.fixture(autouse=True)
def utc_clock(monkeypatch):
    """Timestamps are shown in local time; pin it so the expected text does not depend on the host."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


async def _title(status="done", duration_ms=5_280_000, rating_key="7"):
    await db.upsert_scan_job(plex_guid="g", title="T", file_path="/m.mkv", rating_key=rating_key,
                             library_id="l", library_title="L")
    async with db.get_connection() as conn:
        await conn.execute("UPDATE scan_jobs SET status=?, duration_ms=?, finished_at='2026-10-29 10:00:00' "
                           "WHERE plex_guid='g'", (status, duration_ms))
        await conn.commit()


async def _lines():
    return plex_summary.describe(await db.get_summary_stats("g"))


async def test_a_scanned_title_is_described_by_what_was_found():
    await _title()
    await db.insert_segment("g", "T", 100_000, 160_000, labels="FEMALE_BREAST_EXPOSED", severity="medium")
    await db.insert_segment("g", "T", 300_000, 330_000, labels="FEMALE_BREAST_EXPOSED,MALE_GENITALIA_EXPOSED",
                            severity="high", source="siglip")

    assert await _lines() == [
        "Cleanplex scan: 2 segments found (scanned 2026-10-29 10:00)",
        "Flagged time: 1m 30s, 2% of the runtime (1h 28m)",
        "Found: exposed female breast ×2, exposed male genitalia ×1",
        "Severity: 2 high",
        "From: NudeNet 1, SigLIP 1",
    ]


async def test_overlapping_segments_count_their_shared_time_once():
    await _title()
    await db.insert_segment("g", "T", 100_000, 200_000, labels="BUTTOCKS_EXPOSED")
    await db.insert_segment("g", "T", 150_000, 250_000, labels="BUTTOCKS_EXPOSED")
    assert "Flagged time: 2m 30s" in (await _lines())[1]


async def test_a_title_with_nothing_found_says_so():
    await _title()
    assert await _lines() == ["Cleanplex scan: nothing found (scanned 2026-10-29 10:00)"]


@pytest.mark.parametrize("status", ["pending", "scanning", "failed"])
async def test_only_a_finished_scan_gets_a_note(status):
    await _title(status=status)
    assert plex_summary.block_for(await db.get_summary_stats("g")) is None


async def test_false_positives_are_left_out_of_the_counts_and_reported_as_reviewed():
    await _title()
    keep = await db.insert_segment("g", "T", 10_000, 20_000, labels="BUTTOCKS_EXPOSED")
    wrong = await db.insert_segment("g", "T", 50_000, 60_000, labels="BUTTOCKS_EXPOSED")
    await db.mark_segment_false_positive(wrong)

    lines = await _lines()

    assert lines[0].startswith("Cleanplex scan: 1 segment found")
    assert lines[-1] == "Reviewed: 1 marked as false positive"
    assert keep


async def test_corrections_are_reported_and_the_new_label_is_the_one_shown():
    await _title()
    sid = await db.insert_segment("g", "T", 10_000, 20_000, labels="BUTTOCKS_EXPOSED", severity="medium")
    await db.relabel_segment(sid, ["FEMALE_BREAST_EXPOSED"])

    lines = await _lines()

    assert "Found: exposed female breast ×1" in lines
    assert lines[-1] == "Reviewed: 1 label corrected"


async def test_deleting_a_segment_changes_the_description():
    await _title()
    a = await db.insert_segment("g", "T", 10_000, 20_000, labels="BUTTOCKS_EXPOSED")
    await db.insert_segment("g", "T", 50_000, 60_000, labels="BUTTOCKS_EXPOSED")
    await db.delete_segment(a)
    assert (await _lines())[0].startswith("Cleanplex scan: 1 segment found")


async def test_unknown_title_has_no_stats():
    assert await db.get_summary_stats("nope") is None


@pytest.mark.parametrize("ms, text", [(0, "0s"), (59_000, "59s"), (252_000, "4m 12s"), (5_280_000, "1h 28m")])
def test_duration_text(ms, text):
    assert plex_summary.duration_text(ms) == text


# ── writing it ──────────────────────────────────────────────────────────────────

async def test_refresh_now_writes_the_described_lines_for_the_titles_rating_key():
    await _title()
    await db.insert_segment("g", "T", 10_000, 20_000, labels="BUTTOCKS_EXPOSED")
    client = MagicMock(write_cleanplex_block=AsyncMock(return_value=True))
    with patch.object(plex_summary.plex_mod, "get_client", return_value=client):
        await plex_summary.refresh_now("g")
    rating_key, block = client.write_cleanplex_block.call_args.args
    assert rating_key == "7" and "Cleanplex scan: 1 segment found" in block


async def test_refresh_now_skips_unknown_unscanned_and_keyless_titles():
    client = MagicMock(write_cleanplex_block=AsyncMock())
    with patch.object(plex_summary.plex_mod, "get_client", return_value=client):
        await plex_summary.refresh_now("unknown")
        await _title(rating_key="")
        await plex_summary.refresh_now("g")
        await _title(status="pending")
        await plex_summary.refresh_now("g")
    client.write_cleanplex_block.assert_not_called()


async def test_a_plex_failure_does_not_raise():
    await _title()
    with patch.object(plex_summary.plex_mod, "get_client", side_effect=RuntimeError("plex down")):
        await plex_summary.refresh_now("g")


async def test_a_burst_of_changes_becomes_one_write(monkeypatch):
    await _title()
    monkeypatch.setattr(plex_summary, "DEBOUNCE_S", 0.05)
    calls = []

    async def fake(guid):
        calls.append(guid)

    monkeypatch.setattr(plex_summary, "refresh_now", fake)
    for _ in range(5):
        plex_summary.refresh_soon("g")
    await asyncio.sleep(0.3)
    assert calls == ["g"]


# ── keeping it current ───────────────────────────────────────────────────────────

async def test_deleting_dismissing_and_relabelling_a_mark_updates_plex(http_client, monkeypatch):
    monkeypatch.setattr(plex_summary, "DEBOUNCE_S", 0.01)
    await _title()
    a, b, c = [await db.insert_segment("g", "T", n * 100_000, n * 100_000 + 10_000, labels="BUTTOCKS_EXPOSED")
               for n in (1, 2, 3)]
    client = MagicMock(write_cleanplex_block=AsyncMock(return_value=True))
    loop = asyncio.create_task(plex_summary.summary_loop())
    await asyncio.sleep(0)
    seen = []
    try:
        with patch.object(plex_summary.plex_mod, "get_client", return_value=client):
            for call in (
                lambda: http_client.delete(f"/api/segments/{a}"),
                lambda: http_client.post(f"/api/segments/{b}/false-positive", json={"false_positive": True}),
                lambda: http_client.put(f"/api/segments/{c}/labels", json={"labels": ["FEMALE_BREAST_EXPOSED"]}),
            ):
                response = await call()
                assert response.status_code == 200, response.text
                await asyncio.sleep(0.2)
                seen.append(client.write_cleanplex_block.call_args.args[1])
    finally:
        loop.cancel()
    assert "2 segments found" in seen[0]
    assert "1 segment found" in seen[1] and "1 marked as false positive" in seen[1]
    assert "exposed female breast" in seen[2] and "1 label corrected" in seen[2]


async def test_reconcile_writes_only_titles_whose_note_is_missing_or_old():
    await _title()
    block = plex_summary.block_for(await db.get_summary_stats("g"))
    client = MagicMock(write_cleanplex_block=AsyncMock(return_value=True))

    def item(guid, summary):
        return SimpleNamespace(plex_guid=guid, rating_key="7", title="T", summary=summary)

    assert await plex_summary.reconcile(client, [item("g", f"Plot.\n\n{block}"), item("unscanned", "Plot.")]) == 0
    client.write_cleanplex_block.assert_not_called()
    assert await plex_summary.reconcile(client, [item("g", "Plot, after a Plex refresh.")]) == 1


async def test_reconcile_gives_up_when_plex_keeps_failing():
    await _title()
    client = MagicMock(write_cleanplex_block=AsyncMock(side_effect=RuntimeError("down")))
    items = [SimpleNamespace(plex_guid="g", rating_key="7", title="T", summary="")] * 10
    assert await plex_summary.reconcile(client, items) == 0
    assert client.write_cleanplex_block.await_count == plex_summary.MAX_FAILURES


# ── the Plex client side ────────────────────────────────────────────────────────

def _client(summary, locked=None):
    puts = []

    def handler(request):
        if request.method == "PUT":
            puts.append(request.url)
            return httpx.Response(200)
        item = {"ratingKey": "7", "type": "movie", "librarySectionID": 3, "summary": summary}
        if locked is not None:
            item["Field"] = [{"name": "summary", "locked": locked}]
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [item]}})

    c = PlexClient("http://plex", "t")
    c._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return c, puts


NEW = "[[CLEANPLEX]]\nCleanplex scan: 3 segments found\n[[/CLEANPLEX]]"


async def test_an_unchanged_block_is_not_written_again():
    c, puts = _client(f"Plot.\n\n{NEW}")
    assert await c.write_cleanplex_block("7", NEW) is False
    assert puts == []


async def test_a_changed_block_replaces_the_old_one_keeps_the_plot_and_never_locks_it():
    c, puts = _client("Plot.\n\n[[CLEANPLEX]]\nCleanplex scan: nothing found\n[[/CLEANPLEX]]")
    assert await c.write_cleanplex_block("7", NEW) is True
    assert puts[0].path == "/library/sections/3/all"
    assert puts[0].params["summary.value"] == f"Plot.\n\n{NEW}"
    assert puts[0].params["summary.locked"] == "0" and puts[0].params["id"] == "7"


async def test_a_summary_the_user_locked_stays_locked():
    c, puts = _client("My own text.", locked=True)
    await c.write_cleanplex_block("7", NEW)
    assert puts[0].params["summary.locked"] == "1"


def test_local_time_converts_from_utc(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    assert plex_summary.local_time("2026-10-29 14:00:00") == "2026-10-29 10:00"


def test_local_time_keeps_an_unparseable_stamp_readable():
    assert plex_summary.local_time("yesterday-ish") == "yesterday-ish"
