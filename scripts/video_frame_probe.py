#!/usr/bin/env python3
"""Measure video frame reads on synthetic clips (openspec change serve-media-moments, tasks 1.1-1.3 and 1.5).

The probe writes each clip into a temporary directory, reads frames from it and deletes it. Every frame carries
its own index as a row of black and white bars, so the probe identifies the frame a read returned from its
pixels, never from the read's label. For each cell it reports the wall time per stage, the frames decoded, the
label error (reported time minus the frame's own time) and the seek error (the frame's own time minus the
requested time, and the frame index distance from the frame on screen at that time).

`--read before` measures the label path that the window read used before this change: seek to the keyframe at or
before each time, convert the first decoded frame and label it with the requested time
(`embeddings._decode_frames_at`). `--read after` measures the exact read and the window read of
`evermatter.frame_decode` and `evermatter.video_frames`.

An encoder that this PyAV build lacks makes its cells "not run", never passed. Write the report outside the
repository; a pull request states the outcome only.

    nice -n 19 uv run --frozen python scripts/video_frame_probe.py --read after --output /tmp/probe.json
"""

from __future__ import annotations

import argparse
import dataclasses
import io
import json
import statistics
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

import numpy as np

ENCODERS = {"h264": "libx264", "hevc": "libx265"}
LAYOUTS = {
    "moov-at-end": ("mp4", {}),
    "faststart": ("mp4", {"movflags": "+faststart"}),
    "fragmented": ("mp4", {"movflags": "frag_keyframe+empty_moov+default_base_moof"}),
}
INTERVALS = (1, 2, 5, 10, 60)
BITS = 14  # frame indices up to 16383
FPS = 25
SMALL = (320, 180)
LARGE = (1920, 1080)


@dataclasses.dataclass
class Clip:
    name: str
    times: list[float]  # each frame's intended presentation time, seconds
    keys: set[int]  # frame indices encoded as keyframes
    size: tuple[int, int] = SMALL
    offset: float = 0.0  # added to every timestamp before muxing
    noise: bool = False


def constant(name: str, interval: float, duration: float, **extra) -> Clip:
    count = int(duration * FPS)
    step = int(interval * FPS)
    return Clip(name, [index / FPS for index in range(count)], set(range(0, count, step)), **extra)


def scene_cut_only(name: str, cuts: list[float], duration: float, **extra) -> Clip:
    count = int(duration * FPS)
    return Clip(name, [index / FPS for index in range(count)], {round(cut * FPS) for cut in cuts}, **extra)


def screen_recording(name: str) -> Clip:
    """A variable-frame-rate screen recording: each slide changes in a short burst, then holds for seconds."""
    times: list[float] = []
    keys: set[int] = set()
    for slide in range(12):
        start = slide * 12.0
        if slide % 3 == 0:
            keys.add(len(times))
        times.extend(start + burst * 0.1 for burst in range(5))
    return Clip(name, times, keys)


