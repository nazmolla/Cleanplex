"""Scenes found by what people do in them (sex, foreplay, kissing ...), not by a body part.

Body-part detection misses scenes that are dark, clothed or shot from the side: in Soulm8te
(2026-12-23) SigLIP was up to 96% sure of a sex scene, but each frame was judged as the nearest body
part, against that part's own limit, and dropped. Here SigLIP's share for the acts is averaged over a
stretch of film instead, so cutting between faces, hands and backs does not break a scene up.

Tuned on Soulm8te plus 100 minutes of ten other films; the owner sets levels from real samples later.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .importers._common import ACTION_LABELS, GORE

# SigLIP names these reliably enough from a frame. The other acts only add to the scene's score:
# checked on 3,000 stored frames, "fingering", "oral" and "clothed sex" matched ordinary shots.
NAMED = ("SEX", "FOREPLAY", "BREAST_FONDLING", "STRADDLING")
NAME_SHARE = 0.2  # an act is named when it holds this much of an average frame of the scene
QUIET_SHARE = 0.2  # frames below this at a scene's edges are not part of it
MERGE_GAP_MS = 12_000


@dataclass
class Scene:
    start_ms: int
    end_ms: int
    labels: list[str]
    score: float
    best_ms: int
    best_jpeg: bytes = field(repr=False)


class _Track:
    """One kind of scene: the average share of *acts* over *window_ms* must reach *threshold*."""

    def __init__(self, acts: tuple[str, ...], window_ms: int, threshold: float) -> None:
        self.acts, self.window_ms, self.threshold = acts, window_ms, threshold
        self._window: deque[tuple[int, float, dict[str, float], bytes]] = deque()
        self._open: dict | None = None

    def feed(self, at_ms: int, shares: dict[str, float], jpeg: bytes, step_ms: int) -> Scene | None:
        """Add one frame; returns a scene once it is certain that it has ended."""
        self._window.append((at_ms, sum(shares.get(a, 0.0) for a in self.acts), shares, jpeg))
        while self._window[0][0] <= at_ms - self.window_ms:
            self._window.popleft()
        done = self.finish() if self._open and at_ms - self._open["end"] > MERGE_GAP_MS else None
        # A window that is not full yet (start of the film) counts its missing frames as zero.
        expected = max(len(self._window), self.window_ms // step_ms)
        average = sum(f[1] for f in self._window) / expected
        if average >= self.threshold:
            frames = [f for f in self._window if f[1] >= QUIET_SHARE] or list(self._window)
            scene = self._open or {"start": frames[0][0], "end": 0, "score": 0.0, "seen": {}, "best": frames[0]}
            scene["start"] = min(scene["start"], frames[0][0])
            scene["end"] = max(scene["end"], frames[-1][0] + step_ms)
            scene["score"] = max(scene["score"], average)
            scene["seen"].update({f[0]: f[2] for f in frames})
            scene["best"] = max([scene["best"], *frames], key=lambda f: f[1])
            self._open = scene
        return done

    def finish(self) -> Scene | None:
        scene, self._open = self._open, None
        if scene is None:
            return None
        seen = list(scene["seen"].values())
        mean = {a: sum(s.get(a, 0.0) for s in seen) / len(seen) for a in self.acts}
        if len(self.acts) == 1:
            labels = list(self.acts)
        else:
            labels = [a for a in sorted(NAMED, key=lambda a: -mean[a]) if mean[a] >= NAME_SHARE] or ["SEX_SCENE"]
        return Scene(scene["start"], scene["end"], labels, scene["score"], scene["best"][0], scene["best"][3])


class ActionTracker:
    """Feed every sampled frame in film order; get back the scenes whose labels are enabled."""

    def __init__(self, enabled_labels: set[str], step_ms: int) -> None:
        self.enabled = enabled_labels & {*ACTION_LABELS, GORE}
        self.step_ms = step_ms
        sexual = tuple(a for a in ACTION_LABELS if a not in ("KISSING", "UNDRESSING", "SEX_SCENE"))
        self._tracks = []
        if self.enabled - {"KISSING", "UNDRESSING", GORE}:
            self._tracks.append(_Track(sexual, 12_000, 0.4))
        if "KISSING" in self.enabled:
            self._tracks.append(_Track(("KISSING",), 4_000, 0.6))
        if "UNDRESSING" in self.enabled:
            self._tracks.append(_Track(("UNDRESSING",), 4_000, 0.5))
        if GORE in self.enabled:
            self._tracks.append(_Track((GORE,), 4_000, 0.5))

    def __bool__(self) -> bool:
        return bool(self._tracks)

    def feed(self, at_ms: int, shares: dict[str, float], jpeg: bytes) -> list[Scene]:
        return self._keep(t.feed(at_ms, shares, jpeg, self.step_ms) for t in self._tracks)

    def finish(self) -> list[Scene]:
        """End of a file: whatever is still open ends here."""
        done = self._keep(t.finish() for t in self._tracks)
        for t in self._tracks:
            t._window.clear()
        return done

    def _keep(self, scenes) -> list[Scene]:
        kept = []
        for scene in scenes:
            if scene is None:
                continue
            # An act the owner turned off falls back to the catch-all, if that one is on.
            named = [lbl for lbl in scene.labels if lbl in self.enabled]
            scene.labels = named or [lbl for lbl in ("SEX_SCENE",) if lbl in self.enabled and scene.labels != [GORE]]
            if scene.labels:
                kept.append(scene)
        return kept
