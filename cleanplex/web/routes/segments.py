import asyncio
import hashlib
import json
import mimetypes
import os
import shutil
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator

from ...logger import get_logger
import cleanplex.plex_client as plex_mod
from ... import database as db
from ...importers._common import effective_severity
from ... import events
from ... import frame_extractor
from ... import hayaa_sync
from ... import hover_previews
from ... import scanner as scan_mod
from ... import segment_files
from . import thumbnails as thumbnails_route
from ...importers._common import DETECTOR_LABELS, GEN4_LABELS

_GEN4_LABEL_SET = frozenset(GEN4_LABELS)


def _filter_display_labels(seg: dict, enabled_labels: set[str]) -> str:
    """Apply legacy NudeNet scan_labels filtering only to legacy segments; keep Gen 4 labels intact."""
    labels = seg.get("labels", "") or ""
    if not labels or not enabled_labels:
        return labels
    if (seg.get("detector") or "").startswith("gen4"):
        return labels
    tokens = [l.strip() for l in labels.split(",") if l.strip()]
    if any(t in _GEN4_LABEL_SET for t in tokens):
        return ",".join(tokens)
    return ",".join(t for t in tokens if t in enabled_labels)

logger = get_logger(__name__)
router = APIRouter(prefix="/api", tags=["segments"])

# Pending debounce tasks keyed by plex_guid — cancelled and replaced on each delete.
# This ensures bulk deletes trigger at most one Plex metadata write per title.

# scan_labels changes only when the user edits Settings, so a 30-second TTL avoids
# opening a second aiosqlite connection on every segment-panel expand.
_scan_labels_cache: tuple[float, str] | None = None  # (monotonic_time, raw_json_str)
_SCAN_LABELS_CACHE_TTL = 30.0

# Plex artwork proxy cache — keyed by image path, value is (monotonic_time, bytes, content_type).
# Artwork rarely changes; 1-hour TTL avoids repeated outbound Plex HTTP calls.
# Capped at 300 entries to bound memory; oldest entry is evicted on overflow.
_plex_image_cache: dict[str, tuple[float, bytes, str]] = {}
_PLEX_IMAGE_CACHE_TTL = 3600.0
_PLEX_IMAGE_CACHE_MAX = 300

# Disk-based poster cache: persists across server restarts and survives process memory limits.
# Files are stored under ~/.cleanplex/posters/ and refreshed when older than 7 days.
_POSTERS_DIR = Path.home() / ".cleanplex" / "posters"
_POSTER_DISK_TTL = 7 * 24 * 3600.0  # 7 days


def _invalidate_scan_labels_cache() -> None:
    global _scan_labels_cache
    _scan_labels_cache = None


def _plex_image_proxy_url(path: str) -> str:
    if not path:
        return ""
    return f"/api/plex-image?path={quote(path, safe='')}"


# ── Libraries / titles tree ───────────────────────────────────────────────────

@router.get("/libraries")
async def get_libraries():
    """Return all Plex library sections."""
    try:
        client = plex_mod.get_client()
        sections = await client.get_library_sections()
        return {
            "libraries": [
                {"id": s.section_id, "title": s.title, "type": s.section_type}
                for s in sections
            ]
        }
    except RuntimeError:
        return {"libraries": [], "error": "Plex not configured"}


def _versions_payload(item) -> list[dict]:
    """Extract per-version payloads from a Plex MediaItem for DB storage."""
    versions = getattr(item, "versions", None)
    if versions:
        return [
            {
                "plex_media_id": str(v.plex_media_id),
                "media_index": idx,
                "resolution": v.resolution or "",
                "file_path": v.file_path,
                "part_files": json.dumps(v.part_files or [v.file_path]),
                "part_ids": json.dumps(v.part_ids or []),
                "file_size": int(v.file_size or 0),
                "duration_ms": int(v.duration_ms or 0),
            }
            for idx, v in enumerate(versions)
            if v.file_path
        ]
    return [
        {
            "plex_media_id": "",
            "media_index": 0,
            "resolution": "",
            "file_path": item.file_path,
            "part_files": json.dumps(getattr(item, "part_files", None) or [item.file_path]),
            "part_ids": json.dumps(getattr(item, "part_ids", None) or []),
            "file_size": 0,
            "duration_ms": int(getattr(item, "duration_ms", 0) or 0),
        }
    ]


def _plex_files_for_version(job: dict, item) -> list[str]:
    """Find the current Plex part files corresponding to a stored failed version row."""
    versions = getattr(item, "versions", None) or []
    mid = str(job.get("plex_media_id") or "")
    fpath = job.get("file_path") or ""
    for v in versions:
        if mid and str(v.plex_media_id) == mid:
            return v.part_files or [v.file_path]
    for v in versions:
        if fpath and v.file_path == fpath:
            return v.part_files or [v.file_path]
    return getattr(item, "part_files", None) or [item.file_path]


