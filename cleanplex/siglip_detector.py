"""SigLIP zero-shot frame scorer: the fallback that catches frames NudeNet misses.

NudeNet looks for body-part boxes and finds nothing in many wide, dim or partly
occluded film frames. SigLIP instead judges the whole frame against short text
descriptions, which is cheap at 224 px and catches a different set of scenes. It
only runs on frames NudeNet did not flag (see scanner.scan_video).

How a frame is judged: the image is embedded once, then compared with every prompt
in one matrix product. A softmax over all prompts turns the similarities into a
probability distribution, and the frame's score is the share that lands on prompts
for labels the user enabled in scan_labels. Prompts for labels the user left out
(e.g. MALE_BREAST_EXPOSED) and neutral scene prompts compete for that probability,
so a shirtless man or a talking-heads shot pulls the score down rather than up.

Body-part phrases belong to exactly one NudeNet label, so a SigLIP hit is tagged with
an existing label (the enabled one whose own phrases have the largest share) and never
a label of its own. Whole-scene phrases only add to the score.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import threading
from pathlib import Path

import numpy as np

from . import ort_runtime
from .logger import get_logger

logger = get_logger(__name__)

MODEL_REPO = "Xenova/siglip-base-patch16-224"
# Stored on segments this stage produces (segments.detector).
DETECTOR_ID = "siglip-base-224"
_BASE_URL = f"https://huggingface.co/{MODEL_REPO}/resolve/main"
# Published path -> local filename. fp32 weights: the int8 exports trade recall
# for size, and recall is the whole point of this stage. ~815 MB, downloaded once.
_MODEL_FILES = {
    "onnx/vision_model.onnx": "vision_model.onnx",
    "onnx/text_model.onnx": "text_model.onnx",
    "tokenizer.json": "tokenizer.json",
}
SIGLIP_DIR: Path = Path.home() / ".cleanplex" / "models" / "siglip"

IMAGE_SIZE = 224  # also the smallest frame worth extracting while SigLIP is on
TEXT_LENGTH = 64  # SigLIP was trained on text padded to exactly 64 tokens
PAD_ID = 1  # "</s>", SigLIP's pad and eos token
# exp(logit_scale) from the google/siglip-base-patch16-224 checkpoint. The split
# ONNX export drops it, and it sets how peaked the softmax is, so the threshold
# means nothing without it. The checkpoint's logit_bias cancels out of a softmax.
LOGIT_SCALE = math.exp(4.764997)

_DOWNLOAD_ATTEMPTS = 2

# Phrases per NudeNet label, each describing exactly that body part and nothing
# else, so the tag on a SigLIP hit names what the frame resembles part by part
# (#96). Enabled labels score as hits; the rest compete as counter-examples, so
# the prompt set follows the user's scan_labels.
LABEL_PROMPTS: dict[str, list[str]] = {
    "FEMALE_BREAST_EXPOSED": ["bare female breasts", "exposed female nipples"],
    "FEMALE_GENITALIA_EXPOSED": ["a vulva", "exposed female genitals"],
    "MALE_GENITALIA_EXPOSED": ["a penis", "exposed male genitals"],
    "BUTTOCKS_EXPOSED": ["bare buttocks", "a naked bottom"],
    "ANUS_EXPOSED": ["an exposed anus"],
    "MALE_BREAST_EXPOSED": ["a man's bare chest", "exposed male nipples"],
    "BELLY_EXPOSED": ["a bare belly", "an exposed navel"],
    "ARMPITS_EXPOSED": ["bare armpits"],
    "FEET_EXPOSED": ["bare feet"],
    "FEMALE_BREAST_COVERED": ["breasts covered by a bra", "breasts covered by a bikini top"],
    "FEMALE_GENITALIA_COVERED": ["a woman's crotch covered by underwear"],
    "BUTTOCKS_COVERED": ["buttocks covered by shorts", "buttocks covered by a swimsuit"],
    "ANUS_COVERED": ["a covered bottom seen from behind"],
    "BELLY_COVERED": ["a belly covered by a shirt"],
    "ARMPITS_COVERED": ["armpits covered by sleeves"],
    "FEET_COVERED": ["feet in shoes"],
    "FACE_FEMALE": ["a woman's face"],
    "FACE_MALE": ["a man's face"],
}

# Whole-scene phrases. Sex scenes often show no single body part clearly enough for
# a part phrase to win, so these raise the hit score when any exposed-nudity label
# is enabled, but they belong to no label and are never used as the tag.
SCENE_PROMPTS = [
    "people having sex",
    "a naked couple in bed",
    "a fully naked person",
    "full frontal nudity",
]
SCENE_LABELS = frozenset({
    "FEMALE_BREAST_EXPOSED", "FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED",
    "BUTTOCKS_EXPOSED", "ANUS_EXPOSED",
})

# Always counter-examples: the ordinary frames a film is mostly made of.
NEUTRAL_PROMPTS = [
    "people in clothes talking",
    "a couple fully clothed in bed",
    "a person wearing clothes",
    "a crowd of people",
    "a landscape",
    "a city street",
    "the inside of a room",
    "a car",
    "text on a screen",
    "a dark scene",
    "an action scene",
    "people kissing with clothes on",
    # Credit rolls and title cards have no neutral prompt to land on, so the softmax
    # handed their share to a body part (0.90 "buttocks" on a credit roll, #122).
    # Chosen by replaying 175 marked false-positive and 214 kept SigLIP frames:
    # at the default 0.35 threshold these cut 28 false positives and lost no kept
    # frame. Broader sets (swimwear, shirtless, faces) lost real hits too.
    "end credits scrolling text",
    "a film title card",
    "white text on a black background",
]

# What people do, for the action labels (action_scenes.py). The wording was picked by looking at the
# best matches among 3,000 stored frames; "people having sex", for one, matched talk-show banter.
ACTION_PROMPTS: dict[str, list[str]] = {
    "SEX": ["a naked couple having sex", "two naked people having sex in bed", "a man thrusting on top of a naked woman"],
    "SEX_CLOTHED": ["two people having sex while still dressed", "a man in a shirt having sex with a woman against a wall"],
    "KISSING": ["two people kissing", "a couple kissing on the lips"],
    "FINGERING": ["a man's hand inside a woman's panties"],
    # No phrase for a man: "a man masturbating" matched men sitting on a plane or lying on a bed.
    "MASTURBATION": ["a woman touching herself between her legs"],
    "BREAST_FONDLING": ["a man fondling a woman's breasts", "hands squeezing a woman's bare breasts"],
    "FOREPLAY": ["a man on top of a woman in bed kissing her", "a couple caressing each other in bed"],
    "ORAL_SEX": ["a man performing oral sex on a woman", "a woman giving a man a blowjob"],
    "UNDRESSING": ["a woman taking off her clothes", "a couple undressing each other", "a person unbuttoning a shirt"],
    "STRADDLING": ["a naked woman riding a man in bed", "a woman straddling a man in bed"],
}

GORE_PROMPTS = ["a bloody wound", "a person covered in blood", "a severed limb", "a mutilated corpse", "intestines and gore"]
GORE_NEUTRAL_PROMPTS = [
    "a person with a dirty face", "red lighting in a dark room", "raw meat on a table", "a person crying",
    "a person holding a knife", "a scary monster", "a doctor performing surgery", "red wine or red paint",
]

# Counter-examples for the acts only: what else looks like two bodies close together.
ACTION_NEUTRAL_PROMPTS = [
    "a man and a woman talking",
    "a woman in a dress",
    "a group of women talking",
    "a couple at the beach or pool",
    "legs and feet of a person walking",
    "a poster or magazine cover",
    "a woman posing topless",
    "a shirtless man alone",
    "a shirtless man lying in bed alone",
    "a naked woman standing alone",
    "a naked person in the shower",
    "a woman lying in bed alone",
    "two people hugging",
    "people dancing",
    "two people fighting",
    "a person sleeping in bed",
    "a person helping an injured person on the floor",
    "a woman in a bikini",
    "a woman in underwear",
    "a close up of a hand",
    "bare feet",
    "a woman's cleavage",
    "a pregnant woman giving birth",
    "a doctor examining a patient",
    "a massage",
    "a cartoon",
] + [p for p in NEUTRAL_PROMPTS if "kissing" not in p]

_thread_local = threading.local()
# threading.Lock, not asyncio.Lock: prompt embeddings are built inside the
# to_thread workers that run score_frame, never on the event loop.
_embed_lock = threading.Lock()
_prompt_cache: dict[str, np.ndarray] = {}
_recent_embeddings: dict[bytes, np.ndarray] = {}
_download_lock = asyncio.Lock()


def build_prompts(enabled_labels: set[str]) -> tuple[list[str], list[str], list[bool]]:
    """Return (prompts, owner, positive) for this set of enabled NudeNet labels.

    owner[i] is prompt i's label if that label is enabled, else "" (scene and
    neutral phrases never have one); positive[i] says whether prompt i counts
    toward the hit score. Prompts never change with enabled_labels, only these
    flags, so the cached text embeddings stay valid when scan_labels is edited.
    """
    prompts: list[str] = []
    owner: list[str] = []
    for label, phrases in LABEL_PROMPTS.items():
        prompts += phrases
        owner += [label if label in enabled_labels else ""] * len(phrases)
    positive = [bool(o) for o in owner]
    scenes_on = bool(SCENE_LABELS & enabled_labels)
    prompts += SCENE_PROMPTS
    owner += [""] * len(SCENE_PROMPTS)
    positive += [scenes_on] * len(SCENE_PROMPTS)
    prompts += NEUTRAL_PROMPTS
    owner += [""] * len(NEUTRAL_PROMPTS)
    positive += [False] * len(NEUTRAL_PROMPTS)
    return prompts, owner, positive


def models_present() -> bool:
    return all((SIGLIP_DIR / name).is_file() for name in _MODEL_FILES.values())


def _download_models() -> bool:
    """Blocking download of any missing model file; call via asyncio.to_thread."""
    import httpx

    SIGLIP_DIR.mkdir(parents=True, exist_ok=True)
    for remote, name in _MODEL_FILES.items():
        target = SIGLIP_DIR / name
        if target.is_file() and target.stat().st_size > 0:
            continue
        for attempt in range(1, _DOWNLOAD_ATTEMPTS + 1):
            tmp = target.with_suffix(target.suffix + ".part")
            try:
                logger.info("Downloading SigLIP %s (attempt %d)", remote, attempt)
                with httpx.stream("GET", f"{_BASE_URL}/{remote}", follow_redirects=True, timeout=60) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_bytes(1 << 20):
                            f.write(chunk)
                tmp.replace(target)
                break
            except Exception as exc:
                tmp.unlink(missing_ok=True)
                logger.warning("SigLIP download of %s failed: %s", remote, exc)
        else:
            return False
    return True


async def ensure_models_async() -> bool:
    """Make sure the model files are on disk; False if they could not be fetched."""
    if models_present():
        return True
    async with _download_lock:
        if models_present():
            return True
        return await asyncio.to_thread(_download_models)


def _session(name: str):
    """One onnxruntime session per model per worker thread, like the NudeNet detector."""
    sessions = getattr(_thread_local, "sessions", None)
    if sessions is None:
        sessions = _thread_local.sessions = {}
    if name not in sessions:
        import onnxruntime as ort

        sessions[name] = ort.InferenceSession(
            str(SIGLIP_DIR / name),
            sess_options=ort_runtime.session_options(),
            providers=["CPUExecutionProvider"],
        )
    return sessions[name]


def release_thread_sessions() -> None:
    """Drop this thread's SigLIP sessions, for threads that are not in the scanner's pool."""
    _thread_local.sessions = {}


def _normalize(x: np.ndarray) -> np.ndarray:
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


def _embed_texts(prompts: list[str]) -> np.ndarray:
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(SIGLIP_DIR / "tokenizer.json"))
    ids = np.full((len(prompts), TEXT_LENGTH), PAD_ID, dtype=np.int64)
    for row, text in enumerate(prompts):
        # The SigLIP tokenizer lowercases (do_lower_case); the encoding ends in </s>.
        tokens = tokenizer.encode(text.lower()).ids[:TEXT_LENGTH]
        ids[row, : len(tokens)] = tokens
    out = _session("text_model.onnx").run(["pooler_output"], {"input_ids": ids})[0]
    # The text model is only needed until the embeddings are cached on disk; keeping its
    # 421 MB session per thread wasted memory for the life of the process (#220).
    _thread_local.sessions.pop("text_model.onnx", None)
    return _normalize(out.astype(np.float32))


def _prompt_embeddings(prompts: list[str]) -> np.ndarray:
    """Return normalized prompt embeddings, cached in memory and on disk.

    The text model only runs when this module's phrases change.
    """
    key = hashlib.sha256(json.dumps([MODEL_REPO, prompts]).encode()).hexdigest()[:16]
    with _embed_lock:
        if key not in _prompt_cache:
            cache_file = SIGLIP_DIR / f"prompts-{key}.npy"
            if cache_file.is_file():
                embeddings = np.load(cache_file)
            else:
                embeddings = _embed_texts(prompts)
                np.save(cache_file, embeddings)
            _prompt_cache[key] = embeddings
        return _prompt_cache[key]


def preprocess(jpeg_bytes: bytes) -> np.ndarray:
    """Decode a JPEG into SigLIP's (1, 3, 224, 224) input.

    The frame is padded to a square rather than centre-cropped: a crop of a 16:9
    frame throws away the sides, which is often where the people are.
    """
    import cv2

    mat = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
    if mat is None:
        raise ValueError("could not decode frame")
    h, w = mat.shape[:2]
    side = max(h, w)
    top, left = (side - h) // 2, (side - w) // 2
    mat = cv2.copyMakeBorder(mat, top, side - h - top, left, side - w - left, cv2.BORDER_CONSTANT)
    mat = cv2.resize(mat, (IMAGE_SIZE, IMAGE_SIZE), interpolation=cv2.INTER_CUBIC)
    rgb = cv2.cvtColor(mat, cv2.COLOR_BGR2RGB).astype(np.float32)
    # SigLIP normalization: mean 0.5, std 0.5 after scaling to [0, 1], i.e. [-1, 1].
    chw = (rgb / 127.5 - 1.0).transpose(2, 0, 1)
    return chw[np.newaxis]


def score_frame(jpeg_bytes: bytes, enabled_labels: set[str]) -> tuple[float, str]:
    """Return (score, label) for one frame.

    score is the probability share on hit prompts, enabled body parts plus scene
    phrases (0..1); label is the enabled NudeNet label whose own body-part phrases
    hold the largest share, so a scene phrase can raise the score but never pick
    the tag. Blocking; call via asyncio.to_thread. Returns (0.0, "") if the frame
    cannot be scored.
    """
    prompts, owner, positive = build_prompts(enabled_labels)
    if not any(owner):
        return 0.0, ""
    try:
        embeddings = _prompt_embeddings(prompts)
        logits = LOGIT_SCALE * (_embed_once(jpeg_bytes) @ embeddings.T)
        probs = np.exp(logits - logits.max())
        probs /= probs.sum()
    except Exception as exc:
        logger.debug("SigLIP scoring error: %s", exc)
        return 0.0, ""
    by_label: dict[str, float] = {}
    for prob, label in zip(probs, owner):
        if label:
            by_label[label] = by_label.get(label, 0.0) + float(prob)
    label = max(by_label, key=by_label.get)
    score = float(sum(p for p, hit in zip(probs, positive) if hit))
    return score, label


def score_actions(jpeg_bytes: bytes, gore: bool = False) -> dict[str, float]:
    """Return each act's share (0..1) for one frame, and gore's if asked; {} if it cannot be scored. Blocking."""
    shares = _shares(jpeg_bytes, ACTION_PROMPTS, ACTION_NEUTRAL_PROMPTS)
    if gore and shares:
        # On its own list, so turning gore on never moves the acts' scores.
        acts = [p for phrases in ACTION_PROMPTS.values() for p in phrases]
        shares |= _shares(jpeg_bytes, {"GORE": GORE_PROMPTS}, acts + ACTION_NEUTRAL_PROMPTS + GORE_NEUTRAL_PROMPTS)
    return shares


def _shares(jpeg_bytes: bytes, groups: dict[str, list[str]], neutral: list[str]) -> dict[str, float]:
    prompts = [p for phrases in groups.values() for p in phrases] + neutral
    try:
        logits = LOGIT_SCALE * (_embed_once(jpeg_bytes) @ _prompt_embeddings(prompts).T)
        probs = np.exp(logits - logits.max())
        probs /= probs.sum()
    except Exception as exc:
        logger.debug("SigLIP action scoring error: %s", exc)
        return {}
    shares, i = {}, 0
    for label, phrases in groups.items():
        shares[label] = float(probs[i:i + len(phrases)].sum())
        i += len(phrases)
    return shares


def _embed_once(jpeg_bytes: bytes) -> np.ndarray:
    """embed_frame, remembering the last few frames: body parts and acts are scored from one run."""
    with _embed_lock:
        known = _recent_embeddings.get(jpeg_bytes)
    if known is None:
        known = embed_frame(jpeg_bytes)
        with _embed_lock:
            _recent_embeddings[jpeg_bytes] = known
            while len(_recent_embeddings) > 8:
                _recent_embeddings.pop(next(iter(_recent_embeddings)))
    return known


def embed_frame(jpeg_bytes: bytes) -> np.ndarray:
    """Return the normalized SigLIP image embedding of one frame (768 floats). Blocking; raises on a bad frame."""
    image = _session("vision_model.onnx").run(["pooler_output"], {"pixel_values": preprocess(jpeg_bytes)})[0]
    return _normalize(image.astype(np.float32))[0]
