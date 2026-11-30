"""Merging overlapping segments from different sources without losing provenance."""

from __future__ import annotations

from cleanplex import database as db


def _seg(start: int, end: int) -> dict:
    return {
        "start_ms": start,
        "end_ms": end,
        "category": "nudity",
        "severity": "medium",
        "action": "skip",
        "channel": "both",
    }


async def test_merge_keeps_both_sources_and_the_union_of_the_range(setup_db):
    await db.upsert_scan_job(
        plex_guid="g", title="T", file_path="/m.mkv", rating_key="1",
        library_id="l", library_title="L",
    )
    await db.insert_segments_bulk("g", "T", [_seg(1_000, 5_000)], source="scanner")
    await db.insert_segments_bulk(
        "g", "T", [_seg(4_000, 8_000)], source="videoskip:776"
    )

    removed = await db.merge_segments_for_guid("g")

    assert removed == 1
    rows = await db.get_segments_for_guid("g")
    assert len(rows) == 1
    assert (rows[0]["start_ms"], rows[0]["end_ms"]) == (1_000, 8_000)
    assert set(rows[0]["sources"].split(",")) == {"scanner", "videoskip:776"}


async def test_merge_does_not_join_different_categories(setup_db):
    await db.upsert_scan_job(
        plex_guid="g", title="T", file_path="/m.mkv", rating_key="1",
        library_id="l", library_title="L",
    )
    await db.insert_segments_bulk("g", "T", [_seg(1_000, 5_000)], source="scanner")
    violence = _seg(2_000, 6_000)
    violence["category"] = "violence"
    await db.insert_segments_bulk("g", "T", [violence], source="videoskip:776")

    assert await db.merge_segments_for_guid("g") == 0
    assert len(await db.get_segments_for_guid("g")) == 2