async def _requeue_changed_failures(failed: list[dict], plex_items: dict) -> int:
    """Queue again the failed versions whose files changed or that failed long enough ago; return how many (#190, #233)."""
    if not failed:
        return 0
    excluded = set(json.loads(await db.get_setting("excluded_library_ids", "[]")))
    ratings = set(json.loads(await db.get_setting("scan_ratings", "[]")))
    now = time.time()
    candidates = [j for j in failed if j["plex_guid"] in plex_items and scan_mod.is_scan_eligible(j, excluded, ratings)]
    flags = await asyncio.to_thread(lambda: [
        scan_mod.failed_job_retryable(j, _plex_files_for_version(j, plex_items[j["plex_guid"]]), now)
        for j in candidates
    ])
    vids = [j["version_id"] for j, retry in zip(candidates, flags) if retry and j.get("version_id")]
    if vids:
        await db.reset_version_jobs(vids)
        await scan_mod.rebuild_queue()
        events.publish("scanner_changed")
        return len(vids)
    guids = [j["plex_guid"] for j, retry in zip(candidates, flags) if retry]
    if guids:
        await db.reset_scan_jobs(guids)
        await scan_mod.rebuild_queue()
        events.publish("scanner_changed")
    return len(guids)


@router.post("/libraries/{library_id}/sync")
async def sync_library(library_id: str):
    """Sync a library from Plex into DB. Returns count of new titles added."""
    excluded = set(json.loads(await db.get_setting("excluded_library_ids", "[]")))
    if library_id in excluded:
        return {"ok": False, "error": "Library is excluded from scanning"}
    try:
        client = plex_mod.get_client()
        items = await client.get_library_items(library_id)
        logger.info(f"Syncing library {library_id}: found {len(items)} items from Plex")

        # Sync all titles regardless of scan_ratings — the scanner applies that
        # filter when deciding what to scan, not at discovery time.
        file_items = [i for i in items if i.file_path]
        # Titles whose guid changed in Plex keep their scans under the new guid; ones mid-scan
        # wait for the next pass, so neither the new guid is added nor the old one removed.
        moved, held = await db.rekey_moved_titles(library_id, [(i.rating_key, i.plex_guid) for i in file_items])
        if moved:
            logger.info(f"Library {library_id} sync: kept the scans of {len(moved)} titles whose Plex guid changed")
        held_new = set(held.values())
        file_items = [i for i in file_items if i.plex_guid not in held_new]
        existing_guids = await db.get_existing_guids([i.plex_guid for i in file_items])
        # Read before the refresh below overwrites the stored paths (#190).
        failed_before = await db.get_failed_jobs_for_library(library_id)

        # Refresh mutable Plex metadata for all existing titles in one transaction
        # so that manual rating changes in Plex are reflected after sync.
        existing_items = [i for i in file_items if i.plex_guid in existing_guids]
        await db.refresh_scan_job_metadata_batch([
            (i.plex_guid, i.title, i.file_path, i.rating_key, i.content_rating, i.year, i.show_guid, i.show_rating_key, json.dumps(i.part_files))
            for i in existing_items
        ])

        # Remove DB entries for titles Plex no longer reports in this library
        # (e.g. deleted files or removed duplicates).
        plex_guids = [i.plex_guid for i in file_items] + list(held)
        removed = await db.remove_titles_not_in(library_id, plex_guids)
        if removed:
            logger.info(f"Library {library_id} sync: removed {removed} stale titles")

        added = await db.upsert_scan_jobs_batch([
            {
                "plex_guid": i.plex_guid, "title": i.title, "file_path": i.file_path,
                "rating_key": i.rating_key, "library_id": i.library_id, "library_title": i.library_title,
                "content_rating": i.content_rating, "media_type": i.media_type, "year": i.year,
                "show_guid": i.show_guid, "show_rating_key": i.show_rating_key,
                "part_files": json.dumps(i.part_files), "duration_ms": i.duration_ms,
                "versions": _versions_payload(i),
            }
            for i in file_items if i.plex_guid not in existing_guids
        ])
        sync_res = await db.sync_title_versions_batch([
            {
                "plex_guid": i.plex_guid,
                "rating_key": i.rating_key,
                "title": i.title,
                "versions": _versions_payload(i),
            }
            for i in existing_items
        ])

        versions_map = await db.get_title_versions_for_guids([i.plex_guid for i in file_items])
        part_pairs: list[tuple[int, str, int]] = []
        for it in file_items:
            vlist = versions_map.get(it.plex_guid, [])
            by_mid = {v["plex_media_id"]: v["id"] for v in vlist if v["plex_media_id"]}
            by_path = {v["file_path"]: v["id"] for v in vlist if v["file_path"]}
            fallback_vid = vlist[0]["id"] if vlist else 0
            for ver in getattr(it, "versions", []) or []:
                vid = by_mid.get(str(ver.plex_media_id)) or by_path.get(ver.file_path) or fallback_vid
                for pid in ver.part_ids:
                    part_pairs.append((pid, it.rating_key, vid))
            if not getattr(it, "versions", None):
                for pid in it.part_ids:
                    part_pairs.append((pid, it.rating_key, fallback_vid))
        await db.replace_title_parts(part_pairs)

        retried = await _requeue_changed_failures(failed_before, {i.plex_guid: i for i in file_items})

        logger.info(f"Library {library_id} synced: {added} new titles, {len(sync_res['inserted'])} new versions, {retried} failed retried")
        if added or sync_res["inserted"]:
            await scan_mod.sync_queue()
        events.publish("titles_changed", library_id=library_id)
        return {"ok": True, "synced": len(items), "new": added, "new_versions": len(sync_res["inserted"]), "removed": removed, "retried": retried}
    except RuntimeError as e:
        logger.error(f"Plex client error during library sync: {e}")
        return {"ok": False, "error": str(e)}


