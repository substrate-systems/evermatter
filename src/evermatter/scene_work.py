"""What one picture job does to a video's scene frames (openspec change keep-every-slide-change, D5 and D6).

The job reads the video's stored frames and picture vectors first, and from them picks one kind of work:

- ``DETECT``: no frame names the current bytes. Detect scenes, replace the vectors, add every frame.
- ``REBUILD``: frames of the current bytes exist and the vectors are gone. Read each stored frame
  time exactly and store its vector. Nothing is detected and no frame is written.
- ``COMPLETE``: frames and vectors exist. Read each vector time without a frame and add its frame;
  the vectors stay. Nothing is detected.
- ``REDETECT``: the owner asked to detect the video again. Detect, replace the vectors, add each
  scene without a matching frame, and trash the frames no scene matches.
- ``UNCHANGED``: a re-detection found every scene and every frame matching. Nothing is written.
- ``DEEPEN``: an agent asked for a deeper pass over a range (D15). Detect every boundary in it, fill
  its gaps, and add frames only at times without one, in batches of `scene_frames.FRAME_BATCH`;
  the stored vectors and frames stay (`deepen`).

This module decodes and encodes, holding no vault boundary. `commit` applies the D5 commit rules; the
worker and `backfill-media` call it with their own steps, and only those steps take the boundary
(`media_worker.MediaWorker._commit_scene_work`, `backfill`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from . import embeddings, scene_frames
from .governance import projected_retrieval

log = logging.getLogger(__name__)

DETECT = "detect"
REBUILD = "rebuild"
COMPLETE = "complete"
REDETECT = "redetect"
UNCHANGED = "unchanged"
DEEPEN = "deepen"


@dataclass
class SceneWork:
    """One job's scene-frame work, decoded and encoded, waiting for its commit.

    `vectors` replace the video's picture vectors; None keeps the stored ones. `candidates` are the
    frames the commit may add, each `(scene, jpeg, place)` with its place among the new vector
    times; `scene_frames.frames_to_add` picks the ones it writes. `faces` is None when the job
    did not scan faces, and `faces_scanned` says whether a face commit follows. `request` is the
    count of re-detection requests that the job read, and `digest` the video hash that the plan
    took, None when it took none, so the commit does not hash the video again.
    """

    kind: str
    exact_v4: bool
    vectors: list[tuple[float, Any]] | None = None
    candidates: list[tuple[embeddings.Scene, bytes | None, int]] | None = None
    clip_samples: tuple[projected_retrieval.ProjectionClipSample, ...] | None = None
    detected_ms: tuple[int, ...] | None = None
    missed: int = 0
    faces: list | None = None
    faces_scanned: bool = False
    stale: bool = False
    request: int = 0
    digest: str | None = None
    #: A deeper pass's facts for its report (D15): `left_out`, the frames the ceiling left out; `started_at`;
    #: and `video_seconds`, the video's length when known. `committed` counts the frames its commits wrote.
    deeper: dict[str, Any] | None = None
    committed: int = 0

    def writes_frames(self) -> bool:
        """Whether the commit has anything to do: frames to add, frames of other bytes, or a re-detection."""
        return bool(self.candidates) or self.kind in (REDETECT, DEEPEN) or (self.stale and not self.exact_v4)


FaceScan = Callable[[list[tuple[float, object]]], "list | None"]


def plan(
    view: Path | BinaryIO,
    frames: scene_frames.FrameSet,
    vector_times: list[float],
    *,
    capacity: int | None,
    redetect: bool = False,
    scan_faces: FaceScan | None = None,
) -> SceneWork:
    """Decode and encode what this job needs, in batches of `embeddings.SCENE_DECODE_BATCH`.

    `capacity` is the exact-v4 picture-sample capacity (`scene_frames.picture_sample_capacity`), None
    elsewhere. `scan_faces` reads one decoded batch's faces, or None when faces are off. Raises
    `embeddings.ClipUnavailable` when picture search cannot run.
    """
    exact_v4 = capacity is not None
    if redetect:
        work = _redetect(view, frames, vector_times, capacity=capacity, scan_faces=scan_faces)
    elif not frames.current:
        work = _detect(view, capacity=capacity, scan_faces=scan_faces)
    elif not vector_times:
        work = _rebuild(view, frames, exact_v4=exact_v4, scan_faces=scan_faces)
    elif exact_v4:
        # An exact-v4 catalog binds the picture samples to the whole frame set, so it adds no subset (D5).
        work = SceneWork(COMPLETE, exact_v4)
    else:
        work = _complete(view, frames, vector_times)
    work.stale = bool(frames.stale)
    work.digest = frames.video_sha256
    return work


class _Faces:
    """The faces of every decoded batch, or None once one batch's scan fails."""

    def __init__(self, scan: FaceScan | None) -> None:
        self.scan = scan
        self.found: list | None = [] if scan is not None else None

    def add(self, keyframes: list[tuple[float, object]]) -> None:
        if self.scan is None or self.found is None:
            return
        faces = self.scan(keyframes)
        self.found = None if faces is None else [*self.found, *faces]


