"""Tests for the library watcher's per-pass database access."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from cleanplex import database as db
from cleanplex import watcher


def _item(guid):
    return SimpleNamespace(
        plex_guid=guid, title=guid, file_path=f"/m/{guid}.mkv", rating_key="1", library_id="l",
        library_title="L", content_rating="", media_type="movie", year=2020, show_guid="",
        part_files=[f"/m/{guid}.mkv"], duration_ms=1000, part_ids=[abs(hash(guid)) % 100000], summary="",
    )


async def test_library_watcher_pass_queues_new_items_with_one_lookup_per_section(setup_db):
    await db.upsert_scan_job("known", "known", "/m/known.mkv", "1", "l", "L")
    client = MagicMock()
    client.get_library_sections = AsyncMock(return_value=[SimpleNamespace(section_id="l")])
    client.get_library_items = AsyncMock(return_value=[_item("known"), _item("new1"), _item("new2")])
    config = SimpleNamespace(is_configured=lambda: True)
    enqueue = AsyncMock()

    async def stop(_):
        raise asyncio.CancelledError

    with patch.object(watcher, "enqueue_versions", enqueue), \
         patch.object(watcher, "_import_sidecar", new=AsyncMock(return_value=False)), \
         patch.object(db, "get_scan_job_by_guid", new=AsyncMock()) as per_item, \
         patch.object(watcher.asyncio, "sleep", stop), \
         pytest.raises(asyncio.CancelledError):
        await watcher.library_watcher_loop(AsyncMock(return_value=config), lambda: client)

    per_item.assert_not_called()
    queued_vids = enqueue.call_args_list[0].args[0]
    vmap = await db.get_title_versions_for_guids(["new1", "new2"])
    expected_vids = [v["id"] for g in ("new1", "new2") for v in vmap[g]]
    assert sorted(queued_vids) == sorted(expected_vids)
    assert set(await db.get_scan_jobs_by_guids(["known", "new1", "new2"])) == {"known", "new1", "new2"}


def _library(title_guids, library_id):
    items = [_item(g) for g in title_guids]
    for i, item in enumerate(items):
        item.library_id, item.library_title, item.rating_key = library_id, f"Lib {library_id}", f"{library_id}{i}"
    return items


async def _run_passes(answers, items_by_library):
    """Run one watcher pass per entry of *answers* (the library ids Plex lists); return the published events."""
    client = MagicMock()
    client.get_library_sections = AsyncMock(
        side_effect=[[SimpleNamespace(section_id=i) for i in ids] for ids in answers])
    client.get_library_items = AsyncMock(side_effect=lambda i: items_by_library[i])
    left = len(answers) - 1

    async def sleep(_):
        nonlocal left
        if left <= 0:
            raise asyncio.CancelledError
        left -= 1

    with patch.object(watcher, "enqueue_versions", AsyncMock()), \
         patch.object(watcher, "_import_sidecar", new=AsyncMock(return_value=False)), \
         patch.object(watcher.events, "publish") as publish, \
         patch.object(watcher.asyncio, "sleep", sleep), \
         pytest.raises(asyncio.CancelledError):
        await watcher.library_watcher_loop(
            AsyncMock(return_value=SimpleNamespace(is_configured=lambda: True)), lambda: client)
    return [c for c in publish.call_args_list if c.args[0] == "titles_changed"]


async def test_removed_library_is_cleared_after_two_passes_and_its_marks_are_archived(setup_db):
    await db.upsert_scan_job("old", "old", "/m/old.mkv", "9", "31", "DD")
    await db.insert_segment("old", "old", 1000, 2000)
    libs = {"1": _library(["a"], "1")}

    await _run_passes([["1"]], libs)
    assert "old" in await db.get_scan_jobs_by_guids(["old"])  # one answer is not enough

    published = await _run_passes([["1"], ["1"]], libs)
    assert set(await db.get_scan_jobs_by_guids(["old", "a"])) == {"a"}
    assert len(await db.get_removed_segments("old")) == 1
    assert published


async def test_library_missing_from_one_answer_or_a_failed_answer_keeps_everything(setup_db):
    libs = {"1": _library(["a"], "1"), "2": _library(["b"], "2")}
    await _run_passes([["1", "2"], ["1"], ["1", "2"], [], []], libs)
    assert set(await db.get_scan_jobs_by_guids(["a", "b"])) == {"a", "b"}


async def test_title_of_a_removed_library_that_is_in_another_one_keeps_its_scan(setup_db):
    await db.upsert_scan_job("a", "a", "/m/a.mkv", "9", "31", "DD")
    await db.insert_segment("a", "a", 1000, 2000)
    await _run_passes([["1"], ["1"]], {"1": _library(["a"], "1")})
    job = (await db.get_scan_jobs_by_guids(["a"]))["a"]
    assert (job["library_id"], job["rating_key"]) == ("1", "10")
    assert await db.count_segments_for_guid("a") == 1


async def test_title_being_scanned_is_not_removed_with_its_library(setup_db):
    await db.upsert_scan_job("busy", "busy", "/m/busy.mkv", "9", "31", "DD")
    async with db.get_connection() as conn:
        await conn.execute("UPDATE scan_jobs SET status='scanning' WHERE plex_guid='busy'")
        await conn.commit()
    await db.remove_missing_libraries(["1"], {})
    assert "busy" in await db.get_scan_jobs_by_guids(["busy"])


async def test_new_library_is_announced(setup_db):
    libs = {"1": _library(["a"], "1"), "2": _library(["b"], "2")}
    assert await _run_passes([["1"], ["1", "2"]], libs)
    assert "b" in await db.get_scan_jobs_by_guids(["b"])
