"""Timestamps and GOP-level trimming inside Matroska segments Plex serves for HLS (#266).

Newer Plex players ask for HLS segments in Matroska. Plex keeps the film's own timestamps in
them, so once the proxy has cut segments out of the playlist the player waits through the gap
instead of continuing: nothing resets its clock the way #EXT-X-DISCONTINUITY does for MPEG-TS.
The proxy therefore moves the segments after a cut back in time by the length of the gap, and
can trim flagged GOPs inside boundary segments without re-encoding video or audio (keeping
4K/HDR and original audio intact).

A segment file is a run of Cluster elements. Each starts with a CRC-32 element and a Timecode
(milliseconds), and holds SimpleBlock/BlockGroup frames whose own times are relative to the
Timecode. Only the Timecode changes; the CRC-32 is recomputed.
"""

from dataclasses import dataclass
import zlib

_CLUSTER_ID = b"\x1f\x43\xb6\x75"
_CRC_ID = 0xBF
_TIMECODE_ID = 0xE7
_SIMPLE_BLOCK_ID = 0xA3
_BLOCK_GROUP_ID = 0xA0
_BLOCK_ID = 0xA1
_DEFAULT_FRAME_MS = 42  # ~1 frame at 24 fps, used for end-of-segment estimate


def _read_id(data: bytes | bytearray, i: int) -> tuple[int, int] | None:
    """The element id at *i* (marker bits kept) and its length, or None."""
    if i >= len(data):
        return None
    first = data[i]
    length = 1
    while length <= 4 and not first & (0x80 >> (length - 1)):
        length += 1
    if length > 4 or i + length > len(data):
        return None
    return int.from_bytes(data[i:i + length], "big"), length


def _read_size(data: bytes | bytearray, i: int) -> tuple[int, int] | None:
    """The data size at *i* and the bytes it takes; None when truncated or of unknown size."""
    if i >= len(data):
        return None
    first = data[i]
    length = 1
    while length <= 8 and not first & (0x80 >> (length - 1)):
        length += 1
    if length > 8 or i + length > len(data):
        return None
    value = first & (0xFF >> length)
    unknown = value == (0xFF >> length)
    for byte in data[i + 1:i + length]:
        unknown = unknown and byte == 0xFF
        value = (value << 8) | byte
    return None if unknown else (value, length)


class _Cluster:
    """Where one Cluster, and the Timecode inside it, sit in the segment bytes."""

    def __init__(self, start: int, body: int, end: int, time_at: int, time_len: int, crc_at: int | None):
        self.start, self.body, self.end = start, body, end
        self.time_at, self.time_len = time_at, time_len
        self.crc_at = crc_at


@dataclass
class ClusterInfo:
    """Parsed metadata for one Matroska Cluster inside a segment."""

    start: int
    body: int
    end: int
    time_at: int
    time_len: int
    crc_at: int | None
    time_ms: int
    max_rel_ms: int
    # Per-track (total_blocks, keyframe_blocks) seen in SimpleBlocks of this Cluster.
    track_stats: dict[int, tuple[int, int]]


def _cluster_at(data: bytes | bytearray, i: int, whole: bool = True) -> _Cluster | None:
    if bytes(data[i:i + 4]) != _CLUSTER_ID:
        return None
    size = _read_size(data, i + 4)
    if size is None:
        return None
    body = i + 4 + size[1]
    end = body + size[0]
    if whole and end > len(data):
        return None
    crc_at = None
    j = body
    while j < min(end, len(data)):
        ident = _read_id(data, j)
        if ident is None:
            return None
        length = _read_size(data, j + ident[1])
        if length is None:
            return None
        payload = j + ident[1] + length[1]
        if ident[0] == _CRC_ID and j == body and length[0] == 4:
            crc_at = payload
        if ident[0] == _TIMECODE_ID:
            if length[0] < 1 or length[0] > 8:
                return None
            return _Cluster(i, body, end, payload, length[0], crc_at)
        j = payload + length[0]
    return None


