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

# Legacy NudeNet label vocabulary kept for existing segments and Hayaa compatibility.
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
LEGACY_DETECTOR_LABELS = BODY_LABELS

# Legacy SigLIP action labels (kept for legacy scanner & backwards compatibility).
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
GORE = "GORE"
_SEX_ACTS = frozenset(ACTION_LABELS) - {"KISSING", "UNDRESSING"}
_BARE_PARTS = frozenset({
    "FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED", "FEMALE_BREAST_EXPOSED",
    "BUTTOCKS_EXPOSED", "ANUS_EXPOSED",
})

# Gen 4 unified dual-backbone + temporal classifier vocabulary (55 merged labels).
GEN4_CODE_TO_LABEL: dict[str, str] = {
    # Body (12)
    "bbf": "FEMALE_BREASTS_BARE",
    "bnf": "FEMALE_NIPPLE_SHOWING",
    "pu": "PUSSY_VISIBLE",
    "pe": "PENIS_VISIBLE",
    "anf": "ANUS_VISIBLE",
    "phf": "PUBIC_HAIR_ONLY",
    "nhf": "WOMAN_NAKED_PARTS_HIDDEN",
    "nhm": "MAN_NAKED_PARTS_HIDDEN",
    "buf": "BUTTOCKS_BARE",
    "bnm": "MALE_CHEST_BARE",
    "ftf": "WOMAN_BARE_FEET",
    "lgf": "WOMAN_BARE_LEGS",
    # Clothing (6)
    "br": "BRA",
    "li": "LINGERIE",
    "paf": "PANTIES_OR_THONG",
    "bkf": "BIKINI_OR_SWIMSUIT",
    "cl": "DEEP_CLEAVAGE",
    "pam": "UNDERWEAR_MAN",
    # Actions (29)
    "pv": "PENIS_IN_PUSSY_VISIBLE",
    "pa2": "PENIS_IN_ANUS_VISIBLE",
    "bj": "BLOWJOB",
    "hj": "HAND_ON_PENIS",
    "lp": "LICKING_PUSSY",
    "fp": "FINGERING_PUSSY",
    "faf": "FINGERING_ANUS",
    "laf": "LICKING_ANUS",
    "mf": "WOMAN_MASTURBATING",
    "mm": "MAN_MASTURBATING",
    "ty": "SEX_TOY_IN_USE",
    "sn": "SEX_NAKED_GENITALS_HIDDEN",
    "sb": "SUCKING_OR_LICKING_BREASTS",
    "tb": "HAND_ON_BARE_BREAST",
    "sc": "SEX_WITH_CLOTHES_ON",
    "su": "SEX_UNDER_COVERS",
    "dh": "GRINDING_WITH_CLOTHES_ON",
    "fc": "RUBBING_PUSSY_OVER_CLOTHES",
    "ab": "IN_BED_TOGETHER_NAKED",
    "st": "STRIPTEASE_OR_LAP_DANCE",
    "uo": "UNDRESSING_SOMEONE_ELSE",
    "usf": "WOMAN_UNDRESSING",
    "usm": "MAN_UNDRESSING",
    "tuf": "HAND_ON_BARE_BUTTOCKS",
    "km": "KISSING_ON_MOUTH",
    "kn": "KISSING_NECK_OR_BODY",
    "tc": "HAND_ON_BREAST_OVER_CLOTHES",
    "tkf": "HAND_ON_BUTTOCKS_OVER_CLOTHES",
    "sbm": "KISSING_OR_LICKING_MAN_CHEST",
    # Context / metadata only (8: positions + people)
    "wt": "WOMAN_ON_TOP",
    "ms": "MAN_ON_TOP",
    "fb": "FROM_BEHIND",
    "sd": "STANDING_OR_SIDE",
    "mw": "MAN_AND_WOMAN",
    "ww": "WOMEN_ONLY",
    "mm2": "MEN_ONLY",
    "gr": "THREE_OR_MORE",
}
GEN4_LABELS = tuple(GEN4_CODE_TO_LABEL.values())
GEN4_FINE_LABELS = GEN4_LABELS
GEN4_CONTEXT_LABELS = frozenset({
    "WOMAN_ON_TOP", "MAN_ON_TOP", "FROM_BEHIND", "STANDING_OR_SIDE",
    "MAN_AND_WOMAN", "WOMEN_ONLY", "MEN_ONLY", "THREE_OR_MORE",
})

