"""The audio read of `read_media`: a bounded range of a recording and its measurement (serve-media-moments D5, D7).

`read_audio` applies the local video read's checks (vault confinement, excluded paths, the original's custody and
the background restore of an evicted original), decodes at most the excerpt cap from the packet before the start,
trims at the sample, and measures the range with `audio_measure`. `decode_range` is the one range decode; the
excerpt fetch encodes its samples as FLAC. The frame release gate stays with the caller, as for the video read.
"""

from __future__ import annotations

import dataclasses
import math
import time
from fractions import Fraction
from pathlib import Path
from typing import BinaryIO

import numpy as np

from . import access, media_clock, media_open, mode, request_budget, reserved_paths
from .vault import VaultPathError, resolve_under_vault

# Settings, read like `video_frames_tool_cap` and the other media settings (`EVERMATTER_<NAME>`, else the machine's
# config key, else the default). The cap bounds one read's decode and one excerpt; the edge is the spectrogram's
# longest side in pixels. The window half of a hit's media move lives with the move, in `read_next_action`.
CAP_SECONDS_SETTING = "audio_read_cap_seconds"
DEFAULT_CAP_SECONDS = 60
SPECTROGRAM_EDGE_SETTING = "audio_spectrogram_max_side"
DEFAULT_SPECTROGRAM_EDGE = 1024
MAX_SPECTROGRAM_EDGE = 4096

LOSSY_NOTE = ("This codec is lossy. Lossy encoders often remove content near and above a cut-off frequency, so this "
              "measurement cannot settle what the recording held near its band edge.")
LOSSLESS_NOTE = ("This codec is lossless, but a lossless file can still hold audio that was lossy at an earlier "
                 "stage, so a missing band edge may come from that stage.")
UNKNOWN_LOSS_NOTE = ("The decoder does not say whether this codec is lossy, so this measurement cannot settle what "
                     "the recording held near its band edge.")
_TIMEOUT_REASON = "the audio could not be read before the request deadline; retry, or read a shorter range"


class AudioReadError(Exception):
    def __init__(self, code: str, reason: str) -> None:
        self.code = code
        self.reason = reason
        super().__init__(reason)


@dataclasses.dataclass(frozen=True)
class AudioTrack:
    """The first audio track of a file, as its decoder describes it."""

    codec: str  # the codec descriptor's name
    codec_long_name: str
    sample_rate: int
    channels: int
    lossy: bool | None  # None: the descriptor says neither, or both
    duration_sec: float | None


@dataclasses.dataclass(frozen=True)
class DecodedRange:
    track: AudioTrack
    start_sec: float  # the time of the first sample kept
    samples: np.ndarray  # float32, shape (channels, frames), full scale 1.0

    @property
    def end_sec(self) -> float:
        return self.start_sec + self.samples.shape[1] / self.track.sample_rate


@dataclasses.dataclass(frozen=True)
class AudioRead:
    path: str
    requested: tuple[float | None, float | None]
    decoded: DecodedRange
    cut_by_cap: bool
    bands: list
    band_bin_hz: float
    levels: object  # audio_measure.Levels
    spectrogram: object  # audio_measure.Spectrogram


def cap_seconds() -> int:
    return mode.int_setting(CAP_SECONDS_SETTING, DEFAULT_CAP_SECONDS)


def spectrogram_edge() -> int:
    # Bounded: the spectrogram's memory grows with the square of its side, so a mistyped value must not reach it.
    return min(mode.int_setting(SPECTROGRAM_EDGE_SETTING, DEFAULT_SPECTROGRAM_EDGE), MAX_SPECTROGRAM_EDGE)


def lossy_note(lossy: bool | None) -> str:
    return LOSSY_NOTE if lossy else LOSSLESS_NOTE if lossy is False else UNKNOWN_LOSS_NOTE


def check_range(start_sec: float | None, end_sec: float | None) -> tuple[float, float, bool]:
    """The range to decode: (start, end, whether the cap cut it). Refuses a range no file has with `BAD_RANGE`.

    A missing start reads from 0 and a missing end reads to the cap after the start. A longer range keeps its first
    cap of seconds. The end of the file cuts it later, as it decodes.
    """
    if problem := media_clock.range_problem(start_sec, end_sec):
        raise AudioReadError("BAD_RANGE", problem)
    start = 0.0 if start_sec is None else float(start_sec)
    cap = float(cap_seconds())
    end = start + cap if end_sec is None else float(end_sec)
    return start, min(end, start + cap), end > start + cap