def parse_clusters(data: bytes | bytearray) -> list[ClusterInfo] | None:
    """Parse every Cluster in *data*, returning None if *data* is not a clean sequence of Clusters."""
    if not data:
        return None
    clusters: list[ClusterInfo] = []
    i = 0
    n = len(data)
    while i < n:
        if bytes(data[i:i + 4]) != _CLUSTER_ID:
            return None
        size = _read_size(data, i + 4)
        if size is None:
            return None
        body = i + 4 + size[1]
        end = body + size[0]
        if end > n:
            return None
        crc_at: int | None = None
        time_at: int | None = None
        time_len = 0
        time_ms = 0
        max_rel_ms = 0
        track_stats: dict[int, tuple[int, int]] = {}
        j = body
        while j < end:
            ident = _read_id(data, j)
            if ident is None:
                break
            length = _read_size(data, j + ident[1])
            if length is None:
                break
            payload = j + ident[1] + length[1]
            elem_end = payload + length[0]
            if elem_end > end:
                break
            eid = ident[0]
            if eid == _CRC_ID and j == body and length[0] == 4:
                crc_at = payload
            elif eid == _TIMECODE_ID and time_at is None:
                if length[0] < 1 or length[0] > 8:
                    return None
                time_at = payload
                time_len = length[0]
                time_ms = int.from_bytes(data[payload:elem_end], "big")
            elif eid == _SIMPLE_BLOCK_ID and length[0] >= 4:
                trk = _read_size(data, payload)
                if trk is not None and payload + trk[1] + 3 <= elem_end:
                    track_no = trk[0]
                    rel = int.from_bytes(data[payload + trk[1]:payload + trk[1] + 2], "big", signed=True)
                    flags = data[payload + trk[1] + 2]
                    if rel > max_rel_ms:
                        max_rel_ms = rel
                    tot, kfs = track_stats.get(track_no, (0, 0))
                    track_stats[track_no] = (tot + 1, kfs + (1 if (flags & 0x80) else 0))
            elif eid == _BLOCK_GROUP_ID:
                # Scan for Block (0xA1) inside BlockGroup for relative timestamp.
                k = payload
                while k < elem_end:
                    sub_id = _read_id(data, k)
                    if sub_id is None:
                        break
                    sub_sz = _read_size(data, k + sub_id[1])
                    if sub_sz is None:
                        break
                    sub_pay = k + sub_id[1] + sub_sz[1]
                    if sub_id[0] == _BLOCK_ID and sub_sz[0] >= 4:
                        trk = _read_size(data, sub_pay)
                        if trk is not None and sub_pay + trk[1] + 3 <= sub_pay + sub_sz[0]:
                            rel = int.from_bytes(data[sub_pay + trk[1]:sub_pay + trk[1] + 2], "big", signed=True)
                            if rel > max_rel_ms:
                                max_rel_ms = rel
                    k = sub_pay + sub_sz[0]
            j = elem_end
        if time_at is None:
            return None
        clusters.append(ClusterInfo(
            start=i, body=body, end=end, time_at=time_at, time_len=time_len,
            crc_at=crc_at, time_ms=time_ms, max_rel_ms=max_rel_ms, track_stats=track_stats,
        ))
        i = end
    return clusters


def first_cluster_time(data: bytes) -> int | None:
    """The Timecode (ms) of the first Cluster in *data*, or None when it does not start with one.

    Only the start of the Cluster has to be present, so a few hundred bytes of a segment do.
    """
    cluster = _cluster_at(data, 0, whole=False)
    if cluster is None:
        return None
    return int.from_bytes(data[cluster.time_at:cluster.time_at + cluster.time_len], "big")


def last_cluster_end_time(data: bytes) -> int | None:
    """Approximate end Timecode (ms) of the last Cluster in *data*, or None if not clean Matroska."""
    clusters = parse_clusters(data)
    if not clusters:
        return None
    last = clusters[-1]
    return last.time_ms + max(0, last.max_rel_ms) + _DEFAULT_FRAME_MS


def _rewrite_cluster(data: bytes | bytearray, c: _Cluster | ClusterInfo, delta_ms: int) -> bytes | None:
    """Return *c*'s bytes with its Timecode lowered by *delta_ms* and CRC-32 updated, or None."""
    old = int.from_bytes(data[c.time_at:c.time_at + c.time_len], "big")
    new = old - delta_ms
    if new < 0 or new >= 1 << (8 * c.time_len):
        return None
    chunk = bytearray(data[c.start:c.end])
    rel_time = c.time_at - c.start
    chunk[rel_time:rel_time + c.time_len] = new.to_bytes(c.time_len, "big")
    if c.crc_at is not None:
        rel_crc = c.crc_at - c.start
        crc = zlib.crc32(bytes(chunk[rel_crc + 4:])) & 0xFFFFFFFF
        chunk[rel_crc:rel_crc + 4] = crc.to_bytes(4, "little")
    return bytes(chunk)


def shift_clusters(data: bytes, delta_ms: int) -> bytes | None:
    """*data* with every Cluster Timecode lowered by *delta_ms*, or None if it cannot be done safely.

    None means the bytes are not whole Clusters, or a Timecode would go below zero; the caller
    then serves the segment as Plex made it.
    """
    out = bytearray(data)
    i = 0
    while i < len(out):
        cluster = _cluster_at(out, i)
        if cluster is None:
            return None
        old = int.from_bytes(out[cluster.time_at:cluster.time_at + cluster.time_len], "big")
        new = old - delta_ms
        if new < 0 or new >= 1 << (8 * cluster.time_len):
            return None
        out[cluster.time_at:cluster.time_at + cluster.time_len] = new.to_bytes(cluster.time_len, "big")
        if cluster.crc_at is not None:
            crc = zlib.crc32(bytes(out[cluster.crc_at + 4:cluster.end])) & 0xFFFFFFFF
            out[cluster.crc_at:cluster.crc_at + 4] = crc.to_bytes(4, "little")
        i = cluster.end
    return bytes(out)


