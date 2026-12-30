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


# ── Option 1 (tighter buffer), Option 2 (GOP-level MKV Cluster trimming), and anti-freeze hardening ──

def _simple_block(track: int, rel_ms: int, keyframe: bool, payload: bytes = b"V") -> bytes:
    """Build one Matroska SimpleBlock (0xA3) with track vint, signed int16 rel_ms, flags, and payload."""
    flags = 0x80 if keyframe else 0x00
    body = _vint(track) + int(rel_ms).to_bytes(2, "big", signed=True) + bytes([flags]) + payload
    return b"\xa3" + _vint(len(body)) + body


def _av_cluster(time_ms: int, video_kf: bool, video_track: int = 1, audio_track: int = 2) -> bytes:
    """One Cluster holding a video SimpleBlock + an audio SimpleBlock (audio always keyframe=True)."""
    blocks = (
        _simple_block(video_track, 0, video_kf, b"VID")
        + _simple_block(video_track, 42, False, b"PFR")
        + _simple_block(audio_track, 0, True, b"AUD")
    )
    return _cluster(time_ms, time_len=3, blocks=blocks)


def test_option1_default_cut_buffer_is_500ms():
    from cleanplex.stream_proxy import DEFAULT_CUT_BUFFER_MS
    assert DEFAULT_CUT_BUFFER_MS == 500


def test_option2_trim_leading_trailing_and_mid_segment_gops_preserve_valid_crcs():
    from cleanplex.mkv_segments import parse_clusters, trim_and_shift_clusters

    # Build a 10 s segment with 4 GOPs (at 20s, 22.5s, 25s, 27.5s), audio on track 1 and video on track 2!
    seg = (
        _av_cluster(20_000, True, video_track=2, audio_track=1)
        + _av_cluster(21_000, False, video_track=2, audio_track=1)
        + _av_cluster(22_500, True, video_track=2, audio_track=1)
        + _av_cluster(23_500, False, video_track=2, audio_track=1)
        + _av_cluster(25_000, True, video_track=2, audio_track=1)
        + _av_cluster(26_000, False, video_track=2, audio_track=1)
        + _av_cluster(27_500, True, video_track=2, audio_track=1)
        + _av_cluster(28_500, False, video_track=2, audio_track=1)
    )

    # 1. Trailing trim: cut starts at 26s -> keeps GOP 0 (20-22.5s) and GOP 1 (22.5-25s), drops GOP 2 & 3.
    trail = trim_and_shift_clusters(seg, [(26_000, 32_000)], base_delta_ms=0)
    assert trail is not None
    assert trail.kept_gops == 2 and trail.total_gops == 4
    assert [c.time_ms for c in parse_clusters(trail.data)] == [20_000, 21_000, 22_500, 23_500]
    assert _crcs_valid(trail.data)

    # 2. Leading trim: cut ends at 23s -> drops GOP 0 & 1, keeps GOP 2 & 3 shifted back by 5000ms.
    lead = trim_and_shift_clusters(seg, [(15_000, 23_000)], base_delta_ms=10_000)
    assert lead is not None
    assert lead.kept_gops == 2 and lead.removed_ms == 5_000
    assert [c.time_ms for c in parse_clusters(lead.data)] == [10_000, 11_000, 12_500, 13_500]
    assert _crcs_valid(lead.data)

    # 3. Mid-segment cut: cut 23s-24s -> drops ONLY GOP 1 (22.5s-25s), keeps GOP 0 + GOP 2 & 3 seamlessly closed!
    mid = trim_and_shift_clusters(seg, [(23_000, 24_000)], base_delta_ms=0)
    assert mid is not None
    assert mid.kept_gops == 3 and mid.removed_ms == 2_500
    assert [c.time_ms for c in parse_clusters(mid.data)] == [20_000, 21_000, 22_500, 23_500, 25_000, 26_000]
    assert _crcs_valid(mid.data)


