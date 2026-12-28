"""Unit tests for Gen 4 tier-aware segment splitting, instant re-bucketing, and Hayaa pause."""

from __future__ import annotations

import json
import numpy as np
import pytest

from cleanplex import database as db
from cleanplex import gen4_detector, hayaa, scanner
from cleanplex.hayaa_sync.service import HayaaSyncService
from cleanplex.importers._common import (
    DETECTOR_LABELS,
    GEN4_LABELS,
    effective_label_severities,
    severity_for_labels,
)


def test_gen4_labels_registered_and_non_overlapping():
    assert len(GEN4_LABELS) == 55
    assert set(GEN4_LABELS) <= set(DETECTOR_LABELS)
    sevs = effective_label_severities()
    assert sevs["FEMALE_BREASTS_BARE"] == "high"
    assert sevs["SEX_UNDER_COVERS"] == "medium"
    assert sevs["BUTTOCKS_BARE"] == "low"
    assert sevs["BRA"] == "low"
    assert sevs["WOMAN_BARE_FEET"] == "minimal"
    assert sevs["MAN_AND_WOMAN"] == "none"


def test_tier_splitter_never_merges_covered_bra_into_bare_breast():
    """LOW (BRA) followed immediately by HIGH (FEMALE_BREASTS_BARE) must split into 2 segments."""
    labels = ["BRA", "FEMALE_BREASTS_BARE", "MAN_AND_WOMAN"]
    n = 30
    ts_ms = np.arange(n, dtype=np.int64) * 1000
    sc_p = np.zeros((n, 5), dtype=np.float32)
    cd_p = np.zeros((n, len(labels)), dtype=np.float32)

    # 0..4s: dialogue with man & woman only (context tag -> must NOT trigger!)
    cd_p[0:5, 2] = 0.95
    # 5..14s: bra (LOW)
    cd_p[5:15, 0] = 0.85
    cd_p[5:15, 2] = 0.90
    # 15..24s: bare breasts (HIGH)
    cd_p[15:25, 1] = 0.92
    cd_p[15:25, 2] = 0.90

    segs = gen4_detector.split_timeline_into_tier_segments(ts_ms, sc_p, cd_p, labels)
    assert len(segs) == 2
    assert segs[0]["severity"] == "low"
    assert segs[0]["start_ms"] == 5000 and segs[0]["end_ms"] == 15000
    assert "BRA" in segs[0]["labels"] and "FEMALE_BREASTS_BARE" not in segs[0]["labels"]

    assert segs[1]["severity"] == "high"
    assert segs[1]["start_ms"] == 15000 and segs[1]["end_ms"] == 25000
    assert "FEMALE_BREASTS_BARE" in segs[1]["labels"]
    assert segs[1]["label_timeline"]  # compact timeline stored for instant re-bucketing


def test_tier_splitter_hysteresis_and_sandwiched_dip_absorption():
    """Brief 2-second score flicker inside a continuous HIGH scene stays one HIGH segment."""
    labels = ["FEMALE_BREASTS_BARE", "WOMAN_NAKED_PARTS_HIDDEN"]
    n = 25
    ts_ms = np.arange(n, dtype=np.int64) * 1000
    sc_p = np.zeros((n, 5), dtype=np.float32)
    cd_p = np.zeros((n, 2), dtype=np.float32)

    cd_p[2:22, 0] = 0.80  # HIGH
    cd_p[2:22, 1] = 0.70  # MEDIUM underneath
    # 2-second dip in HIGH score at 10..11s (sandwiched inside HIGH)
    cd_p[10:12, 0] = 0.15

    segs = gen4_detector.split_timeline_into_tier_segments(ts_ms, sc_p, cd_p, labels)
    assert len(segs) == 1
    assert segs[0]["severity"] == "high"
    assert segs[0]["start_ms"] == 2000 and segs[0]["end_ms"] == 22000


