"""On-demand video keyframe retrieval — backend for the `get_video_frames` MCP tool.

Composes the decode primitives that already live in `embeddings` (PyAV seek
decode, perceptual-hash near-dup suppression) into a bounded, vault-confined,
soft-failing sampler that returns JPEG bytes + timestamps. Pure decode and
transcode — no model runs here. The frames come back INLINE in the tool result
so the client never needs an HTTP fetch (openspec capability: video-frames).
"""

from __future__ import annotations

import dataclasses
import io
import time
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

import numpy as np

from . import access, embeddings, frame_decode, media_clock, mode, request_budget, reserved_paths
from .extract import media_type_for
from .vault import VaultPathError, resolve_under_vault

DEFAULT_TOOL_FRAMES = 8
# Settings, read like image view's (`EVERMATTER_<NAME>`, else the machine's config key, else the
# default): the frames one call may return, and the long side a frame gets when the call names
# none ("original" keeps the video's own size). What a model can take changes with the model.
FRAMES_CAP_SETTING = "video_frames_tool_cap"
DEFAULT_FRAMES_CAP = 16
MAX_SIDE_SETTING = "video_frames_max_side"
DEFAULT_MAX_SIDE = 768
# The Cloud frames worker sizes its allocation ceiling and memory admission from this edge, so
# Cloud frames keep it whatever the call asks and report it as the effective side.
CLOUD_MAX_SIDE = 768
CANDIDATE_MULTIPLIER = 2  # sample 2x the requested frames so dedup has headroom
FRAME_JPEG_QUALITY = 80


class VideoFramesError(Exception):
    def __init__(self, code: str, reason: str, *, sound_starts_sec: float = 0.0) -> None:
        self.code = code
        self.reason = reason
        self.sound_starts_sec = sound_starts_sec
        super().__init__(reason)


@dataclasses.dataclass(frozen=True)
class Frame:
    timestamp_sec: float
    jpeg: bytes


@dataclasses.dataclass(frozen=True)
class FramesResult:
    path: str  # resolved vault-relative posix path
    duration_sec: float | None
    frames: list[Frame]
    candidates: int  # sampled before dedup/cap
    dedup_dropped: int
    max_frames_effective: int
    max_side_effective: int | None  # None: the video's own size
    # Timestamps of frames left out because the call reached its byte limit.
    not_shown: tuple[float, ...] = ()
    # Why a window read ended before its last sample: "time" (the request deadline) or "decode_cap" (the
    # forward-decode cap). `read_until_sec` is how far it read: a window that starts there shows the rest.
    not_shown_reason: str | None = None
    read_until_sec: float | None = None
    # The time an exact read asked for; its one frame's `timestamp_sec` is that frame's own time.
    requested_sec: float | None = None
    # How long after the file's start its sound starts, in a local window read.
    sound_starts_sec: float = 0.0
    # Set when a local window holds no picture for its first sample: the time of its first picture.
    first_picture_late_sec: float | None = None


def _tool_frames_cap() -> int:
    return mode.int_setting(FRAMES_CAP_SETTING, DEFAULT_FRAMES_CAP)


def resolve_side(max_side: int | str | None) -> int | None:
    """The frame long side in pixels, or None for the video's own size."""
    from . import image_view

    try:
        return image_view.resolve_side(max_side, setting=MAX_SIDE_SETTING, default=DEFAULT_MAX_SIDE)
    except image_view.ImageViewError as error:
        raise VideoFramesError(error.code, error.reason) from error


def _encode_jpeg(img, max_side: int | None, *, inline_bytes: int | None = None) -> bytes:
    """JPEG encode of a PIL image, its longest side at most `max_side` (None keeps its size)."""
    try:
        from PIL import Image  # noqa: F401 — decoded frames are PIL images
    except ImportError as e:
        raise embeddings.ClipUnavailable(f"Pillow not installed: {e}") from e
    out = img.convert("RGB")
    if max_side is not None:
        out.thumbnail((max_side, max_side))

    def encode(image) -> bytes:
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=FRAME_JPEG_QUALITY)
        return buf.getvalue()

    if inline_bytes is None:
        return encode(out)
    from .image_view import fit_jpeg

    return fit_jpeg(out, inline_bytes, encode)[0]


