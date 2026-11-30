"""Unit tests for database.py — all queries run against a real in-memory SQLite file."""

from __future__ import annotations

import pytest

from cleanplex import database as db
from cleanplex.importers._common import CATEGORIES
from cleanplex.user_profiles import PROFILES


pytestmark = pytest.mark.usefixtures("setup_db")


# ── Settings ───────────────────────────────────────────────────────────────────

async def test_get_setting_returns_default():
    val = await db.get_setting("plex_url")
    assert val == ""


async def test_set_and_get_setting():
    await db.set_setting("plex_url", "http://localhost:32400")
    assert await db.get_setting("plex_url") == "http://localhost:32400"


async def test_set_setting_overwrites_existing():
    await db.set_setting("plex_url", "http://first")
    await db.set_setting("plex_url", "http://second")
    assert await db.get_setting("plex_url") == "http://second"


async def test_get_setting_returns_fallback_for_missing_key():
    result = await db.get_setting("nonexistent_key", default="fallback")
    assert result == "fallback"


async def test_update_settings_writes_multiple_keys():
    await db.update_settings({"plex_url": "http://a", "plex_token": "tok123"})
    assert await db.get_setting("plex_url") == "http://a"
    assert await db.get_setting("plex_token") == "tok123"


async def test_get_all_settings_returns_dict():
    settings = await db.get_all_settings()
    assert isinstance(settings, dict)
    # init_db seeds DEFAULT_SETTINGS
    assert "plex_url" in settings
    assert "confidence_threshold" in settings


# ── User Filters ───────────────────────────────────────────────────────────────

async def test_upsert_and_get_user_filter():
    await db.upsert_user_filter("alice", enabled=True)
    row = await db.get_user_filter("alice")
    assert row is not None
    assert row["plex_username"] == "alice"
    assert row["enabled"] == 1


async def test_get_user_filter_returns_none_for_missing():
    result = await db.get_user_filter("nobody")
    assert result is None


async def test_upsert_user_filter_disables():
    await db.upsert_user_filter("bob", enabled=True)
    await db.upsert_user_filter("bob", enabled=False)
    row = await db.get_user_filter("bob")
    assert row["enabled"] == 0


async def test_get_all_user_filters_returns_list():
    await db.upsert_user_filter("alice", enabled=True)
    await db.upsert_user_filter("bob", enabled=False)
    filters = await db.get_all_user_filters()
    usernames = [f["plex_username"] for f in filters]
    assert "alice" in usernames
    assert "bob" in usernames


# ── Segments ───────────────────────────────────────────────────────────────────

async def test_insert_and_get_segments_for_guid():
    seg_id = await db.insert_segment(
        plex_guid="guid-1",
        title="Test Movie",
        start_ms=1000,
        end_ms=5000,
        confidence=0.9,
        labels="NUDITY",
    )
    assert seg_id > 0

    rows = await db.get_segments_for_guid("guid-1")
    assert len(rows) == 1
    assert rows[0]["start_ms"] == 1000
    assert rows[0]["end_ms"] == 5000
    assert rows[0]["labels"] == "NUDITY"


async def test_get_segments_for_guid_returns_empty_for_unknown():
    rows = await db.get_segments_for_guid("unknown-guid")
    assert rows == []


async def test_get_segments_ordered_by_start_ms():
    await db.insert_segment("guid-ord", "T", start_ms=5000, end_ms=6000)
    await db.insert_segment("guid-ord", "T", start_ms=1000, end_ms=2000)
    rows = await db.get_segments_for_guid("guid-ord")
    assert rows[0]["start_ms"] == 1000
    assert rows[1]["start_ms"] == 5000


async def test_count_segments_for_guid():
    await db.insert_segment("guid-cnt", "T", start_ms=0, end_ms=1000)
    await db.insert_segment("guid-cnt", "T", start_ms=2000, end_ms=3000)
    count = await db.count_segments_for_guid("guid-cnt")
    assert count == 2


async def test_count_segments_for_guid_returns_zero_when_none():
    count = await db.count_segments_for_guid("no-such-guid")
    assert count == 0


