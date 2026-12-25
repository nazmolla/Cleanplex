"""Shared helpers for skip file parsers: timestamps and the category vocabulary."""

from __future__ import annotations

import re

# MovieContentFilter 1.1.0 top-level categories. Parsers normalize onto these so
# user preferences and analytics work the same regardless of source format.
CATEGORIES = (
    "commercial",
    "discrimination",
    "dispensable",
    "drugs",
    "fear",
    "language",
    "nudity",
    "sex",
    "violence",
    "other",
)

SEVERITIES = ("low", "medium", "high")
# Imported files use the MovieContentFilter severities above; detector labels add a lowest
# tier, "minimal", for incidental body parts (#230).
ALL_SEVERITIES = ("minimal", "low", "medium", "high")

# NudeNet's label vocabulary.
BODY_LABELS = (
    "FEMALE_GENITALIA_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "MALE_BREAST_EXPOSED",
    "ANUS_EXPOSED",
    "BUTTOCKS_EXPOSED",
    "FEET_EXPOSED",
    "BELLY_EXPOSED",
    "ARMPITS_EXPOSED",
    "FEMALE_GENITALIA_COVERED",
    "FEMALE_BREAST_COVERED",
    "MALE_BREAST_COVERED",
    "ANUS_COVERED",
    "BUTTOCKS_COVERED",
    "FEET_COVERED",
    "BELLY_COVERED",
    "ARMPITS_COVERED",
    "FACE_FEMALE",
    "FACE_MALE",
)

# What people do in a scene. Whether they are nude is not part of these: a scene carries the act and
# the body parts seen as separate labels (see severity_for_labels).
ACTION_LABELS = (
    "SEX",
    "SEX_CLOTHED",
    "KISSING",
    "FINGERING",
    "MASTURBATION",
    "BREAST_FONDLING",
    "FOREPLAY",
    "ORAL_SEX",
    "UNDRESSING",
    "STRADDLING",
    "SEX_SCENE",  # sexual, but no more specific act fits
)

# The labels a detector segment can carry, and what a user may relabel one to.
# Gore is looked for only when it is enabled in scan_labels, which it is not by default.
GORE = "GORE"
DETECTOR_LABELS = BODY_LABELS + ACTION_LABELS + (GORE,)

# A sexual act with one of these parts bare is nude sex, always the highest level.
_SEX_ACTS = frozenset(ACTION_LABELS) - {"KISSING", "UNDRESSING"}
_BARE_PARTS = frozenset({
    "FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED", "FEMALE_BREAST_EXPOSED",
    "BUTTOCKS_EXPOSED", "ANUS_EXPOSED",
})

# Severity of a detected label, which sets what each viewer level skips: a segment fires
# when level + rank > 4 (SEVERITY_RANK), so level 4 skips everything, 3 low and up, 2
# medium and up, 1 only high, 0 nothing (#126, #230). Labels not listed are minimal
# (covered buttocks, anus and belly, feet, armpits, faces, male breast).
LABEL_SEVERITY = {
    "FEMALE_GENITALIA_EXPOSED": "high",
    "MALE_GENITALIA_EXPOSED": "high",
    "FEMALE_BREAST_EXPOSED": "high",
    "BUTTOCKS_EXPOSED": "medium",
    "ANUS_EXPOSED": "medium",
    "BELLY_EXPOSED": "medium",
    "FEMALE_GENITALIA_COVERED": "low",
    "FEMALE_BREAST_COVERED": "low",
    # One below nude sex for now; the owner sets them from samples later.
    **dict.fromkeys(ACTION_LABELS, "medium"),
    GORE: "medium",
}
SEVERITY_RANK = {"minimal": 1, "low": 2, "medium": 3, "high": 4}
MAX_LEVEL = 4
_SEVERITY_ORDER = SEVERITY_RANK


