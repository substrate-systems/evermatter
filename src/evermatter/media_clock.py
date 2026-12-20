"""The file's clock, which the media reads share with a player and a transcript.

A player and a transcript count seconds from the start of the file: the container's start time, the earliest start of
its streams. One stream can start later than another. A file cut by stream copy starts its audio at the cut and its
video at the next keyframe, seconds later. A reader that counted from its own stream's start would name every moment
of that stream too early by the gap.
"""

from __future__ import annotations

import math
from fractions import Fraction


def range_problem(start_sec: float | None, end_sec: float | None, **times: float | None) -> str | None:
    """Why no read can answer this range on the file's clock, or None: every media read checks a range here."""
    for name, value in (("start_sec", start_sec), ("end_sec", end_sec), *times.items()):
        if value is not None and not math.isfinite(value):
            return f"{name} must be a finite number of seconds"
        if value is not None and value < 0 and name != "end_sec":
            return f"{name} must be >= 0"
    if end_sec is not None and end_sec <= (start_sec or 0.0):
        return "end_sec must be greater than start_sec"
    return None


def origin(container, stream) -> int:
    """The timestamp, in `stream`'s time base, at which the file's clock reads 0.

    The container's start time; else, when the container has none, the stream's own start time; else 0.
    """
    import av

    if container.start_time is not None and stream.time_base:
        # FFmpeg derived the container's start by rounding the earliest stream's start to its microsecond time base;
        # rounding back to the nearest timestamp restores that stream's own start exactly.
        return round(Fraction(container.start_time, av.time_base) / Fraction(stream.time_base))
    return stream.start_time if stream.start_time is not None else 0


def end_sec(container, stream, origin_pts: int) -> float | None:
    """Where `stream` ends on the file's clock, or None when neither the stream nor the container says.

    A stream that starts after the file's start ends that much later than its own duration.
    """
    import av

    if stream.duration and stream.time_base:
        start = stream.start_time if stream.start_time is not None else origin_pts
        return float((start - origin_pts + stream.duration) * Fraction(stream.time_base))
    if container.duration:
        return container.duration / av.time_base  # FFmpeg's file duration runs from the file's start
    return None
