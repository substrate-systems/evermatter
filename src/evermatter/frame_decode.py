"""Frame decoding at exact times for the media read (openspec change serve-media-moments, D2 and D3).

Only `video_frames` calls this module. Scene detection and face scan keep `embeddings._decode_frames_at`, which
labels nothing and takes the first frame after each seek; their behaviour must not move with this one.

Times are seconds on the file's clock (`media_clock`), which a player and a transcript use: from the container's
start time, so a file whose timestamps begin at 10 s shows its first frame at 0, and a video that starts 2 s after
the file's audio shows its first frame at 2 s. A frame whose timestamp lies before the file's start, or that carries
no timestamp, is never presented, so it is never returned.

Each read counts the frames it decodes forward from the last keyframe. The forward-decode cap bounds that count,
so an encode that places keyframes only at scene cuts cannot make one read decode for minutes.
"""

from __future__ import annotations

import dataclasses
import math
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from fractions import Fraction
from typing import BinaryIO

from . import media_clock, media_open, mode

# Settings, read like the other media settings (`EVERMATTER_<NAME>`, else the machine's config key, else the
# default). The cap is a frame count chosen from the synthetic probe's 1080p H.264 scene-cut-only cell
# (`scripts/video_frame_probe.py`): it keeps one read's forward decode within the 5-second exact-frame target
# (design D4) there, and still reaches a frame 60 seconds past its keyframe at 25 frames per second.
DECODE_CAP_SETTING = "video_frames_decode_cap"
DEFAULT_DECODE_CAP = 1500
# At or above this spacing between sample times, a window read takes the keyframe at or before each sample (one
# decoded frame each); below it, it decodes forward.
SNAP_SECONDS_SETTING = "video_frames_snap_seconds"
DEFAULT_SNAP_SECONDS = 10

STOPPED_BY_TIME = "time"
STOPPED_BY_CAP = "decode_cap"


class DecodeStopped(Exception):  # noqa: N818 - a stop, not a failure of the file
    """Decoding stopped before its target: the request deadline or the forward-decode cap.

    `last_sec` is the last presented time decoded, or None when no frame was decoded.
    """

    def __init__(self, reason: str, last_sec: float | None) -> None:
        self.reason = reason
        self.last_sec = last_sec
        super().__init__(reason)


@dataclasses.dataclass
class Stats:
    """What a read cost: frames decoded, seeks made and their wall time, and frames converted to images."""

    decoded: int = 0
    seeks: int = 0
    seek_seconds: float = 0.0
    converted: int = 0


@dataclasses.dataclass(frozen=True)
class Decoded:
    time_sec: float
    frame: object  # an unconverted av.VideoFrame


@dataclasses.dataclass(frozen=True)
class WindowRead:
    taken: list[tuple[float, object]]  # (presented time, converted image), in time order
    stopped: str | None = None  # STOPPED_BY_TIME or STOPPED_BY_CAP, when the read ended early
    last_sec: float | None = None  # the last presented time decoded, when the read ended early


def decode_cap() -> int:
    return mode.int_setting(DECODE_CAP_SETTING, DEFAULT_DECODE_CAP)


def snap_seconds() -> int:
    return mode.int_setting(SNAP_SECONDS_SETTING, DEFAULT_SNAP_SECONDS)


