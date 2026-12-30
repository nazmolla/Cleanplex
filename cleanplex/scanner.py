"""Background video scanner: extracts frames and runs NudeNet inference."""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import threading
import time
from contextlib import aclosing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import cleanplex.plex_client as plex_mod

from .frame_extractor import extract_frames_batch, extract_frames_window, get_duration_ms
from . import events, gen4_detector, plex_summary, segment_files, siglip_detector, verifier
from .segment_refine import REFINE_MAX_FRAMES, dense_hits  # noqa: F401 (REFINE_MAX_FRAMES is re-exported)
from .logger import get_logger
from . import database as db
from .action_scenes import ActionTracker, Scene
from .importers._common import severity_for_labels
from . import ort_runtime

if TYPE_CHECKING:
    pass

logger = get_logger(__name__)

# Lazy-import NudeNet to avoid slow startup when not scanning
_nude_detector = None
_thread_local = threading.local()
# asyncio.Lock guards the async model-download path; threading.local() still owns
# per-thread detector instances (NudeNet is not thread-safe to share).
_model_download_lock = asyncio.Lock()

THUMBNAILS_DIR: Path = Path.home() / ".cleanplex" / "thumbnails"
MODELS_DIR: Path = Path.home() / ".cleanplex" / "models"
# Minimum gap between scan_progress events per scan; the UI bar needs no finer.
PROGRESS_EVENT_INTERVAL_S = 2.0
# Revision of what a scan produces. Bump it when a change means existing results are worth
# redoing (thresholds, prompts, severity, thumbnails and bounds), so "rescan outdated titles"
# can find what an older scanner finished (#138). 1: per-label thresholds, credits skip, SigLIP
# credit prompts. 2: severity from labels. 3: dense re-sample of flagged windows.
# 5: Gen 4 unified 1-fps dual-backbone + temporal scanner with tier-aware splitting.
SCAN_VERSION = 5

# Detection models are cached per thread (threading.local), so the number of
# threads running inference is the number of model copies held in memory. A pool
# sized to scan_workers keeps that at one copy per worker (#103); the default
# asyncio pool has min(32, cpus + 4) threads and ended up loading 16 copies.
_inference_pool: ThreadPoolExecutor | None = None
_inference_pool_size: int | None = None

# Models live as long as the pool's threads, so an idle pool is swapped for a fresh one
# and its threads exit, freeing ~1.5 GB of ONNX sessions (#220). 5 min outlasts the gaps
# between frames, scans and backfill steps, so a busy scanner never reloads.
MODEL_IDLE_RELEASE_S = 300.0
# Event-loop-only state (no lock needed): calls in flight, last finish time, and whether
# the current pool has loaded anything since it was created.
_infer_active = 0
_infer_last_used = 0.0
_pool_used = False


async def _infer(fn, *args):
    """Run a blocking detection call on the inference pool (default pool if none yet)."""
    global _infer_active, _infer_last_used, _pool_used
    pool = _inference_pool
    if pool is None:
        return await asyncio.to_thread(fn, *args)
    _infer_active += 1
    _pool_used = True
    try:
        return await asyncio.get_running_loop().run_in_executor(pool, fn, *args)
    finally:
        _infer_active -= 1
        _infer_last_used = time.monotonic()


def release_idle_models(now: float | None = None) -> bool:
    """Replace the inference pool if it holds models and has been idle MODEL_IDLE_RELEASE_S; True if it did."""
    if _inference_pool is None or not _pool_used or _infer_active:
        return False
    if (now if now is not None else time.monotonic()) - _infer_last_used < MODEL_IDLE_RELEASE_S:
        return False
    _replace_inference_pool(_inference_pool_size)
    logger.info("Inference idle for %ds; released detection models", int(MODEL_IDLE_RELEASE_S))
    return True


def _replace_inference_pool(size: int | None) -> None:
    """Swap in a pool of *size* threads (None: none), letting the old one wind down."""
    global _inference_pool, _inference_pool_size, _pool_used
    _inference_pool_size, _pool_used = size, False
    old, _inference_pool = _inference_pool, (
        ThreadPoolExecutor(max_workers=size, thread_name_prefix="cleanplex-infer") if size else None
    )
    if old is not None:
        old.shutdown(wait=False, cancel_futures=True)
NUDENET_640_MODEL_FILENAME = "640m.onnx"
# The weights live under the v3.4-weights release. GitHub's browser download link
# now redirects anonymous clients to a login page (200, HTML), which is how a web
# page ended up saved as the model (#97); _valid_model_file() rejects that. The API
# asset URL with Accept: application/octet-stream still serves the file anonymously.
NUDENET_640_DOWNLOAD_URLS = [
    "https://api.github.com/repos/notAI-tech/NudeNet/releases/assets/176832019",
    "https://github.com/notAI-tech/NudeNet/releases/download/v3.4-weights/640m.onnx",
]
# The real 640m.onnx is ~103 MB; anything far smaller is an error page or truncated.
NUDENET_640_MIN_BYTES = 50 * 1024 * 1024


def _valid_model_file(path: Path) -> bool:
    """True if *path* looks like a complete 640m ONNX model rather than HTML or a stub."""
    try:
        if path.stat().st_size < NUDENET_640_MIN_BYTES:
            return False
        with open(path, "rb") as f:
            head = f.read(64).lstrip()
    except OSError:
        return False
    return not head.startswith(b"<")

# Follows the scan window: workers set it when the window closes and lift it when it opens.
_paused: bool = False
# A manual pause (#252): until this epoch time (math.inf = until resumed) no job is claimed and
# running scans, forced ones included, are re-queued. Persisted in the scan_paused_until setting
# so a restart keeps it; workers never lift it early, unlike the window-driven _paused.
_hold_until: float | None = None
_HOLD_SETTING = "scan_paused_until"
# Guids and version_ids this process's workers are scanning right now. Only used for in-process skip
# requests; what the UI shows as "scanning" is read from the database (#174, #233).
_current_guids: set[str] = set()
_current_versions: dict[int, str] = {}
# The queue itself lives in title_versions.queue_pos. Idle workers sleep on this until a producer
# says the queue changed (a wake-up hint only: they also poll, so a missed notify costs
# at most the poll interval).
_queue_cond = asyncio.Condition()
_skip_requested_guids: set[str] = set()
_skip_requested_version_ids: set[int] = set()
_worker_pool_size: int = 1
_restart_requested: bool = False

# Guards read-check-modify operations on _current_guids.
_state_lock = asyncio.Lock()
# How long an idle worker sleeps before re-checking the scan window and the database.
IDLE_POLL_S = 30


# Plex says "Not Rated" (or "Unrated") where the scan list says "NR"; they are the same rating (#149).
_RATING_ALIASES = {"not rated": "NR", "unrated": "NR", "nr": "NR"}
# Country ratings arrive as "<country>/<rating>" (the AR library gets Egyptian ones: "eg/G", "eg/16").
# They are mapped onto the US scale so one Scan ratings list covers every library (#219).
_COUNTRY_RATING = re.compile(r"^[a-z]{2}/(.+)$", re.IGNORECASE)
_COUNTRY_WORDS = {"g": "G", "pg": "PG", "pg-13": "PG-13", "r": "R", "nc-17": "NC-17", "x": "X"}


def _age_to_us(age: int) -> str:
    """US rating for a minimum viewing age: 16+ is R, as a US R (17) is the closest adult rating."""
    if age <= 6:
        return "G"
    if age <= 10:
        return "PG"
    if age <= 15:
        return "PG-13"
    return "R"


def normalize_rating(rating: str | None) -> str:
    """Return a rating as the scan list spells it.

    "Not Rated" and "Unrated" become "NR"; country ratings ("eg/16") map onto the US scale, and a
    country rating that names no rating ("eg/Egypt") becomes "NR". Others are trimmed.
    """
    clean = (rating or "").strip()
    match = _COUNTRY_RATING.match(clean)
    if match:
        body = match.group(1).strip().rstrip("+")
        if body.isdigit():
            return _age_to_us(int(body))
        return _COUNTRY_WORDS.get(body.lower(), "NR")
    return _RATING_ALIASES.get(clean.lower(), clean)


def rating_allowed(content_rating: str | None, scan_ratings) -> bool:
    """True if *content_rating* passes the scan list, comparing both sides through normalize_rating.

    An empty list means "scan everything".
    """
    if not scan_ratings:
        return True
    return normalize_rating(content_rating) in {normalize_rating(r) for r in scan_ratings}


def is_scan_eligible(job: dict, excluded_library_ids: set[str], scan_ratings: set[str]) -> bool:
    """Return True if a scan job should enter the normal (non-force) queue.

    A title is eligible when ALL of the following hold:
      - not marked ignored
      - its library is not in the excluded set
      - its content_rating is in scan_ratings, OR scan_ratings is empty (= scan all)

    This is the single source of truth for normal-queue eligibility.
    Apply it everywhere titles are bulk-enqueued (sync_queue, rebuild_queue, scan_library).
    force_scan bypasses this check entirely — callers must not call this for force jobs.
    """
    if job.get("ignored"):
        return False
    if job.get("library_id") in excluded_library_ids:
        return False
    if not rating_allowed(job.get("content_rating"), scan_ratings):
        return False
    return True