# Public Gen 4 Modesty vocabulary (14 clean, clinical family-filtering buckets).
# Strictly disjoint from both legacy BODY_LABELS/ACTION_LABELS and private 55-label GEN4_LABELS.
MODESTY_LABELS = (
    # High (3)
    "EXPLICIT_SEXUAL_CONTENT",
    "EXPOSED_GENITALIA",
    "EXPOSED_FEMALE_BREASTS",
    # Medium (2)
    "IMPLIED_SEXUAL_ACTIVITY",
    "HIDDEN_NUDITY_OR_UNDRESSING",
    # Low (6)
    "BARE_BUTTOCKS",
    "LINGERIE_OR_UNDERWEAR",
    "SWIMWEAR",
    "REVEALING_CLEAVAGE",
    "ROMANTIC_KISSING",
    "SUGGESTIVE_TOUCHING",
    # Minimal (3)
    "BARE_MALE_CHEST",
    "MENS_UNDERWEAR",
    "BARE_LEGS_OR_FEET",
)

# Deterministic parent projection from private 55-label Gen 4 -> 14 public Modesty buckets.
# Context-only Gen 4 tags (positions/people) intentionally have no Modesty bucket.
GEN4_TO_MODESTY: dict[str, str] = {
    # High -> EXPLICIT_SEXUAL_CONTENT
    "PENIS_IN_PUSSY_VISIBLE": "EXPLICIT_SEXUAL_CONTENT",
    "PENIS_IN_ANUS_VISIBLE": "EXPLICIT_SEXUAL_CONTENT",
    "BLOWJOB": "EXPLICIT_SEXUAL_CONTENT",
    "HAND_ON_PENIS": "EXPLICIT_SEXUAL_CONTENT",
    "LICKING_PUSSY": "EXPLICIT_SEXUAL_CONTENT",
    "FINGERING_PUSSY": "EXPLICIT_SEXUAL_CONTENT",
    "FINGERING_ANUS": "EXPLICIT_SEXUAL_CONTENT",
    "LICKING_ANUS": "EXPLICIT_SEXUAL_CONTENT",
    "WOMAN_MASTURBATING": "EXPLICIT_SEXUAL_CONTENT",
    "MAN_MASTURBATING": "EXPLICIT_SEXUAL_CONTENT",
    "SEX_TOY_IN_USE": "EXPLICIT_SEXUAL_CONTENT",
    "SEX_NAKED_GENITALS_HIDDEN": "EXPLICIT_SEXUAL_CONTENT",
    "SUCKING_OR_LICKING_BREASTS": "EXPLICIT_SEXUAL_CONTENT",
    "HAND_ON_BARE_BREAST": "EXPLICIT_SEXUAL_CONTENT",
    # High -> EXPOSED_GENITALIA
    "PUSSY_VISIBLE": "EXPOSED_GENITALIA",
    "PENIS_VISIBLE": "EXPOSED_GENITALIA",
    "ANUS_VISIBLE": "EXPOSED_GENITALIA",
    # High -> EXPOSED_FEMALE_BREASTS
    "FEMALE_BREASTS_BARE": "EXPOSED_FEMALE_BREASTS",
    "FEMALE_NIPPLE_SHOWING": "EXPOSED_FEMALE_BREASTS",
    # Medium -> IMPLIED_SEXUAL_ACTIVITY
    "SEX_WITH_CLOTHES_ON": "IMPLIED_SEXUAL_ACTIVITY",
    "SEX_UNDER_COVERS": "IMPLIED_SEXUAL_ACTIVITY",
    "GRINDING_WITH_CLOTHES_ON": "IMPLIED_SEXUAL_ACTIVITY",
    "RUBBING_PUSSY_OVER_CLOTHES": "IMPLIED_SEXUAL_ACTIVITY",
    # Medium -> HIDDEN_NUDITY_OR_UNDRESSING
    "WOMAN_NAKED_PARTS_HIDDEN": "HIDDEN_NUDITY_OR_UNDRESSING",
    "MAN_NAKED_PARTS_HIDDEN": "HIDDEN_NUDITY_OR_UNDRESSING",
    "PUBIC_HAIR_ONLY": "HIDDEN_NUDITY_OR_UNDRESSING",
    "IN_BED_TOGETHER_NAKED": "HIDDEN_NUDITY_OR_UNDRESSING",
    "STRIPTEASE_OR_LAP_DANCE": "HIDDEN_NUDITY_OR_UNDRESSING",
    "UNDRESSING_SOMEONE_ELSE": "HIDDEN_NUDITY_OR_UNDRESSING",
    "WOMAN_UNDRESSING": "HIDDEN_NUDITY_OR_UNDRESSING",
    "MAN_UNDRESSING": "HIDDEN_NUDITY_OR_UNDRESSING",
    "HAND_ON_BARE_BUTTOCKS": "HIDDEN_NUDITY_OR_UNDRESSING",
    # Low
    "BUTTOCKS_BARE": "BARE_BUTTOCKS",
    "BRA": "LINGERIE_OR_UNDERWEAR",
    "LINGERIE": "LINGERIE_OR_UNDERWEAR",
    "PANTIES_OR_THONG": "LINGERIE_OR_UNDERWEAR",
    "BIKINI_OR_SWIMSUIT": "SWIMWEAR",
    "DEEP_CLEAVAGE": "REVEALING_CLEAVAGE",
    "KISSING_ON_MOUTH": "ROMANTIC_KISSING",
    "KISSING_NECK_OR_BODY": "ROMANTIC_KISSING",
    "KISSING_OR_LICKING_MAN_CHEST": "ROMANTIC_KISSING",
    "HAND_ON_BREAST_OVER_CLOTHES": "SUGGESTIVE_TOUCHING",
    "HAND_ON_BUTTOCKS_OVER_CLOTHES": "SUGGESTIVE_TOUCHING",
    # Minimal
    "MALE_CHEST_BARE": "BARE_MALE_CHEST",
    "UNDERWEAR_MAN": "MENS_UNDERWEAR",
    "WOMAN_BARE_LEGS": "BARE_LEGS_OR_FEET",
    "WOMAN_BARE_FEET": "BARE_LEGS_OR_FEET",
}