def get_frames(
    vault_root: Path, path: str, *, max_frames: int | None = None,
    start_sec: float | None = None, end_sec: float | None = None,
    max_side: int | str | None = None, at_sec: float | None = None,
) -> FramesResult:
    """A window read of sampled frames, or with `at_sec` the one frame on screen at that time.

    `max_frames` None means the default frame count, so an explicit count can be told apart from it.
    """
    from . import cloud_cell

    _check_arguments(max_frames, start_sec, end_sec, at_sec)
    side = resolve_side(max_side)  # refused alike on Cloud, which then keeps its own edge
    frames = DEFAULT_TOOL_FRAMES if max_frames is None else max_frames
    if cloud_cell.cloud_mode_enabled():
        if at_sec is not None:
            raise VideoFramesError(
                "EXACT_FRAME_UNAVAILABLE",
                "this cell reads frames across a window, not at one time; read a short window around it instead: "
                + _call(path, start_sec=max(0.0, at_sec - 1.0), end_sec=at_sec + 1.0),
            )
        from .video_frames_worker import get_frames as cloud_frames

        return _within_call_bytes(cloud_frames(vault_root, path, max_frames=frames,
                                               start_sec=start_sec, end_sec=end_sec))
    return _within_call_bytes(_get_frames_local(vault_root, path, max_frames=max_frames,
                                                start_sec=start_sec, end_sec=end_sec, max_side=side,
                                                at_sec=at_sec))


def _check_arguments(max_frames: int | None, start_sec: float | None, end_sec: float | None,
                     at_sec: float | None) -> None:
    """Refuse a time and window that no read can answer, before anything is opened."""
    if at_sec is None:
        if problem := media_clock.range_problem(start_sec, end_sec):
            raise VideoFramesError("BAD_RANGE", problem)
        return
    conflicts = [name for name, value in (("start_sec", start_sec), ("end_sec", end_sec)) if value is not None]
    if max_frames is not None and max_frames > 1:
        conflicts.append(f"max_frames={max_frames}")
    if conflicts:
        raise VideoFramesError(
            "BAD_RANGE",
            f"at_sec reads the one frame on screen at a time and cannot be combined with {', '.join(conflicts)}; "
            "send at_sec alone, or a window (start_sec, end_sec) without it",
        )
    if problem := media_clock.range_problem(None, None, at_sec=at_sec):
        raise VideoFramesError("BAD_RANGE", problem)


def _call(path: str, **arguments) -> str:
    from . import capabilities

    shown = {"media": "video", "path": path, **{key: value for key, value in arguments.items() if value is not None}}
    # Spelled for the surface serving this call: a public surface lists no `read_media` tool.
    return capabilities.active_call_text("read_media", shown)


def _deadline() -> float:
    """The request's deadline less its delivery reserve, as the Cloud frame worker and image view compute it."""
    return request_budget.delivery_deadline()