def test_option2_edit_playlist_keeps_boundary_mkv_segment_with_clean_interior_gop():
    # Keyframes every 2.5 s -> every 10 s segment has 4 GOPs.
    kfs = [i * 2_500 for i in range(40)]
    pl = "#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-MAP:URI=\"header\"\n#EXT-X-TARGETDURATION:10\n"
    for i in range(6):
        pl += f"#EXTINF:10, nodesc\n{i:05d}.ts\n"
    # Short 2 s cut at 17.5s-19.5s (inside end of segment 1: 10s-20s).
    # Segment 1 has guaranteed clean GOPs [12.5s-15s] and [15s-17.5s] strictly inside [11.5s, 18.5s]!
    edit = edit_playlist(pl, [(17_500, 19_500)], offset_ms=0, keyframes=kfs)
    assert 1 in edit.trimmed
    assert 1 not in edit.removed
    assert "00001.ts" in edit.text
    assert edit.trimmed_est_ms[1] > 0


def test_option2_serve_trimmed_segment_with_plex_10s_offset_and_seamless_next_segment():
    # Keyframes every 2.5 s; Plex MKV timestamps carry +10,000 ms base offset!
    kfs = [i * 2_500 for i in range(20)]
    session = _Session(
        "74311", 0,
        ranges=[(17_600, 19_400)],
        keyframes=kfs,
        trimmed=[1],
        trimmed_est_ms={1: 2_500},
        trimmed_spans=[(17_500, 20_000)],
    )
    # Segment 1 (film 10s-20s -> MKV tc 20s-30s) has 4 GOPs; only last GOP (27.5s-30s = film 17.5s-20s) is flagged.
    seg1 = (
        _av_cluster(20_000, True) + _av_cluster(21_000, False)
        + _av_cluster(22_500, True) + _av_cluster(23_500, False)
        + _av_cluster(25_000, True) + _av_cluster(26_000, False)
        + _av_cluster(27_500, True) + _av_cluster(28_500, False)
    )
    # Segment 2 (film 20s-30s -> MKV tc 30s-40s).
    seg2 = _av_cluster(30_000, True) + _av_cluster(32_500, True)

    resp1, _ = _serve(session, {1: seg1}, 1)
    assert resp1.status_code == 200
    assert session.mkv_base_ms == 10_000
    assert session.trimmed_ms[1] > 0
    # Segment 1 kept 3 clean GOPs (20s..26s), dropped 27.5s-28.5s.
    assert first_cluster_time(resp1.body) == 20_000
    assert len(resp1.body) < len(seg1)

    # Range resume on trimmed segment 1 returns exact matching 206 bytes from seg_cache!
    async def run_range():
        async with httpx.AsyncClient(base_url="http://plex", transport=httpx.MockTransport(
                lambda r: httpx.Response(500))) as client:
            return await serve_rebased_segment(client, session, "sid", 1, "/base/00001.ts", {}, {"Range": "bytes=10-29"})

    part = asyncio.run(run_range())
    assert part.status_code == 206 and part.body == resp1.body[10:30]

    # Segment 2 must start seamlessly right after trimmed segment 1's end (no overlap, no multi-second pause!).
    resp2, _ = _serve(session, {2: seg2}, 2)
    assert resp2.status_code == 200
    seg1_end = session.seg_bounds[1][1]
    seg2_start = first_cluster_time(resp2.body)
    assert abs(seg2_start - seg1_end) <= 500


def test_continuity_guard_prevents_overlap_after_mid_session_transcoder_restart():
    # Suppose segment 124 was served cleanly (rebased 1200s..1210s), then Plex restarted the transcoder
    # so segment 125 unexpectedly starts at raw 1242s instead of 1247s (would overlap 124 by 5s!).
    session = _Session("74311", 0, spans=[(1_200_000, 1_240_000)], removed=[120, 121, 122, 123])
    session.measured = {0: 37_371}
    seg124 = _cluster(1_237_571) + _cluster(1_247_000)  # rebased -> 1_200_200 .. 1_209_671
    seg125_restarted = _cluster(1_242_000) + _cluster(1_252_000)  # raw 1_242_000 - 37_371 = 1_204_629 (< 1_209_671 overlap!)
    seg126 = _cluster(1_254_000)

    r124, _ = _serve(session, {124: seg124}, 124)
    end124 = session.seg_bounds[124][1]
    r125, _ = _serve(session, {125: seg125_restarted}, 125)
    start125 = first_cluster_time(r125.body)
    assert start125 >= end124  # anti-overlap clamp prevents Apple TV 12x retry loop!
    # Following segment 126 inherits the clamped drift so it doesn't jump or overlap either.
    r126, _ = _serve(session, {126: seg126}, 126)
    assert first_cluster_time(r126.body) >= session.seg_bounds[125][1]
