"""Unit tests for the shared per-user profile presets."""

from cleanplex.user_profiles import PROFILE_NAMES, effective_prefs


def test_profile_names_are_adults_teens_kids_custom():
    assert PROFILE_NAMES == ("adults", "teens", "kids", "custom")


def test_effective_prefs_uses_adults_levels_for_unassigned_user():
    prefs = effective_prefs("adults", {})
    assert prefs["nudity"]["level"] == 3
    assert prefs["drugs"]["level"] == 0


def test_effective_prefs_merges_stored_override_over_preset():
    prefs = effective_prefs("kids", {"fear": {"level": 1, "action": "skip"}})
    assert prefs["fear"]["level"] == 1
    assert prefs["nudity"]["level"] == 4