def _get_frames_local(
    vault_root: Path,
    path: str,
    *,
    max_frames: int | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
    max_side: int | None = DEFAULT_MAX_SIDE,
    at_sec: float | None = None,
) -> FramesResult:
    """Open a vault video's original and read its frames within the request's deadline.

    Raises VideoFramesError with code in {INVALID_PATH, NOT_FOUND, NOT_A_FILE, NOT_A_VIDEO, VIDEO_DEPS_MISSING,
    NO_DECODABLE_FRAMES, NO_FRAME_IN_WINDOW, BAD_RANGE, FRAME_DECODE_CAP, VIDEO_TIMEOUT}, a media store code, or
    the `MEDIA_RESTORING` answer.
    """
    _check_arguments(max_frames, start_sec, end_sec, at_sec)
    from . import media_store, originals
    from .governance import egress

    deadline = _deadline()
    try:
        _target, rel_path = resolve_under_vault(vault_root, path)
    except VaultPathError as e:
        raise VideoFramesError(e.code, e.reason) from e
    # `excluded` paths (_access.yaml) refuse identically to a missing path —
    # checked before any other differentiation (e.g. NOT_A_VIDEO) so the
    # refusal never leaks that the excluded path exists.
    if access.refuse_if_excluded(vault_root, rel_path) or egress.write_target_withheld(vault_root, rel_path):
        raise VideoFramesError("NOT_FOUND", f"path does not exist: {rel_path}")
    try:
        abs_path, rel_path = originals.resolve_original_path(vault_root, rel_path)
    except VaultPathError as error:
        raise VideoFramesError(error.code, error.reason) from error
    if media_type_for(abs_path) != "video":
        raise VideoFramesError("NOT_A_VIDEO", f"not a video file: {rel_path}")
    from . import media_restore

    try:
        # An evicted original is restored on a background thread, never inside this request (D1). The deadline
        # bounds the hash of a cached original whose recorded identity no longer matches.
        with media_store.open_original(vault_root, rel_path, read=True, deadline=deadline,
                                       restore=media_store.RESTORE_BACKGROUND) as source:
            if at_sec is not None:
                return exact_stream(source.stream, rel_path, at_sec, max_side=max_side, deadline=deadline)
            return sample_stream(source.stream, rel_path, max_frames=max_frames, start_sec=start_sec,
                                 end_sec=end_sec, max_side=max_side, deadline=deadline)
    except media_restore.MediaRestoring as restoring:
        raise _restoring_answer(restoring, rel_path, max_frames=max_frames, start_sec=start_sec,
                                end_sec=end_sec, at_sec=at_sec) from None
    except media_store.MediaStoreError as error:
        raise VideoFramesError(error.code, error.reason) from error
    except reserved_paths.ReservedPathLeafError as error:
        # The hash under the deadline refuses as I/O; past the deadline that is the request's time, not a
        # missing file.
        if error.code == "IO_REFUSED" and time.monotonic() >= deadline:
            raise VideoFramesError("VIDEO_TIMEOUT", _TIMEOUT_REASON) from None
        raise VideoFramesError(
            "NOT_FOUND", f"path does not exist: {rel_path}"
        ) from None


_TIMEOUT_REASON = ("the video could not be read before the request deadline; retry, or read a shorter window")


def _restoring_answer(restoring, rel_path: str, *, max_frames: int | None, start_sec: float | None,
                      end_sec: float | None, at_sec: float | None = None):
    """`MEDIA_RESTORING` as the reader gets it: the outcome, when to retry, and the exact call to repeat."""
    from . import media_restore

    arguments = {"media": "video", "path": rel_path, "max_frames": max_frames, "start_sec": start_sec,
                 "end_sec": end_sec, "at_sec": at_sec}
    return media_restore.retry_answer(restoring, what="video", arguments=arguments)


@contextmanager
def _decoding(rel_path: str):
    """Map a decode failure to the read's codes: missing media libraries, or an unreadable file."""
    try:
        yield
    except (VideoFramesError, frame_decode.DecodeStopped):
        raise
    except (ImportError, embeddings.ClipUnavailable) as error:
        raise VideoFramesError("VIDEO_DEPS_MISSING", f"{error} — install the media extra to decode video") from error
    except Exception as error:  # noqa: BLE001 — a corrupt or unreadable container
        raise VideoFramesError("NO_DECODABLE_FRAMES", f"decode failed for {rel_path}: {error}") from error


def exact_stream(source: BinaryIO, rel_path: str, at_sec: float, *, max_side: int | None = DEFAULT_MAX_SIDE,
                 deadline: float | None = None) -> FramesResult:
    """The one frame on screen at `at_sec`, labelled with its own presented time (D2)."""
    with _decoding(rel_path):
        with frame_decode.open_timeline(source, deadline=deadline) as timeline:
            if timeline is None:
                raise VideoFramesError("NO_DECODABLE_FRAMES", f"no video stream in {rel_path}")
            duration = timeline.duration_sec
            if duration is not None and duration > 0 and at_sec >= duration:
                raise VideoFramesError(
                    "BAD_RANGE", f"at_sec {at_sec:g} is at or past the end of the video ({duration:.3f}s)")
            try:
                found = frame_decode.frame_at(timeline, at_sec)
            except frame_decode.DecodeStopped as stop:
                raise _exact_stopped(stop, at_sec) from None
            if found is None:
                raise VideoFramesError("NO_DECODABLE_FRAMES", f"no decodable video frames in {rel_path}")
            image = found.frame.to_image()
    jpeg = _encode(image, max_side)
    return FramesResult(
        path=rel_path,
        duration_sec=round(duration, 3) if duration is not None and duration > 0 else None,
        frames=[Frame(timestamp_sec=round(found.time_sec, 3), jpeg=jpeg)],
        candidates=1,
        dedup_dropped=0,
        max_frames_effective=1,
        max_side_effective=max_side,
        requested_sec=at_sec,
    )


