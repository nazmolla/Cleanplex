"""Run ffmpeg over source media: frame extraction for the scanner and preview clips for the UI."""

from __future__ import annotations

import asyncio
from contextlib import aclosing
import json
import os
import shutil
import sys
from pathlib import Path
from typing import AsyncGenerator

from .logger import get_logger

logger = get_logger(__name__)

_FFMPEG_BIN: str = "ffmpeg"

# Known locations where media servers bundle ffmpeg/ffprobe
_FFMPEG_SEARCH_PATHS = [
    r"D:\ffmpeg\ffmpeg-8.1-essentials_build\bin\ffmpeg.exe",
    r"C:\Program Files\Jellyfin\Server\ffmpeg.exe",
    r"C:\Bazarr\bin\Windows\amd64\ffmpeg\ffmpeg.exe",
]
_FFPROBE_SEARCH_PATHS = [
    r"D:\ffmpeg\ffmpeg-8.1-essentials_build\bin\ffprobe.exe",
    r"C:\Program Files\Jellyfin\Server\ffprobe.exe",
    r"C:\Bazarr\bin\Windows\amd64\ffmpeg\ffprobe.exe",
]


def _find_bin(name: str, search_paths: list[str]) -> str:
    found = shutil.which(name)
    if found:
        return found
    for p in search_paths:
        if Path(p).exists():
            return p
    return name  # fall back to bare name, will fail gracefully


_FFMPEG_BIN = _find_bin("ffmpeg", _FFMPEG_SEARCH_PATHS)
_FFPROBE_BIN = _find_bin("ffprobe", _FFPROBE_SEARCH_PATHS)


def check_ffmpeg() -> bool:
    return Path(_FFMPEG_BIN).exists() or shutil.which("ffmpeg") is not None


# Upper bound on one preview render; a 10-minute 4K clip in software still fits.
CLIP_TIMEOUT_S = 300

# Cached source stream codec info keyed by (file_path, mtime) so preview clips from the
# same movie decide between instant remux vs. transcode in 0 ms.
_STREAM_CODEC_CACHE: dict[tuple[str, int], tuple[str, str, str, int]] = {}
_STREAM_CODEC_CACHE_MAX = 1000


async def _probe_stream_codecs(file_path: str) -> tuple[str, str, str, int] | None:
    """Return (video_codec, pix_fmt, audio_codec, audio_channels) for *file_path*, cached by mtime."""
    try:
        mtime = int(os.stat(file_path).st_mtime)
    except OSError:
        return None
    cache_key = (file_path, mtime)
    if cache_key in _STREAM_CODEC_CACHE:
        return _STREAM_CODEC_CACHE[cache_key]
    cmd = [
        _FFPROBE_BIN, "-v", "error",
        "-show_entries", "stream=codec_type,codec_name,pix_fmt,channels",
        "-of", "json", file_path,
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        if proc.returncode != 0 or not stdout:
            return None
        info = json.loads(stdout.decode(errors="replace"))
    except Exception:
        return None
    vcodec = pix_fmt = acodec = ""
    achannels = 0
    for st in info.get("streams", []):
        ctype = st.get("codec_type")
        if ctype == "video" and not vcodec:
            vcodec = (st.get("codec_name") or "").lower()
            pix_fmt = (st.get("pix_fmt") or "").lower()
        elif ctype == "audio" and not acodec:
            acodec = (st.get("codec_name") or "").lower()
            achannels = int(st.get("channels") or 0)
    res = (vcodec, pix_fmt, acodec, achannels)
    if len(_STREAM_CODEC_CACHE) >= _STREAM_CODEC_CACHE_MAX:
        _STREAM_CODEC_CACHE.clear()
    _STREAM_CODEC_CACHE[cache_key] = res
    return res


def _copy_clip_cmd(
    file_path: str, start_ms: int, duration_ms: int, out_path: str,
    vcodec: str, acodec: str, achannels: int,
) -> list[str]:
    """Fast stream-copy MP4 remux (0.1-0.4s): copies video untouched, copies AAC stereo or fast-encodes AAC."""
    audio_args = (
        ["-c:a", "copy"]
        if acodec == "aac" and 0 < achannels <= 2
        else ["-c:a", "aac", "-ac", "2", "-b:a", "128k"]
    )
    tag_args = ["-tag:v", "hvc1"] if vcodec == "hevc" else []
    return [
        _FFMPEG_BIN, "-loglevel", "error", "-y",
        "-ss", f"{max(start_ms, 0) / 1000.0:.3f}",
        "-i", file_path,
        "-t", f"{duration_ms / 1000.0:.3f}",
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "copy", *tag_args,
        *audio_args,
        "-avoid_negative_ts", "make_zero",
        "-movflags", "+faststart",
        "-f", "mp4", out_path,
    ]


def _clip_cmd(file_path: str, start_ms: int, duration_ms: int, out_path: str, hardware: bool) -> list[str]:
    """ffmpeg arguments for one preview clip fallback transcode: H.264/AAC MP4, at most 540p."""
    decode = ["-hwaccel", "videotoolbox"] if hardware else []
    # VideoToolbox is rate-controlled by bitrate; 2 Mbit/s is crisp for 540p and ~2x faster than 720p.
    encode = (["-c:v", "h264_videotoolbox", "-b:v", "2M", "-allow_sw", "1"] if hardware
              else ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "24"])
    return [
        _FFMPEG_BIN, "-loglevel", "error", "-y",
        *decode,
        "-ss", f"{max(start_ms, 0) / 1000.0:.3f}",
        "-i", file_path,
        "-t", f"{duration_ms / 1000.0:.3f}",
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", "scale=-2:'min(540,ih)'",
        *encode, "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ac", "2", "-b:a", "128k",
        # moov atom first, so a browser can start playing and seek by byte range.
        "-movflags", "+faststart",
        "-f", "mp4", out_path,
    ]