# A failed title is tried again after this long even if nothing about it changed: the usual causes
# (share offline, file still copying) clear on their own, and a failure that repeats costs one probe.
FAILED_RETRY_AFTER_S = 24 * 3600


def failed_job_retryable(job: dict, plex_files: list[str], now: float) -> bool:
    """True if a failed title is worth scanning again (#190). Blocking: stats the files.

    Retry when Plex now reports different files; never while a file is missing (nothing to scan);
    otherwise when the failure is a day old or a file was modified after it.
    """
    try:
        stored = json.loads(job.get("part_files") or "[]")
    except ValueError:
        stored = []
    if sorted(plex_files) != sorted(stored or [job.get("file_path") or ""]):
        return True
    if not all(os.path.isfile(p) for p in plex_files):
        return False
    try:
        finished = datetime.fromisoformat(job["finished_at"]).replace(tzinfo=timezone.utc).timestamp()
    except (KeyError, TypeError, ValueError):
        return True
    return now - finished >= FAILED_RETRY_AFTER_S or any(os.stat(p).st_mtime > finished for p in plex_files)


async def get_queue_size() -> int:
    """Number of titles waiting in the queue (read from the database)."""
    return await db.count_queued_scan_jobs()


def get_worker_pool_size() -> int:
    return _worker_pool_size


async def request_scanner_restart() -> None:
    """Signal scanner to restart worker pool with updated config."""
    global _restart_requested
    _restart_requested = True
    logger.info("Scanner restart requested")


async def get_current_scans() -> list[str]:
    """Guids being scanned right now, from the database."""
    return await db.get_scanning_guids()


async def get_current_version_scans() -> list[int]:
    """Version IDs being scanned right now, from the database."""
    return await db.get_scanning_version_ids()


async def get_current_scan() -> str | None:
    """The first guid being scanned, or None."""
    guids = await get_current_scans()
    return guids[0] if guids else None


def pause_scanner() -> None:
    global _paused
    _paused = True
    logger.info("Scanner paused")
    events.publish("scanner_changed")


def resume_scanner() -> None:
    global _paused
    _paused = False
    logger.info("Scanner resumed")
    events.publish("scanner_changed")


def hold_active() -> bool:
    """True while a manual pause holds."""
    return _hold_until is not None and time.time() < _hold_until


def hold_until() -> float | None:
    """End of the manual pause as an epoch time (math.inf = until resumed), or None if none holds."""
    return _hold_until if hold_active() else None


async def set_hold(until: float | None) -> None:
    """Pause scanning until *until* (epoch seconds, math.inf = until resumed); None lifts the pause."""
    global _hold_until
    _hold_until = until
    await db.set_setting(_HOLD_SETTING, "" if until is None else repr(until))
    if until is None:
        logger.info("Manual scan pause lifted")
        await _notify_workers()
    else:
        logger.info("Scanning paused until %s", "resumed" if until == float("inf")
                    else datetime.fromtimestamp(until).strftime("%Y-%m-%d %H:%M"))
    events.publish("scanner_changed")


async def load_hold() -> None:
    """Read the manual pause from the database (an expired or unreadable value means none)."""
    global _hold_until
    raw = await db.get_setting(_HOLD_SETTING, "")
    try:
        until = float(raw) if raw else None
    except ValueError:
        until = None
    _hold_until = until if until is not None and until > time.time() else None


async def force_scan_job(plex_guid: str, version_id: int | None = None, level: int = db.FORCE_NOW) -> None:
    """Prioritize a title or specific version: set its force level and move it to the end of the force group.

    Force jobs are claimed before normal ones. FORCE_NOW (one title's Scan now) may run outside the
    scan window; FORCE_QUEUED (a bulk Scan now) waits for it (#252).
    """
    await db.set_force_scan(plex_guid, level, version_id=version_id)
    if version_id is not None:
        vjob = await db.get_title_version(version_id)
        if vjob and vjob["status"] == "scanning":
            logger.info("Force scan requested for %s (version %d), already scanning", plex_guid, version_id)
            return
        await db.queue_version_jobs([version_id], to_end=True)
    else:
        job = await db.get_scan_job_by_guid(plex_guid)
        if job and job["status"] == "scanning":
            logger.info("Force scan requested for %s, already scanning", plex_guid)
            return
        await db.queue_scan_jobs([plex_guid], to_end=True)
    await _notify_workers()
    events.publish("scanner_changed")
    logger.warning("Force scan activated for %s — will scan immediately", plex_guid)


async def _notify_workers() -> None:
    """Wake every idle worker so each tries to claim a job."""
    async with _queue_cond:
        _queue_cond.notify_all()