async def test_delete_segment_removes_row():
    seg_id = await db.insert_segment("guid-del", "T", start_ms=0, end_ms=1000)
    deleted = await db.delete_segment(seg_id)
    assert deleted is True
    rows = await db.get_segments_for_guid("guid-del")
    assert rows == []


async def test_delete_segment_returns_false_for_missing():
    deleted = await db.delete_segment(99999)
    assert deleted is False


async def test_delete_segments_for_guid_clears_all():
    await db.insert_segment("guid-bulk", "T", start_ms=0, end_ms=1000)
    await db.insert_segment("guid-bulk", "T", start_ms=2000, end_ms=3000)
    count = await db.delete_segments_for_guid("guid-bulk")
    assert count == 2
    assert await db.get_segments_for_guid("guid-bulk") == []


async def test_get_segment_by_id():
    seg_id = await db.insert_segment("guid-id", "T", start_ms=100, end_ms=200, confidence=0.75)
    row = await db.get_segment_by_id(seg_id)
    assert row is not None
    assert row["confidence"] == pytest.approx(0.75)


async def test_get_segment_by_id_returns_none_for_missing():
    row = await db.get_segment_by_id(99999)
    assert row is None


async def test_get_segments_grouped_by_title():
    await db.insert_segment("guid-grp-1", "Movie A", start_ms=0, end_ms=1000)
    await db.insert_segment("guid-grp-2", "Movie B", start_ms=0, end_ms=1000)
    await db.insert_segment("guid-grp-2", "Movie B", start_ms=2000, end_ms=3000)
    groups = await db.get_segments_grouped_by_title()
    counts = {g["plex_guid"]: g["segment_count"] for g in groups}
    assert counts["guid-grp-1"] == 1
    assert counts["guid-grp-2"] == 2


# ── Scan Jobs ──────────────────────────────────────────────────────────────────

async def _make_job(guid: str = "guid-job", title: str = "Movie", status: str = "pending"):
    await db.upsert_scan_job(
        plex_guid=guid,
        title=title,
        file_path=f"/media/{guid}.mkv",
        rating_key="100",
        library_id="1",
        library_title="Movies",
    )
    if status != "pending":
        await db.update_scan_job_status(guid, status)


async def test_upsert_scan_job_creates_job():
    await _make_job()
    job = await db.get_scan_job_by_guid("guid-job")
    assert job is not None
    assert job["title"] == "Movie"
    assert job["status"] == "pending"


async def test_upsert_scan_job_is_idempotent():
    await _make_job()
    await _make_job()  # second call with same guid should be a no-op (INSERT OR IGNORE)
    jobs = await db.get_scan_jobs()
    guids = [j["plex_guid"] for j in jobs if j["plex_guid"] == "guid-job"]
    assert len(guids) == 1


async def test_get_scan_job_by_guid_returns_none_for_missing():
    result = await db.get_scan_job_by_guid("nonexistent")
    assert result is None


async def test_update_scan_job_status_scanning():
    await _make_job("guid-scan")
    await db.update_scan_job_status("guid-scan", "scanning", progress=0.4)
    job = await db.get_scan_job_by_guid("guid-scan")
    assert job["status"] == "scanning"
    assert job["progress"] == pytest.approx(0.4)
    assert job["started_at"] is not None


async def test_update_scan_job_status_done():
    await _make_job("guid-done")
    await db.update_scan_job_status("guid-done", "done", progress=1.0)
    job = await db.get_scan_job_by_guid("guid-done")
    assert job["status"] == "done"
    assert job["finished_at"] is not None


async def test_update_scan_job_status_failed_with_error():
    await _make_job("guid-fail")
    await db.update_scan_job_status("guid-fail", "failed", error_msg="ffmpeg died")
    job = await db.get_scan_job_by_guid("guid-fail")
    assert job["status"] == "failed"
    assert job["error_msg"] == "ffmpeg died"


async def test_reset_scan_job():
    await _make_job("guid-reset")
    await db.update_scan_job_status("guid-reset", "done", progress=1.0)
    await db.reset_scan_job("guid-reset")
    job = await db.get_scan_job_by_guid("guid-reset")
    assert job["status"] == "pending"
    assert job["progress"] == 0


async def test_set_force_scan():
    await _make_job("guid-force")
    await db.set_force_scan("guid-force", True)
    job = await db.get_scan_job_by_guid("guid-force")
    assert job["force_scan"] == 1