async def render_clip(
    file_path: str, start_ms: int, duration_ms: int, out_path: Path, allow_hevc_copy: bool = False,
) -> bool:
    """Write a browser-playable MP4 of one window of *file_path* to *out_path*.

    Tries an instant stream-copy remux first when the source video is browser-playable
    (8-bit H.264 for all browsers, or HEVC with hvc1 tag when *allow_hevc_copy* is True
    for Safari/iOS/macOS Chrome), cutting render time from 5-30s down to ~0.1-0.4s.
    Falls back to fast VideoToolbox hardware transcoding (on macOS) and then libx264.
    Written to a temporary name and renamed, so a half-written clip is never served.
    """
    tmp = out_path.with_name(out_path.name + ".part")
    cmds: list[tuple[str, list[str]]] = []

    codecs = await _probe_stream_codecs(file_path)
    if codecs:
        vcodec, pix_fmt, acodec, achannels = codecs
        h264_ok = vcodec == "h264" and pix_fmt in ("yuv420p", "yuvj420p", "")
        hevc_ok = allow_hevc_copy and vcodec == "hevc"
        if h264_ok or hevc_ok:
            cmds.append((
                f"copy-{vcodec}",
                _copy_clip_cmd(file_path, start_ms, duration_ms, str(tmp), vcodec, acodec, achannels),
            ))

    for hardware in ([True, False] if sys.platform == "darwin" else [False]):
        cmds.append((
            "videotoolbox" if hardware else "libx264",
            _clip_cmd(file_path, start_ms, duration_ms, str(tmp), hardware),
        ))

    for label, cmd in cmds:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=CLIP_TIMEOUT_S)
        except asyncio.TimeoutError:
            await reap_process(proc)
            logger.warning("Preview render (%s) timed out for %s", label, file_path)
            tmp.unlink(missing_ok=True)
            return False
        if proc.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(out_path)
            return True
        logger.info(
            "Preview render (%s) failed for %s: %s",
            label, file_path,
            stderr.decode(errors="replace")[:200],
        )
        tmp.unlink(missing_ok=True)
    return False


# Hover previews (#114): a silent loop of at most HOVER_LOOP_S, made by speeding
# the segment up. 320 px / 12 fps / CRF 30 H.264 averages ~20 KB, against ~470 KB
# for a 240 px GIF of the same segment.
HOVER_LOOP_S = 5.0
HOVER_WIDTH = 320
HOVER_FPS = 12
# Long segments are cut to their first minute: decoding more costs time and the
# loop is already sped up past the point of following it.
HOVER_SOURCE_MAX_MS = 60_000
HOVER_TIMEOUT_S = 180
# Keeps one render from competing with running scans for every core.
HOVER_THREADS = 2