LEGACY_TO_MODESTY: dict[str, str] = {
    "FEMALE_GENITALIA_EXPOSED": "EXPOSED_GENITALIA",
    "MALE_GENITALIA_EXPOSED": "EXPOSED_GENITALIA",
    "ANUS_EXPOSED": "EXPOSED_GENITALIA",
    "FEMALE_BREAST_EXPOSED": "EXPOSED_FEMALE_BREASTS",
    "BUTTOCKS_EXPOSED": "BARE_BUTTOCKS",
    "FEMALE_BREAST_COVERED": "LINGERIE_OR_UNDERWEAR",
    "FEMALE_GENITALIA_COVERED": "LINGERIE_OR_UNDERWEAR",
    "MALE_BREAST_EXPOSED": "BARE_MALE_CHEST",
    "FEET_EXPOSED": "BARE_LEGS_OR_FEET",
    "SEX": "EXPLICIT_SEXUAL_CONTENT",
    "FINGERING": "EXPLICIT_SEXUAL_CONTENT",
    "MASTURBATION": "EXPLICIT_SEXUAL_CONTENT",
    "ORAL_SEX": "EXPLICIT_SEXUAL_CONTENT",
    "BREAST_FONDLING": "EXPLICIT_SEXUAL_CONTENT",
    "SEX_CLOTHED": "IMPLIED_SEXUAL_ACTIVITY",
    "FOREPLAY": "IMPLIED_SEXUAL_ACTIVITY",
    "STRADDLING": "IMPLIED_SEXUAL_ACTIVITY",
    "SEX_SCENE": "IMPLIED_SEXUAL_ACTIVITY",
    "UNDRESSING": "HIDDEN_NUDITY_OR_UNDRESSING",
    "KISSING": "ROMANTIC_KISSING",
}