async def test_set_ignored():
    await _make_job("guid-ignore")
    await db.set_ignored("guid-ignore", True)
    job = await db.get_scan_job_by_guid("guid-ignore")
    assert job["ignored"] == 1


async def test_get_scan_jobs_by_guids_returns_dict():
    await _make_job("guid-batch-1", "Title A")
    await _make_job("guid-batch-2", "Title B")
    result = await db.get_scan_jobs_by_guids(["guid-batch-1", "guid-batch-2"])
    assert set(result.keys()) == {"guid-batch-1", "guid-batch-2"}
    assert result["guid-batch-1"]["title"] == "Title A"


async def test_get_scan_jobs_by_guids_empty_input_returns_empty():
    result = await db.get_scan_jobs_by_guids([])
    assert result == {}


async def test_get_scan_jobs_by_guids_ignores_missing():
    await _make_job("guid-exists")
    result = await db.get_scan_jobs_by_guids(["guid-exists", "guid-missing"])
    assert "guid-exists" in result
    assert "guid-missing" not in result


async def test_get_scan_jobs_by_library():
    await db.upsert_scan_job(
        plex_guid="lib-guid-1",
        title="Film",
        file_path="/f.mkv",
        rating_key="1",
        library_id="lib99",
        library_title="Cinema",
    )
    jobs = await db.get_scan_jobs_by_library("lib99")
    assert len(jobs) == 1
    assert jobs[0]["plex_guid"] == "lib-guid-1"


async def test_get_segment_counts_for_library():
    await db.upsert_scan_job(
        plex_guid="seg-count-guid",
        title="X",
        file_path="/x.mkv",
        rating_key="2",
        library_id="lib-seg",
        library_title="L",
    )
    await db.insert_segment("seg-count-guid", "X", start_ms=0, end_ms=1000)
    await db.insert_segment("seg-count-guid", "X", start_ms=2000, end_ms=3000)
    counts = await db.get_segment_counts_for_library("lib-seg")
    assert counts.get("seg-count-guid") == 2


# ── get_segments_by_rating_key ─────────────────────────────────────────────────

async def test_get_segments_by_rating_key():
    await db.upsert_scan_job(
        plex_guid="rk-guid",
        title="R",
        file_path="/r.mkv",
        rating_key="rk42",
        library_id="1",
        library_title="L",
    )
    await db.insert_segment("rk-guid", "R", start_ms=0, end_ms=1000)
    rows = await db.get_segments_by_rating_key("rk42")
    assert len(rows) == 1
    assert rows[0]["plex_guid"] == "rk-guid"


async def test_get_segments_by_rating_key_returns_empty_for_unknown():
    rows = await db.get_segments_by_rating_key("no-such-rk")
    assert rows == []


# ── get_local_library_for_sync ─────────────────────────────────────────────────

async def test_get_local_library_for_sync_groups_by_guid():
    await db.upsert_scan_job(
        plex_guid="sync-guid",
        title="Sync Movie",
        file_path="/sync.mkv",
        rating_key="99",
        library_id="1",
        library_title="L",
    )
    await db.update_scan_job_status("sync-guid", "done")
    await db.insert_segment("sync-guid", "Sync Movie", start_ms=0, end_ms=1000)
    await db.insert_segment("sync-guid", "Sync Movie", start_ms=2000, end_ms=3000)

    result = await db.get_local_library_for_sync()
    guids = [r["plex_guid"] for r in result]
    assert "sync-guid" in guids
    item = next(r for r in result if r["plex_guid"] == "sync-guid")
    assert item["segments_count"] == 2
    assert len(item["segments"]) == 2


async def test_get_local_library_for_sync_excludes_non_done_jobs():
    await db.upsert_scan_job(
        plex_guid="pending-guid",
        title="Pending",
        file_path="/p.mkv",
        rating_key="50",
        library_id="1",
        library_title="L",
    )
    # Status left as 'pending'
    result = await db.get_local_library_for_sync()
    guids = [r["plex_guid"] for r in result]
    assert "pending-guid" not in guids