def _hover_cmd(file_path: str, start_ms: int, duration_ms: int, out_path: str, hardware: bool) -> list[str]:
    """ffmpeg arguments for one hover preview: silent, sped-up, small H.264 MP4."""
    duration_ms = min(max(duration_ms, 1000), HOVER_SOURCE_MAX_MS)
    speed = max(1.0, duration_ms / 1000.0 / HOVER_LOOP_S)
    return [
        _FFMPEG_BIN, "-loglevel", "error", "-y",
        "-threads", str(HOVER_THREADS),
        *(["-hwaccel", "auto"] if hardware else []),
        "-ss", f"{max(start_ms, 0) / 1000.0:.3f}",
        "-t", f"{duration_ms / 1000.0:.3f}",
        "-i", file_path,
        "-an", "-sn",
        "-vf", f"setpts=PTS/{speed:.3f},fps={HOVER_FPS},scale={HOVER_WIDTH}:-2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "30",
        "-threads", str(HOVER_THREADS),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-f", "mp4", out_path,
    ]


async def render_hover_clip(file_path: str, start_ms: int, duration_ms: int, out_path: Path) -> bool:
    """Write the hover preview of one segment to *out_path*; False if it failed.

    Hardware decoding is tried first and software second, as for scans. Written
    to a temporary name and renamed, so a half-written file is never served.
    """
    tmp = out_path.with_name(out_path.name + ".part")
    for hardware in (True, False):
        cmd = _hover_cmd(file_path, start_ms, duration_ms, str(tmp), hardware)
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=HOVER_TIMEOUT_S)
        except asyncio.TimeoutError:
            await reap_process(proc)
            logger.warning("Hover preview timed out for %s", file_path)
            tmp.unlink(missing_ok=True)
            return False
        # ffmpeg exits 0 with a tiny video-less file when the window lies past the end of
        # the source, so a clean exit alone does not mean there is a preview.
        if proc.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0 and await _has_video_stream(tmp):
            tmp.replace(out_path)
            return True
        logger.info(
            "Hover preview (%s decode) failed for %s: %s",
            "hardware" if hardware else "software", file_path,
            stderr.decode(errors="replace")[:200],
        )
        tmp.unlink(missing_ok=True)
    return False