# Combined detector label vocabulary (legacy + public Gen 4 Modesty + private Gen 4 fine).
DETECTOR_LABELS = LEGACY_DETECTOR_LABELS + ACTION_LABELS + (GORE,) + MODESTY_LABELS + GEN4_LABELS
# Severity of a detected label, which sets what each viewer level skips: a segment fires
# when level + rank > 4 (SEVERITY_RANK), so level 4 skips everything, 3 low and up, 2
# medium and up, 1 only high, 0 nothing (#126, #230). Labels not listed are minimal
# (covered buttocks, anus and belly, feet, armpits, faces, male breast).
LABEL_SEVERITY = {
    # Legacy NudeNet labels
    "FEMALE_GENITALIA_EXPOSED": "high",
    "MALE_GENITALIA_EXPOSED": "high",
    "FEMALE_BREAST_EXPOSED": "high",
    "BUTTOCKS_EXPOSED": "medium",
    "ANUS_EXPOSED": "medium",
    "BELLY_EXPOSED": "medium",
    "FEMALE_GENITALIA_COVERED": "low",
    "FEMALE_BREAST_COVERED": "low",
    # Legacy SigLIP action labels
    **dict.fromkeys(ACTION_LABELS, "medium"),
    GORE: "medium",
    # Public Gen 4 Modesty buckets (14 labels)
    "EXPLICIT_SEXUAL_CONTENT": "high",
    "EXPOSED_GENITALIA": "high",
    "EXPOSED_FEMALE_BREASTS": "high",
    "IMPLIED_SEXUAL_ACTIVITY": "medium",
    "HIDDEN_NUDITY_OR_UNDRESSING": "medium",
    "BARE_BUTTOCKS": "low",
    "LINGERIE_OR_UNDERWEAR": "low",
    "SWIMWEAR": "low",
    "REVEALING_CLEAVAGE": "low",
    "ROMANTIC_KISSING": "low",
    "SUGGESTIVE_TOUCHING": "low",
    "BARE_MALE_CHEST": "minimal",
    "MENS_UNDERWEAR": "minimal",
    "BARE_LEGS_OR_FEET": "minimal",
    # Gen 4 — High (explicit nudity & explicit sexual acts)
    "FEMALE_BREASTS_BARE": "high",
    "FEMALE_NIPPLE_SHOWING": "high",
    "PUSSY_VISIBLE": "high",
    "PENIS_VISIBLE": "high",
    "PENIS_IN_PUSSY_VISIBLE": "high",
    "PENIS_IN_ANUS_VISIBLE": "high",
    "BLOWJOB": "high",
    "HAND_ON_PENIS": "high",
    "LICKING_PUSSY": "high",
    "FINGERING_PUSSY": "high",
    "FINGERING_ANUS": "high",
    "LICKING_ANUS": "high",
    "WOMAN_MASTURBATING": "high",
    "MAN_MASTURBATING": "high",
    "SEX_TOY_IN_USE": "high",
    "SEX_NAKED_GENITALS_HIDDEN": "high",
    "SUCKING_OR_LICKING_BREASTS": "high",
    "HAND_ON_BARE_BREAST": "high",
    # Gen 4 — Medium (implicit/clothed sex, hidden full nudity, undressing)
    "ANUS_VISIBLE": "medium",
    "PUBIC_HAIR_ONLY": "medium",
    "WOMAN_NAKED_PARTS_HIDDEN": "medium",
    "MAN_NAKED_PARTS_HIDDEN": "medium",
    "SEX_WITH_CLOTHES_ON": "medium",
    "SEX_UNDER_COVERS": "medium",
    "GRINDING_WITH_CLOTHES_ON": "medium",
    "RUBBING_PUSSY_OVER_CLOTHES": "medium",
    "IN_BED_TOGETHER_NAKED": "medium",
    "STRIPTEASE_OR_LAP_DANCE": "medium",
    "UNDRESSING_SOMEONE_ELSE": "medium",
    "WOMAN_UNDRESSING": "medium",
    "MAN_UNDRESSING": "medium",
    "HAND_ON_BARE_BUTTOCKS": "medium",
    # Gen 4 — Low (bare buttocks, underwear, swimwear, cleavage, kissing)
    "BUTTOCKS_BARE": "low",
    "BRA": "low",
    "LINGERIE": "low",
    "PANTIES_OR_THONG": "low",
    "BIKINI_OR_SWIMSUIT": "low",
    "DEEP_CLEAVAGE": "low",
    "KISSING_ON_MOUTH": "low",
    "KISSING_NECK_OR_BODY": "low",
    "HAND_ON_BREAST_OVER_CLOTHES": "low",
    "HAND_ON_BUTTOCKS_OVER_CLOTHES": "low",
    "KISSING_OR_LICKING_MAN_CHEST": "low",
    # Gen 4 — Minimal (incidental body parts / men's underwear)
    "MALE_CHEST_BARE": "minimal",
    "UNDERWEAR_MAN": "minimal",
    "WOMAN_BARE_LEGS": "minimal",
    "WOMAN_BARE_FEET": "minimal",
}
SEVERITY_RANK = {"minimal": 1, "low": 2, "medium": 3, "high": 4}
TIER_RANK_WITH_NONE = {"none": 0, **SEVERITY_RANK}
VALID_LABEL_TIERS = ("none", *ALL_SEVERITIES)
MAX_LEVEL = 4
_SEVERITY_ORDER = SEVERITY_RANK


