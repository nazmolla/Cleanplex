"""Scenes found by what people do (2026-12-23): sex, foreplay, kissing ..., next to body parts."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest

import cleanplex.scanner as scanner
from cleanplex import database as db
from cleanplex import siglip_detector
from cleanplex.action_scenes import ActionTracker
from cleanplex.config import Config
from cleanplex.importers._common import ACTION_LABELS, effective_severity

STEP = 1000
ALL = set(ACTION_LABELS)


def _track(shares: dict[int, dict[str, float]], frames=80, enabled=ALL):
    tracker, scenes = ActionTracker(enabled, STEP), []
    for i in range(frames):
        scenes += tracker.feed(i * STEP, shares.get(i, {}), b"f%d" % i)
    return scenes + tracker.finish()


def test_a_scene_that_cuts_between_faces_and_hands_is_one_scene():
    # Every third frame shows nothing: the old rule wanted four hits in a row and found none.
    scenes = _track({i: {"FOREPLAY": 0.7} for i in range(20, 45) if i % 3})
    assert [(s.start_ms, s.end_ms, s.labels) for s in scenes] == [(20_000, 45_000, ["FOREPLAY"])]


def test_a_lone_strong_frame_is_not_a_scene():
    assert _track({30: {"SEX": 1.0}, 31: {"SEX": 1.0}}) == []


def test_two_acts_give_two_labels_and_a_vague_one_the_catch_all():
    both = _track({i: {"SEX": 0.4, "STRADDLING": 0.3} for i in range(20, 40)})
    vague = _track({i: {"ORAL_SEX": 0.3, "FINGERING": 0.3} for i in range(20, 40)})
    assert both[0].labels == ["SEX", "STRADDLING"] and vague[0].labels == ["SEX_SCENE"]


def test_an_act_turned_off_falls_back_to_the_catch_all_or_is_dropped():
    shares = {i: {"FOREPLAY": 0.8} for i in range(20, 40)}
    assert _track(shares, enabled={"SEX", "SEX_SCENE"})[0].labels == ["SEX_SCENE"]
    assert _track(shares, enabled={"SEX"}) == []
    assert not ActionTracker({"FEMALE_BREAST_EXPOSED"}, STEP)


def test_kissing_is_its_own_scene_and_never_sex():
    scenes = _track({i: {"KISSING": 0.9} for i in range(20, 26)})
    assert [s.labels for s in scenes] == [["KISSING"]]


def test_acts_have_wording_for_every_label_but_the_catch_all():
    assert set(siglip_detector.ACTION_PROMPTS) == ALL - {"SEX_SCENE"}


async def _scan(tmp_path, nude: set[int], acts: set[int], labels, act="SEX"):
    media = tmp_path / "m.mkv"
    media.write_bytes(b"x")
    await db.upsert_scan_job(plex_guid="g", title="T", file_path=str(media), rating_key="", library_id="l", library_title="L")
    await db.set_force_scan("g", db.FORCE_NOW)

    async def frames(path, step_ms, duration_ms, size, hardware=False):
        for i in range(60):
            yield i * STEP, f"frame-{i}".encode()

    def n(jpeg):
        return int(jpeg.decode().split("-")[1])

    config = replace(Config(), refine_step_ms=0, scan_step_ms=STEP, segment_gap_ms=1500, segment_min_hits=1,
                     siglip_enabled=True, siglip_threshold=0.5, siglip_min_hits=2, scan_labels=labels)
    with patch.object(scanner, "extract_frames_batch", frames), \
         patch.object(scanner, "get_duration_ms", AsyncMock(return_value=60 * STEP)), \
         patch.object(scanner, "_classify_frame", lambda j, *a: (n(j) in nude, 0.9, ["BUTTOCKS_EXPOSED"] if n(j) in nude else [])), \
         patch.object(siglip_detector, "score_frame", lambda j, e: (0.0, "")), \
         patch.object(siglip_detector, "score_actions", lambda j, gore=False: {act: 0.9} if n(j) in acts else {}), \
         patch.object(siglip_detector, "ensure_models_async", AsyncMock(return_value=True)), \
         patch.object(scanner, "THUMBNAILS_DIR", tmp_path / "thumbs"):
        await scanner.scan_video("g", config)
    return await db.get_segments_for_guid("g")


@pytest.mark.usefixtures("setup_db")
async def test_a_scene_without_a_visible_body_part_is_stored_as_sex(tmp_path):
    segs = await _scan(tmp_path, set(), set(range(20, 40)), ["BUTTOCKS_EXPOSED", "SEX"])
    assert [(s["labels"], s["category"], s["start_ms"], effective_severity(s)) for s in segs] == [("SEX", "sex", 20_000, "medium")]
    assert (tmp_path / "thumbs" / "g_v1_act_20000.jpg").is_file()


@pytest.mark.usefixtures("setup_db")
async def test_an_act_over_a_bare_part_is_one_scene_judged_as_nude_sex(tmp_path):
    segs = await _scan(tmp_path, {25, 26, 27}, set(range(20, 40)), ["BUTTOCKS_EXPOSED", "SEX"])
    assert len(segs) == 1
    assert segs[0]["labels"] == "BUTTOCKS_EXPOSED,SEX" and effective_severity(segs[0]) == "high"
    assert segs[0]["start_ms"] == 20_000 and segs[0]["end_ms"] == 40_000


@pytest.mark.usefixtures("setup_db")
async def test_acts_are_not_looked_for_until_one_is_enabled(tmp_path):
    assert await _scan(tmp_path, set(), set(range(20, 40)), ["BUTTOCKS_EXPOSED"]) == []


@pytest.mark.usefixtures("setup_db")
async def test_gore_is_a_violence_scene_and_only_looked_for_when_enabled(tmp_path):
    segs = await _scan(tmp_path, {25}, set(range(20, 30)), ["BUTTOCKS_EXPOSED", "GORE"], act="GORE")
    gore = [s for s in segs if s["labels"] == "GORE"]
    assert len(gore) == 1 and gore[0]["category"] == "violence"
    assert [s["labels"] for s in segs if s not in gore] == ["BUTTOCKS_EXPOSED"]   # not joined to nudity
    assert not _track({i: {"GORE": 0.9} for i in range(20, 30)}, enabled=ALL)
