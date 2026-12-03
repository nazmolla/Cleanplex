"""Hayaa linking routes (#221)."""

from __future__ import annotations

import json
import time

import httpx
import pytest

from cleanplex import database as db
from cleanplex import hayaa

pytestmark = pytest.mark.usefixtures("setup_db")


@pytest.fixture(autouse=True)
def reset_state():
    yield
    hayaa._access, hayaa._link, hayaa._link_task, hayaa._http = None, None, None, None


async def test_status_starts_on_the_default_service_and_unlinked(http_client):
    resp = await http_client.get("/api/hayaa/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is True and body["linked"] is False and body["link"] is None
    assert body["api_url"] == hayaa.DEFAULT_API_URL and body["auth_url"] == hayaa.DEFAULT_AUTH_URL


async def test_settings_save_https_urls(http_client):
    resp = await http_client.put("/api/hayaa/settings",
                                 json={"api_url": "https://api.test/", "auth_url": "https://auth.test"})
    assert resp.status_code == 200
    assert resp.json()["configured"] is True and resp.json()["api_url"] == "https://api.test"


async def test_settings_reject_plain_http_to_another_host(http_client):
    resp = await http_client.put("/api/hayaa/settings",
                                 json={"api_url": "http://api.test", "auth_url": "https://auth.test"})
    assert resp.status_code == 422


async def test_settings_require_both_fields(http_client):
    resp = await http_client.put("/api/hayaa/settings", json={"api_url": "https://api.test"})
    assert resp.status_code == 422


async def test_unlink_when_not_linked_is_harmless(http_client):
    resp = await http_client.post("/api/hayaa/unlink")
    assert resp.status_code == 200 and resp.json()["linked"] is False


async def test_sync_status_has_defaults(http_client):
    body = (await http_client.get("/api/hayaa/sync")).json()
    assert body["preset"] == "balanced" and body["auto_sync"] is False and body["running"] is False


async def test_sync_settings_save_and_validate(http_client):
    body = (await http_client.put("/api/hayaa/sync", json={"auto_sync": True, "interval_h": 6, "preset": "cautious"})).json()
    assert body["auto_sync"] is True and body["interval_h"] == 6 and body["preset"] == "cautious"
    assert (await http_client.put("/api/hayaa/sync", json={"preset": "reckless"})).status_code == 422
    assert (await http_client.put("/api/hayaa/sync", json={"interval_h": 0})).status_code == 422


async def test_manual_sync_needs_a_link(http_client):
    assert (await http_client.post("/api/hayaa/sync")).status_code == 409


async def test_review_lists_are_empty_and_unknown_claim_is_404(http_client):
    body = (await http_client.get("/api/hayaa/review")).json()
    assert body == {"held": [], "community_false_positives": []}
    resp = await http_client.post("/api/hayaa/review", json={"title_key": "c" * 64, "claim_id": "x1", "keep": True})
    assert resp.status_code == 404
    assert (await http_client.post("/api/hayaa/review", json={"title_key": "bad", "claim_id": "x", "keep": True})).status_code == 422


# ── Overlap teaser & status scanned count ──────────────────────────────────────

async def _insert_keyed_titles(count: int, *, status: str = "done") -> None:
    """Fast bulk insert of live titles with stored 64-hex content keys."""
    async with db.get_connection() as conn:
        await conn.executemany(
            "INSERT INTO scan_jobs(plex_guid, title, file_path, rating_key, library_id, library_title, status) "
            "VALUES (?, ?, ?, ?, '1', 'Movies', ?)",
            [(f"g-{i}", f"Title {i}", f"/m/{i}.mkv", str(i), status) for i in range(count)],
        )
        await conn.executemany(
            "INSERT INTO title_versions(plex_guid, file_path, content_key, content_size, content_mtime, status) "
            "VALUES (?, ?, ?, 1000, 100, ?)",
            [(f"g-{i}", f"/m/{i}.mkv", f"{i:064x}", status) for i in range(count)],
        )
        await conn.commit()


async def test_status_reports_completed_scan_count(http_client):
    await _insert_keyed_titles(3, status="done")
    async with db.get_connection() as conn:
        await conn.execute(
            "INSERT INTO scan_jobs(plex_guid, title, file_path, rating_key, library_id, library_title, status) "
            "VALUES ('g-p', 'Pending', '/m/p.mkv', 'p', '1', 'Movies', 'pending')"
        )
        await conn.execute(
            "INSERT INTO title_versions(plex_guid, file_path, status) VALUES ('g-p', '/m/p.mkv', 'pending')"
        )
        await conn.commit()
    body = (await http_client.get("/api/hayaa/status")).json()
    assert body["scanned_titles"] == 3
    assert body["overlap"] is None


async def test_overlap_no_keys_never_hashes_or_calls_hayaa(http_client, tmp_path, monkeypatch):
    f = tmp_path / "unhashed.mkv"
    f.write_bytes(b"movie data")
    await db.upsert_scan_jobs_batch([{"plex_guid": "g1", "title": "Movie", "file_path": str(f),
                                      "rating_key": "1", "library_id": "1", "library_title": "Movies"}])
    # A removed title's key must not be included in live overlap checks.
    async with db.get_connection() as conn:
        await conn.execute(
            "INSERT INTO removed_titles(plex_guid, title, file_path, content_key) VALUES ('g-old', 'Old', '/m/old.mkv', ?)",
            ("a" * 64,),
        )
        await conn.commit()

    def _boom(*_a, **_kw):
        raise AssertionError("must not hash or call network")

    monkeypatch.setattr(hayaa, "content_key_for_file", _boom)
    monkeypatch.setattr(hayaa, "content_key_for", _boom)
    hayaa._http = httpx.AsyncClient(transport=httpx.MockTransport(_boom))

    resp = await http_client.post("/api/hayaa/overlap")
    assert resp.status_code == 200
    assert resp.json() == {"checked": 0, "known": 0, "checked_at": None}
    assert (await http_client.get("/api/hayaa/status")).json()["overlap"] is None


async def test_overlap_batches_at_3500_sums_caches_and_never_hashes(http_client, tmp_path, monkeypatch):
    await _insert_keyed_titles(7100)
    # One extra live title without a stored key: must not be hashed on this request.
    unhashed = tmp_path / "unhashed.mkv"
    unhashed.write_bytes(b"x" * 1024)
    await db.upsert_scan_jobs_batch([{"plex_guid": "g-unhashed", "title": "Unhashed", "file_path": str(unhashed),
                                      "rating_key": "u1", "library_id": "1", "library_title": "Movies"}])
    monkeypatch.setattr(hayaa, "content_key_for_file", lambda _p: (_ for _ in ()).throw(AssertionError("hashed!")))
    await db.set_setting("hayaa_api_url", "https://api.test")

    batches: list[int] = []
    known_per_batch = [12, 20, 3]

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST" and req.url.path == "/api/v1/public/overlap"
        assert "authorization" not in req.headers
        assert not any(k.lower().startswith("x-hy-") for k in req.headers)
        body = json.loads(req.content)
        keys = body["content_keys"]
        assert len(keys) <= 3500
        known = known_per_batch[len(batches)]
        batches.append(len(keys))
        return httpx.Response(200, json={"checked": len(keys), "known": known})

    hayaa._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    assert not hayaa.is_linked()

    resp = await http_client.post("/api/hayaa/overlap")
    assert resp.status_code == 200
    data = resp.json()
    assert batches == [3500, 3500, 100]
    assert data["checked"] == 7100 and data["known"] == 35 and isinstance(data["checked_at"], float)

    # Cached result is exposed via /api/hayaa/status without calling Hayaa again.
    status = (await http_client.get("/api/hayaa/status")).json()
    assert status["overlap"]["checked"] == 7100
    assert status["overlap"]["known"] == 35
    assert status["overlap"]["checked_at"] == data["checked_at"]


async def test_overlap_stops_and_reports_429(http_client):
    await _insert_keyed_titles(7100)
    await db.set_setting("hayaa_api_url", "https://api.test")

    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"checked": 3500, "known": 42})
        return httpx.Response(429, headers={"Retry-After": "60"}, json={"error": "rate_limited"})

    hayaa._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    resp = await http_client.post("/api/hayaa/overlap")
    assert resp.status_code == 429
    assert calls == 2  # stopped after 429; never sent batch 3
    detail = resp.json()["detail"]
    assert detail["retry_after"] == 60
    assert detail["partial"] is True
    assert detail["checked"] == 3500 and detail["known"] == 42
    # Partial run must not pollute the cached result.
    assert (await http_client.get("/api/hayaa/status")).json()["overlap"] is None


