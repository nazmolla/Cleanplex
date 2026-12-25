"""Matroska HLS segments: timestamps moved back over cut segments (#266)."""

import asyncio
import zlib

import httpx

from cleanplex.mkv_segments import first_cluster_time, shift_clusters
from cleanplex.stream_proxy import (
    _removed_runs,
    _Session,
    edit_playlist,
    position_to_store,
    ranged_response,
    real_cuts,
    retime_subtitle_file,
    segment_needs_rebase,
    serve_rebased_segment,
)

_CLUSTER = bytes.fromhex("1F43B675")


def _vint(n: int) -> bytes:
    return bytes([0x80 | n]) if n < 0x7F else (0x4000 | n).to_bytes(2, "big")


def _cluster(time_ms: int, time_len: int = 3, blocks: bytes = b"\xa3\x84\x81\x00\x00\x80ABCD") -> bytes:
    """One Cluster: CRC-32, Timecode, a block."""
    rest = b"\xe7" + _vint(time_len) + time_ms.to_bytes(time_len, "big") + blocks
    crc = zlib.crc32(rest).to_bytes(4, "little")
    body = b"\xbf\x84" + crc + rest
    return _CLUSTER + _vint(len(body)) + body


def _crcs_valid(data: bytes) -> bool:
    i = 0
    while i < len(data):
        size_len = 1 if data[i + 4] & 0x80 else 2
        size = data[i + 4] & 0x7F if size_len == 1 else ((data[i + 4] & 0x3F) << 8) | data[i + 5]
        body = data[i + 4 + size_len:i + 4 + size_len + size]
        if int.from_bytes(body[2:6], "little") != zlib.crc32(body[6:]) & 0xFFFFFFFF:
            return False
        i += 4 + size_len + size
    return True


def test_first_cluster_time_reads_the_timecode():
    assert first_cluster_time(_cluster(124_304) + _cluster(125_000)) == 124_304


def test_first_cluster_time_needs_only_the_start_of_the_cluster():
    assert first_cluster_time(_cluster(124_304)[:20]) == 124_304


def test_first_cluster_time_is_none_for_other_data():
    assert first_cluster_time(b"\x47" * 188) is None
    assert first_cluster_time(b"") is None


def test_shift_moves_every_cluster_and_keeps_the_crc_valid():
    data = _cluster(124_304) + _cluster(129_000) + _cluster(130_107)
    shifted = shift_clusters(data, 88_604)
    assert shifted is not None and len(shifted) == len(data)
    assert first_cluster_time(shifted) == 35_700
    assert _crcs_valid(shifted)
    assert shifted.count(b"ABCD") == 3  # the blocks themselves are untouched


def test_shift_keeps_the_timecode_width():
    assert shift_clusters(_cluster(70_000, time_len=3), 69_999) is not None
    assert len(shift_clusters(_cluster(70_000, time_len=3), 69_999)) == len(_cluster(70_000, time_len=3))


def test_shift_refuses_a_negative_time_truncated_or_foreign_data():
    assert shift_clusters(_cluster(1_000), 2_000) is None
    assert shift_clusters(_cluster(124_304)[:-3], 5) is None
    assert shift_clusters(b"\x47" * 376, 5) is None


def test_removed_runs_groups_consecutive_indexes():
    assert _removed_runs([2, 3, 4, 9, 10, 20]) == [(2, 4), (9, 10), (20, 20)]
    assert _removed_runs([]) == []


def test_segments_after_the_first_cut_need_a_rebase():
    s = _Session("1", 0, removed=[2, 3])
    assert not segment_needs_rebase(s, 1)
    assert segment_needs_rebase(s, 4)
    assert not segment_needs_rebase(_Session("1", 0), 4)


def _matroska_playlist(n: int = 6) -> str:
    lines = ["#EXTM3U", '#EXT-X-MAP:URI="header"', "#EXT-X-TARGETDURATION:10"]
    for i in range(n):
        lines += ["#EXTINF:10, nodesc", f"{i:05d}.ts"]
    return "\n".join(lines + ["#EXT-X-ENDLIST"]) + "\n"