# Legacy per-label level overrides loaded from label_levels table (if used).
LABEL_LEVEL_OVERRIDES: dict[str, str] = {}

# Segments a detector made: their level comes from their labels. Imported segments (skip files,
# pastes) and subtitle segments keep the severity their author set.
DETECTOR_SOURCES = ("scanner", "siglip", "hayaa")


def default_severity_for(label: str) -> str:
    """Return the built-in tier for one label ('none' for context-only Gen 4 tags, else minimal..high)."""
    if label in GEN4_CONTEXT_LABELS:
        return "none"
    return LABEL_SEVERITY.get(label, "minimal")


def project_labels_to_modesty(labels: list[str] | tuple[str, ...] | str) -> list[str]:
    """Project fine Gen 4, Modesty, or legacy labels onto unique public Modesty buckets."""
    items = [x.strip() for x in labels.split(",") if x.strip()] if isinstance(labels, str) else list(labels)
    modesty_set = set(MODESTY_LABELS)
    out: list[str] = []
    for lbl in items:
        mapped = lbl if lbl in modesty_set else (GEN4_TO_MODESTY.get(lbl) or LEGACY_TO_MODESTY.get(lbl))
        if mapped and mapped not in out:
            out.append(mapped)
    return out


def label_granularity(labels: list[str] | tuple[str, ...] | str) -> int:
    """Return vocabulary granularity level: 3=Gen 4 fine, 2=Modesty public, 1=legacy, 0=none."""
    items = [x.strip() for x in labels.split(",") if x.strip()] if isinstance(labels, str) else list(labels)
    if not items:
        return 0
    fine = set(GEN4_LABELS)
    modesty = set(MODESTY_LABELS)
    if any(lbl in fine for lbl in items):
        return 3
    if any(lbl in modesty for lbl in items):
        return 2
    return 1


def label_level(label: str) -> str:
    """The level of one detector label: the owner's override, else the built-in default."""
    return LABEL_LEVEL_OVERRIDES.get(label) or default_severity_for(label)


def effective_label_severities(overrides: dict[str, str] | None = None) -> dict[str, str]:
    """Return the complete {label: tier} map after applying any valid user bucket overrides."""
    merged = {lbl: default_severity_for(lbl) for lbl in DETECTOR_LABELS}
    if overrides:
        for lbl, tier in overrides.items():
            if lbl in merged and tier in VALID_LABEL_TIERS:
                merged[lbl] = tier
    return merged


def severity_for_labels(
    labels: str,
    default: str = "high",
    overrides: dict[str, str] | None = None,
) -> str:
    """Return the highest severity among comma-separated *labels*; *default* if none.

    Context-only labels ('none') are ignored unless no scored label is present.
    For legacy SigLIP labels, a sexual act together with a bare body part is high.
    """
    found = [lbl.strip() for lbl in (labels or "").split(",") if lbl.strip()]
    if not found:
        return default
    if _SEX_ACTS.intersection(found) and _BARE_PARTS.intersection(found):
        return "high"
    table = effective_label_severities(overrides) if overrides else None
    tiers = []
    for lbl in found:
        t = table.get(lbl, default_severity_for(lbl)) if table is not None else label_level(lbl)
        if t != "none":
            tiers.append(t)
    if not tiers:
        return default
    return max(tiers, key=_SEVERITY_ORDER.__getitem__)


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