def read_audio(vault_root: Path, path: str, *, start_sec: float | None = None,
               end_sec: float | None = None) -> AudioRead:
    """Read and measure a range of a vault recording's first audio track within the request's deadline.

    Raises AudioReadError with code in {INVALID_PATH, NOT_FOUND, NOT_A_FILE, NOT_AUDIO, NO_AUDIO_TRACK, BAD_RANGE,
    AUDIO_DEPS_MISSING, NO_DECODABLE_AUDIO, AUDIO_TIMEOUT}, a media store code, or the `MEDIA_RESTORING` answer.
    """
    from . import audio_measure, media_restore, media_store, originals
    from .extract import media_type_for
    from .governance import egress

    start, end, cut = check_range(start_sec, end_sec)
    deadline = request_budget.delivery_deadline()
    try:
        _target, rel_path = resolve_under_vault(vault_root, path)
    except VaultPathError as error:
        raise AudioReadError(error.code, error.reason) from error
    # An excluded path refuses as a missing one, before anything tells the two apart.
    if access.refuse_if_excluded(vault_root, rel_path) or egress.write_target_withheld(vault_root, rel_path):
        raise AudioReadError("NOT_FOUND", f"path does not exist: {rel_path}")
    try:
        abs_path, rel_path = originals.resolve_original_path(vault_root, rel_path)
    except VaultPathError as error:
        raise AudioReadError(error.code, error.reason) from error
    kind = media_type_for(abs_path)  # the closed extraction kinds of `media_types`; these two can hold audio
    if kind != "audio" and kind != "video":
        raise AudioReadError("NOT_AUDIO", f"not an audio or video file: {rel_path}")
    try:
        # An evicted original is restored on a background thread, never inside this request (D1).
        with media_store.open_original(vault_root, rel_path, read=True, deadline=deadline,
                                       restore=media_store.RESTORE_BACKGROUND) as source:
            decoded = decode_range(source.stream, start, end, deadline=deadline, path=rel_path)
    except media_restore.MediaRestoring as restoring:
        raise media_restore.retry_answer(restoring, what="recording", arguments={
            "media": "audio", "path": rel_path, "start_sec": start_sec, "end_sec": end_sec}) from None
    except media_store.MediaStoreError as error:
        raise AudioReadError(error.code, error.reason) from error
    except reserved_paths.ReservedPathLeafError as error:
        # The hash under the deadline refuses as I/O; past the deadline that is the request's time.
        if error.code == "IO_REFUSED" and time.monotonic() >= deadline:
            raise AudioReadError("AUDIO_TIMEOUT", _TIMEOUT_REASON) from None
        raise AudioReadError("NOT_FOUND", f"path does not exist: {rel_path}") from None
    samples, rate = decoded.samples, decoded.track.sample_rate
    try:
        bands, bin_hz = audio_measure.bands(samples, rate)
        _check_deadline(deadline)
        image = audio_measure.spectrogram(samples, rate, decoded.start_sec, longest_edge=spectrogram_edge())
    except ImportError as error:
        raise AudioReadError("AUDIO_DEPS_MISSING", _missing(error, "draw the spectrogram")) from error
    _check_deadline(deadline)
    return AudioRead(path=rel_path, requested=(start_sec, end_sec), decoded=decoded, cut_by_cap=cut, bands=bands,
                     band_bin_hz=bin_hz, levels=audio_measure.levels(samples), spectrogram=image)


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise AudioReadError("AUDIO_TIMEOUT", _TIMEOUT_REASON)


def _missing(error: ImportError, purpose: str) -> str:
    package = getattr(error, "name", None) or str(error)
    return f"the {package} package is not installed, so the server cannot {purpose}; install the media extra"


# Decoded samples are float32 per channel: the time cap alone leaves memory to the channel count and sample rate.
_DECODE_MAX_BYTES = 512 * 1024 * 1024


def _require_decode_room(track, start_sec: float, end_sec: float) -> None:
    """Refuse a range whose decoded samples would not fit in memory, naming the longest range that would."""
    per_second = (track.channels or 1) * (track.sample_rate or 0) * 4
    if per_second and per_second * (end_sec - start_sec) > _DECODE_MAX_BYTES:
        fits = _DECODE_MAX_BYTES // per_second
        raise AudioReadError("BAD_RANGE", f"this recording has {track.channels} channels at {track.sample_rate} Hz; "
                                          f"read at most {fits} s of it at once")


