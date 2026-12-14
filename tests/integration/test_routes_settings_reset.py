"""POST /api/settings/reset (#256)."""

from cleanplex import database as db
from cleanplex.web.routes.settings import reset_settings


async def test_reset_restores_preferences_and_keeps_the_connection(setup_db):
    await db.update_settings({
        "plex_url": "http://plex:32400", "plex_token": "tok", "excluded_library_ids": '["2"]',
        "scan_ratings": '["R"]', "enforcement_enabled": "1", "scan_step_ms": "4000", "siglip_enabled": "0",
    })
    await reset_settings()
    s = await db.get_all_settings()
    assert s["scan_step_ms"] == "1000" and s["siglip_enabled"] == "1"
    assert s["plex_url"] == "http://plex:32400" and s["plex_token"] == "tok"
    assert s["excluded_library_ids"] == '["2"]' and s["scan_ratings"] == '["R"]'
    assert s["enforcement_enabled"] == "1"


async def test_reset_keeps_the_model_size_of_a_custom_model(setup_db):
    await db.update_settings({"nudenet_model": "640m", "nudenet_model_path": "/m/custom.onnx"})
    await reset_settings()
    assert await db.get_setting("nudenet_model", "") == "640m"
