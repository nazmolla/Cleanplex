"""Finding and removing old Cleanplex blocks from Plex summaries (#259)."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import httpx

from cleanplex.plex_client import PlexClient

BLOCK = "[[CLEANPLEX]]\nCleanplex scan: 2 segments found\n[[/CLEANPLEX]]"


def _client(handler) -> PlexClient:
    c = PlexClient("http://plex", "tok")
    c._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return c


def _listing(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/library/sections":
        return httpx.Response(200, json={"MediaContainer": {"Directory": [
            {"key": "1", "type": "movie"}, {"key": "2", "type": "show"}, {"key": "3", "type": "artist"}]}})
    if path == "/library/sections/1/all":
        start = int(request.headers["X-Plex-Container-Start"])
        size = int(request.headers["X-Plex-Container-Size"])
        movies = [{"ratingKey": i, "title": f"M{i}", "summary": f"Plot {i}\n\n{BLOCK}" if i % 2 else f"Plot {i}"}
                  for i in range(size + 3)]
        return httpx.Response(200, json={"MediaContainer": {"Metadata": movies[start:start + size]}})
    if path == "/library/sections/2/all":
        assert request.url.params["type"] == "4"
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [
            {"ratingKey": 900, "title": "E1", "summary": BLOCK}, {"ratingKey": 901, "title": "E2"}]}})
    raise AssertionError(f"unexpected request {request.url}")


async def test_find_cleanplex_summaries_reads_every_chunk_of_movies_and_episodes_only():
    found = await _client(_listing).find_cleanplex_summaries()
    keys = {f["rating_key"] for f in found}
    size = PlexClient._LISTING_CHUNK
    assert keys == {str(i) for i in range(size + 3) if i % 2} | {"900"}
    episode = next(f for f in found if f["rating_key"] == "900")
    assert episode == {"rating_key": "900", "section_id": "2", "type": 4, "title": "E1", "summary": BLOCK}


async def test_remove_cleanplex_summary_writes_the_plot_back_unlocked_and_refreshes():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, parse_qs(urlsplit(str(request.url)).query)))
        return httpx.Response(200)

    item = {"rating_key": "42", "section_id": "1", "type": 1, "title": "T", "summary": f"The plot.\n\n{BLOCK}"}
    written = await _client(handler).remove_cleanplex_summary(item)

    assert written == "The plot."
    (m1, p1, q1), (m2, p2, _) = calls
    assert (m1, p1) == ("PUT", "/library/sections/1/all")
    assert q1["id"] == ["42"] and q1["type"] == ["1"]
    assert q1["summary.value"] == ["The plot."] and q1["summary.locked"] == ["0"]
    assert (m2, p2) == ("PUT", "/library/metadata/42/refresh")


async def test_remove_cleanplex_summary_clears_a_block_only_summary_without_refreshing_when_asked():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(parse_qs(urlsplit(str(request.url)).query, keep_blank_values=True))
        return httpx.Response(200)

    item = {"rating_key": "7", "section_id": "2", "type": 4, "title": "E", "summary": BLOCK}
    assert await _client(handler).remove_cleanplex_summary(item, refresh=False) == ""
    assert len(calls) == 1 and calls[0]["summary.value"] == [""] and calls[0]["summary.locked"] == ["0"]