def test_matroska_playlist_gets_no_discontinuity_tag():
    edit = edit_playlist(_matroska_playlist(), [(21_000, 24_000)])
    assert edit.removed == [2]
    assert "#EXT-X-DISCONTINUITY" not in edit.text
    assert "00003.ts" in edit.text and "00002.ts" not in edit.text


def test_mpegts_playlist_still_gets_the_tag():
    plain = _matroska_playlist().replace('#EXT-X-MAP:URI="header"\n', "")
    assert "#EXT-X-DISCONTINUITY" in edit_playlist(plain, [(21_000, 24_000)]).text


def _serve(session: _Session, bodies: dict[int, bytes], index: int):
    """Serve segment *index* against a fake Plex holding *bodies*; returns the response and what was asked."""
    asked: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        n = int(request.url.path.rsplit("/", 1)[1].split(".")[0])
        asked.append(n)
        return httpx.Response(200, content=bodies[n])

    async def run():
        async with httpx.AsyncClient(base_url="http://plex", transport=httpx.MockTransport(handler)) as client:
            return await serve_rebased_segment(client, session, "sid", index, f"/base/{index:05d}.ts", {}, {})

    return asyncio.run(run()), asked


# Housemaid's first keyframes, ms; Plex really started segments 1 and 2 at 10.4 s and 25.7 s.
_KF = [0, 10427, 12012, 18018, 25734, 36161, 38080, 45504, 48465, 58850, 62229]


def test_a_cut_is_closed_by_its_real_length_from_the_keyframes():
    # Nominally 20-40 s; really 25.734 s (segment 2) to 45.504 s (segment 4, after 36.161 for segment 3).
    session = _Session("1", 0, spans=[(20_000, 40_000)], removed=[2, 3], keyframes=_KF)
    assert real_cuts(session) == [(25_734, 45_504)]
    response, asked = _serve(session, {4: _cluster(55_504) + _cluster(58_000)}, 4)
    assert first_cluster_time(response.body) == 55_504 - (45_504 - 25_734)
    assert _crcs_valid(response.body) and asked == [4]


def test_reencoded_or_unindexed_streams_keep_the_playlist_times():
    assert real_cuts(_Session("1", 0, spans=[(20_000, 40_000)], removed=[2, 3])) == [(20_000, 40_000)]
    one_second = _Session("1", 0, spans=[(20_000, 22_000)], removed=[20, 21], keyframes=_KF)
    assert real_cuts(one_second) == [(20_000, 22_000)]


def test_subtitles_move_with_the_video():
    srt = ("1\n00:00:05,000 --> 00:00:06,000\nbefore\n\n2\n00:00:30,000 --> 00:00:31,000\ncut\n\n"
           "3\n00:00:46,504 --> 00:00:47,504\nqu\u00e9\n")
    for encoding in ("utf-8", "latin-1"):
        out = retime_subtitle_file(srt.encode(encoding), [(25_734, 45_504)]).decode(encoding)
        assert "00:00:05,000 --> 00:00:06,000" in out
        assert "cut" not in out
        assert "00:00:26,734 --> 00:00:27,734\nqu\u00e9" in out  # 1 s after the join, like the picture
    assert retime_subtitle_file(b"PG\x00\xff", [(0, 5)]) == b"PG\x00\xff"


def test_resuming_past_cuts_uses_the_playlist_length_and_asks_plex_for_nothing_else():
    session = _Session("1", 0, spans=[(20_000, 40_000), (60_000, 70_000)], removed=[2, 3, 6])
    response, asked = _serve(session, {9: _cluster(90_500)}, 9)
    assert first_cluster_time(response.body) == 60_500
    assert asked == [9]


def test_a_non_matroska_segment_is_served_unchanged():
    ts = b"\x47" + b"\x00" * 187
    response, asked = _serve(_Session("1", 0, spans=[(20_000, 30_000)], removed=[2]), {4: ts}, 4)
    assert response.body == ts and asked == [4]


def test_a_player_that_seeks_itself_resumes_where_it_stopped():
    # Housemaid: stopped at 5:30 of the cut film; stored as 7:30 it resumed two minutes further on (#266).
    cuts = [(20_000, 110_000), (140_000, 170_000)]
    tv = _Session("1", 0, spans=cuts, seeks_itself=True)
    assert position_to_store(330_000, 5_346_000, tv) == 330_000
    assert position_to_store(330_000, 0, tv) == 330_000
    assert position_to_store(5_000_000, 5_346_000, tv) == 5_120_000  # near the end: counts as watched
    other = _Session("1", 0, spans=cuts)
    assert position_to_store(330_000, 5_346_000, other) == 450_000