def decode_range(source: BinaryIO, start_sec: float, end_sec: float, *, deadline: float | None = None,
                 path: str = "") -> DecodedRange:
    """The first audio track's samples from `start_sec` to `end_sec`, cut at the track's end, trimmed at the sample.

    It seeks to the packet at or before `start_sec`, decodes forward and drops the samples before it, so the range
    starts within one sample of `start_sec` wherever the container's timestamps are exact. Times are seconds on the
    file's clock (`media_clock`), which the video read, a player and a transcript share. Raises AudioReadError:
    NO_AUDIO_TRACK, BAD_RANGE for a start at or past the end, AUDIO_DEPS_MISSING, NO_DECODABLE_AUDIO, or
    AUDIO_TIMEOUT at `deadline`.
    """
    try:
        import av  # noqa: F401 - says what is missing before the reader opens
    except ImportError as error:
        raise AudioReadError("AUDIO_DEPS_MISSING", _missing(error, "decode audio")) from error
    source.seek(0)
    try:
        with media_open.open_media(source) as container:
            if not container.streams.audio:
                raise AudioReadError("NO_AUDIO_TRACK", f"{path or 'the file'} has no audio track")
            stream = container.streams.audio[0]
            origin = media_clock.origin(container, stream)
            track = _track(container, stream, origin)
            _require_decode_room(track, start_sec, end_sec)
            if track.duration_sec is not None and start_sec >= track.duration_sec:
                raise AudioReadError(
                    "BAD_RANGE", f"start_sec {start_sec:g} is at or past the end of the recording "
                                 f"({track.duration_sec:.3f}s)")
            decoded = _decode(container, stream, track, origin, start_sec, end_sec, deadline, seek=start_sec > 0)
            if decoded is None:
                # The seek landed after the start (a coarse or missing index): decode again from the file's start.
                decoded = _decode(container, stream, track, origin, start_sec, end_sec, deadline, seek=False)
    except AudioReadError:
        raise
    except Exception as error:  # noqa: BLE001 — a corrupt or unreadable container
        raise AudioReadError("NO_DECODABLE_AUDIO", f"decode failed for {path or 'the file'}: {error}") from error
    if decoded is None or decoded.samples.shape[1] == 0:
        raise AudioReadError("BAD_RANGE", f"start_sec {start_sec:g} is at or past the end of the recording")
    return decoded


# FLAC encodes 32-bit input at 24 bits; float32 decoded samples carry 24 bits of precision, so none is lost.
_FLAC_FULL_SCALE = 2**31
_FLAC_FRAME_SAMPLES = 4096
# The FLAC format's own channel limit: an excerpt of a recording with more channels cannot be encoded.
FLAC_MAX_CHANNELS = 8


def encode_flac(decoded: DecodedRange, *, deadline: float | None = None) -> bytes:
    """The decoded range as a FLAC file of the same rate and channels (serve-media-moments D6).

    FLAC is lossless, so an excerpt of a lossy recording adds no second loss. Raises AudioReadError:
    AUDIO_DEPS_MISSING, EXCERPT_ENCODE_FAILED, or AUDIO_TIMEOUT at `deadline`.
    """
    import io

    try:
        import av
    except ImportError as error:
        raise AudioReadError("AUDIO_DEPS_MISSING", _missing(error, "encode the excerpt")) from error
    samples, rate = decoded.samples, decoded.track.sample_rate
    channels = samples.shape[0]
    # FFmpeg's layout names: the two named ones, else an unordered count, which FLAC accepts up to 8 channels.
    layout = "mono" if channels == 1 else "stereo" if channels == 2 else f"{channels}c"
    whole = np.round(np.clip(samples, -1.0, 1.0 - 2.0**-23) * _FLAC_FULL_SCALE).astype(np.int32)
    sink = io.BytesIO()
    try:
        with av.open(sink, "w", format="flac") as container:
            stream = container.add_stream("flac", rate=rate, layout=layout)
            stream.codec_context.format = "s32"
            for at in range(0, whole.shape[1], _FLAC_FRAME_SAMPLES):
                _check_deadline(deadline)
                packed = np.ascontiguousarray(whole[:, at:at + _FLAC_FRAME_SAMPLES].T.reshape(1, -1))
                frame = av.AudioFrame.from_ndarray(packed, format="s32", layout=layout)
                frame.sample_rate, frame.pts = rate, at
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode(None):
                container.mux(packet)
    except AudioReadError:
        raise
    except Exception as error:  # noqa: BLE001 — the encoder refused this rate or channel count
        raise AudioReadError("EXCERPT_ENCODE_FAILED", f"the excerpt could not be encoded as FLAC: {error}") from error
    return sink.getvalue()