async def test_get_local_library_for_sync_job_with_no_segments():
    await db.upsert_scan_job(
        plex_guid="no-segs-guid",
        title="Empty",
        file_path="/e.mkv",
        rating_key="51",
        library_id="1",
        library_title="L",
    )
    await db.update_scan_job_status("no-segs-guid", "done")
    result = await db.get_local_library_for_sync()
    item = next((r for r in result if r["plex_guid"] == "no-segs-guid"), None)
    assert item is not None
    assert item["segments_count"] == 0


# ── Background Jobs ────────────────────────────────────────────────────────────

async def test_create_and_get_bg_job():
    job_id = await db.create_bg_job("upload")
    job = await db.get_bg_job(job_id)
    assert job is not None
    assert job["job_type"] == "upload"
    assert job["status"] == "running"


async def test_get_bg_job_returns_none_for_missing():
    result = await db.get_bg_job(99999)
    assert result is None


async def test_update_bg_job_status_and_progress():
    job_id = await db.create_bg_job("upload")
    await db.update_bg_job(job_id, status="completed", progress=100)
    job = await db.get_bg_job(job_id)
    assert job["status"] == "completed"
    assert job["progress_percent"] == 100
    assert job["completed_at"] is not None


async def test_update_bg_job_error():
    job_id = await db.create_bg_job("upload")
    await db.update_bg_job(job_id, status="failed", error="disk full")
    job = await db.get_bg_job(job_id)
    assert job["error_message"] == "disk full"


# ── Segment Library Entries ────────────────────────────────────────────────────

# ── Category pref backfill (issue #77) ─────────────────────────────────────────

async def test_backfill_adds_missing_categories_at_adults_default():
    await db.upsert_user_category_pref("alice", "language", 1, "mute")

    added = await db.backfill_user_category_prefs()
    prefs = await db.get_user_category_prefs("alice")

    assert added == len(CATEGORIES) - 1
    assert set(prefs) == set(CATEGORIES)
    assert prefs["language"] == {"level": 1, "action": "mute"}
    assert all(p["level"] == PROFILES["adults"][c]["level"]
               for c, p in prefs.items() if c != "language")


async def test_backfill_keeps_explicit_off_rows():
    await db.upsert_user_category_pref("alice", "violence", 0)

    await db.backfill_user_category_prefs()

    assert (await db.get_user_category_prefs("alice"))["violence"]["level"] == 0


async def test_backfill_is_idempotent():
    await db.upsert_user_category_pref("alice", "nudity", 2)

    await db.backfill_user_category_prefs()

    assert await db.backfill_user_category_prefs() == 0
    assert await db.get_missing_user_category_prefs() == []


async def test_backfill_leaves_users_without_prefs_alone():
    await db.upsert_user_filter("bob", True)

    assert await db.backfill_user_category_prefs() == 0
    assert await db.get_user_category_prefs("bob") == {}


async def test_init_db_backfills_existing_users():
    await db.upsert_user_category_pref("alice", "nudity", 2)

    await db.init_db()

    assert set(await db.get_user_category_prefs("alice")) == set(CATEGORIES)


async def test_skip_event_range_with_no_matches_returns_empty():
    from datetime import datetime

    await db.record_skip_event(plex_guid="g")

    window = (datetime(2000, 1, 1), datetime(2000, 1, 2))
    assert await db.get_skip_events(50, 0, *window) == []
    assert await db.count_skip_events(*window) == 0


async def test_reset_scan_jobs_marks_matching_jobs_pending():
    for guid in ("a", "b"):
        await db.upsert_scan_job(plex_guid=guid, title=guid, file_path=f"/{guid}", rating_key="1",
                                 library_id="lib", library_title="Lib")
        await db.update_scan_job_status(guid, "done")

    assert await db.reset_scan_jobs(["a", "b", "missing"]) == 2
    assert (await db.get_scan_job_by_guid("a"))["status"] == "pending"


async def test_reset_scan_jobs_with_empty_list_does_nothing():
    assert await db.reset_scan_jobs([]) == 0


async def test_reset_interrupted_scans_returns_scanning_jobs_to_pending():
    for guid, status in (("a", "scanning"), ("b", "done"), ("c", "scanning")):
        await db.upsert_scan_job(plex_guid=guid, title=guid, file_path=f"/{guid}", rating_key="1",
                                 library_id="lib", library_title="Lib")
        await db.update_scan_job_status(guid, status)

    assert await db.reset_interrupted_scans() == 2
    assert (await db.get_scan_job_by_guid("a"))["status"] == "pending"
    assert (await db.get_scan_job_by_guid("b"))["status"] == "done"


