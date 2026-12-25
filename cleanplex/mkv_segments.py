"""Timestamps inside the Matroska segments Plex serves for HLS (#266).

Newer Plex players ask for HLS segments in Matroska. Plex keeps the film's own timestamps in
them, so once the proxy has cut segments out of the playlist the player waits through the gap
instead of continuing: nothing resets its clock the way #EXT-X-DISCONTINUITY does for MPEG-TS.
The proxy therefore moves the segments after a cut back in time by the length of the gap.

A segment file is a run of Cluster elements. Each starts with a CRC-32 element and a Timecode
(milliseconds), and holds the blocks, whose own times are relative to the Timecode. Only the
Timecode changes; the CRC-32 is recomputed.
"""

import zlib

_CLUSTER_ID = b"\x1f\x43\xb6\x75"
_CRC_ID = 0xBF
_TIMECODE_ID = 0xE7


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


def first_cluster_time(data: bytes) -> int | None:
    """The Timecode (ms) of the first Cluster in *data*, or None when it does not start with one.

    Only the start of the Cluster has to be present, so a few hundred bytes of a segment do.
    """
    cluster = _cluster_at(data, 0, whole=False)
    if cluster is None:
        return None
    return int.from_bytes(data[cluster.time_at:cluster.time_at + cluster.time_len], "big")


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
