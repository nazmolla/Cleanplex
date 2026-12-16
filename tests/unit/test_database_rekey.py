"""Titles whose Plex guid changes keep their scans instead of being rescanned (rekey_moved_titles)."""

from __future__ import annotations

import pytest

from cleanplex import database as db

pytestmark = pytest.mark.usefixtures("setup_db")


async def _title(guid: str, rk: str, status: str = "done", lib: str = "1") -> None:
    await db.upsert_scan_jobs_batch([{
        "plex_guid": guid, "title": "Film", "file_path": f"/m/{rk}.mkv", "rating_key": rk,
        "library_id": lib, "library_title": "Movies",
        "versions": [{"plex_media_id": "m" + rk, "file_path": f"/m/{rk}.mkv"}],
    }])
    await db.update_scan_job_status(guid, status, progress=1.0 if status == "done" else 0.0)


async def _guid_rows(guid: str) -> dict[str, int]:
    out = {}
    async with db.get_connection() as conn:
        for table in ("scan_jobs", "title_versions", "segments"):
            rows = await conn.execute_fetchall(f"SELECT COUNT(*) AS n FROM {table} WHERE plex_guid=?", (guid,))
            out[table] = rows[0]["n"]
    return out


async def test_guid_change_moves_scan_and_segments_to_the_new_guid():
    await _title("plex://movie/abc", "75159")
    await db.insert_segment("plex://movie/abc", "Film", 0, 5000, 0.9)

    moved, held = await db.rekey_moved_titles("1", [("75159", "imdb://tt0078846")])

    assert moved == {"plex://movie/abc": "imdb://tt0078846"} and held == {}
    assert await _guid_rows("plex://movie/abc") == {"scan_jobs": 0, "title_versions": 0, "segments": 0}
    new = await _guid_rows("imdb://tt0078846")
    assert new["scan_jobs"] == 1 and new["segments"] == 1 and new["title_versions"] >= 1
    job = (await db.get_scan_jobs_by_guids(["imdb://tt0078846"]))["imdb://tt0078846"]
    assert job["status"] == "done"
    # The moved title is not stale any more, so the sync removes nothing.
    assert await db.remove_titles_not_in("1", ["imdb://tt0078846"]) == 0


async def test_unchanged_or_still_listed_guid_is_left_alone():
    await _title("imdb://tt1", "10")
    await _title("imdb://tt2", "11")
    # tt2 is still listed (under another rating key), so it did not move.
    moved, held = await db.rekey_moved_titles("1", [("10", "imdb://tt1"), ("11", "imdb://tt9"), ("12", "imdb://tt2")])
    assert moved == {} and held == {}


async def test_title_mid_scan_is_held_not_moved():
    await _title("local://75720", "75720", status="scanning")
    moved, held = await db.rekey_moved_titles("1", [("75720", "imdb://tt0066341")])
    assert moved == {} and held == {"local://75720": "imdb://tt0066341"}
    assert (await _guid_rows("local://75720"))["scan_jobs"] == 1


async def test_empty_duplicate_under_new_guid_is_replaced_but_a_scanned_one_is_kept():
    await _title("plex://movie/a", "1")
    await _title("imdb://ttA", "1x", status="pending")  # added by an older sync, never scanned
    await _title("plex://movie/b", "2")
    await _title("imdb://ttB", "2x")  # already scanned under the new guid

    moved, _ = await db.rekey_moved_titles("1", [("1", "imdb://ttA"), ("2", "imdb://ttB")])

    assert moved == {"plex://movie/a": "imdb://ttA"}
    job = (await db.get_scan_jobs_by_guids(["imdb://ttA"]))["imdb://ttA"]
    assert job["status"] == "done" and job["rating_key"] == "1"
    assert (await _guid_rows("plex://movie/b"))["scan_jobs"] == 1


async def test_other_libraries_and_empty_listings_are_untouched():
    await _title("plex://movie/x", "5", lib="2")
    assert await db.rekey_moved_titles("1", [("5", "imdb://ttX")]) == ({}, {})
    assert await db.rekey_moved_titles("2", []) == ({}, {})
    assert (await _guid_rows("plex://movie/x"))["scan_jobs"] == 1