async def test_reset_interrupted_scans_with_nothing_scanning_does_nothing():
    assert await db.reset_interrupted_scans() == 0


# ── Thumbnail time (#133) ──────────────────────────────────────────────────────

async def test_insert_segment_stores_the_thumbnail_time():
    await db.upsert_scan_job(plex_guid="g", title="T", file_path="/m.mkv", rating_key="1",
                             library_id="l", library_title="L")
    sid = await db.insert_segment("g", "T", 10_000, 20_000, thumbnail_ms=12_500)
    assert (await db.get_segment_by_id(sid))["thumbnail_ms"] == 12_500


async def test_thumbnail_time_is_null_when_not_given():
    await db.upsert_scan_job(plex_guid="g", title="T", file_path="/m.mkv", rating_key="1",
                             library_id="l", library_title="L")
    sid = await db.insert_segment("g", "T", 10_000, 20_000)
    assert (await db.get_segment_by_id(sid))["thumbnail_ms"] is None


async def test_upsert_scan_jobs_batch_inserts_only_new_jobs_in_one_call():
    await db.upsert_scan_job("old", "Old", "/m/old.mkv", "1", "l", "L")
    jobs = [
        {"plex_guid": g, "title": g, "file_path": f"/m/{g}.mkv", "rating_key": "2",
         "library_id": "l", "library_title": "L"}
        for g in ("old", "a", "b")
    ]
    assert await db.upsert_scan_jobs_batch(jobs) == 2
    assert set(await db.get_scan_jobs_by_guids(["old", "a", "b", "zz"])) == {"old", "a", "b"}


async def test_upsert_scan_jobs_batch_persists_external_ids():
    """A library sync must store the IMDb/TMDB ids the external lookups match on."""
    await db.upsert_scan_jobs_batch([{
        "plex_guid": "ext", "title": "Film", "file_path": "/m/film.mkv", "rating_key": "1",
        "library_id": "l", "library_title": "L", "imdb_id": "tt123", "tmdb_id": "456",
    }])

    job = await db.get_scan_job_by_guid("ext")
    assert job["imdb_id"] == "tt123"
    assert job["tmdb_id"] == "456"


async def test_refresh_backfills_external_ids_without_clearing_them():
    """Older rows gain ids on the next sync; an empty Plex value must not erase them."""
    await db.upsert_scan_job(
        "old", "Old", "/m/old.mkv", "1", "l", "L", imdb_id="tt1", tmdb_id="11",
    )
    await db.refresh_scan_job_metadata_batch([
        ("old", "New", "/m/old.mkv", "1", "", None, "", "", "[]", "tt2", "22"),
    ])
    job = await db.get_scan_job_by_guid("old")
    assert job["imdb_id"] == "tt2"
    assert job["tmdb_id"] == "22"

    await db.refresh_scan_job_metadata_batch([
        ("old", "New", "/m/old.mkv", "1", "", None, "", "", "[]", "", ""),
    ])
    job = await db.get_scan_job_by_guid("old")
    assert job["imdb_id"] == "tt2"
    assert job["tmdb_id"] == "22"


async def test_upsert_scan_jobs_batch_returns_zero_for_empty_input():
    assert await db.upsert_scan_jobs_batch([]) == 0


async def test_get_scan_jobs_by_guids_spans_multiple_chunks():
    await db.upsert_scan_jobs_batch([
        {"plex_guid": f"g{i}", "title": "t", "file_path": "/m", "rating_key": "1",
         "library_id": "l", "library_title": "L"}
        for i in range(1200)
    ])
    assert len(await db.get_scan_jobs_by_guids([f"g{i}" for i in range(1200)])) == 1200


async def test_get_segments_for_guids_with_setting_returns_all_guids_and_the_setting():
    for guid in ("a", "b"):
        await db.insert_segment(guid, "T", 0, 500, 0.9)
    await db.set_setting("scan_labels", '["X"]')
    segs, value = await db.get_segments_for_guids_with_setting(["a", "b", "zz"], "scan_labels", "[]")
    assert [s["plex_guid"] for s in segs] == ["a", "b"] and value == '["X"]'