async def _wait_for_work(timeout: float) -> None:
    """Sleep until a producer notifies or *timeout* passes."""
    async with _queue_cond:
        try:
            await asyncio.wait_for(_queue_cond.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass


def is_paused() -> bool:
    return _paused or hold_active()


async def enqueue(plex_guid: str) -> None:
    """Queue one pending title behind everything already waiting (no-op if it is queued or scanning)."""
    await db.queue_scan_jobs([plex_guid])
    await _notify_workers()


async def enqueue_many(plex_guids: list[str]) -> None:
    """Queue all pending versions for several titles, in the order given, in one transaction."""
    if await db.queue_scan_jobs(plex_guids):
        await _notify_workers()


async def enqueue_versions(version_ids: list[int]) -> None:
    """Queue specific pending version IDs, in the order given, in one transaction."""
    if await db.queue_version_jobs(version_ids):
        await _notify_workers()


def _priority_order(jobs: list[dict]) -> list[dict]:
    """Order jobs for the queue: movies newest first, then TV grouped by show.

    Movies: highest Plex rating key (most recently added) first. TV episodes are grouped by
    show_guid (falling back to the show name in the title) so a show's episodes are contiguous,
    shows ordered by their newest episode, episodes in rating-key order within a show.
    """
    from collections import defaultdict

    movies = [j for j in jobs if j.get("media_type") != "episode"]
    episodes = [j for j in jobs if j.get("media_type") == "episode"]
    movies.sort(key=lambda j: int(j.get("rating_key") or 0), reverse=True)

    show_buckets: dict[str, list[dict]] = defaultdict(list)
    for ep in episodes:
        key = ep.get("show_guid") or ep.get("title", "").split(" – ")[0]
        show_buckets[key].append(ep)
    for bucket in show_buckets.values():
        bucket.sort(key=lambda j: int(j.get("rating_key") or 0))
    ordered_shows = sorted(
        show_buckets.values(),
        key=lambda eps: max(int(j.get("rating_key") or 0) for j in eps),
        reverse=True,
    )
    return movies + [ep for eps in ordered_shows for ep in eps]


async def _queueable_jobs(jobs: list[dict]) -> list[dict]:
    """The jobs that belong in the queue: eligible ones, plus force-scan jobs (which bypass the gates)."""
    import json as _json
    excluded_library_ids = set(_json.loads(await db.get_setting("excluded_library_ids", "[]")))
    scan_ratings_set = set(_json.loads(await db.get_setting("scan_ratings", "[]")))
    return [
        j for j in jobs
        if (j.get("force_scan") and not j.get("ignored"))
        or is_scan_eligible(j, excluded_library_ids, scan_ratings_set)
    ]


async def sync_queue() -> int:
    """Queue every pending, eligible version that is not queued yet; returns how many were added.

    The database is the queue, so this is what keeps it complete: it runs when workers are idle,
    after library syncs and when a title is un-ignored. Existing positions are untouched.
    """
    jobs = await _queueable_jobs(await db.get_unqueued_pending_scan_jobs())
    if not jobs:
        return 0
    ordered = _priority_order(jobs)
    if "version_id" in ordered[0]:
        added = await db.queue_version_jobs([j["version_id"] for j in ordered])
    else:
        added = await db.queue_scan_jobs([j["plex_guid"] for j in ordered])
    if added:
        logger.info("Queued %d pending scan job(s)", added)
        await _notify_workers()
        events.publish("scanner_changed")
    return added


async def rebuild_queue() -> None:
    """Recompute the whole queue from the database in priority order (see _priority_order).

    Safe to call at any time (startup, reorder-queue API, rescans). Versions being scanned are not
    affected. Ignored titles stay pending in the database so they can be un-ignored later.
    """
    jobs = await db.get_scan_jobs(status="pending")
    active = await _queueable_jobs(jobs)
    ordered = _priority_order(active)
    # Force jobs run first whatever their position; ordering them first keeps the list readable.
    ordered.sort(key=lambda j: not j.get("force_scan"))
    if ordered and "version_id" in ordered[0]:
        await db.set_version_queue_order([j["version_id"] for j in ordered])
    else:
        await db.set_scan_queue_order([j["plex_guid"] for j in ordered])
    if ordered:
        logger.info(
            "Queued %d pending scan jobs (%d movies, %d episodes, %d not queued)",
            len(ordered),
            sum(1 for j in ordered if j.get("media_type") != "episode"),
            sum(1 for j in ordered if j.get("media_type") == "episode"),
            len(jobs) - len(ordered),
        )
        await _notify_workers()


def _inference_resolution(model_name: str) -> int:
    """Return the square input size NudeNet uses for this model name (640m or 320n)."""
    return 640 if (model_name or "320n").strip().lower().startswith("640") else 320


def _get_detector(model_name: str = "320n", model_path: str = ""):
    detector = getattr(_thread_local, "nude_detector", None)
    detector_key = getattr(_thread_local, "nude_detector_key", None)

    # 640m is pre-warmed by scan_video() via _ensure_640m_model_async() before any
    # thread is dispatched. _get_detector() only does a local path check here.
    requested_resolution = _inference_resolution(model_name)
    selected_model_path = (model_path or "").strip()
    if requested_resolution == 640 and not selected_model_path:
        # Fallback: attempt sync check in case caller skipped pre-warm.
        candidate = MODELS_DIR / NUDENET_640_MODEL_FILENAME
        if _valid_model_file(candidate):
            selected_model_path = str(candidate)
        else:
            logger.warning("640m model not found locally; falling back to bundled 320n")
            requested_resolution = 320

    if selected_model_path and not os.path.isfile(selected_model_path):
        logger.warning(
            "Configured NudeNet model path not found: %s; falling back to bundled 320n",
            selected_model_path,
        )
        selected_model_path = ""
        requested_resolution = 320

    current_key = (requested_resolution, selected_model_path)
    if detector is None or detector_key != current_key:
        try:
            from nudenet import NudeDetector

            kwargs = {"inference_resolution": requested_resolution}
            if selected_model_path:
                kwargs["model_path"] = selected_model_path
            try:
                detector = NudeDetector(**kwargs)
            except ImportError:
                raise
            except Exception as exc:
                if not selected_model_path:
                    raise
                # A model file that will not load must not silently turn every frame
                # into "nothing found" (#97): say so loudly and use the bundled 320n.
                logger.error(
                    "NudeNet could not load %s (%s); falling back to bundled 320n",
                    selected_model_path, exc,
                )
                current_key = (320, "")
                detector = NudeDetector(inference_resolution=320)
            ort_runtime.limit_nudenet_threads(detector, current_key[1])
            _thread_local.nude_detector = detector
            _thread_local.nude_detector_key = current_key
            logger.info("NudeNet detector loaded in thread %s", threading.get_ident())
        except ImportError:
            logger.error("nudenet package not installed. Run: pip install nudenet")
            raise
    return detector


def _ensure_local_640m_model() -> str:
    """Blocking download of the 640m model. Must be called via asyncio.to_thread so the
    event loop is not blocked; caller must hold _model_download_lock before dispatching.

    Returns the model path, or "" if no valid model could be obtained. An existing
    invalid file (HTML page, truncated download) is deleted and fetched again.
    """
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    target = MODELS_DIR / NUDENET_640_MODEL_FILENAME
    if _valid_model_file(target):
        return str(target)
    if target.exists():
        logger.warning("Discarding invalid NudeNet 640m model file %s (%d bytes)", target, target.stat().st_size)
        target.unlink(missing_ok=True)

    tmp = target.with_suffix(target.suffix + ".part")
    for url in NUDENET_640_DOWNLOAD_URLS:
        try:
            logger.info("Downloading NudeNet 640m model from %s", url)
            with httpx.Client(timeout=120.0, follow_redirects=True) as client:
                with client.stream("GET", url, headers={"Accept": "application/octet-stream"}) as resp:
                    resp.raise_for_status()
                    if resp.headers.get("content-type", "").startswith("text/"):
                        raise ValueError(f"got {resp.headers['content-type']} instead of a model file")
                    with open(tmp, "wb") as out:
                        for chunk in resp.iter_bytes():
                            if chunk:
                                out.write(chunk)
            if not _valid_model_file(tmp):
                raise ValueError(f"downloaded file is not a valid model ({tmp.stat().st_size} bytes)")
            tmp.replace(target)
            logger.info("Downloaded NudeNet 640m model to %s", target)
            return str(target)
        except Exception as exc:
            logger.warning("Failed to download NudeNet 640m model from %s: %s", url, exc)
            tmp.unlink(missing_ok=True)
    return ""


async def _ensure_640m_model_async() -> str:
    """Ensure the 640m model file is present, downloading it if needed.

    Uses asyncio.Lock so only one coroutine runs the download at a time; others
    wait and then return the cached path without redundant downloads.
    """
    target = MODELS_DIR / NUDENET_640_MODEL_FILENAME
    # Fast path: model already on disk — no lock needed.
    if _valid_model_file(target):
        return str(target)

    async with _model_download_lock:
        # Re-check after acquiring lock: another coroutine may have just finished.
        if _valid_model_file(target):
            return str(target)
        return await asyncio.to_thread(_ensure_local_640m_model)


_logged_classify_errors: set[str] = set()


def _classify_frame(
    jpeg_bytes: bytes,
    threshold: float,
    enabled_labels: set[str],
    model_name: str,
    model_path: str,
    label_thresholds: dict[str, float] | None = None,
) -> tuple[bool, float, list[str]]:
    """Return (is_nude, confidence, detected_labels) for a JPEG frame.

    A detection counts only if its label is enabled and its score reaches that
    label's entry in label_thresholds, else the global threshold (#120).
    detected_labels holds just the labels that counted; confidence is the best
    score among them, or among all enabled labels when none counted.
    """
    overrides = label_thresholds or {}
    try:
        import tempfile, os
        detector = _get_detector(model_name=model_name, model_path=model_path)

        # NudeNet works on file paths; write to a temp file
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            f.write(jpeg_bytes)
            tmp_path = f.name

        try:
            results = detector.detect(tmp_path)
        finally:
            os.unlink(tmp_path)

        if not results:
            return False, 0.0, []

        best_any = 0.0
        best_passing = 0.0
        detected = []

        for det in results:
            label = det.get("class")
            score = det.get("score", 0.0)
            if label not in enabled_labels:
                continue
            best_any = max(best_any, score)
            if score < overrides.get(label, threshold):
                continue
            if label not in detected:
                detected.append(label)
            best_passing = max(best_passing, score)

        if detected:
            return True, best_passing, detected
        return False, best_any, []
    except Exception as exc:
        # The first occurrence of each distinct error is a warning: a failure that
        # repeats on every frame would otherwise look like a title with no nudity.
        message = str(exc)
        if message not in _logged_classify_errors:
            _logged_classify_errors.add(message)
            logger.warning("NudeNet classification failed: %s", message)
        else:
            logger.debug("Classification error: %s", message)
        return False, 0.0, []


async def _credits_start_ms(rating_key: str) -> int | None:
    """Return where the end credits start per Plex, or None if unknown.

    Prefers a marker Plex flags as final; failing that, the latest credits marker,
    since an earlier one may be a mid-film credit roll. Any Plex error means "no
    marker": the scan must not fail because credits could not be located (#121).
    """
    try:
        markers = await plex_mod.get_client().get_markers(rating_key)
    except Exception as exc:
        logger.debug("No credits marker for rating_key=%s: %s", rating_key, exc)
        return None
    credits = [m for m in markers if m.get("marker_type") == "credits"]
    final = [m for m in credits if m.get("final")]
    chosen = final or credits
    if not chosen:
        return None
    return max(int(m["start_ms"]) for m in chosen)


def _segment_source(nudenet_hits: int, hit_count: int, max_siglip_run: int,
                    min_hits: int, siglip_min_hits: int) -> str | None:
    """Decide what a finished cluster becomes: "scanner", "siglip", or nothing.

    Any NudeNet hit makes it a normal scanner segment, judged by segment_min_hits
    over all its frames as before. A cluster built only from SigLIP fallback hits
    needs a run of siglip_min_hits consecutive frames, since single-frame SigLIP
    hits are noisy.
    """
    if nudenet_hits > 0:
        return "scanner" if hit_count >= min_hits else None
    return "siglip" if max_siglip_run >= siglip_min_hits else None


def _cluster_frames(
    flagged_ms: list[int],
    gap_ms: int = 15_000,
    min_hits: int = 1,
) -> list[tuple[int, int]]:
    """Merge consecutive flagged frame offsets into (start_ms, end_ms) segments."""
    if not flagged_ms:
        return []
    flagged_ms = sorted(flagged_ms)
    segments = []
    start = flagged_ms[0]
    prev = flagged_ms[0]
    hit_count = 1
    for ms in flagged_ms[1:]:
        if ms - prev > gap_ms:
            if hit_count >= max(1, min_hits):
                segments.append((start, prev + gap_ms))
            start = ms
            hit_count = 1
        else:
            hit_count += 1
        prev = ms
    if hit_count >= max(1, min_hits):
        segments.append((start, prev + gap_ms))
    return segments


async def skip_current_scan() -> None:
    """Request that the currently-running scan title be aborted and sent to the back of the queue."""
    current = next((g for g in await get_current_scans() if g in _current_guids), None)
    if current is None:
        return
    request_skip_scan(current)


def request_skip_scan(plex_guid: str, version_id: int | None = None) -> bool:
    """Request that a specific active scan (one of this process's workers) be aborted and requeued."""
    if version_id is not None:
        if version_id not in _current_versions:
            return False
        _skip_requested_version_ids.add(version_id)
        logger.info("Skip requested for active scan: %s (version %d)", plex_guid, version_id)
        return True
    if plex_guid not in _current_guids:
        return False
    _skip_requested_guids.add(plex_guid)
    logger.info("Skip requested for active scan: %s", plex_guid)
    return True


async def prepare_detectors(config, label: str) -> tuple[str, str, bool, bool]:
    """Resolve which detectors a scan uses: (nudenet_model, nudenet_model_path, custom_model, siglip_on).

    Downloads the 640m model once under a lock (so parallel workers do not race), falls back to
    320n when it is unavailable, and turns SigLIP off if its models cannot be fetched.
    """
    enabled_labels = set(config.scan_labels) if config.scan_labels else set()
    nudenet_model = str(getattr(config, "nudenet_model", "320n"))
    nudenet_model_path = str(getattr(config, "nudenet_model_path", ""))
    # A user-supplied model file; checked before the 640m download fills the path.
    custom_model = bool(nudenet_model_path)
    if nudenet_model.startswith("640") and not nudenet_model_path:
        nudenet_model_path = await _ensure_640m_model_async()
        if not nudenet_model_path:
            logger.warning("Could not prepare 640m model for %s; falling back to 320n", label)
            nudenet_model = "320n"

    siglip_on = bool(getattr(config, "siglip_enabled", False)) and bool(enabled_labels)
    if siglip_on and not await siglip_detector.ensure_models_async():
        logger.warning("SigLIP models unavailable; using NudeNet only for %s", label)
        siglip_on = False
    return nudenet_model, nudenet_model_path, custom_model, siglip_on


def frame_size_for(nudenet_model: str, siglip_on: bool) -> int:
    """Frames are sized for NudeNet. SigLIP shrinks every frame to 224 px, so a 320 px frame loses
    it nothing, but it must never get less than that."""
    size = _inference_resolution(nudenet_model)
    return max(size, siglip_detector.IMAGE_SIZE) if siglip_on else size


def make_judge(config, nudenet_model: str, nudenet_model_path: str, siglip_on: bool,
               credits_start_ms: int | None = None):
    """Return judge(jpeg, at_ms, use_siglip=True) -> (is_nude, siglip_hit, score, labels).

    SigLIP only looks at frames NudeNet passed over: its job is the scenes NudeNet misses, not a
    second opinion on its hits, and it is skipped from credits_start_ms on. asyncio runs the
    inference on the pool, so ffmpeg's pipe keeps filling while a frame is being scored.
    """
    enabled_labels = set(config.scan_labels) if config.scan_labels else set()
    threshold = config.confidence_threshold

    async def judge(jpeg: bytes, at_ms: int, use_siglip: bool = True) -> tuple[bool, bool, float, list[str]]:
        is_nude, score, labels = await _infer(
            _classify_frame, jpeg, threshold, enabled_labels, nudenet_model, nudenet_model_path,
            config.label_thresholds,
        )
        siglip_hit = False
        in_credits = credits_start_ms is not None and at_ms >= credits_start_ms
        if not is_nude and use_siglip and siglip_on and not in_credits:
            siglip_score, siglip_label = await _infer(siglip_detector.score_frame, jpeg, enabled_labels)
            siglip_hit = siglip_score >= config.siglip_threshold_for(siglip_label)
            if siglip_hit:
                # Ranked below any NudeNet score so a NudeNet frame always wins the thumbnail
                # and labels of a mixed cluster.
                score, labels = siglip_score - 1.0, [siglip_label]
        return is_nude, siglip_hit, score, labels

    return judge


async def scan_video(plex_guid: str, config, version_id: int | None = None) -> None:
    _skip_requested_guids.discard(plex_guid)
    if version_id is not None:
        _skip_requested_version_ids.discard(version_id)

    job = await db.get_title_version(version_id) if version_id is not None else None
    if job is None:
        versions = await db.get_title_versions(plex_guid)
        if versions:
            chosen = next((v for v in versions if v["status"] in ("scanning", "pending")), versions[0])
            job = await db.get_title_version(chosen["id"])
        if job is None:
            job = await db.get_scan_job_by_guid(plex_guid)
    if not job:
        logger.warning("No scan job found for guid %s (version %s)", plex_guid, version_id)
        return

    vid = int(job.get("version_id") or 0) or None

    # force_scan overrides the gates below — the user explicitly requested this scan. Only a
    # single title's Scan now (FORCE_NOW) also overrides the scan window (#252).
    is_force_scan = bool(job.get("force_scan", 0))
    window_exempt = int(job.get("force_scan") or 0) >= db.FORCE_NOW

    if not is_force_scan:
        # Check if the title's library is excluded from scanning.
        import json as _json
        excluded_library_ids = set(_json.loads(await db.get_setting("excluded_library_ids", "[]")))
        if job.get("library_id") in excluded_library_ids:
            logger.info(
                "Skipping %s: library '%s' is excluded from scanning",
                job["title"],
                job.get("library_id"),
            )
            await db.release_scan_job(plex_guid, requeue=False, version_id=vid)
            return

        # Check if title is marked as ignored
        if bool(job.get("ignored", 0)):
            logger.info("Skipping ignored title: %s", job["title"])
            await db.release_scan_job(plex_guid, requeue=False, version_id=vid)
            return

        # Safety-net gate: rebuild_queue(), sync_queue() and scan_library() pre-filter using
        # is_scan_eligible(), but this check catches anything that slips through
        # (e.g. a single-title enqueue from the API or MCP before the config was set).
        scan_ratings: set[str] = set(config.scan_ratings) if config.scan_ratings else set()
        if scan_ratings:
            job_rating = (job.get("content_rating") or "").strip()
            if not rating_allowed(job_rating, scan_ratings):
                logger.info(
                    "Skipping %s: content rating '%s' not in scan_ratings %s",
                    job["title"],
                    job_rating,
                    scan_ratings,
                )
                await db.release_scan_job(plex_guid, requeue=False, version_id=vid)
                return

    # Don't scan outside the configured time window unless one title was force-scanned.
    if not window_exempt and not config.is_scan_window():
        logger.warning("Attempted to scan outside scan window: %s. Re-queueing.", job["title"])
        await db.release_scan_job(plex_guid, requeue=True, version_id=vid)
        return

    file_path = job["file_path"]
    title = job["title"]
    rating_key = str(job.get("rating_key") or "")

    # Parse multi-part file list; fall back to single-file if not set.
    import json as _json_mod
    _raw_parts = job.get("part_files") or "[]"
    try:
        all_parts = _json_mod.loads(_raw_parts)
    except Exception:
        all_parts = []
    if not all_parts:
        all_parts = [file_path]

    for p in all_parts:
        if not os.path.isfile(p):
            logger.error("Video file not found: %s", p)
            await db.update_scan_job_status(plex_guid, "failed", error_msg=f"File not found: {p}", version_id=vid)
            return

    async with _state_lock:
        _current_guids.add(plex_guid)
        if vid is not None:
            _current_versions[vid] = plex_guid
    # Fresh scan run: clear prior segments for this version only so retries/re-scans do not duplicate
    # and sibling versions' segments remain intact.
    deleted = (
        await segment_files.delete_segments_for_version(vid)
        if vid is not None
        else await segment_files.delete_segments_for_guid(plex_guid)
    )
    if deleted:
        logger.info("Cleared %d previous segment(s) for %s", deleted, title)
        events.publish("segments_changed", guid=plex_guid)
    await db.update_scan_job_status(plex_guid, "scanning", progress=0.0, version_id=vid)
    logger.info("Scanning: %s (%d part(s))", title, len(all_parts))
    events.publish("scan_started", guid=plex_guid)
    # Progress events are throttled by wall time, not frames: frame rate varies with
    # the file and model, and the UI only needs a steady bar.
    last_progress_event = 0.0

    try:
        # Smaller interval improves recall for short scenes; configurable in settings.
        step_ms = max(1000, int(getattr(config, "scan_step_ms", 5000)))
        gap_ms = max(1000, int(getattr(config, "segment_gap_ms", 12000)))
        min_hits = max(1, int(getattr(config, "segment_min_hits", 1)))

        # Get duration for each part; total determines progress denominator.
        part_durations_ms: list[int] = []
        for p in all_parts:
            d = await get_duration_ms(p)
            if not d:
                raise RuntimeError(f"Could not determine video duration for: {p}")
            part_durations_ms.append(d)

        total_duration_ms = sum(part_durations_ms)
        total_steps = max(1, total_duration_ms // step_ms)
        segments_inserted = 0
        use_gen4 = getattr(config, "scanner_engine", "legacy") == "gen4"

        if use_gen4:
            segments_inserted, aborted = await _scan_parts_gen4(
                plex_guid=plex_guid,
                vid=vid,
                title=title,
                rating_key=rating_key,
                all_parts=all_parts,
                part_durations_ms=part_durations_ms,
                total_duration_ms=total_duration_ms,
                config=config,
                window_exempt=window_exempt,
            )
            if aborted:
                return
            await db.update_scan_job_status(plex_guid, "done", progress=1.0, scan_version=SCAN_VERSION, version_id=vid)
            logger.info("Gen 4 scan complete: %s — found %d segment(s)", title, segments_inserted)
            return

        cluster_start_ms: int | None = None
        cluster_prev_ms: int = 0
        cluster_hit_count = 0
        cluster_best_jpeg: bytes = b""
        cluster_best_score = 0.0
        cluster_best_ms: int | None = None  # absolute time of the frame kept as the thumbnail
        cluster_detected_labels: list[str] = []
        cluster_nudenet_hits = 0
        cluster_max_siglip_run = 0
        siglip_run = 0  # consecutive SigLIP-only hit frames ending at the current frame

        enabled_labels = set(config.scan_labels) if config.scan_labels else set()
        nudenet_model, nudenet_model_path, custom_model, siglip_on = await prepare_detectors(config, title)
        siglip_min_hits = max(1, int(getattr(config, "siglip_min_hits", 2)))

        # Frames from here on are credits: SigLIP reads text-heavy screens as nudity,
        # so it skips them while NudeNet keeps looking (a post-credits scene counts).
        credits_start_ms: int | None = None
        if siglip_on and rating_key and bool(getattr(config, "ignore_credits", True)):
            credits_start_ms = await _credits_start_ms(rating_key)
            if credits_start_ms is not None:
                logger.info("Skipping SigLIP after credits start at %dms for %s", credits_start_ms, title)

        frame_size = frame_size_for(nudenet_model, siglip_on)

        # Recorded on each segment so the UI can say which model found it. Taken
        # after the 640m fallback above, so it names the model actually used.
        nudenet_detector = f"nudenet-{nudenet_model}" + ("-custom" if custom_model else "")

        THUMBNAILS_DIR.mkdir(parents=True, exist_ok=True)

        # The part being scanned, for re-sampling a flagged window inside it (#133).
        part_file_now: str | None = None
        part_offset_now = 0
        part_duration_now = 0
        hardware = bool(getattr(config, "hw_decode", True))
        refine_step_ms = max(0, int(getattr(config, "refine_step_ms", 500)))

        _judge = make_judge(config, nudenet_model, nudenet_model_path, siglip_on, credits_start_ms)
        actions = ActionTracker(enabled_labels if siglip_on else set(), step_ms)
        action_scenes: list[Scene] = []

        async def _store_action_scene(scene: Scene) -> int:
            """Add the act to the body-part scenes it overlaps, or store it as a scene of its own."""
            if vid is not None and scene.labels != ["GORE"] and await db.add_labels_to_overlapping(vid, scene.start_ms, scene.end_ms, scene.labels):
                return 0
            safe_guid = re.sub(r"[^\w\-]", "_", plex_guid)
            thumb = THUMBNAILS_DIR / f"{safe_guid}_v{vid or 0}_act_{scene.start_ms}.jpg"
            thumb.write_bytes(scene.best_jpeg)
            labels = ",".join(scene.labels)
            await db.insert_segment(
                plex_guid=plex_guid, title=title, start_ms=scene.start_ms, end_ms=scene.end_ms,
                confidence=scene.score, thumbnail_path=str(thumb), labels=labels, category="violence" if labels == "GORE" else "sex",
                severity=severity_for_labels(labels), source="siglip", detector=siglip_detector.DETECTOR_ID,
                thumbnail_ms=scene.best_ms, version_id=vid,
            )
            return 1

        async def _refine_cluster(source: str) -> str:
            """Re-sample the open cluster's window densely; keep its peak frame and widen its bounds.

            Sampling every few seconds means the best sampled frame is often the edge of a
            scene, and a scene can start or run on between samples (#133). This looks at the
            window at refine_step_ms, takes the highest-scoring frame as the thumbnail, and
            moves the start earlier / the last flagged time later to cover frames above
            threshold. Bounds only ever grow, and the segment is kept or dropped on the coarse
            result as before. Best effort: any failure leaves the coarse result.

            Returns the segment's source. A SigLIP-only cluster whose window turns out to hold
            NudeNet hits becomes a scanner segment (if the usual hit count allows it), since
            NudeNet now vouches for it; otherwise those hits are ignored so the cluster's
            scores stay in one unit (SigLIP scores are stored offset by -1).
            """
            nonlocal cluster_start_ms, cluster_prev_ms, cluster_best_jpeg, cluster_best_score
            nonlocal cluster_detected_labels, cluster_best_ms, cluster_nudenet_hits, cluster_hit_count
            if part_file_now is None or cluster_start_ms is None:
                return source
            part_end = part_offset_now + part_duration_now
            # A scanner segment (NudeNet hit) is refined by NudeNet alone: SigLIP's noisier
            # hits must not stretch a segment NudeNet already vouches for.
            use_siglip = source == "siglip"

            async def judge(jpeg: bytes, at_ms: int) -> tuple[bool, bool, float, list[str]]:
                return await _judge(jpeg, at_ms, use_siglip)

            hits = await dense_hits(
                part_file=part_file_now, part_offset_ms=part_offset_now, part_end_ms=part_end,
                start_ms=cluster_start_ms, last_ms=cluster_prev_ms, coarse_step_ms=step_ms, gap_ms=gap_ms,
                refine_step_ms=refine_step_ms, frame_size=frame_size, hardware=hardware,
                judge=judge, extract=extract_frames_window, label=title,
            )

            if source == "siglip":
                dense_nudenet = sum(1 for h in hits if h[1])
                if dense_nudenet and _segment_source(
                    cluster_nudenet_hits + dense_nudenet, cluster_hit_count + dense_nudenet,
                    cluster_max_siglip_run, min_hits, siglip_min_hits,
                ) == "scanner":
                    cluster_nudenet_hits += dense_nudenet
                    cluster_hit_count += dense_nudenet
                    source = "scanner"
                else:
                    hits = [h for h in hits if not h[1]]
            for at_ms, is_nude, score, labels, jpeg in sorted(hits, key=lambda h: h[0]):
                if score > cluster_best_score:
                    cluster_best_jpeg, cluster_best_score = jpeg, score
                    cluster_detected_labels, cluster_best_ms = labels.copy(), at_ms
                elif is_nude:
                    for label in labels:
                        if label not in cluster_detected_labels:
                            cluster_detected_labels.append(label)
                cluster_start_ms = min(cluster_start_ms, at_ms)
                cluster_prev_ms = max(cluster_prev_ms, at_ms)
            return source

        verifier_pct = int(getattr(config, "verifier_loss_pct", 0))

        async def _rejected_by_verifier(source: str) -> bool:
            """True when the feedback-trained verifier says the cluster's peak frame looks like a false positive (#165)."""
            if not verifier_pct or not cluster_best_jpeg:
                return False
            group = verifier.group_key("siglip" if source == "siglip" else "nudenet", cluster_detected_labels)
            drop, score = await _infer(verifier.judge_jpeg, cluster_best_jpeg, group, verifier_pct)
            if drop:
                logger.info(
                    "Verifier rejected a %s segment in %s at %dms (score %.2f)", group, title, cluster_start_ms or 0, score or 0.0
                )
            return drop

        async def _flush_cluster() -> None:
            nonlocal cluster_start_ms, cluster_prev_ms, cluster_hit_count
            nonlocal cluster_best_jpeg, cluster_best_score, cluster_detected_labels, segments_inserted
            nonlocal cluster_nudenet_hits, cluster_max_siglip_run, cluster_best_ms

            if cluster_start_ms is None:
                return

            rejected = False  # set when the verifier rejects the cluster; it is stored inactive so it can be undone
            source = _segment_source(
                cluster_nudenet_hits, cluster_hit_count, cluster_max_siglip_run, min_hits, siglip_min_hits
            )
            if source:
                if refine_step_ms > 0:
                    source = await _refine_cluster(source)
                rejected = await _rejected_by_verifier(source)
            if source:
                end_ms = cluster_prev_ms + gap_ms
                thumb_path = ""
                if cluster_best_jpeg:
                    # Strip all characters invalid on Windows (colons, asterisks, etc.)
                    # plex_guid values like "imdb://tt123" would otherwise produce "imdb:__tt123"
                    # which raises [Errno 22] on Windows when used as a filename.
                    safe_guid = re.sub(r"[^\w\-]", "_", plex_guid)
                    thumb_filename = (
                        f"{safe_guid}_v{vid}_{cluster_start_ms}.jpg"
                        if vid is not None
                        else f"{safe_guid}_{cluster_start_ms}.jpg"
                    )
                    thumb_full = THUMBNAILS_DIR / thumb_filename
                    thumb_full.write_bytes(cluster_best_jpeg)
                    thumb_path = str(thumb_full)

                labels_str = ",".join(cluster_detected_labels)
                await db.insert_segment(
                    plex_guid=plex_guid,
                    title=title,
                    start_ms=cluster_start_ms,
                    end_ms=end_ms,
                    # Undo the -1 ranking offset applied to SigLIP scores below.
                    confidence=cluster_best_score if source == "scanner" else cluster_best_score + 1.0,
                    thumbnail_path=thumb_path,
                    labels=labels_str,
                    # Severity follows what was detected, so a viewer's level decides
                    # exposed vs covered vs genitalia (#126). SigLIP-only segments say
                    # where they came from; users can tell them apart and threshold them.
                    severity=severity_for_labels(labels_str),
                    source=source,
                    detector=nudenet_detector if source == "scanner" else siglip_detector.DETECTOR_ID,
                    thumbnail_ms=cluster_best_ms,
                    false_positive=db.FP_VERIFIER if rejected else 0,
                    version_id=vid,
                )
                if not rejected:
                    segments_inserted += 1
                events.publish("segments_changed", guid=plex_guid)

            cluster_start_ms = None
            cluster_prev_ms = 0
            cluster_hit_count = 0
            cluster_best_jpeg = b""
            cluster_best_score = 0.0
            cluster_best_ms = None
            cluster_detected_labels = []
            cluster_nudenet_hits = 0
            cluster_max_siglip_run = 0

        # Scan each part in sequence. For multi-part movies (CD1/CD2) all parts
        # share the same plex_guid; frames are assigned absolute timestamps by
        # adding part_time_offset_ms so segments span the full concatenated runtime.
        # Plex reports viewOffset as an absolute position across all parts, so the
        # filter engine requires no changes to match against these segments.
        part_time_offset_ms = 0
        for part_idx, (part_file, part_duration_ms) in enumerate(zip(all_parts, part_durations_ms)):
            if len(all_parts) > 1:
                logger.info(
                    "Scanning part %d/%d for '%s': %s (offset=%dms)",
                    part_idx + 1, len(all_parts), title, part_file, part_time_offset_ms,
                )

            part_file_now, part_offset_now, part_duration_now = part_file, part_time_offset_ms, part_duration_ms
            # aclosing: leaving the loop early (pause, skip, error) must close the ffmpeg generator,
            # not leave it for the event loop to finalize at shutdown (#159).
            async with aclosing(extract_frames_batch(
                part_file, step_ms, part_duration_ms, frame_size,
                hardware=bool(getattr(config, "hw_decode", True)),
            )) as frames:
                async for frame_offset_ms, jpeg in frames:
                    # Absolute timestamp across all parts.
                    offset_ms = part_time_offset_ms + frame_offset_ms
                    idx = offset_ms // step_ms

                    # User requested skip of this title/version — leave it as pending (requeued).
                    if plex_guid in _skip_requested_guids or (vid is not None and vid in _skip_requested_version_ids):
                        _skip_requested_guids.discard(plex_guid)
                        if vid is not None:
                            _skip_requested_version_ids.discard(vid)
                        logger.info("Scan of '%s' skipped by user request", title)
                        await db.release_scan_job(plex_guid, requeue=True, version_id=vid)
                        await _notify_workers()
                        return

                    # A scan exempt from the window ignores the window-driven pause too: otherwise
                    # an idle worker's pause_scanner() aborts it (#201). A manual pause stops every
                    # scan (#252).
                    if hold_active() or (_paused and not window_exempt):
                        # Re-queue for later
                        await db.release_scan_job(plex_guid, requeue=True, progress=idx / total_steps, version_id=vid)
                        await _notify_workers()
                        logger.info("Scan paused mid-way through %s, re-queued", title)
                        return

                    # Periodically check the scan window; abort if it has ended.
                    if idx % 5 == 0 and not window_exempt and not config.is_scan_window():
                        await db.release_scan_job(plex_guid, requeue=True, progress=idx / total_steps, version_id=vid)
                        await _notify_workers()
                        logger.info("Scan window ended during scan of '%s', re-queued", title)
                        if not _paused:
                            pause_scanner()
                        return

                    if jpeg and actions and not (credits_start_ms is not None and offset_ms >= credits_start_ms):
                        shares = await _infer(siglip_detector.score_actions, jpeg, "GORE" in actions.enabled)
                        action_scenes += actions.feed(offset_ms, shares, jpeg)

                    if jpeg:
                        is_nude, siglip_hit, score, detected_labels = await _judge(jpeg, offset_ms)
                        siglip_run = siglip_run + 1 if siglip_hit else 0

                        if is_nude or siglip_hit:
                            if cluster_start_ms is not None and offset_ms - cluster_prev_ms > gap_ms:
                                # Previous segment is complete; persist it immediately.
                                await _flush_cluster()
                            if cluster_start_ms is None:
                                cluster_start_ms = offset_ms
                                cluster_hit_count = 0
                                cluster_best_jpeg = jpeg
                                cluster_best_score = score
                                cluster_best_ms = offset_ms
                                cluster_detected_labels = detected_labels.copy()
                            elif score > cluster_best_score:
                                cluster_best_jpeg = jpeg
                                cluster_best_score = score
                                cluster_best_ms = offset_ms
                                cluster_detected_labels = detected_labels.copy()
                            elif is_nude:
                                # Merge labels from lower-confidence detections
                                for label in detected_labels:
                                    if label not in cluster_detected_labels:
                                        cluster_detected_labels.append(label)
                            cluster_prev_ms = offset_ms
                            cluster_hit_count += 1
                            cluster_nudenet_hits += int(is_nude)
                            cluster_max_siglip_run = max(cluster_max_siglip_run, siglip_run)

                    progress = (idx + 1) / total_steps
                    if idx % 30 == 0:  # Update DB every ~2.5 min of video at 5 s steps
                        await db.update_scan_job_status(plex_guid, "scanning", progress=progress, version_id=vid)
                    now = time.monotonic()
                    if now - last_progress_event >= PROGRESS_EVENT_INTERVAL_S:
                        last_progress_event = now
                        events.publish("scan_progress", guid=plex_guid, progress=round(progress, 4))

            # Flush any open cluster before the next part starts; the time gap
            # between parts would prevent natural flushing via the gap_ms check.
            await _flush_cluster()
            action_scenes += actions.finish()
            part_time_offset_ms += part_duration_ms

        # After the body-part scenes are all stored, so an act can be joined to them.
        for scene in action_scenes:
            segments_inserted += await _store_action_scene(scene)
        if action_scenes:
            events.publish("segments_changed", guid=plex_guid)

        await db.update_scan_job_status(plex_guid, "done", progress=1.0, scan_version=SCAN_VERSION, version_id=vid)
        if len(all_parts) == 1:
            # Hayaa names a file by its content key, which only the file can produce: compute it
            # now so the scan can still be shared if the file is deleted before a sync (#228, #233).
            try:
                from . import hayaa
                await hayaa.content_key_for(all_parts[0], version_id=vid)
            except Exception as exc:
                logger.debug("No Hayaa content key for %s: %s", title, exc)
        # A rescan rewrote the version's segments: put pulled Hayaa segments back and match the new
        # local ones to their claims (#222). Best effort; the next sync does the same.
        try:
            from . import hayaa_sync
            await hayaa_sync.apply_titles([plex_guid], config)
        except Exception as exc:
            logger.warning("Hayaa apply after scan failed for %s: %s", title, exc)

        logger.info("Scan complete: %s — found %d segment(s)", title, segments_inserted)

    except asyncio.CancelledError:
        # A pool restart or shutdown cut the scan short: hand the claim back so the version is
        # not left 'scanning' (and so unclaimable) until the next process start.
        await asyncio.shield(db.release_scan_job(plex_guid, requeue=True, version_id=vid))
        raise
    except Exception as exc:
        logger.error("Scan failed for %s: %s", title, exc)
        await db.update_scan_job_status(plex_guid, "failed", error_msg=str(exc), version_id=vid)
    finally:
        async with _state_lock:
            if vid is not None:
                _current_versions.pop(vid, None)
                if plex_guid not in _current_versions.values():
                    _current_guids.discard(plex_guid)
            else:
                _current_guids.discard(plex_guid)
        # Covers every exit (done, failed, skipped, paused, window ended): the UI
        # refetches the job to learn which.
        events.publish("scan_finished", guid=plex_guid)


async def _scanner_worker_loop(worker_id: int, get_config_fn) -> None:
    """Single scanner worker: claims queued jobs from the database and respects pause and the scan window."""
    while True:
        # Re-read each round so a pause set before a restart holds and an expired one lifts.
        await load_hold()
        if hold_active():
            await _wait_for_work(timeout=min(IDLE_POLL_S, max(1.0, _hold_until - time.time())))
            continue
        config = await get_config_fn()
        in_window = config.is_scan_window()

        # Outside the scan window only force-scan jobs may run.
        job = await db.claim_next_scan_job(force_only=not in_window)
        if job is None:
            if not in_window:
                if not _paused:
                    pause_scanner()
            else:
                if _paused:
                    resume_scanner()
            # Nothing claimable: pick up titles that reached the database without being queued.
            if await sync_queue():
                continue
            # The timeout bounds how long the window check above goes stale;
            # new work wakes the worker immediately.
            await _wait_for_work(timeout=IDLE_POLL_S)
            continue

        plex_guid = job["plex_guid"]
        vid = job.get("version_id")
        is_force_scan = bool(job.get("force_scan", 0))

        if _paused:
            resume_scanner()

        logger.info(
            "Worker %d starting scan of %s (version=%s, force_scan=%s, in_window=%s)",
            worker_id,
            plex_guid,
            vid,
            is_force_scan,
            in_window,
        )
        await scan_video(plex_guid, config, version_id=vid)

        # Clear force_scan once the job is finished; a forced job re-queued by the window end or a
        # manual pause keeps its place at the front (#252).
        if is_force_scan:
            stopped_by_clock = hold_active() or (
                int(job.get("force_scan") or 0) < db.FORCE_NOW and not (await get_config_fn()).is_scan_window())
            after = await db.get_title_version(vid) if vid is not None and stopped_by_clock else None
            if not (after and after.get("status") == "pending" and after.get("queue_pos") is not None):
                await db.set_force_scan(plex_guid, 0, version_id=vid)
            logger.info(f"Cleared force_scan for {plex_guid} (version={vid})")

        await asyncio.sleep(1)  # Brief pause between scans


async def _scan_parts_gen4(
    *,
    plex_guid: str,
    vid: int | None,
    title: str,
    rating_key: str,
    all_parts: list[str],
    part_durations_ms: list[int],
    total_duration_ms: int,
    config,
    window_exempt: bool,
) -> tuple[int, bool]:
    """Scan all parts of a title at 1 fps using Gen 4 dual-backbone + temporal tier-aware splitting.

    Returns (segments_inserted, aborted). Aborted is True when paused, skipped, or window closed.
    """
    import numpy as np

    model_path = getattr(config, "gen4_model_path", "")
    await gen4_detector.ensure_models_async(
        model_path,
        auto_download=bool(getattr(config, "gen4_auto_download", True)),
    )
    eng = await asyncio.to_thread(gen4_detector.get_engine, model_path)
    det_id = getattr(eng, "detector_id", gen4_detector.DETECTOR_ID)

    step_ms = 1000
    frame_size = 512
    batch_size = 32
    hardware = bool(getattr(config, "hw_decode", True))
    total_steps = max(1, total_duration_ms // step_ms)
    credits_start_ms: int | None = None
    if rating_key and bool(getattr(config, "ignore_credits", False)):
        credits_start_ms = await _credits_start_ms(rating_key)

    THUMBNAILS_DIR.mkdir(parents=True, exist_ok=True)
    safe_guid = re.sub(r"[^\w\-]", "_", plex_guid)

    ts_list: list[int] = []
    jpeg_list: list[bytes] = []
    jl_chunks: list[np.ndarray] = []
    je_chunks: list[np.ndarray] = []
    se_chunks: list[np.ndarray] = []
    sz_chunks: list[np.ndarray] = []

    batch_jpegs: list[bytes] = []
    last_progress_event = 0.0
    part_time_offset_ms = 0

    async def _flush_batch() -> None:
        if not batch_jpegs:
            return
        jl, je, se, sz = await asyncio.to_thread(gen4_detector.encode_batch_locked, list(batch_jpegs), model_path)
        jl_chunks.append(jl)
        je_chunks.append(je)
        se_chunks.append(se)
        sz_chunks.append(sz)
        batch_jpegs.clear()

    for part_file, part_duration_ms in zip(all_parts, part_durations_ms):
        async with aclosing(extract_frames_batch(
            part_file, step_ms, part_duration_ms, frame_size, hardware=hardware,
        )) as frames:
            async for frame_offset_ms, jpeg in frames:
                offset_ms = part_time_offset_ms + frame_offset_ms
                idx = offset_ms // step_ms

                if plex_guid in _skip_requested_guids or (vid is not None and vid in _skip_requested_version_ids):
                    _skip_requested_guids.discard(plex_guid)
                    if vid is not None:
                        _skip_requested_version_ids.discard(vid)
                    logger.info("Gen 4 scan of '%s' skipped by user request", title)
                    await db.release_scan_job(plex_guid, requeue=True, version_id=vid)
                    await _notify_workers()
                    return 0, True

                if hold_active() or (_paused and not window_exempt):
                    await db.release_scan_job(plex_guid, requeue=True, progress=idx / total_steps, version_id=vid)
                    await _notify_workers()
                    logger.info("Gen 4 scan paused mid-way through %s, re-queued", title)
                    return 0, True

                if idx % 15 == 0 and not window_exempt and not config.is_scan_window():
                    await db.release_scan_job(plex_guid, requeue=True, progress=idx / total_steps, version_id=vid)
                    await _notify_workers()
                    logger.info("Scan window ended during Gen 4 scan of '%s', re-queued", title)
                    if not _paused:
                        pause_scanner()
                    return 0, True

                if credits_start_ms is not None and offset_ms >= credits_start_ms:
                    continue

                if jpeg:
                    ts_list.append(offset_ms)
                    jpeg_list.append(jpeg)
                    batch_jpegs.append(jpeg)
                    if len(batch_jpegs) >= batch_size:
                        await _flush_batch()

                progress = min(0.95, (idx + 1) / total_steps * 0.95)
                if idx % 60 == 0:
                    await db.update_scan_job_status(plex_guid, "scanning", progress=progress, version_id=vid)
                now = time.monotonic()
                if now - last_progress_event >= PROGRESS_EVENT_INTERVAL_S:
                    last_progress_event = now
                    events.publish("scan_progress", guid=plex_guid, progress=round(progress, 4))

        part_time_offset_ms += part_duration_ms

    await _flush_batch()
    if not ts_list:
        return 0, False

    ts_arr = np.array(ts_list, dtype=np.int64)
    sc_p, cd_p, labels = await asyncio.to_thread(
        gen4_detector.score_sequence_locked,
        ts_arr,
        np.concatenate(jl_chunks, axis=0),
        np.concatenate(je_chunks, axis=0),
        np.concatenate(se_chunks, axis=0),
        np.concatenate(sz_chunks, axis=0),
        model_path,
    )

    segs = gen4_detector.split_timeline_into_tier_segments(
        ts_arr,
        sc_p,
        cd_p,
        labels,
        severity_overrides=getattr(config, "label_severities", None),
        label_thresholds=getattr(config, "gen4_label_thresholds", None),
        enter_th=float(getattr(config, "gen4_enter_threshold", 0.45)),
        hold_th=float(getattr(config, "gen4_hold_threshold", 0.28)),
        same_tier_gap_s=int(getattr(config, "gen4_same_tier_gap_s", 4)),
        dip_absorb_s=int(getattr(config, "gen4_dip_absorb_s", 4)),
    )

    inserted = 0
    for seg in segs:
        peak_jpeg = jpeg_list[seg["peak_idx"]]
        thumb_name = (
            f"{safe_guid}_v{vid}_{seg['start_ms']}.jpg"
            if vid is not None
            else f"{safe_guid}_{seg['start_ms']}.jpg"
        )
        thumb_full = THUMBNAILS_DIR / thumb_name
        await asyncio.to_thread(thumb_full.write_bytes, peak_jpeg)
        await db.insert_segment(
            plex_guid=plex_guid,
            title=title,
            start_ms=seg["start_ms"],
            end_ms=seg["end_ms"],
            confidence=seg["confidence"],
            thumbnail_path=str(thumb_full),
            labels=seg["labels"],
            category="nudity",
            severity=seg["severity"],
            source="scanner",
            detector=det_id,
            thumbnail_ms=seg["thumbnail_ms"],
            version_id=vid,
            label_timeline=seg["label_timeline"],
            mark_refined=True,
        )
        inserted += 1
    if inserted:
        events.publish("segments_changed", guid=plex_guid)
    return inserted, False


_rebucket_rescan_tasks: set[asyncio.Task] = set()


async def _rescan_legacy_mixed_segments(segments: list[dict], overrides: dict[str, str]) -> None:
    """Background targeted section-only re-scan for legacy segments whose labels split across tiers.

    Never rescans whole movies: only samples [start_ms - 5s, end_ms + 5s] of each mixed-tier segment.
    """
    import numpy as np
    from .config import Config

    config = await Config.load()
    if getattr(config, "scanner_engine", "legacy") != "gen4":
        return
    try:
        model_path = getattr(config, "gen4_model_path", "")
        await gen4_detector.ensure_models_async(
            model_path,
            auto_download=bool(getattr(config, "gen4_auto_download", True)),
        )
        eng = await asyncio.to_thread(gen4_detector.get_engine, model_path)
        det_id = getattr(eng, "detector_id", gen4_detector.DETECTOR_ID)
    except Exception as exc:
        logger.warning("Cannot section-rescan legacy mixed-tier segments (Gen 4 unavailable): %s", exc)
        return

    THUMBNAILS_DIR.mkdir(parents=True, exist_ok=True)
    hardware = bool(getattr(config, "hw_decode", True))
    replaced_total = 0

    for seg in segments:
        path = seg.get("file_path") or ""
        if not path or not await asyncio.to_thread(os.path.isfile, path):
            continue
        duration = int(seg.get("duration_ms") or 0) or (await get_duration_ms(path) or 0)
        if not duration:
            continue
        lo_ms = max(0, int(seg["start_ms"]) - 5000)
        hi_ms = min(duration, int(seg["end_ms"]) + 5000)
        ts_l: list[int] = []
        jp_l: list[bytes] = []
        try:
            async with aclosing(extract_frames_window(
                path, lo_ms, hi_ms - lo_ms, 1000, 512, hardware=hardware,
            )) as frames:
                async for at_ms, jpeg in frames:
                    if jpeg:
                        ts_l.append(at_ms)
                        jp_l.append(jpeg)
        except Exception as exc:
            logger.warning("Section-only rescan failed for segment %s: %s", seg.get("id"), exc)
            continue
        if not ts_l:
            continue
        jl, je, se, sz = await asyncio.to_thread(gen4_detector.encode_batch_locked, jp_l, model_path)
        ts_arr = np.array(ts_l, dtype=np.int64)
        sc_p, cd_p, labels = await asyncio.to_thread(gen4_detector.score_sequence_locked, ts_arr, jl, je, se, sz, model_path)
        children = gen4_detector.split_timeline_into_tier_segments(
            ts_arr, sc_p, cd_p, labels,
            severity_overrides=overrides,
            label_thresholds=getattr(config, "gen4_label_thresholds", None),
            enter_th=float(getattr(config, "gen4_enter_threshold", 0.45)),
            hold_th=float(getattr(config, "gen4_hold_threshold", 0.28)),
            same_tier_gap_s=int(getattr(config, "gen4_same_tier_gap_s", 4)),
            dip_absorb_s=int(getattr(config, "gen4_dip_absorb_s", 4)),
        )
        if not children:
            continue
        safe_guid = re.sub(r"[^\w\-]", "_", seg["plex_guid"])
        vid = seg.get("version_id") or 0
        for ch in children:
            thumb_name = f"{safe_guid}_v{vid}_{ch['start_ms']}.jpg" if vid else f"{safe_guid}_{ch['start_ms']}.jpg"
            thumb_full = THUMBNAILS_DIR / thumb_name
            await asyncio.to_thread(thumb_full.write_bytes, jp_l[ch["peak_idx"]])
            ch["thumbnail_path"] = str(thumb_full)
            ch["detector"] = det_id
        await db.apply_rebucket_changes([], [(int(seg["id"]), children)])
        replaced_total += 1
        events.publish("segments_changed", guid=seg["plex_guid"])
    if replaced_total:
        logger.info("Section-only rescan split %d legacy mixed-tier segment(s)", replaced_total)


async def rebucket_segments_for_severity_change(overrides: dict[str, str]) -> dict[str, int]:
    """Re-derive severities and split mixed-tier segments after a label bucket edit.

    1. Gen 4 segments with stored ``label_timeline`` re-split instantly in Python (0 video frames).
    2. Single-tier segments whose bucket moved simply update their ``severity`` in SQLite.
    3. Legacy segments without ``label_timeline`` whose labels now span >=2 tiers queue a
       targeted section-only partial re-scan of ONLY those segments' time windows.
    """
    segs = await db.get_detector_segments_for_rebucket()
    sev_updates: list[tuple[str, int]] = []
    split_replacements: list[tuple[int, list[dict]]] = []
    legacy_section_rescans: list[dict] = []
    touched_guids: set[str] = set()

    for seg in segs:
        labels_csv = seg.get("labels") or ""
        mixed = gen4_detector.segment_has_mixed_tiers(labels_csv, overrides)
        if seg.get("label_timeline"):
            new_sev = severity_for_labels(labels_csv, seg.get("severity") or "high", overrides)
            if mixed or new_sev != seg.get("severity"):
                children = gen4_detector.rebucket_segment_from_timeline(seg, overrides)
                if children is not None and len(children) > 0:
                    if len(children) == 1 and children[0]["severity"] == new_sev and children[0]["labels"] == labels_csv:
                        if new_sev != seg.get("severity"):
                            sev_updates.append((new_sev, int(seg["id"])))
                            touched_guids.add(seg["plex_guid"])
                    else:
                        split_replacements.append((int(seg["id"]), children))
                        touched_guids.add(seg["plex_guid"])
                elif new_sev != seg.get("severity"):
                    sev_updates.append((new_sev, int(seg["id"])))
                    touched_guids.add(seg["plex_guid"])
        else:
            new_sev = severity_for_labels(labels_csv, seg.get("severity") or "high", overrides)
            if new_sev != seg.get("severity"):
                sev_updates.append((new_sev, int(seg["id"])))
                touched_guids.add(seg["plex_guid"])
            if mixed:
                legacy_section_rescans.append(seg)

    n_upd, n_split = await db.apply_rebucket_changes(sev_updates, split_replacements)
    for g in touched_guids:
        events.publish("segments_changed", guid=g)

    if legacy_section_rescans:
        task = asyncio.create_task(_rescan_legacy_mixed_segments(legacy_section_rescans, overrides))
        _rebucket_rescan_tasks.add(task)
        task.add_done_callback(_rebucket_rescan_tasks.discard)

    logger.info(
        "Rebucket complete: %d severity update(s), %d instant timeline split(s), %d legacy section rescan(s) queued",
        n_upd, n_split, len(legacy_section_rescans),
    )
    return {"updated": n_upd, "split": n_split, "section_rescans_queued": len(legacy_section_rescans)}


async def scanner_loop(get_config_fn) -> None:
    """Main scanner supervisor — runs multiple scanner workers concurrently."""
    global _worker_pool_size, _restart_requested

    while True:
        # Re-apply queue ordering on every start/restart so settings changes
        # (or an explicit reorder-queue API call) take effect immediately.
        await rebuild_queue()

        config = await get_config_fn()
        worker_count = max(1, int(getattr(config, "scan_workers", 2)))
        _worker_pool_size = worker_count
        threads = ort_runtime.configure(worker_count, int(getattr(config, "inference_threads", 0)))
        logger.info("Inference sessions capped at %d thread(s) each", threads)
        _restart_requested = False
        logger.info("Starting scanner pool with %d worker(s)", worker_count)
        _replace_inference_pool(worker_count)

        # Create worker tasks
        worker_tasks = [
            asyncio.create_task(_scanner_worker_loop(i + 1, get_config_fn))
            for i in range(worker_count)
        ]

        try:
            # Run workers until restart or unexpected completion.
            # timeout=5 ensures _restart_requested is polled promptly even while
            # all workers are mid-scan (workers never complete normally, so without
            # a timeout asyncio.wait would block indefinitely).
            while not _restart_requested:
                done, _ = await asyncio.wait(
                    worker_tasks,
                    return_when=asyncio.FIRST_COMPLETED,
                    timeout=5.0,
                )
                release_idle_models()
                if done:
                    # A worker unexpectedly completed; restart the pool
                    logger.warning("Worker task completed unexpectedly, restarting pool")
                    break

            # Restart requested or worker failed; cancel all tasks
            logger.info("Shutting down worker pool for restart")
            for task in worker_tasks:
                if not task.done():
                    task.cancel()
            # Wait for all tasks to complete/cancel
            try:
                await asyncio.gather(*worker_tasks)
            except asyncio.CancelledError:
                pass
            # Loop continues, which will pick up config changes and restart

        except Exception as exc:
            logger.error("Scanner pool error: %s", exc)
            for task in worker_tasks:
                if not task.done():
                    task.cancel()
            try:
                await asyncio.gather(*worker_tasks)
            except asyncio.CancelledError:
                pass
            await asyncio.sleep(5)  # Backoff before retry