def test_serving_a_matroska_segment_marks_the_player_as_seeking_itself():
    session = _Session("1", 0, spans=[(20_000, 30_000)], removed=[2])
    _serve(session, {4: _cluster(50_000)}, 4)
    assert session.seeks_itself


# Soulm8te (2026-12-22): the keyframe estimate put cut 1 at 42.9 s, Plex's segments made it 37.4 s. Moved back
# 5.5 s too far, segment 124 overlapped segment 119 and the Apple TV fetched it 12 times without playing on.
_SOULM8TE_KF = __import__("json").loads((__import__("pathlib").Path(__file__).parent / "soulm8te_keyframes.json").read_text())
_SOULM8TE_PLEX = {119: 1_190_190, 120: 1_200_200, 124: 1_237_571, 125: 1_247_289}   # segment starts from Plex's statistics


def _soulm8te(fetched):
    session = _Session("74311", 0, spans=[(1_200_000, 1_240_000)], removed=[120, 121, 122, 123], keyframes=_SOULM8TE_KF)
    session.fetched = set(fetched)
    return session


def test_crossing_a_cut_measures_it_from_plex_segments_so_play_runs_on_without_overlap():
    session = _soulm8te({118, 119})
    assert real_cuts(session)[0][1] - real_cuts(session)[0][0] == 42_918          # the estimate that froze the TV
    bodies = {n: _cluster(t) + _cluster(t + 5_000) for n, t in _SOULM8TE_PLEX.items()}
    response, asked = _serve(session, bodies, 124)
    assert first_cluster_time(response.body) == _SOULM8TE_PLEX[120]                 # starts exactly where 119 ends
    assert session.measured == {0: 37_371} and asked == [124, 120]
    response, asked = _serve(session, bodies, 125)                                   # later segments: same shift, no more fetches
    assert first_cluster_time(response.body) == _SOULM8TE_PLEX[125] - 37_371 and asked == [125]


def test_resuming_after_a_cut_never_asks_plex_for_the_cut_segments():
    session = _soulm8te(set())                                                       # the player started after the cut
    bodies = {n: _cluster(t) for n, t in _SOULM8TE_PLEX.items()}
    response, asked = _serve(session, bodies, 124)
    assert asked == [124] and session.measured == {}                                 # asking for 120 would make Plex seek
    assert first_cluster_time(response.body) == _SOULM8TE_PLEX[124] - 42_918


def test_a_player_reconnecting_after_a_pause_gets_only_the_rest_of_the_segment():
    session = _Session("1", 0, spans=[(20_000, 30_000)], removed=[2])
    body = _cluster(50_000) + _cluster(55_000)

    async def run(headers):
        async with httpx.AsyncClient(base_url="http://plex", transport=httpx.MockTransport(
                lambda request: httpx.Response(200, content=body))) as client:
            return await serve_rebased_segment(client, session, "sid", 4, "/base/00004.ts", {}, headers)

    whole = asyncio.run(run({}))
    rest = asyncio.run(run({"Range": "bytes=20-"}))
    assert whole.status_code == 200 and rest.status_code == 206
    assert whole.body[:20] + rest.body == whole.body          # moved timestamps in both, so the parts join up
    assert rest.headers["content-range"] == f"bytes 20-{len(body) - 1}/{len(body)}"
    assert rest.headers["content-length"] == str(len(body) - 20)


def test_other_range_forms():
    def ask(value):
        r = ranged_response(b"0123456789", value, {}, None)
        return r.status_code, r.body, r.headers.get("content-range")

    assert ask("bytes=2-4") == (206, b"234", "bytes 2-4/10")
    assert ask("bytes=-3") == (206, b"789", "bytes 7-9/10")
    assert ask("bytes=0-99") == (206, b"0123456789", "bytes 0-9/10")
    assert ask("bytes=10-") == (416, b"", "bytes */10")
    assert ask("bytes=0-1,4-5") == (200, b"0123456789", None)
    assert ask("") == (200, b"0123456789", None)