def _embedded(
    view: Path | BinaryIO,
    detection: embeddings.SceneDetection | None,
    faces: _Faces,
    wants_jpeg: Callable[[int], bool],
    *,
    capacity: int | None = None,
) -> tuple[list[tuple[float, Any]], list[tuple[embeddings.Scene, bytes | None, int]]]:
    def keep(batch: list[tuple[embeddings.Scene, object]]) -> list[object]:
        faces.add([(float(scene.rep_ts), image) for scene, image in batch])
        return [
            scene_frames.encode_jpeg(image) if wants_jpeg(scene_frames.frame_timestamp_ms(scene.rep_ts)) else None
            for scene, image in batch
        ]

    vectors, pairs = embeddings.embed_video_scenes(view, capacity=capacity, detection=detection, on_batch=keep)
    return vectors, [(scene, jpeg, place) for place, (scene, jpeg) in enumerate(pairs)]


def _detect(view: Path | BinaryIO, *, capacity: int | None, scan_faces: FaceScan | None) -> SceneWork:
    faces = _Faces(scan_faces)
    vectors, candidates = _embedded(view, None, faces, lambda _ms: True, capacity=capacity)
    # Only an exact-v4 catalog takes picture samples, and only for the whole set in one batch (D5).
    samples = scene_frames.projection_clip_samples(vectors) if capacity is not None else None
    return SceneWork(
        DETECT, capacity is not None, vectors=vectors, candidates=candidates, clip_samples=samples,
        faces=faces.found, faces_scanned=scan_faces is not None,
    )


def _redetect(
    view: Path | BinaryIO,
    frames: scene_frames.FrameSet,
    vector_times: list[float],
    *,
    capacity: int | None,
    scan_faces: FaceScan | None,
) -> SceneWork:
    detection = embeddings.detect_video_scenes(view, capacity=capacity)
    detected = tuple(scene_frames.frame_timestamp_ms(scene.rep_ts) for scene in detection.scenes)
    stored = [frame.ms for frame in frames.current]
    if (
        detected
        and not frames.stale
        and all(frame.matched for frame in frames.current)
        and set(stored) == set(detected)
        # Lost or partial vectors are no match: `unchanged` writes nothing, so they would stay lost.
        and {scene_frames.frame_timestamp_ms(t) for t in vector_times} == set(detected)
    ):
        # Matching reads only times, markers and which JPEGs exist, so an unchanged video decodes nothing (D6 step 3).
        return SceneWork(UNCHANGED, capacity is not None, detected_ms=detected)
    matched = frames.matched_times()
    faces = _Faces(scan_faces)
    vectors, candidates = _embedded(view, detection, faces, lambda ms: ms not in matched)
    # The fallback may have replaced the scenes while decoding, so the match reads them afterwards.
    detected = tuple(scene_frames.frame_timestamp_ms(scene.rep_ts) for scene in detection.scenes)
    return SceneWork(
        REDETECT, capacity is not None, vectors=vectors,
        candidates=[candidate for candidate in candidates if candidate[1] is not None],
        detected_ms=detected, faces=faces.found, faces_scanned=scan_faces is not None,
    )


def _rebuild(
    view: Path | BinaryIO, frames: scene_frames.FrameSet, *, exact_v4: bool, scan_faces: FaceScan | None
) -> SceneWork:
    # One read per time: two frames share a time where re-detection kept a linked frame (D6).
    times = sorted({frame.ms for frame in frames.current})
    faces = _Faces(scan_faces)
    vectors: list[tuple[float, Any]] = []
    landed = 0
    for batch in embeddings.read_frames_at(view, [ms / 1000.0 for ms in times]):
        if not batch:
            continue
        landed += len(batch)
        encoded = embeddings.encode_video_images([image for _t, image in batch])
        vectors.extend((t, vector) for (t, _image), vector in zip(batch, encoded, strict=True))
        faces.add(batch)
        del batch, encoded
    return SceneWork(
        REBUILD, exact_v4, vectors=vectors or None, missed=len(times) - landed,
        faces=faces.found, faces_scanned=scan_faces is not None and bool(vectors),
    )


def _complete(view: Path | BinaryIO, frames: scene_frames.FrameSet, vector_times: list[float]) -> SceneWork:
    missing = scene_frames.missing_times(vector_times, frames.times())
    candidates: list[tuple[embeddings.Scene, bytes | None, int]] = []
    if missing:
        place_of = {t: place for place, t in missing}
        for batch in embeddings.read_frames_at(view, [t for _place, t in missing]):
            for t, image in batch:
                jpeg = scene_frames.encode_jpeg(image)
                if jpeg is not None:
                    candidates.append((embeddings.Scene(t, t, t, 0.0), jpeg, place_of[t]))
            del batch
        if len(candidates) < len(missing):
            log.info(
                "scene frames: %d of %d vector time(s) without a frame could not be read",
                len(missing) - len(candidates), len(missing),
            )
    return SceneWork(COMPLETE, False, candidates=candidates)


@dataclass(frozen=True)
class DeeperPass:
    """The frames a deeper pass adds, in time order, how many the ceiling left out, and the video's length (D15)."""

    scenes: list[embeddings.Scene]
    left_out: int
    length: float | None = None