class Timeline:
    """The first video stream of an open container, read on the file's clock."""

    def __init__(self, container, stream, *, cap: int, deadline: float | None, stats: Stats) -> None:
        self.container = container
        self.stream = stream
        self.time_base = Fraction(stream.time_base)
        self.origin = media_clock.origin(container, stream)
        self.duration_sec = media_clock.end_sec(container, stream, self.origin)
        self.cap = cap
        self.deadline = deadline
        self.stats = stats
        self.last_sec: float | None = None
        self._since_key = 0

    def seconds(self, pts: int) -> float:
        return float((pts - self.origin) * self.time_base)

    def sound_starts_sec(self) -> float:
        """How long after the file's start its first sound track starts, or 0 when the file does not say."""
        sound = next(iter(self.container.streams.audio), None)
        if sound is None or sound.start_time is None or not sound.time_base:
            return 0.0
        return max(0.0, float(sound.start_time * Fraction(sound.time_base) - self.origin * self.time_base))

    def pts_at(self, seconds: float) -> int:
        """The last timestamp at or before `seconds` on the file's clock."""
        # Read the time as the decimal the caller wrote: the binary float of 3.8 lies just below 3.8, and a frame
        # presented at exactly 3.8 s would otherwise count as after it.
        return self.origin + math.floor(Fraction(repr(float(seconds))) / self.time_base)

    def frames_from(self, seconds: float | None) -> Iterator[tuple[int, object]]:
        """Presented frames from the keyframe at or before `seconds` (the file's start when None), with pts.

        It checks the deadline and the cap between decoded frames and raises `DecodeStopped` at either.
        """
        started = time.monotonic()
        self.container.seek(self.origin if seconds is None else self.pts_at(seconds), stream=self.stream,
                            backward=True)
        self.stats.seeks += 1
        self.stats.seek_seconds += time.monotonic() - started
        self._since_key = 0
        for frame in self.container.decode(self.stream):
            self.stats.decoded += 1
            if frame.key_frame:
                self._since_key = 0
            else:
                self._since_key += 1
            pts = frame.pts if frame.pts is not None else frame.dts
            if pts is not None and pts >= self.origin:
                self.last_sec = self.seconds(pts)
                yield pts, frame
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise DecodeStopped(STOPPED_BY_TIME, self.last_sec)
            if self._since_key >= self.cap:
                raise DecodeStopped(STOPPED_BY_CAP, self.last_sec)


@contextmanager
def open_timeline(source: BinaryIO, *, cap: int | None = None, deadline: float | None = None,
                  stats: Stats | None = None) -> Iterator[Timeline | None]:
    """The source's first video stream as a `Timeline`, or None when it has none."""

    source.seek(0)
    with media_open.open_media(source) as container:
        if not container.streams.video:
            yield None
            return
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        yield Timeline(container, stream, cap=decode_cap() if cap is None else cap, deadline=deadline,
                       stats=stats if stats is not None else Stats())


def frame_at(timeline: Timeline, at_sec: float) -> Decoded | None:
    """The frame on screen at `at_sec`: the last presented frame whose time is at or before it; None without frames.

    It seeks to the keyframe at or before `at_sec` and decodes forward without converting, until the next frame
    would start after `at_sec`. Past the last frame, the last frame answers. Before the first frame, the first
    frame answers with its own time. Raises `DecodeStopped` at the deadline or the cap.
    """
    target = timeline.pts_at(at_sec)
    for seconds in (at_sec, None):
        best: tuple[int, object] | None = None
        frames = timeline.frames_from(seconds)
        try:
            for pts, frame in frames:
                if pts > target:
                    if best is None and seconds is None:
                        return Decoded(timeline.seconds(pts), frame)  # `at_sec` precedes the first frame
                    break
                if best is None or pts >= best[0]:
                    best = (pts, frame)
        finally:
            frames.close()
        if best is not None:
            return Decoded(timeline.seconds(best[0]), best[1])
        # The seek landed after `at_sec` (a coarse or missing index): read again from the file's start.
    return None