def _detect_video_track(clusters: list[ClusterInfo]) -> int | None:
    """Identify the video track number from Cluster SimpleBlock keyframe ratios.

    Audio packets mark nearly every block as keyframe (0x80), while video tracks only mark
    IDR keyframes (0 < kf < total). Falls back to track 1 (or lowest track) for synthetic
    segments where every block is marked as a keyframe.
    """
    totals: dict[int, list[int]] = {}
    for c in clusters:
        for trk, (tot, kfs) in c.track_stats.items():
            acc = totals.setdefault(trk, [0, 0])
            acc[0] += tot
            acc[1] += kfs
    if not totals:
        return None
    video_candidates = sorted(trk for trk, (tot, kfs) in totals.items() if 0 < kfs < tot)
    if video_candidates:
        return video_candidates[0]
    return 1 if 1 in totals else min(totals)


@dataclass
class TrimResult:
    """Result of GOP-level Cluster trimming and timestamp rebasing on one MKV segment."""

    data: bytes
    removed_ms: int       # total duration (ms) of GOPs dropped inside this segment
    kept_gops: int        # number of surviving GOPs
    total_gops: int       # total GOPs originally in the segment
    first_rebased_tc: int # rebased Timecode (ms) of the first kept Cluster
    last_rebased_end: int # rebased approximate end Timecode (ms) of the last kept Cluster
    raw_first_kept_tc: int


def trim_and_shift_clusters(
    data: bytes,
    cut_ranges_tc: list[tuple[int, int]],
    base_delta_ms: int = 0,
    video_track: int | None = None,
) -> TrimResult | None:
    """Drop flagged GOPs inside an MKV segment and shift surviving Clusters cleanly.

    *cut_ranges_tc* are (start_ms, end_ms) intervals in the SAME timecode space as the
    segment's Cluster Timecodes (i.e. already offset by Plex's MKV base offset if present).
    Cuts happen strictly at video keyframe Cluster boundaries so H.264/HEVC video and
    matching audio decode cleanly in copy mode with zero re-encoding.

    Returns None if *data* is not valid Matroska Clusters, if zero clean GOPs survive,
    or if shifting would push a Timecode below zero.
    """
    clusters = parse_clusters(data)
    if not clusters:
        return None
    vtrack = video_track if video_track is not None else _detect_video_track(clusters)

    # Group clusters into independent GOPs starting on video keyframe Clusters.
    gops: list[list[ClusterInfo]] = []
    for idx, c in enumerate(clusters):
        has_kf = (
            idx == 0
            or (vtrack is not None and c.track_stats.get(vtrack, (0, 0))[1] > 0)
        )
        if has_kf or not gops:
            gops.append([c])
        else:
            gops[-1].append(c)

    # Compute each GOP's [start_tc, end_tc) span in raw Cluster Timecode ms.
    gop_spans: list[tuple[int, int]] = []
    for g_idx, g in enumerate(gops):
        start_tc = g[0].time_ms
        if g_idx + 1 < len(gops):
            end_tc = max(gops[g_idx + 1][0].time_ms, start_tc + _DEFAULT_FRAME_MS)
        else:
            last_c = g[-1]
            end_tc = max(last_c.time_ms + max(0, last_c.max_rel_ms) + _DEFAULT_FRAME_MS, start_tc + _DEFAULT_FRAME_MS)
        gop_spans.append((start_tc, end_tc))

    # Drop any GOP overlapping any cut range; shift surviving GOPs across both base_delta_ms
    # and any internal cuts dropped earlier inside this same segment.
    out_parts: list[bytes] = []
    internal_removed_ms = 0
    kept_gops = 0
    first_rebased_tc: int | None = None
    raw_first_kept_tc: int | None = None
    last_rebased_end = 0

    for g, (g_start, g_end) in zip(gops, gop_spans):
        overlaps = any(g_start < r_end and g_end > r_start for r_start, r_end in cut_ranges_tc)
        if overlaps:
            internal_removed_ms += g_end - g_start
            continue
        delta = base_delta_ms + internal_removed_ms
        for c in g:
            rewritten = _rewrite_cluster(data, c, delta)
            if rewritten is None:
                return None
            out_parts.append(rewritten)
            if first_rebased_tc is None:
                first_rebased_tc = c.time_ms - delta
                raw_first_kept_tc = c.time_ms
            last_rebased_end = c.time_ms - delta + max(0, c.max_rel_ms) + _DEFAULT_FRAME_MS
        kept_gops += 1

    if kept_gops == 0 or first_rebased_tc is None or raw_first_kept_tc is None:
        return None

    return TrimResult(
        data=b"".join(out_parts),
        removed_ms=internal_removed_ms,
        kept_gops=kept_gops,
        total_gops=len(gops),
        first_rebased_tc=first_rebased_tc,
        last_rebased_end=last_rebased_end,
        raw_first_kept_tc=raw_first_kept_tc,
    )