async def test_get_segments_for_guids_with_setting_falls_back_to_default_when_empty():
    assert await db.get_segments_for_guids_with_setting([], "nope", "[]") == ([], "[]")


async def test_fail_unfinished_bg_jobs_marks_running_and_queued_only():
    assert await db.fail_unfinished_bg_jobs("restart") == 0


# ── DB-backed scan queue (#174) ───────────────────────────────────────────────

async def _qjob(guid, **kw):
    await db.upsert_scan_job(guid, guid, f"/{guid}.mkv", kw.pop("rating_key", "1"), "lib", "L", **kw)


async def _queue_guids():
    return [j["plex_guid"] for j in await db.get_queued_scan_jobs()]


async def test_queue_scan_jobs_appends_in_order_and_keeps_existing_positions():
    for g in ("a", "b", "c"):
        await _qjob(g)
    assert await db.queue_scan_jobs(["b", "a"]) == 2
    assert await db.queue_scan_jobs(["c", "b"]) == 1  # b is already queued
    assert await _queue_guids() == ["b", "a", "c"]


async def test_queue_scan_jobs_to_end_moves_an_already_queued_job_last():
    for g in ("a", "b"):
        await _qjob(g)
    await db.queue_scan_jobs(["a", "b"])
    await db.queue_scan_jobs(["a"], to_end=True)
    assert await _queue_guids() == ["b", "a"]


async def test_queue_scan_jobs_with_nothing_or_only_unknown_guids_queues_nothing():
    assert await db.queue_scan_jobs([]) == 0
    assert await db.queue_scan_jobs(["ghost"]) == 0
    assert await db.count_queued_scan_jobs() == 0


async def test_claim_returns_none_when_the_queue_is_empty():
    await _qjob("a")  # pending but not queued
    assert await db.claim_next_scan_job() is None


async def test_claim_takes_the_first_in_order_and_marks_it_scanning():
    for g in ("a", "b"):
        await _qjob(g)
    await db.queue_scan_jobs(["b", "a"])
    job = await db.claim_next_scan_job()
    assert job["plex_guid"] == "b" and job["status"] == "scanning"
    assert (await db.get_scan_job_by_guid("b"))["status"] == "scanning"
    assert await db.get_scanning_guids() == ["b"]
    assert await _queue_guids() == ["a"]  # a scanning job is not in the waiting queue


async def test_concurrent_claims_never_return_the_same_job():
    import asyncio
    for i in range(12):
        await _qjob(f"g{i}")
    await db.queue_scan_jobs([f"g{i}" for i in range(12)])
    results = await asyncio.gather(*[db.claim_next_scan_job() for _ in range(12)])
    guids = [r["plex_guid"] for r in results if r]
    assert len(guids) == 12 and len(set(guids)) == 12


async def test_a_scanning_job_cannot_be_claimed_again():
    await _qjob("a")
    await db.queue_scan_jobs(["a"])
    assert await db.claim_next_scan_job() is not None
    assert await db.claim_next_scan_job() is None


async def test_claim_prefers_force_jobs_and_force_only_skips_the_rest():
    for g in ("plain", "forced"):
        await _qjob(g)
    await db.queue_scan_jobs(["plain", "forced"])
    assert (await db.claim_next_scan_job(force_only=True)) is None
    await db.set_force_scan("forced", True)
    assert (await db.claim_next_scan_job(force_only=True))["plex_guid"] == "forced"
    assert (await db.claim_next_scan_job(force_only=True)) is None
    assert (await db.claim_next_scan_job())["plex_guid"] == "plain"


async def test_claim_skips_ignored_jobs_unless_forced():
    for g in ("ign", "forced"):
        await _qjob(g)
    await db.queue_scan_jobs(["ign", "forced"])
    await db.set_force_scan("forced", True)
    await db.set_ignored("forced", True)  # forced on purpose: stays queued
    await db.set_ignored("ign", True)     # leaves the queue
    assert await _queue_guids() == ["forced"]
    assert (await db.claim_next_scan_job())["plex_guid"] == "forced"
    assert await db.claim_next_scan_job() is None