def window_frames(timeline: Timeline, lo: float, hi: float, times: list[float], *,
                  convert: Callable[[object], object], snap: float | None = None) -> WindowRead:
    """One frame per sample time, each inside `[lo, hi]` and labelled with its own presented time.

    `times` must be sorted. At or above the snapping threshold the read takes the keyframe at or before each time;
    below it, the frame on screen at each time, decoding forward. Where the frame found lies before `lo`, the read
    decodes forward to the first frame inside the window. A frame found twice is taken once. At the deadline or
    the cap it returns what it took, with the reason.
    """
    snap = snap_seconds() if snap is None else snap
    spacing = times[1] - times[0] if len(times) > 1 else hi - lo
    taken: dict[int, tuple[float, object]] = {}

    def take(pts: int, frame) -> None:
        if pts not in taken and lo <= timeline.seconds(pts) <= hi:
            taken[pts] = (timeline.seconds(pts), convert(frame))
            timeline.stats.converted += 1

    try:
        if spacing >= snap:
            _snapped(timeline, lo, hi, times, take)
        else:
            _forward(timeline, lo, hi, times, take)
    except DecodeStopped as stop:
        return WindowRead([taken[pts] for pts in sorted(taken)], stop.reason, stop.last_sec)
    return WindowRead([taken[pts] for pts in sorted(taken)])


def _snapped(timeline: Timeline, lo: float, hi: float, times: list[float], take) -> None:
    """The keyframe at or before each sample time; one decoded frame each when it lies inside the window."""
    keys: set[int] = set()
    for sample in times:
        frames = timeline.frames_from(sample)
        try:
            first = next(frames, None)
            if first is None or first[0] in keys:
                continue  # Another sample already read this keyframe: it adds nothing.
            keys.add(first[0])
            if timeline.seconds(first[0]) >= lo:
                take(*first)
                continue
            # The keyframe lies before the window: decode forward to the first frame inside it.
            for pts, frame in frames:
                if timeline.seconds(pts) >= lo:
                    take(pts, frame)
                    break
        finally:
            frames.close()


def _forward(timeline: Timeline, lo: float, hi: float, times: list[float], take) -> None:
    """The frame on screen at each sample time, decoding forward rather than seeking within a keyframe interval.

    It seeks again only when the next sample lies further ahead than the longest keyframe interval seen so far,
    so the seek lands past the frames already decoded. A sample whose frame on screen started before the window
    takes the first frame inside it.
    """
    index = 0
    previous: tuple[int, object] | None = None
    waiting = False  # a sample found no frame inside the window yet; the first one at or after `lo` answers it
    last_key: float | None = None
    interval: float | None = None  # the longest keyframe interval seen
    sought = 0  # the sample the last seek was for: a seek never repeats for one sample
    frames = timeline.frames_from(times[0])
    try:
        while index < len(times) or waiting:
            step = next(frames, None)
            if step is None:
                break
            pts, frame = step
            now = timeline.seconds(pts)
            if frame.key_frame:
                if last_key is not None and now > last_key:
                    interval = max(interval or 0.0, now - last_key)
                last_key = now
            while index < len(times) and now > times[index]:
                if previous is not None and timeline.seconds(previous[0]) >= lo:
                    take(*previous)
                else:
                    waiting = True
                index += 1
            if waiting and now >= lo:
                take(pts, frame)
                waiting = False
            if now > hi:
                return
            previous = (pts, frame)
            if (index < len(times) and index != sought and interval is not None
                    and times[index] - now > interval):
                sought = index
                frames.close()
                frames = timeline.frames_from(times[index])
                previous = None
        # The stream ended: the last frame is on screen for every sample left.
        if previous is not None and index < len(times) and timeline.seconds(previous[0]) >= lo:
            take(*previous)
    finally:
        frames.close()


def first_frames(timeline: Timeline, count: int, *, convert: Callable[[object], object]) -> WindowRead:
    """The first `count` presented frames in order, with their own times: the read of a video of unknown length."""
    taken: list[tuple[float, object]] = []
    frames = timeline.frames_from(None)
    try:
        for pts, frame in frames:
            taken.append((timeline.seconds(pts), convert(frame)))
            timeline.stats.converted += 1
            if len(taken) >= count:
                break
    except DecodeStopped as stop:
        return WindowRead(taken, stop.reason, stop.last_sec)
    finally:
        frames.close()
    return WindowRead(taken)
