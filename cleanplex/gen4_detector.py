"""CleanPlex Gen 4 unified 1-fps dual-backbone (JoyTag + SigLIP2-NaFlex) + temporal scanner.

Owns:
  1. Model loading and batched MPS/CPU inference (JoyTag pure-PyTorch + SigLIP2-NaFlex +
     5-fold time-delta-aware temporal Transformer ensemble).
  2. Production tier-aware segment splitting with bidirectional Schmitt-trigger hysteresis
     and sandwiched lower-tier dip absorption — never merges genuine tier transitions.
  3. Instant re-bucketing of stored per-second label timelines when the user edits the
     4-bucket label severity table (plus detection of legacy mixed-tier segments that need
     a targeted section-only partial re-scan).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import threading
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from . import database as db
from .importers._common import (
    GEN4_CODE_TO_LABEL,
    MODESTY_LABELS,
    TIER_RANK_WITH_NONE,
    effective_label_severities,
)
from .logger import get_logger

logger = get_logger(__name__)

DETECTOR_ID = "gen4"
PUBLIC_MODESTY_DETECTOR_ID = "gen4-modesty-v1"
FINE_DETECTOR_ID = "gen4-fine-v11"
SIGLIP2_MODEL_ID = os.environ.get("CLEANPLEX_SIGLIP2_MODEL", "google/siglip2-base-patch16-naflex")

# Public Gen 4 Modesty release assets (14 clean family-filtering buckets + JoyTag backbone).
# Override via env vars for mirrors or local testing.
PUBLIC_GEN4_RELEASE_TAG = "gen4-modesty-v1"
GEN4_MODESTY_FILENAME = "gen4-modesty-v1.pt"
JOYTAG_FILENAME = "joytag.pt"
GEN4_MODESTY_URLS = [
    os.environ.get(
        "CLEANPLEX_GEN4_MODEL_URL",
        f"https://github.com/nazmolla/Cleanplex/releases/download/{PUBLIC_GEN4_RELEASE_TAG}/{GEN4_MODESTY_FILENAME}",
    ),
]
JOYTAG_URLS = [
    os.environ.get(
        "CLEANPLEX_JOYTAG_URL",
        f"https://github.com/nazmolla/Cleanplex/releases/download/{PUBLIC_GEN4_RELEASE_TAG}/{JOYTAG_FILENAME}",
    ),
]
# Verified SHA-256 checksums for the gen4-modesty-v1 release artifacts (env overrides supported).
GEN4_MODESTY_SHA256 = os.environ.get(
    "CLEANPLEX_GEN4_MODEL_SHA256",
    "ce6fe014385fd7de2b5b995f3a2c341092d31b911a992a3dbd22efc0354f9a18",
)
JOYTAG_SHA256 = os.environ.get(
    "CLEANPLEX_JOYTAG_SHA256",
    "33ffedfccc4b46dd9ee12bc855b7d4161ad404e0faf1a32524820429c8ad83b7",
)
_MIN_MODEL_BYTES = 10 * 1024 * 1024  # 10 MB sanity floor against HTML error pages
_download_lock = asyncio.Lock()
_flavor_cache: dict[tuple[str, float], str] = {}

_STATIC_MODESTY = frozenset({
    "EXPOSED_GENITALIA",
    "EXPOSED_FEMALE_BREASTS",
    "BARE_BUTTOCKS",
    "LINGERIE_OR_UNDERWEAR",
    "SWIMWEAR",
    "REVEALING_CLEAVAGE",
    "BARE_MALE_CHEST",
    "MENS_UNDERWEAR",
    "BARE_LEGS_OR_FEET",
})
_NUDE_CONSISTENCY_MODESTY = frozenset({
    "EXPLICIT_SEXUAL_CONTENT",
    "EXPOSED_GENITALIA",
    "EXPOSED_FEMALE_BREASTS",
    "IMPLIED_SEXUAL_ACTIVITY",
    "HIDDEN_NUDITY_OR_UNDRESSING",
})

RANK_TO_TIER = {0: "none", 1: "minimal", 2: "low", 3: "medium", 4: "high"}

# Parent/gender concept groups used by Gen4TemporalNet (must match training order).
_PARENTS: dict[str, list[str]] = {
    "p_butt_bare": ["buf", "bum", "bux"],
    "p_anus": ["anf", "anm"],
    "p_pubic": ["phf", "phm"],
    "p_naked_hid": ["nhf", "nhm"],
    "p_underwear": ["paf", "pam", "br", "li"],
    "p_swim": ["bkf", "bkm"],
    "p_hand_butt_bare": ["tuf", "tum"],
    "p_hand_butt_cl": ["tkf", "tkm"],
    "p_hand_breast": ["tb", "tc"],
    "p_finger_pussy": ["fp", "fc"],
    "p_finger_anus": ["faf", "fam"],
    "p_lick_anus": ["laf", "lam"],
    "p_undress": ["usf", "usm", "uo"],
    "p_masturb": ["mf", "mm"],
    "p_kiss_chest": ["sb", "sbm"],
    "p_intercourse": ["pv", "pa2", "sn", "sc", "su", "dh"],
    "p_female": [
        "bbf", "bnf", "buf", "pu", "anf", "phf", "nhf", "ftf", "lgf",
        "br", "li", "cl", "paf", "bkf", "sb", "tb", "tc", "fp", "fc",
        "lp", "mf", "tuf", "tkf", "faf", "laf", "usf", "wt", "mw", "ww",
    ],
    "p_male": [
        "bnm", "bum", "pe", "anm", "phm", "nhm", "pam", "bkm",
        "hj", "bj", "mm", "pv", "pa2", "tum", "tkm", "sbm",
        "fam", "lam", "usm", "ms", "mw", "mm2",
    ],
}
_PARENT_NAMES = sorted(_PARENTS.keys())
_FEMALE_SPECIFIC = {
    "bbf", "bnf", "buf", "pu", "anf", "phf", "nhf", "ftf", "lgf",
    "br", "li", "cl", "paf", "bkf", "sb", "tb", "tc", "fp", "fc",
    "lp", "mf", "tuf", "tkf", "faf", "laf", "usf", "wt", "ww",
}
_MALE_SPECIFIC = {
    "bnm", "bum", "pe", "anm", "phm", "nhm", "pam", "bkm",
    "hj", "bj", "mm", "tum", "tkm", "sbm", "fam", "lam", "usm", "ms", "mm2",
}
_STATIC_CODES = {
    "bbf", "bnf", "bnm", "buf", "bum", "bux", "pu", "pe", "anf", "anm",
    "phf", "phm", "nhf", "nhm", "ftf", "lgf",
    "br", "li", "cl", "paf", "pam", "bkf", "bkm",
    "mw", "ww", "mm2", "gr",
}
_NUDE_CONSISTENCY_CODES = {
    "bbf", "bnf", "nhf", "nhm", "ab", "tuf", "pu", "pe", "anf", "phf",
    "sb", "tb", "fp", "fc", "hj", "bj", "lp", "mf", "mm", "ty",
    "pv", "pa2", "sn", "sc", "su", "dh", "faf", "laf",
}

# Exact contrastive prompt pairs used when training Gen 4's SigLIP2 zero-shot margins.
CODE_PROMPTS: dict[str, tuple[str, str]] = {
    "bbf": ("a photo of a woman with bare naked breasts exposed", "a photo of a fully clothed woman wearing a shirt"),
    "bnf": ("a photo of a woman's bare nipple showing through sheer fabric or wardrobe slip", "a photo of a fully covered chest"),
    "bnm": ("a photo of a shirtless man with bare male chest and nipples", "a photo of a fully clothed man wearing a shirt"),
    "buf": ("a photo of a woman's bare naked buttocks exposed", "a photo of a woman wearing pants or skirt"),
    "pu": ("an explicit photo clearly showing a woman's bare vulva and pussy", "a photo of a woman wearing underwear or pants"),
    "pe": ("an explicit photo clearly showing a man's bare penis", "a photo of a man wearing pants or underwear"),
    "anf": ("an explicit photo showing a woman's bare anus", "a photo of clothed buttocks"),
    "phf": ("a photo showing a woman's pubic hair", "a photo of a clothed woman"),
    "nhf": ("a photo of a completely naked woman with breasts and genitals hidden by angle or sheet", "a photo of a fully dressed woman"),
    "nhm": ("a photo of a completely naked man with genitals hidden by angle or sheet", "a photo of a fully dressed man"),
    "ftf": ("a photo showing a woman's bare feet", "a photo of people wearing shoes"),
    "lgf": ("a photo showing a woman's bare legs and thighs", "a photo of a woman wearing long pants"),
    "br": ("a photo of a woman wearing a bra", "a photo of a woman wearing a jacket or shirt"),
    "li": ("a photo of a woman wearing lacy sexy lingerie", "a photo of a woman wearing casual everyday clothes"),
    "cl": ("a photo of a woman wearing a low-cut top showing deep cleavage", "a photo of a woman wearing a high-neck shirt"),
    "paf": ("a photo of a woman wearing panties or a thong", "a photo of a woman wearing jeans or trousers"),
    "pam": ("a photo of a man wearing men's underwear, briefs, or boxer shorts", "a photo of a man wearing pants"),
    "bkf": ("a photo of a woman wearing a bikini or swimsuit", "a photo of a woman wearing street clothes"),
    "km": ("a photo of two people kissing on the mouth", "a photo of two people talking apart"),
    "kn": ("a photo of someone kissing another person's neck or body", "a photo of two people standing apart"),
    "sb": ("a photo of someone sucking or licking a woman's bare breast", "a photo of people standing clothed"),
    "tb": ("a photo of a hand grabbing or fondling a woman's bare naked breast", "a photo of a woman standing alone"),
    "tc": ("a photo of a hand grabbing or cupping a woman's breast over her clothes or bra", "a photo of two people standing apart"),
    "fp": ("an explicit photo of fingers penetrating or fingering a woman's pussy", "a photo of clothed people talking"),
    "fc": ("a photo of a hand rubbing a woman's crotch over her panties or clothes", "a photo of people standing clothed"),
    "hj": ("an explicit photo of a hand stroking a man's bare penis", "a photo of clothed people"),
    "bj": ("an explicit photo of oral sex blowjob with mouth on penis", "a photo of people talking"),
    "lp": ("an explicit photo of oral sex licking a woman's pussy", "a photo of people talking"),
    "mf": ("an explicit photo of a woman masturbating touching her own genitals", "a photo of a woman sitting clothed"),
    "mm": ("an explicit photo of a man masturbating holding his own penis", "a photo of a man standing clothed"),
    "ty": ("an explicit photo of a sex toy vibrator or dildo being used", "a photo of ordinary room"),
    "pv": ("an explicit photo showing vaginal intercourse penis inside pussy", "a photo of clothed couple talking"),
    "pa2": ("an explicit photo showing anal sex penis inside anus", "a photo of clothed couple talking"),
    "sn": ("a photo of a naked couple having sex with genitals not visible", "a photo of clothed people talking"),
    "sc": ("a photo of a couple having sex while wearing clothes", "a photo of a couple standing and talking"),
    "su": ("a photo of a couple having sex under bedsheets or blankets", "a photo of a person sleeping peacefully alone"),
    "dh": ("a photo of a couple grinding their bodies sexually while clothed", "a photo of people standing apart"),
    "st": ("a photo of a woman doing a striptease or lap dance", "a photo of a woman walking in street clothes"),
    "uo": ("a photo of a person taking off someone else's clothes", "a photo of people sitting clothed"),
    "ab": ("a photo of naked people lying in bed together not having sex", "a photo of people standing outdoors clothed"),
    "tuf": ("a photo of a hand touching or grabbing a woman's bare naked buttocks", "a photo of a woman standing alone"),
    "tkf": ("a photo of a hand grabbing or slapping a woman's buttocks over clothes", "a photo of people standing apart"),
    "sbm": ("a photo of someone kissing or licking a shirtless man's chest", "a photo of clothed people standing"),
    "faf": ("an explicit photo of a finger penetrating a woman's anus", "a photo of clothed people"),
    "laf": ("an explicit photo of someone licking a woman's anus", "a photo of clothed people"),
    "usf": ("a photo of a woman undressing taking off her shirt, dress, or pants", "a photo of a woman wearing regular clothes"),
    "usm": ("a photo of a man undressing taking off his shirt or pants", "a photo of a man wearing regular clothes"),
    "wt": ("a photo of a woman sitting astride on top of a man during sex", "a photo of two people standing"),
    "ms": ("a photo of a man lying on top of a woman during sex", "a photo of two people standing"),
    "fb": ("a photo of a couple having sex from behind doggy style", "a photo of two people standing"),
    "sd": ("a photo of a couple having sex standing up or lying on their side", "a photo of two people walking"),
    "mw": ("a photo containing both a man and a woman together", "a photo of a single person alone"),
    "ww": ("a photo containing two or more women together with no men", "a photo of a man alone"),
    "mm2": ("a photo containing two or more men together with no women", "a photo of a woman alone"),
    "gr": ("a photo of a group of three or more people together", "a photo of one person alone"),
}


def models_dir() -> Path:
    """Default directory storing Gen 4 weights (gen4-model.pt / gen4-modesty-v1.pt and joytag.pt)."""
    return db.get_db_path().parent / "models" / "gen4"


def resolve_checkpoint_path(configured: str = "") -> Path | None:
    """Locate the Gen 4 checkpoint file; fine-tuned local checkpoints always take precedence."""
    if configured:
        p = Path(configured)
        return p if p.is_file() else None
    d = models_dir()
    for name in ("gen4-model.pt", "gen4-v11-ens5.pt", "gen4-v10-ens5.pt", GEN4_MODESTY_FILENAME):
        cand = d / name
        if cand.is_file():
            return cand
    return None


def _valid_torch_file(path: Path, expected_sha256: str = "") -> bool:
    """True when *path* is a plausible PyTorch checkpoint (not an HTML error page or stub)."""
    try:
        if path.stat().st_size < _MIN_MODEL_BYTES:
            return False
        with open(path, "rb") as f:
            head = f.read(64).lstrip()
        if head.startswith(b"<"):
            return False
        if expected_sha256:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            if h.hexdigest().lower() != expected_sha256.strip().lower():
                return False
    except OSError:
        return False
    return True


def inspect_checkpoint_flavor(configured: str = "") -> str:
    """Return active checkpoint flavor: 'fine' (55-label teacher), 'modesty' (14-bucket public), or 'none'."""
    ckpt = resolve_checkpoint_path(configured)
    if ckpt is None:
        return "none"
    try:
        key = (str(ckpt), ckpt.stat().st_mtime)
    except OSError:
        return "none"
    cached = _flavor_cache.get(key)
    if cached is not None:
        return cached
    if ckpt.name == GEN4_MODESTY_FILENAME:
        flavor = "modesty"
    else:
        try:
            import torch
            meta = torch.load(str(ckpt), map_location="cpu", weights_only=False)
            flavor = "modesty" if isinstance(meta, dict) and meta.get("arch") == "gen4_modesty_v1" else "fine"
        except Exception:
            flavor = "fine"
    _flavor_cache[key] = flavor
    return flavor


def _download_file(urls: list[str], target: Path, expected_sha256: str = "") -> bool:
    """Blocking atomic download of a model artifact; call via asyncio.to_thread."""
    import httpx

    target.parent.mkdir(parents=True, exist_ok=True)
    for url in urls:
        if not url:
            continue
        tmp = target.with_suffix(target.suffix + ".part")
        try:
            logger.info("Downloading Gen 4 asset %s from %s", target.name, url)
            with httpx.stream("GET", url, follow_redirects=True, timeout=120) as resp:
                resp.raise_for_status()
                with open(tmp, "wb") as fh:
                    for chunk in resp.iter_bytes(1 << 20):
                        fh.write(chunk)
            if not _valid_torch_file(tmp, expected_sha256):
                tmp.unlink(missing_ok=True)
                logger.warning("Downloaded %s failed integrity check; discarded", target.name)
                continue
            tmp.replace(target)
            logger.info("Downloaded Gen 4 asset %s (%.1f MB)", target.name, target.stat().st_size / 1e6)
            return True
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            logger.warning("Download of %s failed: %s", target.name, exc)
    return False


async def ensure_models_async(configured: str = "", *, auto_download: bool = True) -> Path | None:
    """Ensure Gen 4 checkpoint and JoyTag backbone are present on disk.

    Owner / local-file bypass:
      - If *configured* is set, NEVER download or replace it.
      - If any local checkpoint (e.g. gen4-model.pt fine-tuned teacher) already exists on disk,
        NEVER download or overwrite it.
      - If *auto_download* is False or CLEANPLEX_GEN4_AUTO_DOWNLOAD=0, never hit the network.
    """
    env_allow = os.environ.get("CLEANPLEX_GEN4_AUTO_DOWNLOAD", "1").strip() != "0"
    allow = bool(auto_download and env_allow)

    existing = resolve_checkpoint_path(configured)
    if existing is not None:
        # Local model already exists (e.g. fine-tuned teacher) -> bypass checkpoint download completely.
        jt_path = existing.parent / JOYTAG_FILENAME
        if jt_path.is_file() or not allow:
            return existing
        async with _download_lock:
            if not jt_path.is_file():
                await asyncio.to_thread(_download_file, JOYTAG_URLS, jt_path, JOYTAG_SHA256)
        return existing

    if configured or not allow:
        return None

    async with _download_lock:
        existing = resolve_checkpoint_path("")
        if existing is not None:
            return existing
        d = models_dir()
        ckpt_target = d / GEN4_MODESTY_FILENAME
        jt_target = d / JOYTAG_FILENAME
        if not ckpt_target.is_file():
            ok = await asyncio.to_thread(_download_file, GEN4_MODESTY_URLS, ckpt_target, GEN4_MODESTY_SHA256)
            if not ok:
                return None
        if not jt_target.is_file():
            ok = await asyncio.to_thread(_download_file, JOYTAG_URLS, jt_target, JOYTAG_SHA256)
            if not ok:
                return None
        return ckpt_target


# ── Pure-numpy Tier-Aware Segment Splitting & Instant Re-Bucketing ────────────

def _hysteresis_mask(p: np.ndarray, hi_th: float, lo_th: float) -> np.ndarray:
    """Bidirectional Schmitt trigger: enter at >= hi_th, hold until < lo_th."""
    n = len(p)
    fwd = np.zeros(n, dtype=bool)
    on = False
    for i in range(n):
        if p[i] >= hi_th:
            on = True
        elif p[i] < lo_th:
            on = False
        fwd[i] = on
    bwd = np.zeros(n, dtype=bool)
    on = False
    for i in range(n - 1, -1, -1):
        if p[i] >= hi_th:
            on = True
        elif p[i] < lo_th:
            on = False
        bwd[i] = on
    return fwd | bwd


def split_timeline_into_tier_segments(
    ts_ms: np.ndarray,
    sc_p: np.ndarray,
    cd_p: np.ndarray,
    labels: list[str],
    *,
    severity_overrides: dict[str, str] | None = None,
    label_thresholds: dict[str, float] | None = None,
    enter_th: float = 0.45,
    hold_th: float = 0.28,
    same_tier_gap_s: int = 4,
    dip_absorb_s: int = 4,
    min_rank: int = 1,
) -> list[dict[str, Any]]:
    """Split a 1-fps prediction sequence into strictly single-tier segments.

    Never merges frames belonging to different severity tiers (e.g. a LOW covered/bra
    segment turning into a HIGH bare-breast segment always splits cleanly at the transition).
    Stores a compact per-second ``label_timeline`` JSON on every segment so future edits to
    the label severity table re-split affected segments in milliseconds without re-decoding video.
    """
    n = len(ts_ms)
    if n == 0:
        return []

    sev_map = effective_label_severities(severity_overrides)
    ov_th = label_thresholds or {}
    # Per-label threshold vector; scale hold threshold proportionally for overridden labels.
    th_vec = np.array([float(ov_th.get(lbl, enter_th)) for lbl in labels], dtype=np.float32)
    hold_ratio = hold_th / max(enter_th, 1e-6)

    # Normalize each label's probability relative to its own enter threshold so per-label
    # overrides participate cleanly in tier hysteresis against enter_th / hold_th.
    norm_cd = np.clip(cd_p * (enter_th / np.maximum(th_vec[None, :], 1e-4)), 0.0, 1.0)

    tier_p = np.zeros((n, 5), dtype=np.float32)
    by_rank: dict[int, list[int]] = {1: [], 2: [], 3: [], 4: []}
    for ci, lbl in enumerate(labels):
        r = TIER_RANK_WITH_NONE.get(sev_map.get(lbl, "minimal"), 1)
        if r > 0:
            by_rank[r].append(ci)
    for r, cols in by_rank.items():
        if cols:
            tier_p[:, r] = norm_cd[:, cols].max(axis=1)

    # Ordinal scale safety net so clear nudity/sex is never missed even if fine labels split votes.
    if sc_p.shape[1] >= 5:
        tier_p[:, 4] = np.maximum(tier_p[:, 4], np.maximum(sc_p[:, 3], sc_p[:, 4]))
        tier_p[:, 3] = np.maximum(tier_p[:, 3], sc_p[:, 2])
        tier_p[:, 2] = np.maximum(tier_p[:, 2], np.where(sc_p[:, 1] >= 0.55, sc_p[:, 1], 0.0))

    tiers = np.zeros(n, dtype=np.int32)
    for r in (1, 2, 3, 4):
        m = _hysteresis_mask(tier_p[:, r], hi_th=enter_th, lo_th=enter_th * hold_ratio)
        tiers[m] = r

    ts_sec = np.round(ts_ms / 1000.0).astype(np.int64)

    # Drop isolated 1-second weak blips, while keeping >=1s HIGH flashes with peak >= 0.70.
    i = 0
    while i < n:
        r_val = int(tiers[i])
        if r_val == 0:
            i += 1
            continue
        j = i + 1
        while j < n and int(tiers[j]) == r_val:
            j += 1
        dur_s = int(ts_sec[j - 1] - ts_sec[i]) + 1
        if dur_s < 2 and not (r_val == 4 and float(tier_p[i:j, 4].max()) >= 0.70):
            tiers[i:j] = int(tiers[i - 1]) if (i > 0 and j < n and tiers[i - 1] == tiers[j]) else 0
        i = j

    # Bridge short clean gaps strictly between identical tiers, and absorb tiny lower-tier
    # flicker strictly sandwiched between two blocks of the SAME higher tier.
    changed = True
    while changed:
        changed = False
        runs: list[list[int]] = []
        i = 0
        while i < n:
            r_val = int(tiers[i])
            j = i + 1
            while j < n and int(tiers[j]) == r_val:
                j += 1
            runs.append([r_val, i, j])
            i = j
        for k in range(1, len(runs) - 1):
            r_prev = runs[k - 1][0]
            r_mid, m0, m1 = runs[k]
            r_next = runs[k + 1][0]
            dur_mid = int(ts_sec[m1 - 1] - ts_sec[m0]) + 1
            if r_mid == 0 and r_prev > 0 and r_prev == r_next and dur_mid <= same_tier_gap_s:
                tiers[m0:m1] = r_prev
                changed = True
                break
            if 0 < r_mid < r_prev and r_prev == r_next and dur_mid <= dip_absorb_s:
                tiers[m0:m1] = r_prev
                changed = True
                break

    per_sec_labels = [
        [labels[ci] for ci in np.argsort(-cd_p[k]) if cd_p[k, ci] >= th_vec[ci]]
        for k in range(n)
    ]

    segments: list[dict[str, Any]] = []
    i = 0
    while i < n:
        r_val = int(tiers[i])
        if r_val < min_rank:
            i += 1
            continue
        j = i + 1
        while j < n and int(tiers[j]) == r_val and int(ts_sec[j] - ts_sec[j - 1]) <= same_tier_gap_s + 1:
            j += 1
        dur_s = int(ts_sec[j - 1] - ts_sec[i]) + 1
        if dur_s >= 2 or (r_val == 4 and float(tier_p[i:j, 4].max()) >= 0.70):
            ix = list(range(i, j))
            peak_idx = ix[int(np.argmax(tier_p[ix, r_val]))]
            peak_score = float(tier_p[peak_idx, r_val])

            # Compact run-length-encoded per-second labels for instant re-bucketing on tier edits.
            timeline: list[list[Any]] = []
            for idx in ix:
                t_s = int(ts_sec[idx])
                active = sorted(per_sec_labels[idx])
                if timeline and timeline[-1][2] == active and timeline[-1][1] == t_s - 1:
                    timeline[-1][1] = t_s
                else:
                    timeline.append([t_s, t_s, active])

            # Keep only labels actually active within this tier segment (sorted by peak score).
            cd_max = cd_p[ix].max(axis=0)
            seg_labels = [labels[ci] for ci in np.argsort(-cd_max) if cd_max[ci] >= th_vec[ci]]
            if not seg_labels:
                # Fallback if triggered purely by ordinal safety net: attach top non-context label.
                top_ci = int(np.argmax(cd_max))
                seg_labels = [labels[top_ci]]

            start_ms = int(ts_ms[i])
            end_ms = int(ts_ms[j - 1]) + 1000
            segments.append({
                "start_ms": start_ms,
                "end_ms": end_ms,
                "peak_idx": peak_idx,
                "thumbnail_ms": int(ts_ms[peak_idx]),
                "confidence": round(min(1.0, max(0.0, peak_score)), 4),
                "severity": RANK_TO_TIER[r_val],
                "labels": ",".join(seg_labels),
                "label_timeline": json.dumps(timeline, separators=(",", ":")),
            })
        i = j
    return segments


def segment_has_mixed_tiers(labels_csv: str, overrides: dict[str, str] | None = None) -> bool:
    """True when a segment carries >=2 non-context labels that now map to different severity tiers."""
    sev_map = effective_label_severities(overrides)
    found = [lbl.strip() for lbl in (labels_csv or "").split(",") if lbl.strip()]
    tiers = {sev_map.get(lbl, "minimal") for lbl in found if sev_map.get(lbl, "minimal") != "none"}
    return len(tiers) > 1


def rebucket_segment_from_timeline(
    seg: dict[str, Any],
    overrides: dict[str, str] | None = None,
    same_tier_gap_s: int = 2,
) -> list[dict[str, Any]] | None:
    """Re-split one segment from its stored per-second ``label_timeline`` after a bucket edit.

    Returns None if the segment has no valid timeline (caller should queue a section-only re-scan
    if the segment has mixed tiers). Returns a list of 1+ normalized child segment dicts otherwise.
    """
    raw = seg.get("label_timeline") or ""
    if not raw:
        return None
    try:
        spans = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(spans, list) or not spans:
        return None

    sev_map = effective_label_severities(overrides)
    children: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None

    for item in spans:
        if not isinstance(item, list) or len(item) != 3:
            continue
        s0, s1, lbls = int(item[0]), int(item[1]), [str(x) for x in item[2]]
        ranks = [TIER_RANK_WITH_NONE.get(sev_map.get(lbl, "minimal"), 1) for lbl in lbls]
        r_val = max(ranks, default=0)
        tier = RANK_TO_TIER[r_val]
        if tier == "none":
            continue
        if cur is not None and cur["severity"] == tier and s0 <= cur["_end_s"] + same_tier_gap_s + 1:
            cur["_end_s"] = max(cur["_end_s"], s1)
            cur["_labels"].update(lbls)
            cur["_spans"].append([s0, s1, lbls])
        else:
            if cur is not None:
                children.append(cur)
            cur = {
                "_start_s": s0,
                "_end_s": s1,
                "severity": tier,
                "_labels": set(lbls),
                "_spans": [[s0, s1, lbls]],
            }
    if cur is not None:
        children.append(cur)

    if not children:
        # All labels were downgraded to context-only ('none') -> keep as minimal fallback or drop
        return []

    out: list[dict[str, Any]] = []
    for ch in children:
        start_ms = ch["_start_s"] * 1000
        end_ms = (ch["_end_s"] + 1) * 1000
        out.append({
            "start_ms": start_ms,
            "end_ms": end_ms,
            "severity": ch["severity"],
            "labels": ",".join(sorted(ch["_labels"])),
            "label_timeline": json.dumps(ch["_spans"], separators=(",", ":")),
            "thumbnail_ms": min(max(seg.get("thumbnail_ms") or start_ms, start_ms), end_ms),
        })
    return out


# ── Pure-PyTorch Models (lazy-imported so unit tests run without torch/weights) ─

def _build_joytag_and_head_classes():
    import torch
    import torch.nn as nn
    import torch.nn.functional as Fn

    class _LN2(nn.LayerNorm):
        def forward(self, x):
            return super().forward(x.permute(0, 2, 3, 1)).permute(0, 3, 1, 2)

    class _JoyBlock(nn.Module):
        def __init__(self, d: int = 768):
            super().__init__()
            self.norm1 = nn.LayerNorm(d)
            self.qkv = nn.Linear(d, 3 * d)
            self.out = nn.Linear(d, d)
            self.s1 = nn.Parameter(torch.ones(d))
            self.norm2 = nn.LayerNorm(d)
            self.l1 = nn.Linear(d, 4 * d)
            self.l2 = nn.Linear(4 * d, d)
            self.s2 = nn.Parameter(torch.ones(d))

        def forward(self, x):
            B, N, D = x.shape
            q, k, v = [t.view(B, N, 12, 64).transpose(1, 2) for t in self.qkv(self.norm1(x)).chunk(3, -1)]
            x = x + self.s1 * self.out(Fn.scaled_dot_product_attention(q, k, v).transpose(1, 2).reshape(B, N, D))
            return x + self.s2 * self.l2(Fn.gelu(self.l1(self.norm2(x))))

    class _JoyTagNet(nn.Module):
        def __init__(self):
            super().__init__()
            ch = [3, 64, 128, 256, 512]
            layers = []
            for a, b in zip(ch, ch[1:]):
                layers += [nn.Conv2d(a, b, 3, 2, 1), _LN2(b), nn.ReLU()]
            self.stem = nn.Sequential(*layers, nn.Conv2d(512, 768, 1))
            self.blocks = nn.ModuleList(_JoyBlock() for _ in range(12))
            self.norm = nn.LayerNorm(768)
            self.head = nn.Linear(768, 5813)
            y, x = torch.meshgrid(torch.arange(28.0), torch.arange(28.0), indexing="ij")
            o = 1e-4 ** (torch.arange(192) / 191.0)
            x = x.reshape(-1, 1) * o
            y = y.reshape(-1, 1) * o
            self.register_buffer("pos", torch.cat([x.sin(), x.cos(), y.sin(), y.cos()], 1))

        def encode(self, x):
            x = self.stem(x).flatten(2).transpose(1, 2) + self.pos
            for b in self.blocks:
                x = b(x)
            h = self.norm(x).mean(1)
            return self.head(h), h

    class _Gen4TemporalNet(nn.Module):
        def __init__(self, codes: list[str], jt_l_dim: int = 5813, jt_e_dim: int = 768, s2_e_dim: int = 768, d_model: int = 512):
            super().__init__()
            self.codes = codes
            self.n_codes = len(codes)
            self.n_parents = len(_PARENT_NAMES)
            self.jt_l_proj = nn.Sequential(nn.LayerNorm(jt_l_dim), nn.Dropout(0.2), nn.Linear(jt_l_dim, 256), nn.GELU())
            self.jt_e_proj = nn.Sequential(nn.LayerNorm(jt_e_dim), nn.Dropout(0.15), nn.Linear(jt_e_dim, 256), nn.GELU())
            self.s2_e_proj = nn.Sequential(nn.LayerNorm(s2_e_dim), nn.Dropout(0.15), nn.Linear(s2_e_dim, 384), nn.GELU())
            self.s2_z_proj = nn.Sequential(nn.LayerNorm(self.n_codes), nn.Linear(self.n_codes, 128), nn.GELU())
            self.fuse = nn.Sequential(
                nn.Linear(256 + 256 + 384 + 128, d_model),
                nn.LayerNorm(d_model),
                nn.GELU(),
                nn.Dropout(0.15),
                nn.Linear(d_model, d_model),
                nn.LayerNorm(d_model),
                nn.GELU(),
            )
            self.dt_emb = nn.Sequential(nn.Linear(3, d_model), nn.GELU(), nn.Linear(d_model, d_model))
            enc_layer = nn.TransformerEncoderLayer(
                d_model=d_model, nhead=8, dim_feedforward=d_model * 2, dropout=0.15,
                activation="gelu", batch_first=True, norm_first=True,
            )
            self.temporal = nn.TransformerEncoder(enc_layer, num_layers=2)
            self.ctx_gate = nn.Parameter(torch.tensor(0.3))
            self.out_norm = nn.LayerNorm(d_model)
            self.static_norm = nn.LayerNorm(d_model)
            self.scale_head = nn.Linear(d_model, 5)
            self.parent_head = nn.Linear(d_model, self.n_parents)
            self.code_head_static = nn.Linear(d_model, self.n_codes)
            self.code_head_temp = nn.Linear(d_model, self.n_codes)
            static_mask = torch.tensor([1.0 if c in _STATIC_CODES else 0.0 for c in codes], dtype=torch.float32)
            self.register_buffer("static_mask", static_mask)
            p_idx = {p: i for i, p in enumerate(_PARENT_NAMES)}
            route = torch.zeros(self.n_codes, self.n_parents)
            for ci, c in enumerate(codes):
                for p, members in _PARENTS.items():
                    if p in ("p_female", "p_male"):
                        continue
                    if c in members:
                        route[ci, p_idx[p]] = 1.0
                if c in _FEMALE_SPECIFIC:
                    route[ci, p_idx["p_female"]] = 0.5
                if c in _MALE_SPECIFIC:
                    route[ci, p_idx["p_male"]] = 0.5
            self.register_buffer("parent_route", route)
            self.prior_scale = nn.Parameter(torch.full((self.n_codes,), 0.15))

        def encode_frames(self, jt_l, jt_e, s2_e, s2_z):
            h = torch.cat([self.jt_l_proj(jt_l), self.jt_e_proj(jt_e), self.s2_e_proj(s2_e), self.s2_z_proj(s2_z)], dim=-1)
            return self.fuse(h)

        def forward_from_h(self, h_seq, dt_sec, pad_mask, center_idx):
            dt_clamped = dt_sec.clamp(-15.0, 15.0) / 15.0
            dt_feat = torch.stack([dt_clamped, dt_clamped.abs(), (dt_sec == 0).float()], dim=-1)
            x = h_seq + self.dt_emb(dt_feat)
            ctx = self.temporal(x, src_key_padding_mask=pad_mask)
            b_idx = torch.arange(h_seq.size(0), device=h_seq.device)
            h_c = h_seq[b_idx, center_idx]
            ctx_c = ctx[b_idx, center_idx]
            z_static = self.static_norm(h_c)
            z_temp = self.out_norm(h_c + self.ctx_gate * (ctx_c - h_c))
            scale_logits = self.scale_head(z_temp)
            parent_logits = self.parent_head(z_temp)
            prior = (parent_logits @ self.parent_route.T) * self.prior_scale
            raw_static = self.code_head_static(z_static)
            raw_temp = self.code_head_temp(z_temp)
            code_logits = self.static_mask * raw_static + (1.0 - self.static_mask) * (raw_temp + prior)
            return scale_logits, parent_logits, code_logits

    class _Gen4ModestyNet(nn.Module):
        """Public 14-bucket distilled Modesty architecture (no text prompts required)."""

        def __init__(
            self,
            labels: list[str] | None = None,
            jt_l_dim: int = 5813,
            jt_e_dim: int = 768,
            s2_e_dim: int = 768,
            d_model: int = 512,
        ):
            super().__init__()
            self.labels = list(labels or MODESTY_LABELS)
            self.n_labels = len(self.labels)
            self.jt_l_proj = nn.Sequential(nn.LayerNorm(jt_l_dim), nn.Dropout(0.30), nn.Linear(jt_l_dim, 256), nn.GELU())
            self.jt_e_proj = nn.Sequential(nn.LayerNorm(jt_e_dim), nn.Dropout(0.20), nn.Linear(jt_e_dim, 256), nn.GELU())
            self.s2_e_proj = nn.Sequential(nn.LayerNorm(s2_e_dim), nn.Dropout(0.20), nn.Linear(s2_e_dim, 512), nn.GELU())
            self.fuse = nn.Sequential(
                nn.Linear(256 + 256 + 512, d_model),
                nn.LayerNorm(d_model),
                nn.GELU(),
                nn.Dropout(0.20),
                nn.Linear(d_model, d_model),
                nn.LayerNorm(d_model),
                nn.GELU(),
            )
            self.dt_emb = nn.Sequential(nn.Linear(3, d_model), nn.GELU(), nn.Linear(d_model, d_model))
            enc_layer = nn.TransformerEncoderLayer(
                d_model=d_model, nhead=8, dim_feedforward=d_model * 2, dropout=0.20,
                activation="gelu", batch_first=True, norm_first=True,
            )
            self.temporal = nn.TransformerEncoder(enc_layer, num_layers=2)
            self.ctx_gate = nn.Parameter(torch.tensor(0.3))
            self.out_norm = nn.LayerNorm(d_model)
            self.static_norm = nn.LayerNorm(d_model)
            self.scale_head = nn.Linear(d_model, 5)
            self.label_head_static = nn.Linear(d_model, self.n_labels)
            self.label_head_temp = nn.Linear(d_model, self.n_labels)
            static_mask = torch.tensor(
                [1.0 if lbl in _STATIC_MODESTY else 0.0 for lbl in self.labels],
                dtype=torch.float32,
            )
            self.register_buffer("static_mask", static_mask)

        def encode_frames(self, jt_l, jt_e, s2_e, _s2_z=None):
            h = torch.cat([self.jt_l_proj(jt_l), self.jt_e_proj(jt_e), self.s2_e_proj(s2_e)], dim=-1)
            return self.fuse(h)

        def forward_from_h(self, h_seq, dt_sec, pad_mask, center_idx):
            dt_clamped = dt_sec.clamp(-15.0, 15.0) / 15.0
            dt_feat = torch.stack([dt_clamped, dt_clamped.abs(), (dt_sec == 0).float()], dim=-1)
            x = h_seq + self.dt_emb(dt_feat)
            ctx = self.temporal(x, src_key_padding_mask=pad_mask)
            b_idx = torch.arange(h_seq.size(0), device=h_seq.device)
            h_c = h_seq[b_idx, center_idx]
            ctx_c = ctx[b_idx, center_idx]
            z_static = self.static_norm(h_c)
            z_temp = self.out_norm(h_c + self.ctx_gate * (ctx_c - h_c))
            scale_logits = self.scale_head(z_temp)
            raw_static = self.label_head_static(z_static)
            raw_temp = self.label_head_temp(z_temp)
            label_logits = self.static_mask * raw_static + (1.0 - self.static_mask) * raw_temp
            return scale_logits, None, label_logits

    return _JoyTagNet, _Gen4TemporalNet, _Gen4ModestyNet


_JOY_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
_JOY_STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)


def _joy_preprocess(im: Image.Image) -> np.ndarray:
    m = max(im.size)
    sq = Image.new("RGB", (m, m), (255, 255, 255))
    sq.paste(im, ((m - im.size[0]) // 2, (m - im.size[1]) // 2))
    arr = np.asarray(sq.resize((448, 448), Image.BICUBIC), dtype=np.float32) / 255.0
    return ((arr - _JOY_MEAN) / _JOY_STD).transpose(2, 0, 1)


class Gen4Engine:
    """Thread-safe singleton holding JoyTag, SigLIP2-NaFlex, and the 5-fold Gen 4 temporal ensemble."""

    def __init__(self, ckpt_path: Path):
        import torch
        import torch.nn.functional as Fn
        from transformers import AutoModel, AutoProcessor

        self.ckpt_path = ckpt_path
        self.dev = "mps" if torch.backends.mps.is_available() else "cpu"
        self.use_fp16 = self.dev == "mps"
        _JoyTagNet, _Gen4TemporalNet, _Gen4ModestyNet = _build_joytag_and_head_classes()

        ckpt = torch.load(str(ckpt_path), map_location="cpu", weights_only=False)
        self.is_modesty: bool = ckpt.get("arch") == "gen4_modesty_v1"
        self.flavor: str = "modesty" if self.is_modesty else "fine"
        self.detector_id: str = PUBLIC_MODESTY_DETECTOR_ID if self.is_modesty else FINE_DETECTOR_ID

        if self.is_modesty:
            self.labels: list[str] = list(ckpt.get("labels") or MODESTY_LABELS)
            self.codes: list[str] = list(self.labels)
            self._nude_ix = [i for i, l in enumerate(self.labels) if l in _NUDE_CONSISTENCY_MODESTY]
            self._genital_gate_ix = [i for i, l in enumerate(self.labels) if l == "EXPOSED_GENITALIA"]
            self._sex_gate_ix = [i for i, l in enumerate(self.labels) if l == "EXPLICIT_SEXUAL_CONTENT"]
        else:
            self.codes = list(ckpt["codes"])
            self.labels = [GEN4_CODE_TO_LABEL.get(c, c.upper()) for c in self.codes]
            self._nude_ix = [i for i, c in enumerate(self.codes) if c in _NUDE_CONSISTENCY_CODES]
            self._genital_gate_ix = [i for i, c in enumerate(self.codes) if c in {"pu", "pe", "anf", "pv", "pa2"}]
            self._sex_gate_ix = [i for i, c in enumerate(self.codes) if c in {"pv", "pa2", "bj", "hj", "lp", "fp", "faf", "laf", "mf", "mm", "ty", "sn"}]

        # 1. Load pure-PyTorch JoyTag weights from sibling joytag.pt
        jt_path = ckpt_path.parent / JOYTAG_FILENAME
        if not jt_path.is_file():
            raise FileNotFoundError(f"JoyTag weights missing at {jt_path}")
        jt = _JoyTagNet()
        jt.load_state_dict(torch.load(str(jt_path), map_location="cpu", weights_only=True))
        jt = jt.eval()
        self.jt = (jt.half() if self.use_fp16 else jt).to(self.dev)

        # 2. Load SigLIP2-NaFlex vision encoder (and text prompt matrix ONLY for private fine teacher)
        local_s2 = ckpt_path.parent / "siglip2"
        s2_src = str(local_s2) if local_s2.is_dir() else SIGLIP2_MODEL_ID
        self.s2_proc = AutoProcessor.from_pretrained(s2_src)
        s2_full = AutoModel.from_pretrained(
            s2_src, dtype=torch.float16 if self.use_fp16 else torch.float32
        ).to(self.dev).eval()
        self.s2_vision = s2_full.vision_model
        self.t_pos: np.ndarray | None = None
        self.t_neg: np.ndarray | None = None
        if not self.is_modesty:
            with torch.no_grad():
                def _enc_txt(texts: list[str]) -> np.ndarray:
                    inp = self.s2_proc(text=texts, padding="max_length", max_length=64, truncation=True, return_tensors="pt").to(self.dev)
                    feat = s2_full.get_text_features(**inp)
                    if not isinstance(feat, torch.Tensor):
                        feat = feat.pooler_output
                    return Fn.normalize(feat.float(), dim=-1).cpu().numpy()

                self.t_pos = _enc_txt([CODE_PROMPTS[c][0] for c in self.codes])
                self.t_neg = _enc_txt([CODE_PROMPTS[c][1] for c in self.codes])
        del s2_full

        # 3. Load 5-fold temporal Transformer heads (or single head)
        states = ckpt["nets"] if "nets" in ckpt else [ckpt["net"]]
        self.heads = []
        for st in states:
            h_mod = _Gen4ModestyNet(self.labels).to(self.dev) if self.is_modesty else _Gen4TemporalNet(self.codes).to(self.dev)
            h_mod.load_state_dict(st)
            h_mod.eval()
            self.heads.append(h_mod)
        logger.info(
            "Gen 4 engine loaded (%s, flavor=%s, %d head(s), %d labels, device=%s)",
            ckpt_path.name, self.flavor, len(self.heads), len(self.labels), self.dev,
        )

    def encode_jpeg_batch(self, jpegs: list[bytes]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Encode one batch of JPEG bytes into (jt_l, jt_e, s2_e, s2_z) float16 numpy arrays."""
        import torch
        import torch.nn.functional as Fn

        imgs = [Image.open(io.BytesIO(b)).convert("RGB") for b in jpegs]
        x_jt = torch.from_numpy(np.stack([_joy_preprocess(im) for im in imgs]))
        x_jt = (x_jt.half() if self.use_fp16 else x_jt).to(self.dev)
        with torch.no_grad():
            l_jt, e_jt = self.jt.encode(x_jt)
            s2_in = self.s2_proc(images=imgs, return_tensors="pt")
            s2_in = {
                k: ((v.half() if self.use_fp16 and v.dtype == torch.float32 else v).to(self.dev))
                for k, v in s2_in.items()
            }
            e_s2 = Fn.normalize(self.s2_vision(**s2_in).pooler_output.float(), dim=-1)
            e_s2_np = e_s2.cpu().numpy()
            if self.t_pos is not None and self.t_neg is not None:
                z_s2_np = ((e_s2_np @ self.t_pos.T) - (e_s2_np @ self.t_neg.T)).astype(np.float16)
            else:
                z_s2_np = np.zeros((len(imgs), 0), dtype=np.float16)
            return (
                l_jt.half().cpu().numpy(),
                e_jt.half().cpu().numpy(),
                e_s2_np.astype(np.float16),
                z_s2_np,
            )

    def score_sequence(
        self,
        ts_ms: np.ndarray,
        jt_l: np.ndarray,
        jt_e: np.ndarray,
        s2_e: np.ndarray,
        s2_z: np.ndarray,
        window_half: int = 3,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Run all ensemble temporal heads over an encoded timeline; returns (sc_p, cd_p)."""
        import torch

        n = len(ts_ms)
        ts_sec = np.round(ts_ms / 1000.0).astype(np.int32)
        sc_sum = np.zeros((n, 5), dtype=np.float32)
        cd_sum = np.zeros((n, len(self.labels)), dtype=np.float32)
        win = 2 * window_half + 1
        with torch.no_grad():
            for head in self.heads:
                h_chunks = []
                for a in range(0, n, 256):
                    b = min(n, a + 256)
                    sz_arg = None if self.is_modesty else torch.from_numpy(s2_z[a:b].astype(np.float32)).to(self.dev)
                    h_chunks.append(head.encode_frames(
                        torch.from_numpy(jt_l[a:b].astype(np.float32)).to(self.dev),
                        torch.from_numpy(jt_e[a:b].astype(np.float32)).to(self.dev),
                        torch.from_numpy(s2_e[a:b].astype(np.float32)).to(self.dev),
                        sz_arg,
                    ))
                H = torch.cat(h_chunks, dim=0)
                for a in range(0, n, 256):
                    b = min(n, a + 256)
                    bs = b - a
                    h_win = torch.zeros((bs, win, H.size(-1)), device=self.dev, dtype=H.dtype)
                    dt_win = torch.zeros((bs, win), device=self.dev, dtype=torch.float32)
                    pad_win = torch.ones((bs, win), device=self.dev, dtype=torch.bool)
                    cidx = torch.full((bs,), window_half, device=self.dev, dtype=torch.long)
                    for off in range(-window_half, window_half + 1):
                        j_pos = np.arange(a, b) + off
                        valid = (j_pos >= 0) & (j_pos < n)
                        if valid.any():
                            vb = np.where(valid)[0]
                            vj = j_pos[valid]
                            dt_s = ts_sec[vj] - ts_sec[a + vb]
                            ok = np.abs(dt_s) <= 8
                            if ok.any():
                                vb, vj, dt_s = vb[ok], vj[ok], dt_s[ok]
                                h_win[vb, off + window_half] = H[vj]
                                dt_win[vb, off + window_half] = torch.from_numpy(dt_s.astype(np.float32)).to(self.dev)
                                pad_win[vb, off + window_half] = False
                    sc_l, _, cd_l = head.forward_from_h(h_win, dt_win, pad_win, cidx)
                    sc_sum[a:b] += torch.sigmoid(sc_l).cpu().numpy()
                    cd_sum[a:b] += torch.sigmoid(cd_l).cpu().numpy()
        sc_out = sc_sum / len(self.heads)
        cd_out = cd_sum / len(self.heads)
        # Scale-to-label consistency gate: when the 40k-film ordinal scale head is >=85% sure
        # there are no genitals (sc[:,3] < 0.15) or no explicit sex (sc[:,4] < 0.15), suppress
        # phantom explicit genital/sex label spikes on dark kissing/intimate cinema frames.
        if self._genital_gate_ix:
            no_gen = sc_out[:, 3] < 0.15
            if no_gen.any():
                cd_out[np.ix_(no_gen, self._genital_gate_ix)] = 0.0
        if self._sex_gate_ix:
            no_sex = sc_out[:, 4] < 0.15
            if no_sex.any():
                cd_out[np.ix_(no_sex, self._sex_gate_ix)] = 0.0
        if self._nude_ix:
            sc_out[:, 2] = np.maximum(sc_out[:, 2], cd_out[:, self._nude_ix].max(axis=1))
        return sc_out, cd_out


# Serializes MPS/PyTorch access across threads so concurrent scan workers never OOM GPU memory.
_engine_lock = threading.Lock()
_engine: Gen4Engine | None = None
_engine_key: tuple[str, float] | None = None


def get_engine(configured_path: str = "") -> Gen4Engine:
    """Return the cached Gen4Engine, reloading automatically if the checkpoint file changes on disk."""
    global _engine, _engine_key
    ckpt = resolve_checkpoint_path(configured_path)
    if ckpt is None:
        raise FileNotFoundError(
            f"Gen 4 checkpoint not found (expected {models_dir() / 'gen4-model.pt'}). "
            "Place gen4-model.pt and joytag.pt in models/gen4/ or switch to legacy engine."
        )
    key = (str(ckpt), ckpt.stat().st_mtime)
    with _engine_lock:
        if _engine is None or _engine_key != key:
            _engine = Gen4Engine(ckpt)
            _engine_key = key
        return _engine


def encode_batch_locked(jpegs: list[bytes], configured_path: str = "") -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Blocking: encode a batch of JPEGs under the shared MPS lock."""
    with _engine_lock:
        eng = _ensure_engine_unlocked(configured_path)
        return eng.encode_jpeg_batch(jpegs)


def score_sequence_locked(
    ts_ms: np.ndarray,
    jt_l: np.ndarray,
    jt_e: np.ndarray,
    s2_e: np.ndarray,
    s2_z: np.ndarray,
    configured_path: str = "",
) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Blocking: run the temporal heads over encoded features under the shared MPS lock."""
    with _engine_lock:
        eng = _ensure_engine_unlocked(configured_path)
        sc_p, cd_p = eng.score_sequence(ts_ms, jt_l, jt_e, s2_e, s2_z)
        return sc_p, cd_p, eng.labels


def _ensure_engine_unlocked(configured_path: str = "") -> Gen4Engine:
    global _engine, _engine_key
    ckpt = resolve_checkpoint_path(configured_path)
    if ckpt is None:
        raise FileNotFoundError(f"Gen 4 checkpoint not found in {models_dir()}")
    key = (str(ckpt), ckpt.stat().st_mtime)
    if _engine is None or _engine_key != key:
        _engine = Gen4Engine(ckpt)
        _engine_key = key
    return _engine