@router.get("/libraries/{library_id}/actor-photos")
async def get_library_actor_photos(library_id: str):
    """Return {actor: plex_image_path} for a library, loaded lazily when the Actor filter opens."""
    photos = await db.get_actor_photos_for_library(library_id)
    actor_photos = {
        a: "/photo/:/transcode?width=96&height=96&minSize=1&upscale=1&url=" + quote(t, safe="")
        for a, t in photos.items()
    }
    return Response(
        content=json.dumps({"actor_photos": actor_photos}),
        media_type="application/json",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/libraries/{library_id}/titles")
async def get_titles_in_library(library_id: str, compact: bool = False):
    """Return all titles for a given library with per-version status and Plex poster URLs.

    When *compact=True* (used by Browse):
    - Omits actor_photos (loaded lazily via /actor-photos when the Filter panel opens).
    - Sends deduplicated *cast_by_key* instead of repeating each show's cast on every episode.
    - Omits redundant *versions* arrays for single-version titles (only multi-version titles need them).
    """
    bundle = await db.get_library_titles_bundle(library_id, include_photos=not compact)
    jobs = bundle["jobs"]
    versions_by_guid = bundle["versions_by_guid"]
    seg_counts = bundle["seg_counts"]
    fp_counts = bundle["fp_counts"]
    ver_seg_counts = bundle["ver_seg_counts"]
    ver_fp_counts = bundle["ver_fp_counts"]
    cast_by_key = bundle["cast_by_key"]
    photos = bundle["photos"]

    try:
        client = plex_mod.get_client()
    except RuntimeError:
        client = None

    result = []
    # Fallback cache for episodes whose show_rating_key is not yet in the DB.
    # Keyed by parsed show name; value: (show_guid, show_title, poster_url, show_rating_key, season_rating_key)
    show_meta_fallback: dict[str, tuple[str, str, str, str, str]] = {}

    for job in jobs:
        thumb_url = ""
        poster_url = ""
        show_guid = job.get("show_guid") or ""
        show_title = ""
        show_rating_key = job.get("show_rating_key") or ""
        season_rating_key = ""

        if client and job.get("rating_key"):
            rating_key = job["rating_key"]
            thumb_url = _plex_image_proxy_url(f"/library/metadata/{rating_key}/thumb")

            if job.get("media_type") == "episode":
                parsed_show_name = (job.get("title", "").split("\u2013")[0].strip())

                if show_rating_key:
                    # Fast path: build poster URL directly from DB data — zero Plex API calls.
                    poster_url = _plex_image_proxy_url(f"/library/metadata/{show_rating_key}/thumb")
                    show_title = parsed_show_name
                else:
                    # Slow fallback: Plex API call for old rows missing show_rating_key.
                    # Once these rows are re-synced from Plex the fast path takes over.
                    if parsed_show_name and parsed_show_name in show_meta_fallback:
                        show_guid, show_title, poster_url, show_rating_key, season_rating_key = show_meta_fallback[parsed_show_name]
                    else:
                        resolved = await client.get_episode_show_art(rating_key)
                        show_guid = resolved[0] or show_guid
                        show_title = resolved[1] or parsed_show_name
                        poster_url = _plex_image_proxy_url(resolved[2]) if resolved[2] else ""
                        show_rating_key = resolved[3]
                        season_rating_key = resolved[4]
                        if parsed_show_name and (show_guid or poster_url):
                            show_meta_fallback[parsed_show_name] = (show_guid, show_title, poster_url, show_rating_key, season_rating_key)
            else:
                poster_url = thumb_url

        raw_versions = versions_by_guid.get(job["plex_guid"], [])
        versions_payload = (
            [
                {
                    "id": v["id"],
                    "plex_media_id": v.get("plex_media_id") or "",
                    "resolution": v.get("resolution") or "",
                    "file_path": v.get("file_path") or "",
                    "status": v.get("status") or "pending",
                    "progress": float(v.get("progress") or 0.0),
                    "finished_at": v.get("finished_at"),
                    "error_msg": (v.get("error_msg") or "") if v.get("status") == "failed" else "",
                    "duration_ms": int(v.get("duration_ms") or 0),
                    "segment_count": ver_seg_counts.get(v["id"], 0),
                    "false_positive_count": ver_fp_counts.get(v["id"], 0),
                }
                for v in raw_versions
            ]
            if (not compact or len(raw_versions) > 1)
            else []
        )

        cast_key = (
            show_rating_key
            if job.get("media_type") == "episode" and show_rating_key
            else (job.get("rating_key") or "")
        )
        entry = {
            "plex_guid": job["plex_guid"],
            "rating_key": job.get("rating_key", ""),
            "title": job["title"],
            "status": job["status"],
            "progress": job["progress"],
            "finished_at": job.get("finished_at"),
            # Why a scan failed; empty for every other status.
            "error_msg": (job.get("error_msg") or "") if job["status"] == "failed" else "",
            "thumb_url": thumb_url,
            "poster_url": poster_url,
            "show_guid": show_guid,
            "show_title": show_title,
            "show_rating_key": show_rating_key,
            "season_rating_key": season_rating_key,
            "segment_count": seg_counts.get(job["plex_guid"], 0),
            "false_positive_count": fp_counts.get(job["plex_guid"], 0),
            "content_rating": job.get("content_rating", ""),
            "media_type": job.get("media_type", "movie"),
            "year": job.get("year"),
            "ignored": bool(job.get("ignored", 0)),
        }
        if versions_payload or not compact:
            entry["versions"] = versions_payload
        if not compact:
            entry["cast"] = cast_by_key.get(cast_key, [])
        result.append(entry)

    if compact:
        return {"titles": result, "cast_by_key": cast_by_key}

    # Actor photos for the actor filter (#227), as /api/plex-image paths: Plex's photo transcoder
    # fetches and shrinks the remote image, and the image proxy caches it and keeps the token server-side.
    actor_photos = {a: "/photo/:/transcode?width=96&height=96&minSize=1&upscale=1&url=" + quote(t, safe="")
                    for a, t in photos.items()}
    return {"titles": result, "actor_photos": actor_photos}


def _poster_disk_path(image_path: str) -> Path:
    """Return the disk cache path for a Plex image path, keyed by MD5 of the path string."""
    key = hashlib.md5(image_path.encode()).hexdigest()
    return _POSTERS_DIR / key


@router.get("/plex-image")
async def get_plex_image(path: str):
    """Proxy Plex images through Cleanplex so artwork loads from remote clients.

    Cache hierarchy:
    1. In-memory cache (1-hour TTL) — fastest, avoids disk reads on repeated requests.
    2. Disk cache under ~/.cleanplex/posters/ (7-day TTL) — survives server restarts.
    3. Plex API fetch — writes to both disk and memory caches on miss.
    """
    if not path:
        raise HTTPException(status_code=400, detail="Missing image path")

    now = time.monotonic()

    # 1. In-memory cache hit
    cached = _plex_image_cache.get(path)
    if cached and now - cached[0] < _PLEX_IMAGE_CACHE_TTL:
        return Response(
            content=cached[1],
            media_type=cached[2] or "image/jpeg",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    # 2. Disk cache hit — file exists and is younger than 7 days
    disk_path = _poster_disk_path(path)
    if disk_path.exists():
        age = time.time() - disk_path.stat().st_mtime
        if age < _POSTER_DISK_TTL:
            content = disk_path.read_bytes()
            content_type = "image/jpeg"
            # Warm the in-memory cache from disk so subsequent requests skip disk I/O.
            if len(_plex_image_cache) >= _PLEX_IMAGE_CACHE_MAX:
                oldest = min(_plex_image_cache, key=lambda k: _plex_image_cache[k][0])
                del _plex_image_cache[oldest]
            _plex_image_cache[path] = (now, content, content_type)
            return Response(
                content=content,
                media_type=content_type,
                headers={"Cache-Control": "public, max-age=3600"},
            )

    # 3. Fetch from Plex — cache result to both disk and memory
    try:
        client = plex_mod.get_client()
    except RuntimeError:
        raise HTTPException(status_code=503, detail="Plex not configured")

    content, content_type = await client.fetch_image(path)
    if not content:
        raise HTTPException(status_code=404, detail="Image not available")

    # Write to disk (best-effort — never fail the request on write errors).
    try:
        _POSTERS_DIR.mkdir(parents=True, exist_ok=True)
        disk_path.write_bytes(content)
    except Exception as exc:
        logger.debug("Failed to write poster cache to disk for %s: %s", path, exc)

    # Evict oldest entry when memory cache is full.
    if len(_plex_image_cache) >= _PLEX_IMAGE_CACHE_MAX:
        oldest = min(_plex_image_cache, key=lambda k: _plex_image_cache[k][0])
        del _plex_image_cache[oldest]
    _plex_image_cache[path] = (now, content, content_type)

    return Response(
        content=content,
        media_type=content_type or "image/jpeg",
        # Plex artwork is stable; let browsers cache for 1 hour before revalidating.
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.post("/titles/segments/batch")
async def get_segments_batch(data: dict):
    """Return segments for a list of plex_guids in a single DB query.

    Accepts {"guids": ["guid1", "guid2", ...]} and applies the same
    label-filtering logic as the single-title endpoint.
    """
    guids: list[str] = data.get("guids", [])
    if not guids:
        return {"segments": []}

    global _scan_labels_cache
    now = time.monotonic()
    if _scan_labels_cache and now - _scan_labels_cache[0] < _SCAN_LABELS_CACHE_TTL:
        # Review list: include marked false positives so they can be undone.
        segments = await db.get_segments_for_guids(guids, include_false_positives=True)
        scan_labels_raw_str = _scan_labels_cache[1]
    else:
        # Fetch segments + setting in one connection.
        segments, scan_labels_raw_str = await db.get_segments_for_guids_with_setting(guids, "scan_labels", "[]")
        _scan_labels_cache = (now, scan_labels_raw_str)

    scan_labels_raw = json.loads(scan_labels_raw_str)
    enabled_labels = set(scan_labels_raw) if isinstance(scan_labels_raw, list) else set()
    result = []
    for seg in segments:
        labels = _filter_display_labels(seg, enabled_labels)
        thumbnails_route.prime_thumbnail_cache(seg["id"], seg.get("thumbnail_path"))
        result.append({
            "id": seg["id"],
            "plex_guid": seg["plex_guid"],
            "version_id": int(seg.get("version_id") or 0),
            "title": seg["title"],
            "start_ms": seg["start_ms"],
            "end_ms": seg["end_ms"],
            "confidence": seg["confidence"],
            "thumbnail_ms": seg.get("thumbnail_ms"),
            "has_thumbnail": bool(seg.get("thumbnail_path")),
            "thumbnail_url": f"/api/thumbnails/{seg['id']}" if seg.get("thumbnail_path") else "",
            "hover_url": f"/api/segments/{seg['id']}/hover" if seg.get("hover_status") == "done" else "",
            "created_at": seg["created_at"],
            "labels": labels,
            # Classification, so the UI can show what a segment is and how it is
            # handled. Imported segments rely on these entirely: their labels are
            # free text from the source file rather than detector class names.
            "category": seg.get("category") or "nudity",
            "severity": effective_severity(seg),
            "action": seg.get("action") or "skip",
            "channel": seg.get("channel") or "both",
            "language": seg.get("language") or "",
            "source": seg.get("source") or "scanner",
            "detector": seg.get("detector") or "",
            "false_positive": bool(seg.get("false_positive")),
            "auto_rejected": seg.get("false_positive") == db.FP_VERIFIER,
            "community_rejected": seg.get("false_positive") == db.FP_COMMUNITY,
        })
    return Response(
        content=json.dumps({"segments": result}),
        media_type="application/json",
        # Never cached: scans and deletes change this list, and a cached copy made
        # the Segments page show pre-rescan results until a hard reload (#81).
        headers={"Cache-Control": "no-store"},
    )


@router.get("/titles/{plex_guid:path}/segments")
async def get_segments_for_title(plex_guid: str, version_id: int | None = None):
    """Return all segments for a specific title (or one media version) with all detected labels."""
    global _scan_labels_cache
    now = time.monotonic()
    if version_id is not None and version_id > 0:
        segments = await db.get_segments_for_version(version_id, include_false_positives=True)
        if _scan_labels_cache and now - _scan_labels_cache[0] < _SCAN_LABELS_CACHE_TTL:
            scan_labels_raw_str = _scan_labels_cache[1]
        else:
            scan_labels_raw_str = await db.get_setting("scan_labels", "[]") or "[]"
            _scan_labels_cache = (now, scan_labels_raw_str)
    elif _scan_labels_cache and now - _scan_labels_cache[0] < _SCAN_LABELS_CACHE_TTL:
        # Cache hit: fetch segments only — single DB connection open.
        # Review list: include marked false positives so they can be undone.
        segments = await db.get_segments_for_guid(plex_guid, include_false_positives=True)
        scan_labels_raw_str = _scan_labels_cache[1]
    else:
        # Cache miss: fetch segments + setting together in one connection open.
        segments, scan_labels_raw_str = await db.get_segments_for_guid_with_setting(
            plex_guid, "scan_labels", "[]"
        )
        _scan_labels_cache = (now, scan_labels_raw_str)
    scan_labels_raw = json.loads(scan_labels_raw_str)
    enabled_labels = set(scan_labels_raw) if isinstance(scan_labels_raw, list) else set()
    result = []
    for seg in segments:
        labels = _filter_display_labels(seg, enabled_labels)
        thumbnails_route.prime_thumbnail_cache(seg["id"], seg.get("thumbnail_path"))
        result.append({
            "id": seg["id"],
            "plex_guid": seg["plex_guid"],
            "version_id": int(seg.get("version_id") or 0),
            "title": seg["title"],
            "start_ms": seg["start_ms"],
            "end_ms": seg["end_ms"],
            "confidence": seg["confidence"],
            "thumbnail_ms": seg.get("thumbnail_ms"),
            "has_thumbnail": bool(seg.get("thumbnail_path")),
            "thumbnail_url": f"/api/thumbnails/{seg['id']}" if seg.get("thumbnail_path") else "",
            "hover_url": f"/api/segments/{seg['id']}/hover" if seg.get("hover_status") == "done" else "",
            "created_at": seg["created_at"],
            "labels": labels,
            # Classification, so the UI can show what a segment is and how it is
            # handled. Imported segments rely on these entirely: their labels are
            # free text from the source file rather than detector class names.
            "category": seg.get("category") or "nudity",
            "severity": effective_severity(seg),
            "action": seg.get("action") or "skip",
            "channel": seg.get("channel") or "both",
            "language": seg.get("language") or "",
            "source": seg.get("source") or "scanner",
            "detector": seg.get("detector") or "",
            "false_positive": bool(seg.get("false_positive")),
            "auto_rejected": seg.get("false_positive") == db.FP_VERIFIER,
            "community_rejected": seg.get("false_positive") == db.FP_COMMUNITY,
        })
    return Response(
        content=json.dumps({"segments": result}),
        media_type="application/json",
        # Never cached: scans and deletes change this list, and a cached copy made
        # the Segments page show pre-rescan results until a hard reload (#81).
        headers={"Cache-Control": "no-store"},
    )


@router.post("/segments/{segment_id}/jump")
async def jump_to_segment(segment_id: int):
    """Seek an active, controllable Plex session for this title to the segment start."""
    seg = await db.get_segment_by_id(segment_id)
    if not seg:
        raise HTTPException(status_code=404, detail="Segment not found")

    job = await db.get_scan_job_by_guid(seg["plex_guid"])

    try:
        client = plex_mod.get_client()
    except RuntimeError:
        raise HTTPException(status_code=503, detail="Plex not configured")

    sessions = await client.get_active_sessions()

    target = None
    rating_key = str(job.get("rating_key", "")) if job else ""

    if rating_key:
        target = next(
            (s for s in sessions if s.is_controllable and str(s.rating_key) == rating_key),
            None,
        )

    if target is None:
        target = next(
            (s for s in sessions if s.is_controllable and s.plex_guid == seg["plex_guid"]),
            None,
        )

    if target is None:
        raise HTTPException(
            status_code=409,
            detail="No active controllable Plex playback found for this title. Start the title in Plex first.",
        )

    ok = await client.seek(
        target.client_identifier,
        int(seg["start_ms"]),
        target.client_address,
        target.client_port,
    )
    if not ok:
        raise HTTPException(status_code=502, detail="Failed to seek Plex client")

    return {
        "ok": True,
        "segment_id": segment_id,
        "seek_to_ms": int(seg["start_ms"]),
        "client": target.client_title,
        "user": target.user,
    }


# Preview context around a segment, so the viewer sees what leads into it.
PREVIEW_PAD_MS = 5000
# Upper bound on one preview transcode; long segments are cut, not refused.
PREVIEW_MAX_MS = 10 * 60 * 1000
# Rendered clips are cached so replays, seeks and Safari's range requests are
# served from disk. Bounded by count; the oldest clips are deleted first.
PREVIEWS_DIR: Path = Path.home() / ".cleanplex" / "previews"
PREVIEW_CACHE_FILES = 150
# One render per clip at a time: Safari opens several requests for one <video>.
# Entries are removed once nobody is waiting, so the dict does not grow.
_preview_locks: dict[str, asyncio.Lock] = {}
# At most this many clips render at once. Stream-copy clips take <0.4s and minimal CPU;
# transcode fallbacks are still bounded so bursts don't saturate the host (#189).
PREVIEW_MAX_RENDERS = 3
_render_slots: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None


def _render_semaphore() -> asyncio.Semaphore:
    """The render semaphore for the running loop (created on first use, as a Semaphore binds to one loop)."""
    global _render_slots
    loop = asyncio.get_running_loop()
    if _render_slots is None or _render_slots[0] is not loop:
        _render_slots = (loop, asyncio.Semaphore(PREVIEW_MAX_RENDERS))
    return _render_slots[1]


async def _segment_source(segment_id: int) -> tuple[dict, str, str | None]:
    """Return (segment, readable source path, the title's part_files JSON) or raise 404.

    The path is opened by this server process, i.e. the service account, which
    is the account with access to the media shares; the browser never touches it.
    """
    seg = await db.get_segment_by_id(segment_id)
    if not seg:
        raise HTTPException(status_code=404, detail="Segment not found")

    vid = int(seg.get("version_id") or 0)
    ver = await db.get_title_version(vid) if vid else None
    job = ver or await db.get_scan_job_by_guid(seg["plex_guid"])
    if not job:
        # Library sync drops a removed or re-matched title's job but keeps its segments for a while.
        raise HTTPException(status_code=404, detail="This title is no longer in the library, so its source file is unknown")
    if not job.get("file_path"):
        raise HTTPException(status_code=404, detail="Source file not found for this segment")

    file_path = job["file_path"]
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="Source media file does not exist on disk")
    return seg, file_path, job.get("part_files")


@router.get("/segments/{segment_id}/vlc")
async def vlc_segment(segment_id: int, request: Request):
    """Return an M3U playlist that opens the segment source in VLC at the segment."""
    seg = await db.get_segment_by_id(segment_id)
    if not seg:
        raise HTTPException(status_code=404, detail="Segment not found")
    base = str(request.base_url).rstrip("/")
    stream_url = f"{base}/api/segments/{segment_id}/stream"
    title = seg.get("title") or "Segment"
    start_s = max(int(seg["start_ms"]) - PREVIEW_PAD_MS, 0) / 1000
    stop_s = (int(seg["end_ms"]) + PREVIEW_PAD_MS) / 1000
    m3u = (
        f"#EXTM3U\n#EXTINF:-1,{title}\n"
        f"#EXTVLCOPT:start-time={start_s:.1f}\n#EXTVLCOPT:stop-time={stop_s:.1f}\n"
        f"{stream_url}\n"
    )
    return Response(content=m3u, media_type="audio/x-mpegurl",
                    headers={"Content-Disposition": f'attachment; filename="segment_{segment_id}.m3u"'})


def _prune_preview_cache(keep: Path) -> None:
    clips = sorted(PREVIEWS_DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in clips[PREVIEW_CACHE_FILES:]:
        if old != keep:
            old.unlink(missing_ok=True)


def _browser_supports_hevc(user_agent: str) -> bool:
    """True for Safari (macOS/iOS/iPadOS) and Chromium on Apple Silicon / Edge, where hvc1 MP4 plays natively."""
    ua = (user_agent or "").lower()
    if "firefox" in ua:
        return False
    return any(tok in ua for tok in ("safari", "iphone", "ipad", "macintosh", "edg/"))


@router.get("/segments/{segment_id}/preview")
async def preview_segment(segment_id: int, request: Request):
    """Serve a browser-playable MP4 clip of the segment plus PREVIEW_PAD_MS either side.

    The clip timeline starts at 0, i.e. at segment start minus the padding. It is
    rendered once (instant stream-copy when source codec is browser-playable, else fast
    hardware transcode) and served as a file, so byte-range requests work on Safari.
    """
    seg, file_path, part_files = await _segment_source(segment_id)
    # Segment times run across all parts of a multi-part title (#188): cut from the right part.
    file_path, seg_start_ms, seg_duration_ms = await frame_extractor.resolve_window(
        file_path, part_files, int(seg["start_ms"]), int(seg["end_ms"]),
    )
    start_ms = max(seg_start_ms - PREVIEW_PAD_MS, 0)
    duration_ms = min(seg_start_ms + seg_duration_ms + PREVIEW_PAD_MS - start_ms, PREVIEW_MAX_MS)
    allow_hevc = _browser_supports_hevc(request.headers.get("user-agent", ""))
    # The source's mtime and codec profile are in the key so a replaced file or incompatible codec is never served stale.
    mtime = int(os.stat(file_path).st_mtime)
    codec_tag = "hevc" if allow_hevc else "avc"
    key = f"{segment_id}_{start_ms}_{duration_ms}_{mtime}_{codec_tag}"
    clip = PREVIEWS_DIR / f"{key}.mp4"

    if not clip.is_file():
        lock = _preview_locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                if not clip.is_file():
                    PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
                    async with _render_semaphore():
                        rendered = await frame_extractor.render_clip(
                            file_path, start_ms, duration_ms, clip, allow_hevc_copy=allow_hevc,
                        )
                    if not rendered:
                        raise HTTPException(status_code=502, detail="Could not render a preview of this segment")
                    _prune_preview_cache(keep=clip)
        finally:
            if not lock.locked():
                _preview_locks.pop(key, None)

    return FileResponse(
        clip,
        media_type="video/mp4",
        headers={"Cache-Control": "private, max-age=3600", "X-Clip-Start-Ms": str(start_ms)},
    )


@router.get("/segments/{segment_id}/hover")
async def hover_preview(segment_id: int):
    """Serve the segment's hover preview (a short silent MP4), or 404 if none yet."""
    path = hover_previews.hover_path(segment_id)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="No hover preview for this segment yet")
    # Named by segment id and never rewritten (a rescan makes new ids), so it can
    # be cached hard.
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, max-age=604800"})


@router.get("/segments/{segment_id}/stream")
async def stream_segment_source(segment_id: int):
    """Stream the original source file (range requests supported), e.g. for VLC."""
    _, file_path, _ = await _segment_source(segment_id)
    media_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
    return FileResponse(path=file_path, media_type=media_type)


class FalsePositiveUpdate(BaseModel):
    false_positive: bool


# Frames of segments marked as false positives, copied at mark time: rescans
# overwrite thumbnails, and these frames are the sample for retraining later.
FEEDBACK_DIR: Path = segment_files.FEEDBACK_DIR


@router.post("/segments/{segment_id}/false-positive")
async def set_segment_false_positive(segment_id: int, body: FalsePositiveUpdate):
    """Mark or unmark a segment as a false positive; it stays listed but stops acting."""
    seg = await db.get_segment_by_id(segment_id)
    if not seg:
        raise HTTPException(status_code=404, detail="Segment not found")
    if body.false_positive:
        frame_path = ""
        thumb = seg.get("thumbnail_path") or ""
        if thumb and os.path.isfile(thumb) and seg.get("false_positive") != db.FP_MARKED:
            FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)
            dest = FEEDBACK_DIR / f"{segment_id}_{int(time.time())}.jpg"
            await asyncio.to_thread(shutil.copyfile, thumb, dest)
            frame_path = str(dest)
        await db.mark_segment_false_positive(segment_id, frame_path)
    else:
        await hayaa_sync.on_false_positive_cleared(seg)
        for frame in await db.unmark_segment_false_positive(segment_id):
            Path(frame).unlink(missing_ok=True)
    events.publish("segments_changed", guid=seg["plex_guid"])
    return {"ok": True, "segment_id": segment_id, "false_positive": body.false_positive}


@router.get("/segments/refine-status")
async def get_refine_status():
    """How many stored segments still wait for the dense re-sample backfill (#141)."""
    step = int(await db.get_setting("refine_step_ms", "500") or 0)
    return {"remaining": await db.count_segments_to_refine(), "enabled": step > 0}


class LabelsUpdate(BaseModel):
    labels: list[str] = Field(min_length=1, max_length=len(DETECTOR_LABELS))

    @field_validator("labels")
    @classmethod
    def _known_labels(cls, labels: list[str]) -> list[str]:
        """Only labels from the detector vocabulary are allowed."""
        unknown = [lbl for lbl in labels if lbl not in DETECTOR_LABELS]
        if unknown:
            raise ValueError(f"unknown label(s): {', '.join(unknown)}")
        return labels


@router.put("/segments/{segment_id}/labels")
async def set_segment_labels(segment_id: int, body: LabelsUpdate):
    """Correct a segment's labels; recorded as feedback, and a detector segment's severity follows them."""
    seg = await db.get_segment_by_id(segment_id)
    if not seg:
        raise HTTPException(status_code=404, detail="Segment not found")
    frame_path = ""
    thumb = seg.get("thumbnail_path") or ""
    if thumb and os.path.isfile(thumb):
        FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)
        # Unique per edit: a second edit within the same second must not share (and then
        # delete) the first edit's kept frame.
        dest = FEEDBACK_DIR / f"{segment_id}_relabel_{time.time_ns()}.jpg"
        await asyncio.to_thread(shutil.copyfile, thumb, dest)
        frame_path = str(dest)
    result = await db.relabel_segment(segment_id, body.labels, frame_path)
    # Frames the database did not keep (an edit of an existing correction, or an undo).
    for frame in result["frames"]:
        Path(frame).unlink(missing_ok=True)
    events.publish("segments_changed", guid=seg["plex_guid"])
    return {"ok": True, "segment_id": segment_id, "labels": result["labels"], "severity": result["severity"]}