async def test_release_requeue_puts_the_job_behind_the_queue_with_its_progress():
    for g in ("a", "b"):
        await _qjob(g)
    await db.queue_scan_jobs(["a", "b"])
    await db.claim_next_scan_job()  # a
    await db.release_scan_job("a", requeue=True, progress=0.4)
    job = await db.get_scan_job_by_guid("a")
    assert job["status"] == "pending" and job["progress"] == 0.4
    assert await _queue_guids() == ["b", "a"]


async def test_release_without_requeue_leaves_the_queue():
    await _qjob("a")
    await db.queue_scan_jobs(["a"])
    await db.claim_next_scan_job()
    await db.release_scan_job("a", requeue=False)
    assert (await db.get_scan_job_by_guid("a"))["status"] == "pending"
    assert await _queue_guids() == []
    assert [j["plex_guid"] for j in await db.get_unqueued_pending_scan_jobs()] == ["a"]


async def test_finished_jobs_leave_the_queue_and_reset_clears_the_position():
    for g in ("done1", "failed1", "again"):
        await _qjob(g)
    await db.queue_scan_jobs(["done1", "failed1", "again"])
    await db.update_scan_job_status("done1", "done")
    await db.update_scan_job_status("failed1", "failed", error_msg="x")
    assert await _queue_guids() == ["again"]
    await db.reset_scan_job("again")
    assert await _queue_guids() == []


async def test_set_scan_queue_order_replaces_the_queue():
    for g in ("a", "b", "c"):
        await _qjob(g)
    await db.queue_scan_jobs(["a", "b"])
    await db.set_scan_queue_order(["c", "a"])
    assert await _queue_guids() == ["c", "a"]


async def test_dequeue_scan_jobs_removes_only_the_given_jobs():
    for g in ("a", "b"):
        await _qjob(g)
    await db.queue_scan_jobs(["a", "b"])
    await db.dequeue_scan_jobs(["a"])
    await db.dequeue_scan_jobs([])
    assert await _queue_guids() == ["b"]


async def test_queued_jobs_page_and_count():
    for g in ("a", "b", "c"):
        await _qjob(g)
    await db.queue_scan_jobs(["a", "b", "c"])
    assert await db.count_queued_scan_jobs() == 3
    assert [j["plex_guid"] for j in await db.get_queued_scan_jobs(limit=2, offset=1)] == ["b", "c"]


async def test_get_content_rating_counts_groups_raw_ratings(setup_db):
    from cleanplex import database as db
    assert await db.get_content_rating_counts() == []
    await db.upsert_scan_job("a", "A", "/a", "1", "1", "M", content_rating="eg/G")
    await db.upsert_scan_job("b", "B", "/b", "2", "1", "M", content_rating="eg/G")
    await db.upsert_scan_job("c", "C", "/c", "3", "1", "M")
    rows = {r["content_rating"]: r["n"] for r in await db.get_content_rating_counts()}
    assert rows == {"eg/G": 2, "": 1}


async def test_user_filters_default_profile_is_adults():
    await db.upsert_user_filter("alice", True)
    assert (await db.get_all_user_filters())[0]["profile"] == "adults"


async def test_set_user_profile_enables_and_stores_levels():
    await db.upsert_user_filter("alice", False)
    await db.set_user_profile("alice", "kids")
    record = await db.get_user_filter("alice")
    assert record["enabled"] == 1
    assert record["profile"] == "kids"
    prefs = await db.get_effective_user_category_prefs("alice")
    assert prefs["fear"]["level"] == 3
    assert prefs["nudity"]["level"] == 4


async def test_manual_category_edit_marks_profile_custom():
    await db.set_user_profile("alice", "kids")
    await db.upsert_user_category_pref("alice", "fear", 1)
    assert (await db.get_user_filter("alice"))["profile"] == "custom"


async def test_reset_categories_restores_adults_profile():
    await db.set_user_profile("alice", "kids")
    await db.delete_user_category_prefs("alice")
    assert (await db.get_user_filter("alice"))["profile"] == "adults"


async def test_effective_prefs_for_user_without_row_is_adults():
    prefs = await db.get_effective_user_category_prefs("newcomer")
    assert prefs["nudity"]["level"] == 3
