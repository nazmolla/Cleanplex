"""A rescan must not destroy segments it cannot recreate."""

from __future__ import annotations

from cleanplex import database as db
from cleanplex import segment_files


def _seg(start: int) -> dict:
    return {
        "start_ms": start,
        "end_ms": start + 1_000,
        "category": "nudity",
        "severity": "high",
        "action": "skip",
        "channel": "both",
    }


async def test_rescan_deletes_only_generated_segments(setup_db):
    await db.upsert_scan_job(
        plex_guid="g", title="T", file_path="/m.mkv", rating_key="1",
        library_id="l", library_title="L",
    )
    for offset, source in enumerate(
        ["scanner", "siglip", "subtitles", "skp", "videoskip:776"]
    ):
        await db.insert_segments_bulk(
            "g", "T", [_seg(offset * 10_000)], source=source
        )

    deleted = await segment_files.delete_generated_segments_for_guid("g")

    assert deleted == 2
    remaining = await db.get_segments_for_guid("g")
    assert {seg["source"] for seg in remaining} == {
        "subtitles", "skp", "videoskip:776"
    }