def _exact_stopped(stop: frame_decode.DecodeStopped, at_sec: float) -> VideoFramesError:
    reached = ("no frame" if stop.last_sec is None
               else f"the last frame it decoded is at {stop.last_sec:.3f}s")
    if stop.reason == frame_decode.STOPPED_BY_CAP:
        return VideoFramesError(
            "FRAME_DECODE_CAP",
            f"the forward-decode cap was reached before {at_sec:g}s: this video has no keyframe close enough "
            f"before that time, and {reached}. Read a window that ends there to see the frames before it.",
        )
    return VideoFramesError("VIDEO_TIMEOUT", f"the frame at {at_sec:g}s was not reached before the request "
                                             f"deadline; {reached}. Retry the read.")


def _encode(image, max_side: int | None, **limits) -> bytes:
    try:
        return _encode_jpeg(image, max_side, **limits)
    except embeddings.ClipUnavailable as e:
        raise VideoFramesError(
            "VIDEO_DEPS_MISSING", f"{e} — install the media extra to encode frames"
        ) from e


def sample_stream(
    source: BinaryIO, rel_path: str, *, max_frames: int | None = None,
    start_sec: float | None = None, end_sec: float | None = None,
    resize_candidates: bool = False, max_side: int | None = DEFAULT_MAX_SIDE,
    inline_bytes: int | None = None, deadline: float | None = None,
) -> FramesResult:
    """Sample one retained seekable stream; the caller owns custody and disclosure.

    Every frame carries its own presented time and lies inside the window (D3). A read without a window reads
    0 to a known duration; with an unknown duration it keeps the first frames in order. `resize_candidates`
    shrinks each candidate to `max_side` as it decodes, so it needs a size. With a `deadline`, a read that
    reaches it returns the frames it has, with `not_shown_reason` "time"; without one (the Cloud worker, whose
    parent owns the deadline and returns no partial result), it never stops early for time.
    """
    _check_arguments(max_frames, start_sec, end_sec, None)
    frames_asked = DEFAULT_TOOL_FRAMES if max_frames is None else max_frames
    effective = max(1, min(frames_asked, _tool_frames_cap()))
    windowed = start_sec is not None or end_sec is not None

    def convert(frame) -> tuple[object, int | None]:
        image = frame.to_image()
        if not resize_candidates:
            return image, None
        # The hash is taken before the shrink, as `_retain_video_candidate` keeps it.
        hashes: list[int | None] = []
        return embeddings._retain_video_candidate(image, max_side, hashes), hashes[0]

    with _decoding(rel_path):
        with frame_decode.open_timeline(source, deadline=deadline) as timeline:
            if timeline is None:
                raise VideoFramesError("NO_DECODABLE_FRAMES", f"no decodable video frames in {rel_path}")
            sound_starts = round(timeline.sound_starts_sec(), 3)
            first_sample = None
            duration = timeline.duration_sec
            if duration is not None and duration > 0:
                lo = start_sec if start_sec is not None else 0.0
                if lo >= duration:
                    raise VideoFramesError(
                        "BAD_RANGE",
                        f"start_sec {lo:g} is past the end of the video ({duration:.1f}s)",
                    )
                hi = min(end_sec, duration) if end_sec is not None else duration
                n = CANDIDATE_MULTIPLIER * effective
                times = [lo + (hi - lo) * (k + 0.5) / n for k in range(n)]
                first_sample = times[0]
                read = frame_decode.window_frames(timeline, lo, hi, times, convert=convert)
            elif windowed:
                raise VideoFramesError(
                    "NO_DECODABLE_FRAMES",
                    f"duration of {rel_path} is unknown; windowed sampling is "
                    "unavailable — read one moment with at_sec, or the start of the video without start_sec/end_sec",
                    sound_starts_sec=sound_starts,
                )
            else:
                duration = None
                read = frame_decode.first_frames(timeline, _first_frames_count(), convert=convert)
    candidates = [(seconds, image) for seconds, (image, _hash) in read.taken]
    if not candidates:
        if read.stopped is not None:
            raise _window_stopped(read, rel_path, sound_starts)
        if duration is not None and windowed:
            raise VideoFramesError(
                "NO_FRAME_IN_WINDOW",
                f"this read of {rel_path} found no picture that starts inside the window. "
                f"See what was on screen at its start with {_call(rel_path, at_sec=start_sec or 0.0)}.",
                sound_starts_sec=sound_starts,
            )
        raise VideoFramesError(
            "NO_DECODABLE_FRAMES", f"no decodable video frames in {rel_path}"
        )
    hashes = [value for _seconds, (_image, value) in read.taken] if resize_candidates else None
    kept = (embeddings._dedup_keyframes(candidates, hashes=hashes) if hashes is not None
            else embeddings._dedup_keyframes(candidates))
    dropped = len(candidates) - len(kept)
    if len(kept) > effective:  # uniform subsample preserving time order
        idx = sorted(set(np.linspace(0, len(kept) - 1, effective).round().astype(int).tolist()))
        kept = [kept[i] for i in idx]
    encode_limits = {} if inline_bytes is None else {"inline_bytes": inline_bytes}
    frames: list[Frame] = []
    stopped, last = read.stopped, read.last_sec
    for ts, img in kept:
        # Encoding spends request time too: past the deadline, return the frames already encoded.
        if frames and deadline is not None and time.monotonic() >= deadline:
            stopped, last = frame_decode.STOPPED_BY_TIME, frames[-1].timestamp_sec
            break
        frames.append(Frame(timestamp_sec=round(float(ts), 3), jpeg=_encode(img, max_side, **encode_limits)))
    return FramesResult(
        path=rel_path,
        duration_sec=round(duration, 3) if duration is not None else None,
        frames=frames,
        candidates=len(candidates),
        dedup_dropped=dropped,
        max_frames_effective=effective,
        max_side_effective=max_side,
        not_shown_reason=stopped,
        read_until_sec=None if last is None else round(last, 3),
        sound_starts_sec=sound_starts,
        first_picture_late_sec=(
            frames[0].timestamp_sec if windowed and first_sample is not None and candidates[0][0] > first_sample else None),
    )