def _track(container, stream, origin: int) -> AudioTrack:
    context = stream.codec_context
    codec = context.codec
    # The descriptor marks a codec lossy, lossless, or both when it can be either (WavPack, DTS).
    lossy = True if codec.lossy and not codec.lossless else False if codec.lossless and not codec.lossy else None
    duration = media_clock.end_sec(container, stream, origin)
    return AudioTrack(codec=codec.canonical_name or codec.name, codec_long_name=codec.long_name or "",
                      sample_rate=int(context.sample_rate), channels=int(context.layout.nb_channels), lossy=lossy,
                      duration_sec=duration)


def _decode(container, stream, track: AudioTrack, origin: int, start_sec: float, end_sec: float,
            deadline: float | None, *, seek: bool) -> DecodedRange | None:
    """The decoded range, or None when the first frame after a seek already starts after `start_sec`."""
    time_base = Fraction(stream.time_base) if stream.time_base else None
    if seek and time_base is not None:
        container.seek(origin + math.floor(Fraction(repr(float(start_sec))) / time_base), stream=stream,
                       backward=True)
    else:
        container.seek(origin, stream=stream, backward=True)
    rate = track.sample_rate
    chunks: list[np.ndarray] = []
    first: float | None = None
    first_rate = rate
    # Read from the start, a first frame without a timestamp begins where the track starts on the file's clock.
    clock: float | None = None if seek else (
        float((stream.start_time - origin) * time_base) if stream.start_time is not None and time_base else 0.0)
    seen = False
    for frame in container.decode(stream):
        if deadline is not None and time.monotonic() >= deadline:
            raise AudioReadError("AUDIO_TIMEOUT", _TIMEOUT_REASON)
        rate = frame.sample_rate or rate
        if frame.pts is not None and time_base is not None:
            begins = float((frame.pts - origin) * time_base)
        elif clock is not None:
            begins = clock  # a frame without a timestamp follows the one before it
        else:
            return None  # no timestamp to place the frame after a seek
        samples = _planar(frame)
        clock = begins + samples.shape[1] / rate
        if seek and not seen and begins > start_sec + 0.5 / rate:
            return None
        seen = True
        if clock <= start_sec:
            continue
        if begins >= end_sec:
            break
        low = max(0, round((start_sec - begins) * rate))
        high = min(samples.shape[1], round((end_sec - begins) * rate))
        if high <= low:
            continue
        if chunks and (samples.shape[0] != chunks[0].shape[0] or rate != first_rate):
            break  # the track changed its channel count or rate: the range ends where it did
        if first is None:
            first, first_rate = begins + low / rate, rate
        chunks.append(samples[:, low:high])
    if first is None:
        return DecodedRange(track, start_sec, np.zeros((track.channels, 0), dtype=np.float32))
    return DecodedRange(dataclasses.replace(track, sample_rate=first_rate, channels=chunks[0].shape[0]), first,
                        np.concatenate(chunks, axis=1))


def _planar(frame) -> np.ndarray:
    """A decoded frame's samples as float32, shape (channels, samples), full scale 1.0.

    The sample format is one of FFmpeg's closed set: planar or packed, unsigned 8-bit or signed 16-, 32- or 64-bit
    integers, or 32- or 64-bit floats.
    """
    data = frame.to_ndarray()
    channels = frame.layout.nb_channels
    if not frame.format.is_planar:
        data = data.reshape(-1, channels).T
    if data.dtype == np.uint8:
        return (data.astype(np.float32) - 128.0) / 128.0
    if np.issubdtype(data.dtype, np.integer):
        return (data / float(2 ** (8 * data.dtype.itemsize - 1))).astype(np.float32)
    return data.astype(np.float32, copy=False)