# ── Progress after linking ─────────────────────────────────────────────────────

async def test_progress_caches_for_one_hour_and_refreshes_after_sync(http_client, monkeypatch):
    await db.set_setting("hayaa_api_url", "https://api.test")
    hayaa._write_private(hayaa._token_path(), b"ref")

    now = [1_700_000_000.0]
    monkeypatch.setattr(hayaa.time, "time", lambda: now[0])

    calls = 0
    replies = [
        {"eligible": False, "account_days": 3, "min_days": 14, "days_left": 11,
         "titles_shared": 10, "min_titles": 25, "titles_left": 15},
        {"eligible": False, "account_days": 3, "min_days": 14, "days_left": 11,
         "titles_shared": 12, "min_titles": 25, "titles_left": 13},
        {"eligible": True, "account_days": 14, "min_days": 14, "days_left": 0,
         "titles_shared": 25, "min_titles": 25, "titles_left": 0},
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        assert req.method == "GET" and req.url.path == "/api/v1/progress"
        assert req.headers["x-hy-key"] and req.headers["x-hy-signature"]
        body = replies[calls]
        calls += 1
        return httpx.Response(200, json=body)

    hayaa._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    # First fetch hits Hayaa.
    r1 = (await http_client.get("/api/hayaa/progress")).json()
    assert r1["progress"]["titles_shared"] == 10 and calls == 1

    # Within an hour (no sync), returns cached value without hitting Hayaa.
    now[0] += 1800.0
    r2 = (await http_client.get("/api/hayaa/progress")).json()
    assert r2["progress"]["titles_shared"] == 10 and calls == 1

    # After a sync completes, cache is invalidated and next read fetches fresh data.
    now[0] += 60.0
    await db.set_setting("hayaa_last_sync", str(now[0]))
    await hayaa.invalidate_progress_cache()
    r3 = (await http_client.get("/api/hayaa/progress")).json()
    assert r3["progress"]["titles_shared"] == 12 and calls == 2

    # After an hour expires, fetches fresh data again.
    now[0] += hayaa.PROGRESS_CACHE_S + 1
    r4 = (await http_client.get("/api/hayaa/progress")).json()
    assert r4["progress"]["eligible"] is True and calls == 3


async def test_progress_error_or_unlinked_returns_hidden(http_client, monkeypatch):
    # Unlinked -> hidden (200 with progress: null).
    assert (await http_client.get("/api/hayaa/progress")).json() == {"progress": None}

    # Linked, but Hayaa fails -> still 200 with progress: null so UI hides the block.
    await db.set_setting("hayaa_api_url", "https://api.test")
    hayaa._write_private(hayaa._token_path(), b"ref")
    monkeypatch.setattr(hayaa, "RETRY_WAITS_S", ())
    hayaa._http = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _r: httpx.Response(500, json={"error": "boom"})
    ))
    resp = await http_client.get("/api/hayaa/progress")
    assert resp.status_code == 200
    assert resp.json() == {"progress": None}