async def extract_frame(file_path: str, offset_ms: int) -> bytes | None:
    """Return JPEG bytes of one frame at *offset_ms*, or None on failure."""
    offset_s = offset_ms / 1000.0
    cmd = [
        _FFMPEG_BIN,  # resolved at startup
        "-loglevel", "error",
        "-ss", str(offset_s),
        "-i", file_path,
        "-frames:v", "1",
        "-vf", "scale=320:-1",   # resize for faster inference
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "pipe:1",
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        if proc.returncode != 0 or not stdout:
            logger.debug("ffmpeg error at %dms: %s", offset_ms, stderr.decode(errors="replace")[:200])
            return None
        return stdout
    except asyncio.TimeoutError:
        logger.warning("ffmpeg timed out at offset %dms for %s", offset_ms, file_path)
        proc.kill()
        return None
    except Exception as exc:
        logger.warning("Frame extraction error: %s", exc)
        return None


# Silence from ffmpeg for this long means it is stuck rather than slow: software
# decoding of 4K HEVC under load can take several seconds per sampled frame.
FRAME_STALL_TIMEOUT_S = 180


class FrameStreamStalled(RuntimeError):
    """ffmpeg stopped producing frames before the end of the file."""


async def extract_frames_batch(
    file_path: str,
    step_ms: int,
    duration_ms: int,
    size: int = 320,
    hardware: bool = False,
) -> AsyncGenerator[tuple[int, bytes | None], None]:
    """Yield (offset_ms, jpeg_bytes) for every step_ms interval via one ffmpeg process.

    Uses a single ffmpeg invocation with the fps filter rather than spawning a new
    process per frame. On Windows this eliminates ~200-500 ms of process-creation
    overhead per frame. While NudeNet runs in the thread pool between yields, the
    event loop continues draining ffmpeg's stdout pipe, so extraction and inference
    overlap naturally.

    Splits the MJPEG pipe stream on JPEG SOI (FF D8) / EOI (FF D9) markers.
    The generator's finally block kills the ffmpeg process if the caller breaks
    early (skip/pause/window exit).

    Yields None for offset_ms values where ffmpeg produced no frame (e.g. the video
    ended earlier than duration_ms indicated).

    Frames are scaled so their longest side is *size*, keeping aspect ratio. NudeNet
    pads each frame to a square and resizes it to the model's input size, so this
    should equal that size: smaller starves the model of detail, larger is wasted.

    With *hardware*, ffmpeg uses whatever hardware decoder the host offers
    (-hwaccel auto: VideoToolbox, VAAPI, NVDEC, D3D11...) and decodes in software
    where there is none. A file the hardware decoder cannot handle, i.e. one that
    yields no frames, is retried in software.

    Raises FrameStreamStalled if ffmpeg goes silent mid-file, so the scan fails
    visibly instead of being saved as complete with the rest of the film unscanned.
    """
    produced = False
    try:
        async with aclosing(_frame_stream(file_path, step_ms, duration_ms, size, hardware)) as stream:
            async for item in stream:
                produced = True
                yield item
    except FrameStreamStalled:
        if produced or not hardware:
            raise
    if hardware and not produced:
        logger.info("Hardware decoding gave no frames for %s; retrying in software", file_path)
        async with aclosing(_frame_stream(file_path, step_ms, duration_ms, size, False)) as stream:
            async for item in stream:
                yield item


async def extract_frames_window(
    file_path: str,
    start_ms: int,
    length_ms: int,
    step_ms: int,
    size: int = 320,
    hardware: bool = False,
) -> AsyncGenerator[tuple[int, bytes | None], None]:
    """Yield (offset_ms, jpeg_bytes) every step_ms across [start_ms, start_ms + length_ms).

    Like extract_frames_batch but for one short window: ffmpeg seeks to the window
    instead of decoding from the start, so re-sampling a flagged scene costs time
    proportional to the scene, not to the film (#133). Offsets are absolute positions in
    *file_path*. A hardware decoder that yields nothing is retried in software.
    """
    end_ms = start_ms + length_ms
    produced = False
    try:
        async with aclosing(_frame_stream(file_path, step_ms, end_ms, size, hardware, start_ms, length_ms)) as stream:
            async for item in stream:
                produced = True
                yield item
    except FrameStreamStalled:
        if produced or not hardware:
            raise
    if hardware and not produced:
        async with aclosing(_frame_stream(file_path, step_ms, end_ms, size, False, start_ms, length_ms)) as stream:
            async for item in stream:
                yield item


# Bound on draining a killed process's pipes; ffmpeg dies at once, so this only guards
# against a pipe that never reports EOF.
REAP_TIMEOUT_S = 10.0


async def reap_process(proc: asyncio.subprocess.Process) -> None:
    """Kill *proc* if it is still running and wait for it without hanging (#218).

    asyncio's wait() (CPython 3.12) returns only after every pipe has disconnected. A stdout
    pipe left unread is paused once its buffer fills and never sees EOF, so a bare wait()
    after kill() can block forever. communicate() reads the pipes to EOF, which lets them close.
    """
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(proc.communicate(), timeout=REAP_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("Process %s did not close its pipes after kill; leaving it to the event loop", proc.pid)


async def _frame_stream(
    file_path: str, step_ms: int, duration_ms: int, size: int, hardware: bool,
    start_ms: int = 0, length_ms: int | None = None,
) -> AsyncGenerator[tuple[int, bytes | None], None]:
    """One ffmpeg run of extract_frames_batch (or, with start_ms/length_ms, of one window)."""
    # Express step as a rational fps fraction to avoid float rounding (e.g. 1000/5000).
    fps_str = f"1000/{step_ms}"
    cmd = [
        _FFMPEG_BIN,
        "-loglevel", "error",
        *(["-hwaccel", "auto"] if hardware else []),
        *(["-ss", f"{start_ms / 1000:.3f}"] if start_ms else []),
        "-i", file_path,
        *(["-t", f"{length_ms / 1000:.3f}"] if length_ms is not None else []),
        "-vf", f"fps={fps_str},scale={size}:{size}:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "pipe:1",
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )

    buffer = bytearray()
    offset_ms = start_ms
    # SOI / EOI byte sequences that delimit each JPEG in the MJPEG stream.
    SOI = b"\xff\xd8"
    EOI = b"\xff\xd9"

    try:
        while True:
            try:
                chunk = await asyncio.wait_for(proc.stdout.read(131_072), timeout=FRAME_STALL_TIMEOUT_S)
            except asyncio.TimeoutError:
                raise FrameStreamStalled(
                    f"ffmpeg produced no frames for {FRAME_STALL_TIMEOUT_S:.0f}s at {offset_ms} ms of {file_path}"
                ) from None
            if not chunk:
                break
            buffer.extend(chunk)

            # Extract every complete JPEG frame that has arrived in the buffer.
            while True:
                soi = buffer.find(SOI)
                if soi == -1:
                    buffer.clear()
                    break
                eoi = buffer.find(EOI, soi + 2)
                if eoi == -1:
                    # Incomplete frame — keep from SOI, wait for more data.
                    if soi > 0:
                        del buffer[:soi]
                    break
                frame = bytes(buffer[soi : eoi + 2])
                del buffer[: eoi + 2]
                if offset_ms <= duration_ms:
                    yield offset_ms, frame
                    offset_ms += step_ms
    finally:
        # shield: closing the generator on a skip must not leave ffmpeg unreaped if the
        # closing task is itself cancelled.
        await asyncio.shield(reap_process(proc))


def locate_in_parts(parts: list[str], durations_ms: list[int], start_ms: int, end_ms: int) -> tuple[str, int, int]:
    """Map an absolute window of a multi-part title to (part file, part-local start, duration).

    Segment times run across all parts joined end to end (the scanner adds each part's
    offset). A window that spans a join is cut at the end of the part it starts in.
    Past the last part there is nothing to map to, so the first file and the absolute
    time are returned unchanged (what a single-file title would get).
    """
    offset = 0
    for part, duration in zip(parts, durations_ms):
        if start_ms < offset + duration:
            local_start = start_ms - offset
            return part, local_start, min(end_ms - offset, duration) - local_start
        offset += duration
    return parts[0], start_ms, end_ms - start_ms


# Part durations by (path, size, mtime): previews of one title would otherwise
# re-probe every part each time. Bounded by the number of multi-part files in use.
_part_duration_cache: dict[tuple[str, int, int], int] = {}


async def _part_duration_ms(path: str) -> int | None:
    try:
        st = await asyncio.to_thread(os.stat, path)
        key = (path, st.st_size, int(st.st_mtime))
    except OSError:
        return await get_duration_ms(path)
    if key not in _part_duration_cache:
        duration = await get_duration_ms(path)
        if not duration:
            return None
        _part_duration_cache[key] = duration
    return _part_duration_cache[key]


async def resolve_window(file_path: str, part_files: str | None, start_ms: int, end_ms: int) -> tuple[str, int, int]:
    """Return (file, local start, duration) to cut a segment's window from its title's media.

    *part_files* is the scan job's JSON list of parts. A title with one file (or none
    recorded) is returned as is, without probing. If a part's duration cannot be read
    the window falls back to the first file, as before part-awareness.
    """
    try:
        parts = json.loads(part_files) if part_files else []
    except ValueError:
        parts = []
    if len(parts) < 2:
        return file_path, start_ms, end_ms - start_ms
    durations: list[int] = []
    for part in parts:
        duration = await _part_duration_ms(part)
        if not duration:
            return file_path, start_ms, end_ms - start_ms
        durations.append(duration)
    return locate_in_parts(parts, durations, start_ms, end_ms)


async def _has_video_stream(path: Path) -> bool:
    """True if ffprobe finds a video stream in *path*."""
    proc = await asyncio.create_subprocess_exec(
        _FFPROBE_BIN, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_type",
        "-of", "csv=p=0", str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()
    return b"video" in stdout


async def get_duration_ms(file_path: str) -> int | None:
    """Return video duration in milliseconds using ffprobe."""
    ffprobe = _FFPROBE_BIN
    if not Path(ffprobe).exists() and not shutil.which(ffprobe):
        logger.error("ffprobe not found. Checked: %s", ffprobe)
        return None
    cmd = [
        ffprobe,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        file_path,
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
        duration_s = float(stdout.strip())
        return int(duration_s * 1000)
    except Exception:
        pass
    # Some muxers (WEB-DL MKVs) write no duration in the header (#225); the last video
    # packet's timestamp gives it. This may read the whole file, hence the long timeout.
    cmd = [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-read_intervals", "999999", "-show_entries", "packet=pts_time",
        "-of", "csv=p=0", file_path,
    ]
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=300)
        times = [float(t) for t in stdout.split() if t.strip(b",") and t != b"N/A"]
        return int(max(times) * 1000) if times else None
    except asyncio.TimeoutError:
        await reap_process(proc)
        return None
    except Exception:
        return None