def frame_pixels(index: int, size: tuple[int, int], noise: bool, rng: np.random.Generator) -> np.ndarray:
    width, height = size
    image = np.empty((height, width, 3), dtype=np.uint8)
    image[:] = ((index * 37) % 200 + 30, (index * 11) % 200 + 30, 90)
    if noise:
        tiles = rng.integers(0, 256, size=(height // 16, width // 16, 3), dtype=np.uint8)
        image[: tiles.shape[0] * 16, : tiles.shape[1] * 16] = np.repeat(np.repeat(tiles, 16, 0), 16, 1)
    band = height * 2 // 5
    column = width // BITS
    for bit in range(BITS):
        value = 255 if index >> (BITS - 1 - bit) & 1 else 0
        image[:band, bit * column:(bit + 1) * column] = value
    return image


def read_index(gray: np.ndarray) -> int:
    """The frame index from its bars: the middle of each column, thresholded."""
    height, width = gray.shape
    band = height * 2 // 5
    column = width / BITS
    index = 0
    for bit in range(BITS):
        left, right = int(bit * column + column / 4), int((bit + 1) * column - column / 4)
        cell = gray[band // 4: band * 3 // 4, left:right]
        index = index << 1 | int(cell.mean() > 128)
    return index


def image_index(image) -> int:
    return read_index(np.asarray(image.convert("L")))


def write_clip(path: Path, clip: Clip, codec: str, layout: str, container_format: str | None = None,
               options: dict | None = None) -> None:
    import av

    fmt, layout_options = LAYOUTS[layout] if container_format is None else (container_format, options or {})
    rng = np.random.default_rng(7)
    with av.open(str(path), "w", format=fmt, options=layout_options) as container:
        stream = container.add_stream(ENCODERS[codec], rate=FPS)
        stream.width, stream.height = clip.size
        stream.pix_fmt = "yuv420p"
        stream.time_base = Fraction(1, 1000)
        stream.codec_context.time_base = Fraction(1, 1000)
        # Keyframes come only where the clip forces them: no interval, no scene-cut detection.
        params = ("x264-params", "keyint=infinite:scenecut=0") if codec == "h264" else (
            "x265-params", "keyint=-1:scenecut=0:log-level=error")
        stream.options = {"preset": "veryfast" if clip.noise else "ultrafast", params[0]: params[1],
                          "forced-idr": "1"}
        for index, seconds in enumerate(clip.times):
            frame = av.VideoFrame.from_ndarray(frame_pixels(index, clip.size, clip.noise, rng), format="rgb24")
            frame.pts = round((seconds + clip.offset) * 1000)
            frame.time_base = Fraction(1, 1000)
            frame.pict_type = (av.video.frame.PictureType.I if index in clip.keys
                               else av.video.frame.PictureType.NONE)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


@dataclasses.dataclass
class Truth:
    start: float  # the stream's start time, seconds
    times: dict[int, float]  # frame index -> own time on the player clock
    keys: list[float]  # presented keyframe times on the player clock
    decode_fps: float
    duration: float | None


def truth(path: Path) -> Truth:
    """Every presented frame's own time, from one sequential decode that reads each frame's bars."""
    import av

    times: dict[int, float] = {}
    keys: list[float] = []
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        base = Fraction(stream.time_base)
        origin = stream.start_time or 0
        duration = (float(stream.duration * base) if stream.duration
                    else (container.duration / av.time_base if container.duration else None))
        started = time.monotonic()
        count = 0
        for frame in container.decode(stream):
            count += 1
            pts = frame.pts if frame.pts is not None else frame.dts
            if pts is None or pts < origin:
                continue
            seconds = float((pts - origin) * base)
            times[read_index(frame.to_ndarray(format="gray"))] = seconds
            if frame.key_frame:
                keys.append(seconds)
        rate = count / max(time.monotonic() - started, 1e-6)
    return Truth(float(origin * base), times, keys, rate, duration)


def on_screen(reference: Truth, at: float) -> int | None:
    shown = [(seconds, index) for index, seconds in reference.times.items() if seconds <= at + 1e-9]
    return max(shown)[1] if shown else None


def targets(reference: Truth) -> dict[str, float]:
    """`T` at the start, middle and end of a keyframe interval in the middle of the clip."""
    keys = reference.keys
    if len(keys) < 2:
        return {}
    middle = len(keys) // 2
    first, second = keys[middle - 1], keys[middle]
    frame_times = sorted(seconds for seconds in reference.times.values() if first <= seconds < second)
    return {"interval-start": first, "interval-middle": (first + second) / 2,
            "interval-end": frame_times[-1] + (second - frame_times[-1]) / 2}


def jpeg(image) -> tuple[bytes, float]:
    started = time.monotonic()
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=80)
    return buffer.getvalue(), time.monotonic() - started


def read_before(path: Path, at: float) -> dict:
    """The window read's label path before this change, at one time: the first frame after a seek, labelled `at`."""
    import av

    stages = {}
    started = time.monotonic()
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        stages["open"] = time.monotonic() - started
        mark = time.monotonic()
        container.seek(int(at / float(stream.time_base)), stream=stream, backward=True)
        stages["seek"] = time.monotonic() - mark
        mark = time.monotonic()
        frame = next(container.decode(stream))
        stages["decode"] = time.monotonic() - mark
        mark = time.monotonic()
        image = frame.to_image()
        stages["convert"] = time.monotonic() - mark
    _bytes, stages["encode"] = jpeg(image)
    return {"reported": at, "index": image_index(image), "decoded": 1, "stages": stages}


def read_after(path: Path, at: float, cap: int | None) -> dict:
    from evermatter import frame_decode

    stages = {}
    stats = frame_decode.Stats()
    started = time.monotonic()
    with path.open("rb") as source, frame_decode.open_timeline(source, cap=cap, stats=stats) as timeline:
        stages["open"] = time.monotonic() - started
        mark = time.monotonic()
        try:
            found = frame_decode.frame_at(timeline, at)
        except frame_decode.DecodeStopped as stop:
            return {"stopped": stop.reason, "last_sec": stop.last_sec, "decoded": stats.decoded}
        spent = time.monotonic() - mark
        stages["seek"], stages["decode"] = stats.seek_seconds, spent - stats.seek_seconds
        mark = time.monotonic()
        image = found.frame.to_image()
        stages["convert"] = time.monotonic() - mark
    _bytes, stages["encode"] = jpeg(image)
    return {"reported": found.time_sec, "index": image_index(image), "decoded": stats.decoded, "stages": stages}


def window_before(path: Path, start: float, end: float, count: int) -> list[tuple[float, int]]:
    from evermatter import embeddings

    times = [start + (end - start) * (k + 0.5) / count for k in range(count)]
    with path.open("rb") as source:
        images = embeddings._decode_frames_at(source, times)
    return [(at, image_index(image)) for at, image in zip(times, images, strict=True) if image is not None]


def window_after(path: Path, start: float | None, end: float | None, frames: int) -> tuple[list[tuple[float, int]], str | None]:
    from PIL import Image

    from evermatter import video_frames

    with path.open("rb") as source:
        result = video_frames.sample_stream(source, path.name, max_frames=frames, start_sec=start, end_sec=end,
                                            max_side=None)
    shown = [(frame.timestamp_sec, image_index(Image.open(io.BytesIO(frame.jpeg)))) for frame in result.frames]
    return shown, result.not_shown_reason


def measure_cell(path: Path, mode: str, cap: int | None, repeats: int) -> dict:
    reference = truth(path)
    period = statistics.median(np.diff(sorted(reference.times.values()))) if len(reference.times) > 1 else 0
    cell: dict = {"stream_start_sec": reference.start, "duration_sec": reference.duration,
                  "keyframes": len(reference.keys), "sequential_decode_fps": round(reference.decode_fps),
                  "bytes": path.stat().st_size, "points": {}}
    for label, at in targets(reference).items():
        runs = []
        for _ in range(repeats):
            read = read_before(path, at) if mode == "before" else read_after(path, at, cap)
            runs.append(read)
        read = runs[-1]
        if "stopped" in read:
            cell["points"][label] = {"at": round(at, 3), "stopped": read["stopped"], "last_sec": read["last_sec"],
                                     "decoded": read["decoded"]}
            continue
        own = reference.times.get(read["index"])
        expected = on_screen(reference, at)
        ordered = sorted(reference.times, key=reference.times.get)
        distance = (ordered.index(read["index"]) - ordered.index(expected)
                    if read["index"] in reference.times and expected in reference.times else None)
        totals = [sum(run["stages"].values()) for run in runs]
        cell["points"][label] = {
            "at": round(at, 3), "decoded": read["decoded"],
            "label_error_sec": None if own is None else round(read["reported"] - own, 4),
            "seek_error_sec": None if own is None else round(own - at, 4),
            "frames_from_on_screen": distance,
            "stages_ms": {stage: round(value * 1000, 1) for stage, value in read["stages"].items()},
            "total_ms_p50": round(statistics.median(totals) * 1000, 1),
            "total_ms_max": round(max(totals) * 1000, 1),
        }
    keys = reference.keys
    if len(keys) >= 2:
        middle = len(keys) // 2
        first, second = keys[middle - 1], keys[middle]
        start, end = first + 0.3 * (second - first), first + 0.7 * (second - first)
        if mode == "before":
            shown, stopped = window_before(path, start, end, 8), None
        else:
            shown, stopped = window_after(path, start, end, 4)
        errors = [abs(reported - reference.times[index]) for reported, index in shown if index in reference.times]
        outside = [reference.times[index] for _reported, index in shown
                   if index in reference.times and not start - 1e-6 <= reference.times[index] <= end + 1e-6]
        cell["window"] = {"start": round(start, 3), "end": round(end, 3), "frames": len(shown),
                          "max_label_error_sec": round(max(errors), 4) if errors else None,
                          "frames_outside": len(outside), "stopped": stopped,
                          "frame_period_sec": round(float(period), 4)}
    return cell


def grid(quick: bool) -> list[tuple[str, Clip, str, str, dict]]:
    """(cell name, clip, codec, layout, extra) for every cell of task 1.1."""
    cells = []
    for codec in ENCODERS:
        for layout in LAYOUTS:
            for interval in INTERVALS if not quick else (2, 10):
                duration = max(interval * 3 + 2, 12)
                cells.append((f"{codec}/{layout}/keyframes-{interval}s", constant("c", interval, duration),
                              codec, layout, {}))
            cells.append((f"{codec}/{layout}/scene-cut-only",
                          scene_cut_only("s", [0, 15, 40] if quick else [0, 15, 330], 60 if quick else 340),
                          codec, layout, {}))
            cells.append((f"{codec}/{layout}/screen-recording-vfr", screen_recording("v"), codec, layout, {}))
    cells.append(("h264/mp4/start-time-10s", constant("o", 2, 12, offset=10.0), "h264", "faststart", {}))
    cells.append(("h264/matroska/negative-first-pts", constant("n", 2, 12, offset=-0.2), "h264", "custom",
                  {"format": "matroska", "options": {"avoid_negative_ts": "disabled"}}))
    cells.append(("h264/mp4/negative-first-pts-edit-list", constant("e", 2, 12, offset=-0.2), "h264", "moov-at-end", {}))
    if not quick:
        cells.append(("h264/faststart/1080p-keyframes-10s",
                      constant("l", 10, 60, size=LARGE, noise=True), "h264", "faststart", {"repeats": 7}))
        cells.append(("h264/faststart/1080p-scene-cut-only",
                      scene_cut_only("m", [0, 80], 90, size=LARGE, noise=True), "h264", "faststart", {"repeats": 3}))
    return cells


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--read", choices=("before", "after"), required=True)
    parser.add_argument("--output", type=Path, help="write the JSON report here (default: stdout)")
    parser.add_argument("--cap", type=int, help="forward-decode cap for --read after (default: the setting)")
    parser.add_argument("--budget-seconds", type=float, default=1200.0,
                        help="stop starting cells after this long; the rest report 'not run (budget)'")
    parser.add_argument("--quick", action="store_true", help="a small grid, for a smoke run")
    args = parser.parse_args()
    try:
        import av
    except ImportError:
        print("PyAV is not installed: install the frame-codecs extra", file=sys.stderr)
        return 2
    available = {}
    for codec, encoder in ENCODERS.items():
        try:
            av.codec.Codec(encoder, "w")
            available[codec] = True
        except Exception:  # noqa: BLE001 - any failure means the encoder cannot run here
            available[codec] = False
    deadline = time.monotonic() + args.budget_seconds
    report = {"read": args.read, "pyav": av.__version__, "cells": {}}
    with tempfile.TemporaryDirectory(prefix="video-frame-probe-") as scratch:
        for name, clip, codec, layout, extra in grid(args.quick):
            if not available[codec]:
                report["cells"][name] = {"status": f"not run: the {ENCODERS[codec]} encoder is not installed"}
                continue
            if time.monotonic() >= deadline:
                report["cells"][name] = {"status": "not run (budget)"}
                continue
            suffix = ".mkv" if extra.get("format") == "matroska" else ".mp4"
            path = Path(scratch) / f"clip{suffix}"
            try:
                if layout == "custom":
                    write_clip(path, clip, codec, layout, extra["format"], extra["options"])
                else:
                    write_clip(path, clip, codec, layout)
                cell = measure_cell(path, args.read, args.cap, extra.get("repeats", 1))
                cell["status"] = "ran"
            except Exception as error:  # noqa: BLE001 - a failed cell is reported, never dropped
                cell = {"status": f"failed: {type(error).__name__}: {error}"}
            finally:
                path.unlink(missing_ok=True)
            report["cells"][name] = cell
            print(f"{name}: {cell['status']}", file=sys.stderr)
    text = json.dumps(report, indent=1)
    if args.output:
        args.output.write_text(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
