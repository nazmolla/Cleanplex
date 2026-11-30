"""Shared per-user filtering profiles and effective preference resolution."""

PROFILES: dict[str, dict[str, dict]] = {
    "kids": {
        "nudity": {"level": 4, "action": "skip"},
        "sex": {"level": 4, "action": "skip"},
        "violence": {"level": 4, "action": "skip"},
        "language": {"level": 4, "action": "mute"},
        "drugs": {"level": 4, "action": "skip"},
        "fear": {"level": 3, "action": "skip"},
        "discrimination": {"level": 4, "action": "skip"},
        "commercial": {"level": 2, "action": "skip"},
        "dispensable": {"level": 2, "action": "skip"},
        "other": {"level": 4, "action": "skip"},
    },
    "teens": {
        "nudity": {"level": 4, "action": "skip"},
        "sex": {"level": 4, "action": "skip"},
        "violence": {"level": 3, "action": "skip"},
        "language": {"level": 3, "action": "mute"},
        "drugs": {"level": 3, "action": "skip"},
        "fear": {"level": 2, "action": "skip"},
        "discrimination": {"level": 3, "action": "skip"},
        "commercial": {"level": 2, "action": "skip"},
        "dispensable": {"level": 2, "action": "skip"},
        "other": {"level": 3, "action": "skip"},
    },
    "adults": {
        "nudity": {"level": 3, "action": "skip"},
        "sex": {"level": 3, "action": "skip"},
        "violence": {"level": 2, "action": "skip"},
        "language": {"level": 2, "action": "mute"},
        "drugs": {"level": 0, "action": ""},
        "fear": {"level": 0, "action": ""},
        "discrimination": {"level": 2, "action": "skip"},
        "commercial": {"level": 2, "action": "skip"},
        "dispensable": {"level": 0, "action": ""},
        "other": {"level": 2, "action": "skip"},
    },
}

PROFILE_NAMES = ("adults", "teens", "kids", "custom")


def effective_prefs(profile: str, stored: dict[str, dict]) -> dict[str, dict]:
    """Return a viewer's levels: preset baseline (Adults by default) with stored overrides.

    ``custom`` and unknown names keep the Adults baseline so editing one category
    does not silently tighten every category the viewer never touched.
    """
    baseline = PROFILES.get(profile) or PROFILES["adults"]
    result = {category: dict(pref) for category, pref in baseline.items()}
    result.update({category: dict(pref) for category, pref in stored.items()})
    return result