@pytest.mark.asyncio
async def test_instant_rebucket_splits_on_label_downgrade(tmp_path):
    """Downgrading one label inside a combined HIGH segment splits it cleanly from stored timeline."""
    db.set_db_path(tmp_path / "test.db")
    await db.init_db()

    timeline = json.dumps([
        [10, 19, ["FEMALE_BREASTS_BARE"]],
        [20, 29, ["PUSSY_VISIBLE"]],
    ])
    await db.insert_segment(
        plex_guid="imdb://tt9999",
        title="Test Film",
        start_ms=10_000,
        end_ms=30_000,
        confidence=0.95,
        labels="FEMALE_BREASTS_BARE,PUSSY_VISIBLE",
        severity="high",
        source="scanner",
        detector="gen4",
        label_timeline=timeline,
        mark_refined=True,
    )

    # Downgrade FEMALE_BREASTS_BARE from high -> medium while PUSSY_VISIBLE stays high.
    overrides = {"FEMALE_BREASTS_BARE": "medium"}
    res = await scanner.rebucket_segments_for_severity_change(overrides)
    assert res["split"] == 1
    assert res["section_rescans_queued"] == 0

    segs = await db.get_segments_for_guid("imdb://tt9999")
    assert len(segs) == 2
    assert (segs[0]["start_ms"], segs[0]["end_ms"], segs[0]["severity"]) == (10_000, 20_000, "medium")
    assert (segs[1]["start_ms"], segs[1]["end_ms"], segs[1]["severity"]) == (20_000, 30_000, "high")


@pytest.mark.asyncio
async def test_hayaa_sync_paused_when_gen4_enabled(tmp_path):
    """Hayaa automatic and manual sync stay paused while scanner_engine == 'gen4'."""
    db.set_db_path(tmp_path / "test.db")
    await db.init_db()
    await db.set_setting("scanner_engine", "gen4")
    await db.set_setting("hayaa_auto_sync", "1")

    svc = HayaaSyncService()
    assert await svc.auto_sync_due() is False
    with pytest.raises(hayaa.HayaaError, match="paused"):
        await svc.run_sync(manual=True)


def test_severity_overrides_respected():
    assert severity_for_labels("FEMALE_BREASTS_BARE") == "high"
    assert severity_for_labels("FEMALE_BREASTS_BARE", overrides={"FEMALE_BREASTS_BARE": "low"}) == "low"
    assert gen4_detector.segment_has_mixed_tiers("BRA,FEMALE_BREASTS_BARE") is True
    assert gen4_detector.segment_has_mixed_tiers("BRA,LINGERIE") is False


@pytest.mark.asyncio
async def test_legacy_feedback_does_not_suppress_or_overwrite_gen4(tmp_path):
    """Old NudeNet/SigLIP false positives and relabels must not carry over onto Gen 4 segments."""
    db.set_db_path(tmp_path / "test.db")
    await db.init_db()

    # Legacy NudeNet segment marked false positive, and another relabeled.
    leg_fp = await db.insert_segment(
        "imdb://tt1234", "Movie", 10_000, 20_000,
        labels="FEMALE_BREAST_EXPOSED", severity="high", source="scanner", detector="nudenet-320n",
    )
    await db.mark_segment_false_positive(leg_fp)
    leg_rl = await db.insert_segment(
        "imdb://tt1234", "Movie", 40_000, 50_000,
        labels="FEMALE_BREAST_EXPOSED", severity="high", source="scanner", detector="nudenet-320n",
    )
    await db.relabel_segment(leg_rl, ["BUTTOCKS_EXPOSED"])

    # Gen 4 scan overlaps both windows -> must stay active and keep Gen 4 labels.
    g4_a = await db.insert_segment(
        "imdb://tt1234", "Movie", 12_000, 18_000,
        labels="MALE_CHEST_BARE", severity="minimal", source="scanner", detector="gen4",
    )
    g4_b = await db.insert_segment(
        "imdb://tt1234", "Movie", 42_000, 48_000,
        labels="FEMALE_BREASTS_BARE", severity="high", source="scanner", detector="gen4",
    )
    seg_a = await db.get_segment_by_id(g4_a)
    seg_b = await db.get_segment_by_id(g4_b)
    assert seg_a["false_positive"] == 0
    assert seg_b["labels"] == "FEMALE_BREASTS_BARE"

    # Gen 4 feedback DOES carry over onto a later Gen 4 rescan.
    await db.mark_segment_false_positive(g4_a)
    g4_a2 = await db.insert_segment(
        "imdb://tt1234", "Movie", 12_000, 18_000,
        labels="MALE_CHEST_BARE", severity="minimal", source="scanner", detector="gen4",
    )
    assert (await db.get_segment_by_id(g4_a2))["false_positive"] == 1