def _first_frames_count() -> int:
    """The unknown-duration read's frame count: the same fallback as `embeddings._sample_video_keyframes`."""
    return embeddings.fallback_frame_count(embeddings._max_video_keyframes())


def _window_stopped(read: frame_decode.WindowRead, rel_path: str, sound_starts: float) -> VideoFramesError:
    reached = ("before any frame" if read.last_sec is None
               else f"after decoding up to {read.last_sec:.3f}s, before the first frame inside the window")
    if read.stopped == frame_decode.STOPPED_BY_CAP:
        return VideoFramesError(
            "FRAME_DECODE_CAP",
            f"the forward-decode cap stopped the read of {rel_path} {reached}: this video has no keyframe close "
            "enough before the window. Read a window that starts later.",
            sound_starts_sec=sound_starts,
        )
    return VideoFramesError("VIDEO_TIMEOUT", f"the read of {rel_path} reached the request deadline {reached}; "
                                             "retry, or read a shorter window")


def _within_call_bytes(result: FramesResult) -> FramesResult:
    """`result` cut to the frames that fit image view's inline and per-call byte limits.

    Applied once, in the process that answers the call, after the local or Cloud read. Frames keep
    time order; once one does not fit, it and every later frame are listed in `not_shown`, so the
    shown frames are the start of the sample and a later window can ask for the rest. When not
    even the first frame fits, the call is refused with the size to lower, never answered empty.
    """
    from . import image_view

    bounds = image_view.limits()
    inline, budget = bounds.inline_bytes, bounds.call_bytes
    used = 0
    for index, frame in enumerate(result.frames):
        size = image_view.wire_bytes(frame.jpeg)
        if size > inline or used + size > budget:
            if index == 0:
                raise VideoFramesError(
                    "FRAME_TOO_LARGE",
                    "one frame at this size is larger than a call can carry; ask for a smaller max_side, "
                    "or raise the image_view_max_call_bytes setting",
                    sound_starts_sec=result.sound_starts_sec,
                )
            return dataclasses.replace(result, frames=list(result.frames[:index]),
                                       not_shown=tuple(left.timestamp_sec for left in result.frames[index:]))
        used += size
    return result