# The owner's own levels for labels, over LABEL_SEVERITY: the label_levels table, loaded by
# database.init_db and kept current by database.set_label_level. A scene stores only its labels;
# its level is looked up here every time, so changing a label's level never rewrites scenes.
LABEL_LEVEL_OVERRIDES: dict[str, str] = {}

# Segments a detector made: their level comes from their labels. Imported segments (skip files,
# pastes) and subtitle segments keep the severity their author set.
DETECTOR_SOURCES = ("scanner", "siglip", "hayaa")


def label_level(label: str) -> str:
    """The level of one detector label: the owner's override, else the built-in default."""
    return LABEL_LEVEL_OVERRIDES.get(label) or LABEL_SEVERITY.get(label, "minimal")


def severity_for_labels(labels: str, default: str = "high") -> str:
    """Return the highest level among comma-separated *labels*; *default* if none.

    A sexual act together with a bare body part is nude sex: high, whatever each is alone.
    """
    found = [lbl.strip() for lbl in (labels or "").split(",") if lbl.strip()]
    if not found:
        return default
    if _SEX_ACTS.intersection(found) and _BARE_PARTS.intersection(found):
        return "high"
    return max((label_level(lbl) for lbl in found), key=_SEVERITY_ORDER.__getitem__)


def effective_severity(segment: dict) -> str:
    """The level a segment is judged at now: from its labels when a detector made it."""
    stored = segment.get("severity") or "high"
    if segment.get("source") in DETECTOR_SOURCES and segment.get("labels"):
        return severity_for_labels(segment["labels"], stored)
    return stored
ACTIONS = ("skip", "mute", "blank", "blur", "fast")
CHANNELS = ("both", "video", "audio")

_TIME_RE = re.compile(r"^\d+(:\d{1,2}){0,2}([.,]\d+)?$")


class ParseError(ValueError):
    """Raised when a skip file cannot be understood. Message is user-facing."""


def to_ms(value: str) -> int:
    """Convert a skip-file timestamp to milliseconds.

    Accepts `H:MM:SS.ss`, `MM:SS.ss` and bare seconds, with `,` or `.` as the
    decimal separator. Hours are not zero-padded in VideoSkip output, and EDL
    files often use plain float seconds, so all three shapes are common.
    """
    raw = value.strip().replace(",", ".")
    if raw.startswith("#"):
        raise ParseError(
            f"Frame-based timing ({value}) is not supported: the frame rate is "
            "unknown at import time. Re-export the file with time-based timings."
        )
    if not _TIME_RE.match(raw):
        raise ParseError(f"Unrecognised timestamp: {value!r}")

    parts = raw.split(":")
    try:
        seconds = float(parts[-1])
        if len(parts) >= 2:
            seconds += int(parts[-2]) * 60
        if len(parts) == 3:
            seconds += int(parts[0]) * 3600
    except ValueError as exc:
        raise ParseError(f"Unrecognised timestamp: {value!r}") from exc
    return int(round(seconds * 1000))


def to_timestamp(ms: int) -> str:
    """Render milliseconds as `HH:MM:SS.mmm`, the form MCF requires."""
    total_seconds, millis = divmod(max(0, int(ms)), 1000)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def validate_segment(seg: dict) -> dict:
    """Normalize one parsed segment, raising if the times make no sense."""
    if seg["end_ms"] < seg["start_ms"]:
        raise ParseError(
            f"Segment ends before it starts ({seg['start_ms']}ms → {seg['end_ms']}ms)"
        )
    seg.setdefault("category", "other")
    seg.setdefault("severity", "high")
    seg.setdefault("action", "skip")
    seg.setdefault("channel", "both")
    seg.setdefault("labels", "")
    if seg["category"] not in CATEGORIES:
        seg["category"] = "other"
    if seg["severity"] not in SEVERITIES:
        seg["severity"] = "high"
    if seg["channel"] not in CHANNELS:
        seg["channel"] = "both"
    return seg
