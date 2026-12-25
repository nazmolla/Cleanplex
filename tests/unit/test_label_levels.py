"""Scenes keep only their labels; a label's level lives in one place (2026-12-22)."""

import asyncio

import pytest

from cleanplex import database as db
from cleanplex.filter_engine import _is_filtered
from cleanplex.importers import _common
from cleanplex.importers._common import effective_severity


@pytest.fixture
def fresh_db(tmp_path):
    db.set_db_path(tmp_path / "t.db")
    asyncio.run(db.init_db())
    yield
    _common.LABEL_LEVEL_OVERRIDES.clear()


def _scene(labels, severity="low", source="scanner"):
    return {"labels": labels, "severity": severity, "source": source, "category": "nudity"}


def test_buttocks_rank_with_anus():
    assert effective_severity(_scene("BUTTOCKS_EXPOSED")) == effective_severity(_scene("ANUS_EXPOSED")) == "medium"


def test_a_detector_scene_is_judged_by_its_labels_not_what_was_stored():
    stale = _scene("BUTTOCKS_EXPOSED", severity="low")
    assert _is_filtered(stale, {"nudity": {"level": 2}})        # Medium viewer: cut, whatever the old copy says


def test_imported_and_subtitle_scenes_keep_their_own_severity():
    assert effective_severity(_scene("violence", severity="low", source="skp")) == "low"
    assert effective_severity(_scene("", severity="high", source="subtitle")) == "high"


def test_changing_a_label_level_changes_decisions_without_touching_scenes(fresh_db):
    scene = _scene("BUTTOCKS_EXPOSED", severity="medium")
    asyncio.run(db.set_label_level("BUTTOCKS_EXPOSED", "low"))
    assert not _is_filtered(scene, {"nudity": {"level": 2}}) and scene["severity"] == "medium"
    assert asyncio.run(db.get_label_levels())["BUTTOCKS_EXPOSED"] == "low"
    asyncio.run(db.set_label_level("BUTTOCKS_EXPOSED", None))
    assert _is_filtered(scene, {"nudity": {"level": 2}})
    with pytest.raises(ValueError):
        asyncio.run(db.set_label_level("NOT_A_LABEL", "low"))


def test_nude_sex_is_the_act_plus_a_bare_body_part():
    assert effective_severity(_scene("SEX")) == effective_severity(_scene("SEX_CLOTHED")) == "medium"
    assert effective_severity(_scene("SEX,BUTTOCKS_EXPOSED")) == "high"      # medium + medium, but nude sex
    assert effective_severity(_scene("SEX,FEMALE_BREAST_COVERED")) == "medium"
    assert effective_severity(_scene("KISSING,BUTTOCKS_EXPOSED")) == "medium"  # kissing is not sex


def test_every_action_can_be_picked_and_given_its_own_level(fresh_db):
    levels = asyncio.run(db.get_label_levels())
    assert all(levels[a] == "medium" for a in _common.ACTION_LABELS)
    asyncio.run(db.set_label_level("KISSING", "low"))
    assert effective_severity(_scene("KISSING")) == "low"


def test_action_labels_are_not_shared_with_hayaa():
    from cleanplex.hayaa_sync.planner import _labels
    assert _labels("SEX,FEMALE_BREAST_EXPOSED") == ["FEMALE_BREAST_EXPOSED"]