@router.delete("/segments/{segment_id}")
async def delete_segment(segment_id: int):
    seg = await db.get_segment_by_id(segment_id)
    if not seg:
        raise HTTPException(status_code=404, detail="Segment not found")

    await hayaa_sync.on_segment_deleted(seg)
    deleted = await segment_files.delete_segment(segment_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Segment not found")

    events.publish("segments_changed", guid=seg["plex_guid"])

    return {"ok": True}


@router.delete("/titles/{plex_guid:path}/segments")
async def delete_all_segments_for_title(plex_guid: str, version_id: int | None = None):
    """Delete all segments for a title, or only for one media version when version_id is passed."""
    if version_id is not None and version_id > 0:
        for seg in await db.get_segments_for_version(version_id, include_false_positives=True):
            await hayaa_sync.on_segment_deleted(seg)
        deleted = await segment_files.delete_segments_for_version(version_id)
    else:
        for seg in await db.get_segments_for_guid(plex_guid, include_false_positives=True):
            await hayaa_sync.on_segment_deleted(seg)
        deleted = await segment_files.delete_segments_for_guid(plex_guid)
    events.publish("segments_changed", guid=plex_guid)
    return {"ok": True, "deleted": deleted}


@router.get("/segments")
async def get_all_segments(limit: int = 100, offset: int = 0):
    segments = await db.get_all_segments(limit=limit, offset=offset)
    return {"segments": segments}
