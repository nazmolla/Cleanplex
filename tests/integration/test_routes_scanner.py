"""Integration tests for scanner API routes."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import asyncio
import pytest

from cleanplex import database as db


pytestmark = pytest.mark.usefixtures("setup_db")


async def _make_job(guid: str = "job-guid", title: str = "Movie", library_id: str = "lib1"):
    await db.upsert_scan_job(
        plex_guid=guid,
        title=title,
        file_path=f"/media/{guid}.mkv",
        rating_key="100",
        library_id=library_id,
        library_title="Movies",
    )


# ── GET /api/scan/queue ───────────────────────────────────────────────────────

async def test_get_scan_queue_returns_jobs(http_client):
    await _make_job()
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.get_queue_size", new=AsyncMock(return_value=0)), \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.get_current_scan", return_value=None), \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.get_current_scans", return_value=[]), \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.is_paused", return_value=False):
        resp = await http_client.get("/api/scan/queue")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["jobs"]) == 1
    assert data["jobs"][0]["plex_guid"] == "job-guid"


async def test_get_scan_queue_paused_field(http_client):
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.get_queue_size", new=AsyncMock(return_value=0)), \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.get_current_scan", return_value=None), \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.get_current_scans", return_value=[]), \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.is_paused", return_value=True):
        resp = await http_client.get("/api/scan/queue")
    assert resp.json()["paused"] is True


# ── POST /api/scan/title ──────────────────────────────────────────────────────

async def test_scan_title_returns_404_when_job_not_found(http_client):
    with patch("cleanplex.web.routes.scanner_routes.plex_mod.get_client", side_effect=RuntimeError):
        resp = await http_client.post("/api/scan/title", json={"plex_guid": "no-such-guid"})
    assert resp.status_code == 404


async def test_scan_title_queues_existing_job(http_client):
    await _make_job("scan-me")
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.enqueue", new=AsyncMock()) as mock_enqueue, \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.get_queue_size", new=AsyncMock(return_value=1)):
        resp = await http_client.post("/api/scan/title", json={"plex_guid": "scan-me"})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["queued"] == "scan-me"
    mock_enqueue.assert_awaited_once_with("scan-me")


async def test_scan_title_force_calls_force_scan_job(http_client):
    await _make_job("force-me")
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.force_scan_job", new=AsyncMock()) as mock_force, \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.get_queue_size", new=AsyncMock(return_value=0)):
        resp = await http_client.post("/api/scan/title", json={"plex_guid": "force-me", "now": True})
    assert resp.status_code == 200
    mock_force.assert_awaited_once_with("force-me")


# ── POST /api/scan/pause ──────────────────────────────────────────────────────

async def test_pause_scanner_holds_until_resumed_and_persists(http_client):
    from cleanplex import scanner
    resp = await http_client.post("/api/scan/pause")
    assert resp.status_code == 200
    assert resp.json()["paused"] is True
    assert resp.json()["paused_until"] is None
    assert scanner.hold_active() and scanner.is_paused()
    assert await db.get_setting("scan_paused_until") == "inf"
    # A restart re-reads the pause from the database (#252).
    scanner._hold_until = None
    await scanner.load_hold()
    assert scanner.hold_active()
    await http_client.post("/api/scan/resume")


async def test_pause_scanner_until_time_ends_at_next_occurrence(http_client):
    import time
    from cleanplex import scanner
    resp = await http_client.post("/api/scan/pause", json={"until": "01:00"})
    assert resp.status_code == 200
    until = resp.json()["paused_until"]
    assert time.time() < until <= time.time() + 24 * 3600
    assert time.localtime(until).tm_hour == 1 and time.localtime(until).tm_min == 0
    assert scanner.hold_active()
    await http_client.post("/api/scan/resume")


async def test_pause_scanner_rejects_bad_time(http_client):
    resp = await http_client.post("/api/scan/pause", json={"until": "soon"})
    assert resp.status_code == 422


async def test_expired_pause_lifts_itself():
    import time
    from cleanplex import scanner
    await db.set_setting("scan_paused_until", repr(time.time() - 5))
    await scanner.load_hold()
    assert not scanner.hold_active()


# ── POST /api/scan/resume ─────────────────────────────────────────────────────

async def test_resume_scanner_lifts_manual_pause(http_client):
    from cleanplex import scanner
    await http_client.post("/api/scan/pause")
    resp = await http_client.post("/api/scan/resume")
    assert resp.status_code == 200
    assert resp.json()["paused"] is False
    assert not scanner.hold_active() and not scanner.is_paused()
    assert await db.get_setting("scan_paused_until") == ""


# ── Scan now levels (#252) ────────────────────────────────────────────────────

async def test_bulk_scan_now_waits_for_the_window_but_single_does_not(http_client):
    await _make_job("a")
    await _make_job("b")
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.force_scan_job", new=AsyncMock()) as mock_force:
        await http_client.post("/api/scan/titles", json={"plex_guids": ["a", "b"], "now": True})
        assert {c.kwargs["level"] for c in mock_force.await_args_list} == {db.FORCE_QUEUED}
        mock_force.reset_mock()
        await http_client.post("/api/scan/titles", json={"plex_guids": ["a"], "now": True})
        assert mock_force.await_args.kwargs["level"] == db.FORCE_NOW


# ── POST /api/scan/skip-current ───────────────────────────────────────────────

async def test_skip_current_scan_returns_404_when_nothing_scanning(http_client):
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.get_current_scan", return_value=None):
        resp = await http_client.post("/api/scan/skip-current", json={})
    assert resp.status_code == 404


async def test_skip_current_scan_returns_ok(http_client):
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.get_current_scan", return_value="guid-curr"), \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.skip_current_scan") as mock_skip:
        resp = await http_client.post("/api/scan/skip-current", json={})
    assert resp.status_code == 200
    assert resp.json()["skipped"] == "guid-curr"
    mock_skip.assert_called_once()


async def test_skip_current_scan_specific_guid(http_client):
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.request_skip_scan", return_value=True) as mock_skip:
        resp = await http_client.post("/api/scan/skip-current", json={"plex_guid": "specific-guid"})
    assert resp.status_code == 200
    assert resp.json()["skipped"] == "specific-guid"
    mock_skip.assert_called_once_with("specific-guid")


async def test_skip_current_scan_specific_guid_not_active(http_client):
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.request_skip_scan", return_value=False):
        resp = await http_client.post("/api/scan/skip-current", json={"plex_guid": "not-active"})
    assert resp.status_code == 404


# ── POST /api/scan/title/{plex_guid}/ignore ───────────────────────────────────

async def test_toggle_ignored_sets_flag(http_client):
    await _make_job("ig-guid")
    resp = await http_client.post("/api/scan/title/ig-guid/ignore", json={"ignored": True})
    assert resp.status_code == 200
    assert resp.json()["ignored"] is True
    job = await db.get_scan_job_by_guid("ig-guid")
    assert job["ignored"] == 1


async def test_toggle_ignored_clears_flag(http_client):
    await _make_job("ig-guid2")
    await db.set_ignored("ig-guid2", True)
    resp = await http_client.post("/api/scan/title/ig-guid2/ignore", json={"ignored": False})
    assert resp.status_code == 200
    job = await db.get_scan_job_by_guid("ig-guid2")
    assert job["ignored"] == 0


async def test_toggle_ignored_returns_404_for_missing(http_client):
    resp = await http_client.post("/api/scan/title/no-such/ignore", json={"ignored": True})
    assert resp.status_code == 404


# ── POST /api/scan/restart-scanner ───────────────────────────────────────────

async def test_restart_scanner_calls_request_scanner_restart(http_client):
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.request_scanner_restart", new=AsyncMock()) as mock_restart:
        resp = await http_client.post("/api/scan/restart-scanner")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    # Regression: previously called without await so the coroutine was dropped
    mock_restart.assert_awaited_once()


# ── POST /api/scan/library/{library_id} ───────────────────────────────────────

async def test_scan_library_queues_pending_jobs(http_client):
    await _make_job("lib-job-1")
    await _make_job("lib-job-2")
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.enqueue", new=AsyncMock()):
        resp = await http_client.post("/api/scan/library/lib1", json={})
    assert resp.status_code == 200
    assert resp.json()["queued"] == 2


async def test_scan_library_skips_done_jobs(http_client):
    await _make_job("done-job", library_id="lib2")
    await db.update_scan_job_status("done-job", "done")
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.enqueue", new=AsyncMock()) as mock_enqueue:
        resp = await http_client.post("/api/scan/library/lib2", json={})
    assert resp.status_code == 200
    assert resp.json()["queued"] == 0
    mock_enqueue.assert_not_awaited()


async def test_scan_library_now_skips_ignored_jobs(http_client):
    await _make_job("keep", library_id="lib3")
    await _make_job("ignored", library_id="lib3")
    await db.set_ignored("ignored", True)
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.force_scan_job", new=AsyncMock()) as mock_force:
        resp = await http_client.post("/api/scan/library/lib3", json={"now": True})
    assert resp.json()["queued"] == 1
    mock_force.assert_awaited_once_with("keep", level=db.FORCE_NOW)


async def test_scan_library_now_skips_out_of_scope_ratings(http_client):
    await db.set_setting("scan_ratings", '["R"]')
    for guid, rating in (("rated-r", "R"), ("rated-pg", "PG")):
        await db.upsert_scan_job(plex_guid=guid, title=guid, file_path=f"/media/{guid}.mkv", rating_key="100",
                                 library_id="lib4", library_title="Movies", content_rating=rating)
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.force_scan_job", new=AsyncMock()) as mock_force:
        resp = await http_client.post("/api/scan/library/lib4", json={"now": True})
    assert resp.json()["queued"] == 1
    assert resp.json()["skipped_ineligible"] == 1
    mock_force.assert_awaited_once_with("rated-r", level=db.FORCE_NOW)


# ── POST /api/scan/titles (issue #79) ────────────────────────────────────────

async def test_scan_titles_queues_known_jobs_for_tonight(http_client):
    for guid in ("ep1", "ep2"):
        await _make_job(guid)
        await db.update_scan_job_status(guid, "done")
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.enqueue_many", new=AsyncMock()) as mock_enqueue:
        resp = await http_client.post("/api/scan/titles", json={"plex_guids": ["ep1", "ep2", "ep1", "nope"]})

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "queued": 2, "missing": ["nope"]}
    assert mock_enqueue.await_args_list[0].args[0] == ["ep1", "ep2"]
    jobs = await db.get_scan_jobs_by_guids(["ep1", "ep2"])
    assert {j["status"] for j in jobs.values()} == {"pending"}


async def test_scan_titles_now_forces_each_job(http_client):
    await _make_job("ep1")
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.force_scan_job", new=AsyncMock()) as mock_force:
        resp = await http_client.post("/api/scan/titles", json={"plex_guids": ["ep1"], "now": True})

    assert resp.status_code == 200
    mock_force.assert_awaited_once_with("ep1", level=db.FORCE_NOW)


async def test_scan_titles_404_when_no_jobs_match(http_client):
    resp = await http_client.post("/api/scan/titles", json={"plex_guids": ["nope"]})

    assert resp.status_code == 404


async def test_scan_titles_rejects_an_empty_list(http_client):
    resp = await http_client.post("/api/scan/titles", json={"plex_guids": []})

    assert resp.status_code == 422


async def test_get_scan_queue_excludes_done_jobs_and_reports_counts(http_client):
    await _make_job("a")
    await _make_job("b")
    await db.update_scan_job_status("b", "done")
    with patch("cleanplex.web.routes.scanner_routes.scan_mod.get_queue_size", new=AsyncMock(return_value=0)), \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.get_current_scan", return_value=None), \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.get_current_scans", return_value=[]), \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.is_paused", return_value=False):
        data = (await http_client.get("/api/scan/queue")).json()
        paged = (await http_client.get("/api/scan/queue?status=done,pending&limit=1")).json()
    assert [j["plex_guid"] for j in data["jobs"]] == ["a"]
    assert data["counts"] == {"pending": 1, "done": 1}
    assert len(paged["jobs"]) == 1


async def test_scan_library_resets_all_jobs_with_one_batched_call(http_client):
    for g in ("a", "b", "c"):
        await _make_job(g)
    with patch("cleanplex.web.routes.scanner_routes.db.reset_scan_jobs", wraps=db.reset_scan_jobs) as batched, \
         patch("cleanplex.web.routes.scanner_routes.db.reset_scan_job", new=AsyncMock()) as single, \
         patch("cleanplex.web.routes.scanner_routes.scan_mod.enqueue", new=AsyncMock()):
        resp = await http_client.post("/api/scan/library/lib1", json={"now": False})
    assert resp.json()["queued"] == 3
    batched.assert_called_once()
    single.assert_not_called()


async def test_verifier_status_reports_untrained_state(http_client):
    data = (await http_client.get("/api/scan/verifier")).json()
    assert data["running"] is False and data["trained_at"] is None and data["groups"] == {}


async def test_train_verifier_starts_a_background_run(http_client):
    with patch("cleanplex.web.routes.scanner_routes.verifier.train", new=AsyncMock()) as train:
        resp = await http_client.post("/api/scan/verifier/train")
        await asyncio.sleep(0)
    assert resp.status_code == 200
    train.assert_awaited_once()


async def test_train_verifier_rejects_a_second_run_while_one_is_going(http_client):
    with patch("cleanplex.web.routes.scanner_routes.verifier.status", return_value={"running": True}):
        resp = await http_client.post("/api/scan/verifier/train")
    assert resp.status_code == 409


# ── queue endpoints read and write the database (#174) ────────────────────────

async def test_scan_title_queues_in_the_database(http_client):
    await _make_job("q1")
    resp = await http_client.post("/api/scan/title", json={"plex_guid": "q1"})
    assert resp.status_code == 200
    assert [j["plex_guid"] for j in await db.get_queued_scan_jobs()] == ["q1"]
    assert (await http_client.get("/api/scan/queue")).json()["queue_size"] == 1


async def test_scan_title_now_forces_it_to_the_front(http_client):
    await _make_job("a"); await _make_job("b")
    await http_client.post("/api/scan/title", json={"plex_guid": "a"})
    await http_client.post("/api/scan/title", json={"plex_guid": "b", "now": True})
    assert [j["plex_guid"] for j in await db.get_queued_scan_jobs()] == ["b", "a"]


async def test_ignoring_a_queued_title_dequeues_it_and_unignoring_requeues_it(http_client):
    await _make_job("a")
    await http_client.post("/api/scan/title", json={"plex_guid": "a"})
    await http_client.post("/api/scan/title/a/ignore", json={"ignored": True})
    assert await db.count_queued_scan_jobs() == 0
    await http_client.post("/api/scan/title/a/ignore", json={"ignored": False})
    assert [j["plex_guid"] for j in await db.get_queued_scan_jobs()] == ["a"]


async def test_reorder_queue_rebuilds_from_the_database(http_client):
    await _make_job("old")
    resp = await http_client.post("/api/scan/reorder-queue")
    assert resp.json() == {"ok": True, "queue_size": 1}