def deepen(
    view: Path, frames: scene_frames.FrameSet, start: float, end: float, gap: float, *, ceiling: int
) -> DeeperPass:
    """Plan a deeper pass from `start` to `end` seconds: every boundary in the range, then gap frames at `gap`.

    Only times without a stored frame count. When the ceiling's room binds, the strongest boundaries
    go first, then the gap frames; the rest are left out. Reads the range's keyframes, decodes no frame.
    """
    held = frames.times()
    room = max(ceiling - len(frames.current), 0)
    scenes, candidates, length = embeddings.detect_range_scenes(view, start, end)
    end = min(end, length) if length else end  # an end past the video reads as its end
    new = [scene for scene in scenes if scene_frames.frame_timestamp_ms(scene.rep_ts) not in held]
    kept = sorted(new, key=lambda scene: scene.boundary_score, reverse=True)[:room]
    anchors = [ms / 1000.0 for ms in held] + [scene.rep_ts for scene in kept]
    free = [t for t in candidates if scene_frames.frame_timestamp_ms(t) not in held]
    gaps = [t for t in embeddings.gap_times(anchors, free, start, end, gap) if t not in {s.rep_ts for s in kept}]
    added = [embeddings.Scene(t, t, t, 0.0) for t in gaps[: room - len(kept)]]
    left_out = len(new) - len(kept) + len(gaps) - len(added)
    return DeeperPass(sorted([*kept, *added], key=lambda scene: scene.rep_ts), left_out, length)


def encode_batch(view: Path | BinaryIO, scenes: list[embeddings.Scene], *, first_index: int) -> SceneWork:
    """Decode, encode and JPEG one deeper-pass batch → its vectors and candidates; a missed read is left out."""
    by_time = {scene.rep_ts: scene for scene in scenes}
    vectors: list[tuple[float, Any]] = []
    candidates: list[Candidate] = []
    for batch in embeddings.read_frames_at(view, [scene.rep_ts for scene in scenes]):
        if not batch:
            continue
        encoded = embeddings.encode_video_images([image for _t, image in batch])
        for (t, image), vector in zip(batch, encoded, strict=True):
            jpeg = scene_frames.encode_jpeg(image)
            if jpeg is None:
                continue
            vectors.append((t, vector))
            candidates.append((by_time[t], jpeg, first_index + len(candidates)))
        del batch, encoded
    return SceneWork(DEEPEN, False, vectors=vectors, candidates=candidates)


Candidate = tuple[embeddings.Scene, bytes | None, int]


@dataclass
class Commit:
    """What `commit` did. `frames` are the stored frames once frames of other bytes left, before any add;
    `digest` is the hash of the video's bytes that names them, or None when no step needed it. `finished`
    is False when a step stopped the commit, and `stopped_by` is then that step's value."""

    frames: scene_frames.FrameSet
    digest: str | None
    replaced: bool = False
    written: list = field(default_factory=list)
    finished: bool = True
    stopped_by: object = None

    def stop(self, value: object) -> Commit:
        self.finished, self.stopped_by = False, value
        return self


def commit(
    vault_root: Path,
    video: Path,
    work: SceneWork,
    *,
    remove: Callable[[list[scene_frames.StoredFrame]], object],
    add: Callable[[list[Candidate], str | None], object],
) -> Commit:
    """Commit a job's scene work by the D5 rules, through the caller's own steps.

    Outside exact-v4, frames of other bytes go first, `FRAME_BATCH` at a time, then the added frames in
    batches of at most `FRAME_BATCH`. `remove(chunk)` returns True to go on; `add(batch, digest)` returns
    the frames it wrote, a list, to go on. Any other value stops the commit before the next step. An
    exact-v4 catalog binds the picture samples to the whole set, so it adds one batch and removes nothing.
    The video is hashed at most once per job: the plan's hash (`work.digest`) or one taken here. Each
    batch gets that hash, and its guard proves the bytes at publish. Raises OSError or ValueError when
    the video cannot be hashed.
    """
    frames = scene_frames.frame_set(vault_root, video, digest=work.digest)
    done = Commit(frames, frames.video_sha256)
    if frames.stale and not work.exact_v4:
        for start in range(0, len(frames.stale), scene_frames.FRAME_BATCH):
            outcome = remove(list(frames.stale[start:start + scene_frames.FRAME_BATCH]))
            if outcome is not True:
                return done.stop(outcome)
        done.replaced = True
        done.frames = scene_frames.frame_set(vault_root, video, digest=done.digest)
    added = scene_frames.frames_to_add(work.candidates or [], done.frames, redetect=work.kind == REDETECT)
    if added and done.digest is None:
        done.digest = scene_frames.video_sha256(vault_root, video)
    size = max(len(added) if work.exact_v4 else scene_frames.FRAME_BATCH, 1)
    for start in range(0, len(added), size):
        outcome = add(added[start:start + size], done.digest)
        if not isinstance(outcome, list):
            return done.stop(outcome)
        done.written.extend(outcome)
    return done
