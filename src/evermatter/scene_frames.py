"""Persisted scene frames for videos (`EVERMATTER_VIDEO_SCENE_FRAMES`).

One representative JPEG per detected scene lands in a `<video-filename>.frames/`
directory sibling to the video, each with a standard `.md` sidecar carrying
`parent_media` (the vault-relative video path) and `frame_ts` (seconds). The
timestamp is also encoded in the filename (`scene-<NNN>-t<ms>ms.jpg`) so lookups
need no extra index. Frames ride the existing image OCR path via
`extracted_by: pending`; they get NO ClipIndex rows — the parent video's
per-scene vectors own visual search (the worker scan and backfill skip
`parent_media` children at every CLIP-enqueue point).

Encoding and ordinary batch failures soft-fail without blocking the caller's
CLIP vectors. Exact-v4 catalog refusal/uncertainty reaches the surrounding media
boundary so governed publication is never reported as an ordinary skipped frame.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import logging
import math
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from . import embeddings, index_sync, prior_claims, semantic_contract
from .governance import projected_retrieval
from .preserve import _render_sidecar
from .vault import (
    MISSING_CONTENT_HASH,
    DeferredGraphCompletion,
    PathGuard,
    PlannedWrite,
    PreparedBinaryContent,
    batch_atomic_write,
    content_hash,
    read_guarded_bytes,
    read_guarded_text,
)

if TYPE_CHECKING:
    from .governance import catalog_publication

log = logging.getLogger(__name__)

FRAMES_DIR_SUFFIX = ".frames"
JPEG_MAX_SIDE = 1280  # downscale bound — keeps slide/terminal text legible for OCR
JPEG_QUALITY = 80

_FRAME_NAME_RE = re.compile(r"^scene-(\d{3,})-t(\d+)ms\.jpe?g$", re.IGNORECASE)
_MAX_FRAME_TIMESTAMP_MS = 4_294_967_295
# A frame page's `frame_clock`: the frame holds the picture of the time it names, on the file's clock.
# Re-detection trusts a frame by its time only when its page carries this value.
FRAME_CLOCK = "file"
_JPEG_SPOOL_MEMORY_BYTES = 4 * 1024 * 1024


def scene_frames_enabled() -> bool:
    """Single gate, shared with the sampler (`EVERMATTER_VIDEO_SCENE_FRAMES`)."""
    return embeddings.scene_frames_enabled()


def frames_dir_for(video_path: Path) -> Path:
    """`<dir>/<video-filename>.frames/` — the sibling directory owning this video's frames."""
    return video_path.with_name(video_path.name + FRAMES_DIR_SUFFIX)


def picture_sample_capacity(vault_root: Path, *, strict: bool = False) -> int | None:
    """The most picture samples one video may keep in this vault: the catalog's capacity on exact-v4, else None.

    A governance store that cannot be read keeps a job within the capacity; with `strict` it raises
    `store.GovernanceStoreUnreadable`, for a caller that must not act on a guess.
    """
    from .governance import schema_v4, store

    try:
        version = store.authorization_session_schema_version(vault_root)
    except store.GovernanceStoreUnreadable:
        if strict:
            raise
        # A budget above the capacity makes an exact-v4 catalog refuse the whole video, so an unreadable store keeps within it.
        log.warning(
            "scene frames: the vault's governance store could not be read, so this job keeps each video within "
            "the exact-v4 picture-sample capacity and removes no frame of earlier bytes"
        )
        version = schema_v4.SCHEMA_USER_VERSION
    if version == schema_v4.SCHEMA_USER_VERSION:
        return projected_retrieval.MAX_PROJECTED_CLIP_SAMPLES_PER_VARIANT
    return None


def frame_timestamp_ms(ts: float) -> int:
    """Canonical bounded milliseconds for one binary64 scene timestamp."""
    if type(ts) not in {int, float} or isinstance(ts, bool):
        raise ValueError("scene-frame timestamp must be a finite number")
    seconds = float(ts)
    milliseconds = seconds * 1000.0
    if not math.isfinite(seconds) or not math.isfinite(milliseconds) or seconds < 0:
        raise ValueError("scene-frame timestamp must be finite and nonnegative")
    value = int(round(milliseconds))
    if not 0 <= value <= _MAX_FRAME_TIMESTAMP_MS:
        raise ValueError("scene-frame timestamp is outside the supported range")
    return value


def projection_clip_samples(
    frames: list[tuple[float, object]],
) -> tuple[projected_retrieval.ProjectionClipSample, ...]:
    """Canonicalize one scene embedding result for immutable v4 publication."""
    return tuple(
        projected_retrieval.ProjectionClipSample(
            frame_timestamp_ms(timestamp),
            tuple(float(value) for value in vector),
        )
        for timestamp, vector in frames
    )


def _frame_filename_ms(index: int, milliseconds: int) -> str:
    return f"scene-{index:03d}-t{milliseconds}ms.jpg"


def frame_filename(index: int, ts: float) -> str:
    """`scene-<NNN>-t<ms>ms.jpg` — sorts chronologically, timestamp parseable back out."""
    return _frame_filename_ms(index, frame_timestamp_ms(ts))


def parse_frame_ts(name: str) -> float | None:
    """Timestamp (seconds) encoded in a frame filename, or None for non-frame files."""
    m = _FRAME_NAME_RE.match(name)
    if not m:
        return None
    return int(m.group(2)) / 1000.0


def parse_frame_name(name: str) -> tuple[int, int] | None:
    """`(index, milliseconds)` of a frame JPEG's filename, or None for any other file."""
    m = _FRAME_NAME_RE.match(name)
    return (int(m.group(1)), int(m.group(2))) if m else None


#: The most frames one hold of the vault boundary writes or removes (keep-every-slide-change D5),
#: today's default keyframe cap; a foreground save then waits behind at most one batch.
FRAME_BATCH = 40


@dataclass(frozen=True)
class StoredFrame:
    """One scene frame a video has: its JPEG, its page, and what the page records.

    `parent_sha256` is the video hash the page names (`governance_companion.parent_sha256`), None for
    a frame written before frames recorded it. `marked` says the page carries `frame_clock: file`,
    so the frame holds the picture of the time it names. `picture` says its JPEG exists: on disk, or held
    by the media store while evicted (`originals.original_state`). Only a missing one is absent.
    """

    index: int
    ms: int
    jpg: Path
    sidecar: Path
    parent_sha256: str | None
    marked: bool
    picture: bool

    @property
    def matched(self) -> bool:
        """Whether the frame shows the picture of the time it names: its page says so and its JPEG is there."""
        return self.marked and self.picture


@dataclass(frozen=True)
class FrameSet:
    """A video's stored frames split by the bytes they name.

    A frame without a video hash counts as a frame of the current bytes: it predates the hash, and
    no job can tell new bytes from a touch, a move or a restart.
    """

    video_sha256: str | None  # None when no stored frame names a hash, so the video was not hashed
    current: tuple[StoredFrame, ...]
    stale: tuple[StoredFrame, ...]

    def times(self) -> set[int]:
        """The milliseconds that a frame of the current bytes holds; a page whose JPEG is missing holds its
        time too, so a job adds no second frame there and only a re-detection replaces it (D5)."""
        return {frame.ms for frame in self.current}

    def matched_times(self) -> set[int]:
        """The milliseconds that a frame of the current bytes holds with its own picture (`StoredFrame.matched`)."""
        return {frame.ms for frame in self.current if frame.matched}


def _frame_page_fields(text: str | None) -> tuple[str | None, bool]:
    """The video hash and the clock marker that a frame page records."""
    from .vault import parse_frontmatter

    if text is None:
        return None, False
    try:
        fields = parse_frontmatter(text)[0]
    except Exception:  # noqa: BLE001 - an unreadable page records neither
        return None, False
    companion = fields.get("governance_companion")
    parent = companion.get("parent_sha256") if isinstance(companion, dict) else None
    return (parent if isinstance(parent, str) and parent else None), fields.get("frame_clock") == FRAME_CLOCK


def frame_page_parent(text: str | None) -> str | None:
    """The video that a scene-frame page belongs to (its `parent_media`), or None for any other page."""
    from .vault import parse_frontmatter

    if text is None:
        return None
    try:
        parent = parse_frontmatter(text)[0].get("parent_media")
    except Exception:  # noqa: BLE001 - an unreadable page names no parent
        return None
    return parent.strip() if isinstance(parent, str) and parent.strip() else None


def stored_frames(vault_root: Path, video_path: Path) -> list[StoredFrame]:
    """Every scene frame the video has, by its JPEG or its page, in time order (higher index last on a tie).

    A store-mode vault reads the pages and the JPEG records from the store; file mode reads the folder,
    and asks `originals.original_state` about a page whose JPEG the folder lacks (`_held_elsewhere`).
    """
    root = Path(vault_root)
    d = frames_dir_for(video_path)
    frames_rel = stored_frames_folder(root, d)
    pages: dict[str, str | None] = {}
    pictures: set[str] = set()
    page_bytes: dict[str, bytes] = {}
    if frames_rel is not None:
        from .vault_store import read

        with read.snapshot(root) as view:
            sidecars, recorded = _stored_frames(view, frames_rel)
            for rel in sidecars:
                page = view.page(rel)
                pages[rel.rsplit("/", 1)[-1][:-3]] = None if page is None else page.body.decode("utf-8", "replace")
        for rel in recorded:
            pictures.add(rel.rsplit("/", 1)[-1])
            pages.setdefault(rel.rsplit("/", 1)[-1], None)
    else:
        try:
            entries = list(d.iterdir()) if d.is_dir() else []
        except OSError:
            entries = []
        for entry in entries:
            name = entry.name[:-3] if entry.name.lower().endswith(".md") else entry.name
            if parse_frame_name(name) is None:
                continue
            if entry.name != name:
                try:
                    page_bytes[name] = entry.read_bytes()
                    pages[name] = page_bytes[name].decode("utf-8")
                except (OSError, UnicodeError):
                    pages[name] = None
            else:
                pictures.add(name)
                pages.setdefault(name, None)
        pictures |= _held_elsewhere(root, d, [name for name in pages if name not in pictures], page_bytes)
    out: list[StoredFrame] = []
    for name, text in pages.items():
        parsed = parse_frame_name(name)
        if parsed is None:
            continue
        parent, marked = _frame_page_fields(text)
        jpg = d / name
        out.append(
            StoredFrame(parsed[0], parsed[1], jpg, jpg.with_name(name + ".md"), parent, marked, name in pictures)
        )
    return sorted(out, key=lambda frame: (frame.ms, frame.index))


def _held_elsewhere(root: Path, folder: Path, names: list[str], pages: dict[str, bytes]) -> set[str]:
    """The frames among `names`, whose JPEG the folder lacks, that still have it: evicted to the media store
    or held in the original pool. Only a JPEG that `originals.original_state` finds missing is absent, and only
    when its page names no stored object.

    The pages already read stand in for the companion reads, and one `ArchiveReads` serves every frame, so the
    store binding and the pool marker are read once.
    """
    if not names:
        return set()  # the common case: every JPEG is in the folder, and nothing more is read
    from . import originals
    from .vault import parse_frontmatter

    archive = originals.ArchiveReads(root)
    held: set[str] = set()
    for name in names:
        try:
            relative = (folder.resolve() / name).relative_to(root.resolve()).as_posix()
            # A picture's only companion path is `<name>.md` (`originals.companion_paths`), which the listing read.
            companions = {f"{relative}.md": pages[name]} if name in pages else None
            present = originals.original_state(root, relative, companions=companions, archive=archive).present
            if not present and name in pages:
                # A page that names a stored object had its JPEG offloaded. A process without that store's setting
                # cannot see the object, so the JPEG's state is unknown here, not lost.
                present = "stored_object" in parse_frontmatter(pages[name].decode("utf-8"))[0]
        except Exception:  # noqa: BLE001 - a JPEG whose state cannot be read keeps its frame; only a missing one is lost
            present = True
        if present:
            held.add(name)
    return held


def video_sha256(vault_root: Path, video_path: Path) -> str:
    """The hash of the video's current bytes, as a frame page records it."""
    root = Path(os.path.abspath(vault_root))
    relative = Path(os.path.abspath(video_path)).relative_to(root).as_posix()
    return _content_guard(root, relative)[0]


def recorded_video_sha256(vault_root: Path, sidecar: Path) -> str | None:
    """The `binary_sha256` that a video's page records, or None; it reads the page and never the video."""
    from .vault import parse_frontmatter

    try:
        content, _guard = read_guarded_text(vault_root, sidecar)
        value = parse_frontmatter(content)[0].get("binary_sha256")
    except Exception:  # noqa: BLE001 - an unreadable page records no hash
        return None
    return value if isinstance(value, str) and value else None


def frame_set(vault_root: Path, video_path: Path, *, digest: str | None = None) -> FrameSet:
    """The video's stored frames, split into frames of its current bytes and frames of other bytes.

    The video is hashed only when a stored frame names a hash and the caller gives no `digest`, so a
    video whose frames predate the hash is not read. Raises OSError or ValueError when the video
    cannot be hashed.
    """
    frames = stored_frames(vault_root, video_path)
    if not any(frame.parent_sha256 for frame in frames):
        return FrameSet(digest, tuple(frames), ())
    digest = digest or video_sha256(vault_root, video_path)
    stale = tuple(f for f in frames if f.parent_sha256 is not None and f.parent_sha256 != digest)
    return FrameSet(digest, tuple(f for f in frames if f not in stale), stale)


def missing_times(times: Sequence[float], held: set[int]) -> list[tuple[int, float]]:
    """Each picture-vector time whose millisecond no frame holds → `[(position, time)]` in time order.

    The position is the time's place among the vector times, which is its scene's index.
    """
    ordered = sorted(times)
    return [(position, t) for position, t in enumerate(ordered) if frame_timestamp_ms(t) not in held]


def is_complete(vector_times: Sequence[float], frames: FrameSet) -> bool:
    """A frame set is done when the video has picture vectors and each vector time has a frame."""
    return bool(vector_times) and not frames.stale and not missing_times(vector_times, frames.times())


def frames_to_add(
    candidates: Sequence[tuple[embeddings.Scene, bytes | None, int]], frames: FrameSet, *, redetect: bool = False
) -> list[tuple[embeddings.Scene, bytes | None, int]]:
    """The candidate frames `(scene, jpeg, place)` that a commit writes, each with its index.

    A commit adds a frame only at a time that no frame of the current bytes holds (D5). Re-detection
    also replaces a frame that is no match (`StoredFrame.matched`). A frame at a time that a stored
    frame names takes an index above the highest stored index, so its name is new (D6). A frame at
    any other time takes its place among the scenes as its index; its time makes its name new.
    """
    held = frames.matched_times() if redetect else frames.times()
    occupied = frames.times()
    top = max((frame.index for frame in (*frames.current, *frames.stale)), default=-1)
    out: list[tuple[embeddings.Scene, bytes | None, int]] = []
    for scene, jpeg, place in candidates:
        milliseconds = frame_timestamp_ms(scene.rep_ts)
        if milliseconds in held:
            continue
        if milliseconds in occupied:
            top += 1
            out.append((scene, jpeg, top))
        else:
            out.append((scene, jpeg, place))
    return out


def frames_to_trash(frames: FrameSet, detected_ms: Sequence[int]) -> list[StoredFrame]:
    """The frames of the current bytes that re-detection moves to the trash: each that matches no detected scene.

    A frame matches when it is `StoredFrame.matched` and holds a detected scene's time. A frame at a
    detected time that no matching frame holds yet stays, so no time loses its only frame (D6).
    """
    detected = set(detected_ms)
    matched = frames.matched_times()
    return [
        frame
        for frame in frames.current
        if not (frame.matched and frame.ms in detected) and not (frame.ms in detected and frame.ms not in matched)
    ]


def stored_frames_folder(vault_root: Path, frames: Path) -> str | None:
    """The vault-relative frames folder when a store-mode vault owns it, else None (file mode)."""
    from .vault_store import mode, ownership

    if not mode.store_mode_active(vault_root):
        return None
    try:
        relative = frames.resolve().relative_to(Path(vault_root).resolve()).as_posix()
    except (ValueError, OSError):
        return None
    return relative if ownership.owns_folder(relative) else None


def _clear_in_store(vault_root: Path, frames: Path, frames_rel: str, names: frozenset[str] | None = None) -> int:
    """Clear a video's frames in a store-mode vault: unlink each JPEG, then one commit.

    A frame's JPEG is a binary, whose bytes are on disk, and its sidecar is a stored page. The
    commit deletes every frame sidecar the store holds and the record of every JPEG it unlinked.
    `names`, when given, limits both to those JPEG names. It runs on the store thread, as a media
    sidecar commit does; a thread with no writer and no service to hop to raises before anything is
    unlinked. A kill between the unlinks and the commit leaves the sidecar pages: the next sweep
    drops the records of the gone JPEGs, and reconcile's frame pass clears the pages. Returns the
    number of JPEGs and sidecar pages removed.
    """
    from .vault_store import availability, batch, read, write
    from .vault_store import media as store_media

    if store_media.off_store_thread(vault_root):
        return store_media.on_store_thread(
            vault_root,
            lambda: _clear_in_store(vault_root, frames, frames_rel, names),
            operation="vault_store_clear_scene_frames",
        )

    def chosen(name: str) -> bool:
        return parse_frame_ts(name) is not None and (names is None or name in names)

    writer = availability.page_writer(vault_root)
    with read.snapshot(vault_root) as view:
        sidecars, recorded = _stored_frames(view, frames_rel)
    sidecars = [rel for rel in sidecars if chosen(rel.rsplit("/", 1)[-1][:-3])]
    recorded = {rel for rel in recorded if chosen(rel.rsplit("/", 1)[-1])}
    unlinked: list[str] = []
    if frames.is_dir():
        for jpg in sorted(frames.iterdir()):
            if not chosen(jpg.name):
                continue
            try:
                jpg.unlink()
            except OSError as e:
                log.warning("could not remove stale scene frame %s: %s", jpg.name, e)
                continue
            unlinked.append(jpg.name)
    # A JPEG that stayed keeps its record; one that is gone, by this pass or before it, loses it.
    gone = sorted(recorded - {f"{frames_rel}/{name}" for name in _on_disk(frames)})
    if sidecars or gone:
        batch.commit_batch(
            writer,
            [],
            vault_root=vault_root,
            lifecycle=batch.Lifecycle(
                deletes=tuple(write.PageDelete(rel, absent_ok=True) for rel in sidecars),
                binary_deletes=tuple(write.BinaryDelete(rel, on_disk=True) for rel in gone),
            ),
        )
    return len(unlinked) + len(sidecars)


def _stored_frames(view, frames_rel: str) -> tuple[list[str], set[str]]:
    """The frame sidecar pages that the store holds below ``frames_rel``, and the frame JPEGs that
    it records there, from two range reads of ``view``."""
    prefix = f"{frames_rel}/"
    sidecars = [
        meta.path
        for meta in view.pages(prefix)
        if parse_frame_ts(meta.path[len(prefix):].removesuffix(".md")) is not None
    ]
    recorded = {
        meta.path
        for meta in view.binaries(prefix)
        if parse_frame_ts(meta.path[len(prefix):]) is not None
    }
    return sidecars, recorded


def _on_disk(frames: Path) -> set[str]:
    """The names of the entries still in a frames folder."""
    try:
        return {entry.name for entry in frames.iterdir()}
    except OSError:
        return set()


def clear_scene_frames(vault_root: Path, video_path: Path, names: frozenset[str] | None = None) -> int:
    """Remove the frames this feature owns (`scene-*.jpg` + sidecars) for a video, or only `names`.

    Removed sidecars are purged from the text embedding index so stale rows don't linger. Returns
    the number of files removed. Processing removes only frames of earlier video bytes
    (`remove_scene_frames`); owner re-detection trashes the frames it no longer keeps.
    """
    d = frames_dir_for(video_path)
    frames_rel = stored_frames_folder(vault_root, d)
    if frames_rel is not None:
        return _clear_in_store(vault_root, d, frames_rel, names)
    if not d.is_dir():
        return 0
    removed_sidecars: list[str] = []
    n = 0
    for f in sorted(d.iterdir()):
        if parse_frame_ts(f.name) is None or (names is not None and f.name not in names):
            continue
        for victim in (f, f.with_name(f.name + ".md")):
            if not victim.exists():
                continue
            rel: str | None
            try:
                rel = victim.resolve().relative_to(vault_root.resolve()).as_posix()
            except (ValueError, OSError):
                rel = None
            try:
                victim.unlink()
                n += 1
            except OSError as e:
                log.warning("could not remove stale scene frame %s: %s", victim.name, e)
                continue
            if rel and victim.suffix.lower() == ".md":
                removed_sidecars.append(rel)
    if names is not None:
        # A page whose JPEG is already gone is still one of these frames.
        for name in sorted(names):
            orphan = d / f"{name}.md"
            if (d / name).exists() or not orphan.exists():
                continue
            try:
                orphan.unlink()
                n += 1
                removed_sidecars.append(orphan.resolve().relative_to(vault_root.resolve()).as_posix())
            except (OSError, ValueError) as e:
                log.warning("could not remove stale scene frame %s: %s", orphan.name, e)
    if removed_sidecars:
        index_sync.delete_after_remove(vault_root, removed_sidecars)
    return n


def remove_scene_frames(vault_root: Path, video_path: Path, frames: Sequence[StoredFrame]) -> int:
    """Remove these frames of a changed video, JPEG and page, with their index rows; the caller holds
    the boundary and passes at most `FRAME_BATCH`. Returns the number of files removed."""
    return clear_scene_frames(vault_root, video_path, frozenset(frame.jpg.name for frame in frames))


def linked_frames(vault_root: Path, frames: Sequence[StoredFrame]) -> set[str]:
    """The JPEG names of the frames that another page links to, by the JPEG or by its page."""
    from .vault import find_inbound_wikilinks_many

    root = Path(vault_root)
    targets: dict[str, StoredFrame] = {}
    for frame in frames:
        for path in (frame.jpg, frame.sidecar):
            targets[path.relative_to(root).as_posix()] = frame
    found = find_inbound_wikilinks_many(root, list(targets), held=True)
    linked: set[str] = set()
    for target, links in found.items():
        frame = targets[target]
        own = frame.sidecar.relative_to(root).as_posix()
        if any(link.path != own for link in links):
            linked.add(frame.jpg.name)
    return linked


def trash_scene_frame(vault_root: Path, frame: StoredFrame) -> bool:
    """Move one frame's JPEG and page to the vault trash under one name, as `delete_file` does; the
    caller holds the boundary. False, with nothing moved, when a page links to the JPEG."""
    from . import delete_file, graph_sync

    root = Path(vault_root)
    # One clock names both halves. The JPEG goes first: a page moved first takes the JPEG's companion
    # slot, and the JPEG then gets another name. Links to a frame mostly name its JPEG; a link made to
    # the page since the caller's check refuses the page alone, and that error reports the frame as stayed.
    now = dt.datetime.now()
    for first, path in ((True, frame.jpg), (False, frame.sidecar)):
        rel = path.relative_to(root).as_posix()
        try:
            # Nobody waits on this background trash, so it leaves graph repair queued. Without the waiver,
            # a long run outgrows the graph debt record and each frame joins a whole-graph rebuild in its hold.
            with graph_sync.standalone_join_waived():
                delete_file.delete_file(root, path=rel, confirm=True, now=now, _scene_frame=True)
        except delete_file.DeleteFileError as error:
            if error.code == "NOT_FOUND":
                continue  # the other half of a frame whose page or JPEG is already gone
            if error.code == "INBOUND_LINKS" and first:
                return False
            raise
    return True


def list_scene_frame_children(vault_root: Path, video_path: Path) -> list[str]:
    """Vault-relative rel paths of this video's owned frame files (jpg + `.md`
    sidecar), read-only. Mirrors `clear_scene_frames`' iteration without
    deleting -- for a caller that needs to know what a deletion is about to
    remove (e.g. watcher self-delete suppression) before it happens. No-op
    (empty list) when no `.frames/` directory exists.
    """
    d = frames_dir_for(video_path)
    frames_rel = stored_frames_folder(vault_root, d)
    if frames_rel is not None:
        # The store holds each sidecar page and records each JPEG; the folder on disk may trail it.
        from .vault_store import read

        with read.snapshot(vault_root) as view:
            sidecars, recorded = _stored_frames(view, frames_rel)
        return sorted({*sidecars, *recorded})
    if not d.is_dir():
        return []
    out: list[str] = []
    for f in sorted(d.iterdir()):
        if parse_frame_ts(f.name) is None:
            continue
        for child in (f, f.with_name(f.name + ".md")):
            if not child.exists():
                continue
            try:
                rel = child.resolve().relative_to(vault_root.resolve()).as_posix()
            except (ValueError, OSError):
                continue
            out.append(rel)
    return out


def _save_jpeg(img, target: BinaryIO) -> None:
    """Downscale (longest side ≤ JPEG_MAX_SIDE) and save as JPEG."""
    w, h = img.size
    scale = JPEG_MAX_SIDE / max(w, h)
    if scale < 1.0:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    converted = img.convert("RGB")
    try:
        converted.save(target, format="JPEG", quality=JPEG_QUALITY)
        return
    except TypeError:
        # Pillow accepts a binary file object. A few compatible encoders and
        # lightweight test doubles accept only a pathname, so give them a
        # private non-canonical path and copy those reviewed bytes into the
        # spool. Nothing under the vault is visible before the held batch.
        target.seek(0)
        target.truncate()
    with tempfile.TemporaryDirectory(prefix="exomem-scene-frame-") as directory:
        stage = Path(directory) / "frame.jpg"
        converted.save(str(stage), format="JPEG", quality=JPEG_QUALITY)
        with stage.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                target.write(chunk)


def _format_mmss(ts: float) -> str:
    total = int(ts)
    return f"{total // 60:02d}:{total % 60:02d}"


def _content_guard(
    vault_root: Path,
    relative: str,
    known_sha256: str | None = None,
) -> tuple[str, PathGuard, PathGuard]:
    """Hash one parent and return cheap identity plus completion guards.

    With `known_sha256`, a hash that the caller took earlier in its job, the parent is not read
    again: the content guard re-reads the bytes when the frames publish and refuses other bytes.
    """
    from . import originals

    shared = originals.pooled(vault_root, vault_root / relative)
    if shared is not None:
        # A shared original has no file at its path. Its identity is the immutable pool object
        # that its filing binds, and the exact bytes of that filing guard the binding.
        raw, guard = read_guarded_bytes(vault_root, shared.sidecar_path)
        if shared.binary_sha256 is None or hashlib.sha256(raw).hexdigest() != shared.sidecar_hash:
            raise ValueError("the filing of a shared original changed while it was read")
        return shared.binary_sha256, guard, guard
    stable = PathGuard.capture(vault_root, relative, leaf_policy="stable")
    if known_sha256 is not None:
        size = os.stat(vault_root / relative, follow_symlinks=False).st_size
        return (
            known_sha256,
            stable,
            PathGuard.capture(
                vault_root,
                relative,
                leaf_policy="content",
                expected_content_hash=known_sha256,
                expected_content_size=size,
            ),
        )
    digest = hashlib.sha256()
    size = 0
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(vault_root / relative, flags)
    try:
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    finally:
        os.close(descriptor)
    stable.recheck(vault_root)
    value = digest.hexdigest()
    return (
        value,
        stable,
        PathGuard.capture(
            vault_root,
            relative,
            leaf_policy="content",
            expected_content_hash=value,
            expected_content_size=size,
        ),
    )


def encode_jpeg(image: object) -> bytes | None:
    """A decoded frame as the JPEG bytes that `prepare_scene_frames` writes; None when it fails to encode.

    The worker encodes each decode batch here and then releases the batch's images, so only JPEG
    bytes grow with the frame count. The media child encodes, and the serving process prepares from
    the bytes, because only the serving process can commit a store-mode vault's frames.
    """
    buffer = io.BytesIO()
    try:
        _save_jpeg(image, buffer)
    except Exception as error:  # noqa: BLE001 - one bad frame must not block the rest
        log.warning("scene frame encoding failed: %s", error)
        return None
    return buffer.getvalue()


def _spooled_jpeg(img) -> tuple[tempfile.SpooledTemporaryFile[bytes], int, str]:
    """Spool a frame's JPEG: encode a decoded image, or take bytes that `encode_jpeg` already encoded."""
    if img is None:
        raise ValueError("the scene frame was not encoded")
    stream = tempfile.SpooledTemporaryFile(max_size=_JPEG_SPOOL_MEMORY_BYTES, mode="w+b")
    try:
        if isinstance(img, bytes):
            stream.write(img)
        else:
            _save_jpeg(img, stream)
        size = stream.tell()
        stream.seek(0)
        digest = hashlib.sha256()
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
        stream.seek(0)
        return stream, size, digest.hexdigest()
    except BaseException:
        stream.close()
        raise


def _has_owned_scene_frames(video_path: Path) -> bool:
    directory = frames_dir_for(video_path)
    try:
        return directory.is_dir() and any(
            parse_frame_ts(
                child.name[:-3] if child.name.casefold().endswith(".md") else child.name
            )
            is not None
            for child in directory.iterdir()
        )
    except OSError:
        return True


@dataclass
class PreparedSceneFrames:
    """Scene frames encoded and rendered with no vault boundary held, waiting for their commit.

    Encoding a frame and rendering its sidecar need no vault state, so they run before any
    boundary is taken; `commit_scene_frames` then holds the boundary only to publish them. A
    caller that does not commit must `close()` it to release the spooled JPEG bytes.
    """

    root: Path
    video: Path
    video_rel: str
    parent_identity_guard: PathGuard
    parent_content_guard: PathGuard
    parent_clip_samples: tuple[projected_retrieval.ProjectionClipSample, ...] | None
    writes: list[PlannedWrite]
    written: list[tuple[Path, Path]]
    streams: list[tempfile.SpooledTemporaryFile[bytes]]

    def close(self) -> None:
        for stream in self.streams:
            stream.close()

    def drop_reserved(self) -> None:
        """Drop each frame pair whose sidecar path a moved page still claims; the boundary is held.

        A frame pair that moved away still claims these names, so its old links never reach a
        re-extracted frame; that one frame is skipped. A move can land after preparation and no
        commit guard rechecks a reservation, so this reads the newest claims inside the hold.
        """
        kept: list[tuple[Path, Path]] = []
        for jpg, sidecar in self.written:
            try:
                prior_claims.require_unreserved(self.root, sidecar.relative_to(self.root).as_posix())
            except Exception as error:  # noqa: BLE001 - keep per-frame isolation
                log.warning("scene frame companion failed for %s: %s", jpg.name, error)
                continue
            kept.append((jpg, sidecar))
        if len(kept) == len(self.written):
            return
        paths = {path for pair in kept for path in pair}
        self.writes = [write for write in self.writes if write.path in paths]
        self.written = kept


def prepare_scene_frames(
    vault_root: Path,
    video_path: Path,
    scenes_with_images: list[tuple[embeddings.Scene, object]],
    *,
    parent_clip_samples: tuple[projected_retrieval.ProjectionClipSample, ...] | None = None,
    indices: Sequence[int] | None = None,
    today: dt.date | None = None,
    video_sha256: str | None = None,
) -> PreparedSceneFrames | None:
    """Encode one JPEG and render one pending sidecar per scene, holding no vault boundary.

    `indices` names each frame's index (`scene-<NNN>`): its scene's place in the detection, or a
    number above every stored index for a frame that replaces an unmarked one. By default the
    scenes are numbered in order. `video_sha256` is the video's hash when the caller took it in
    this job; the video is then not read again for each batch.

    Returns None when the video cannot be hashed or no frame could be prepared. Encoding failures
    are per-frame soft failures. The parent video's content hash is taken here; the commit's
    guards prove the video unchanged when the frames publish, and the commit drops the frames
    whose names a moved page still claims (`PreparedSceneFrames.drop_reserved`).
    """
    root = Path(os.path.abspath(vault_root))
    try:
        canonical_video = Path(os.path.abspath(video_path))
        video_rel = canonical_video.relative_to(root).as_posix()
        parent_sha256, parent_identity_guard, parent_content_guard = _content_guard(
            root, video_rel, video_sha256
        )
    except (ValueError, OSError) as e:
        log.warning("scene frames skipped for %s: %s", video_path.name, e)
        return None
    if parent_clip_samples is not None:
        if type(parent_clip_samples) is not tuple or any(
            not isinstance(sample, projected_retrieval.ProjectionClipSample)
            for sample in parent_clip_samples
        ):
            raise ValueError("parent CLIP samples must be a finite immutable tuple")
        expected_timestamps = tuple(
            frame_timestamp_ms(scene.rep_ts) for scene, _image in scenes_with_images
        )
        if (
            tuple(sample.frame_timestamp_ms for sample in parent_clip_samples)
            != expected_timestamps
        ):
            raise ValueError("parent CLIP samples do not match the scene frame set")
    d = frames_dir_for(canonical_video)
    # Tag context from <managed root>/Evidence/<scope>/<category>/… (same derivation
    # as preserve.ensure_media_sidecar).
    parts = video_rel.split("/")
    scope = parts[2] if len(parts) > 2 else "evidence"
    category = parts[3] if len(parts) > 3 else "uncategorized"
    date_iso = (today or dt.date.today()).isoformat()
    writes: list[PlannedWrite] = []
    out: list[tuple[Path, Path]] = []
    streams: list[tempfile.SpooledTemporaryFile[bytes]] = []
    if indices is not None and len(indices) != len(scenes_with_images):
        raise ValueError("scene frame indices do not match the scene frame set")
    for position, (scene, img) in enumerate(scenes_with_images):
        i = position if indices is None else indices[position]
        try:
            timestamp_ms = frame_timestamp_ms(scene.rep_ts)
            name = _frame_filename_ms(i, timestamp_ms)
            stream, artifact_size, artifact_sha256 = _spooled_jpeg(img)
        except Exception as e:  # noqa: BLE001 — one bad frame must not block the rest
            log.warning("scene frame preparation failed for scene %d: %s", i, e)
            continue
        jpg = d / name
        sidecar = jpg.with_name(name + ".md")
        artifact_rel = jpg.relative_to(root).as_posix()
        try:
            md = _render_sidecar(
                artifact_name=name,
                scope=scope,
                category=category,
                date_iso=date_iso,
                description=(
                    f"Scene frame of `{canonical_video.name}` at "
                    f"{_format_mmss(timestamp_ms / 1000.0)} "
                    f"(parent: {video_rel})."
                ),
                media_type="image",
                evidence_file=artifact_rel,
                extracted_by="pending",
                parent_media=video_rel,
                frame_ts=timestamp_ms / 1000.0,
                frame_clock=FRAME_CLOCK,
                binary_sha256=artifact_sha256,
                binary_size=artifact_size,
                governance_artifact_path=artifact_rel,
                governance_artifact_sha256=artifact_sha256,
                governance_artifact_size=artifact_size,
                governance_parent_path=video_rel,
                governance_parent_sha256=parent_sha256,
                governance_frame_timestamp_ms=timestamp_ms,
            )
        except Exception as error:  # noqa: BLE001 - keep per-frame isolation
            stream.close()
            log.warning("scene frame companion failed for %s: %s", name, error)
            continue
        streams.append(stream)
        writes.append(
            PlannedWrite(
                path=jpg,
                content=PreparedBinaryContent(stream, artifact_size, artifact_sha256),
                create_only=True,
                expected_hash=MISSING_CONTENT_HASH,
            )
        )
        writes.append(
            PlannedWrite(
                path=sidecar,
                content=md,
                create_only=True,
                expected_hash=MISSING_CONTENT_HASH,
            )
        )
        out.append((jpg, sidecar))
    if not writes:
        return None
    return PreparedSceneFrames(
        root, canonical_video, video_rel, parent_identity_guard, parent_content_guard,
        parent_clip_samples, writes, out, streams,
    )


def commit_scene_frames(
    prepared: PreparedSceneFrames,
    *,
    deferred: bool = False,
    publication_intents_out: list[object] | None = None,
) -> tuple[list[tuple[Path, Path]], DeferredGraphCompletion | None]:
    """Publish prepared frames; the caller holds the vault boundary and closes ``prepared``.

    Returns the committed `[(jpg_path, sidecar_path)]` and, when ``deferred``, the handoff whose
    fan-out the caller completes after releasing the boundary (the commit then fans nothing out
    and registers its watcher self-writes in ``publication_intents_out``). Fresh JPEG bytes and
    their sidecars share one held rollback set. When the caller supplied the scene sampler's
    canonical parent CLIP samples, exact-v4 binds them to the unchanged parent sidecar in that
    same successor. Outside exact-v4 the commit adds the frames and removes none. Exact-v4 refuses
    an existing frame set until removal publication has its own atomic successor protocol. It first drops the frames whose names a
    moved page claims (`PreparedSceneFrames.drop_reserved`), and commits nothing, clearing no
    earlier frame set, when none remain. A batch failure soft-fails to `[]`; exact-v4 catalog
    refusal/uncertainty is surfaced to the caller.
    """
    from .governance import catalog_publication, graph_producer
    from .vault_store import mode as store_mode

    root = prepared.root
    prepared.drop_reserved()
    if not prepared.writes:
        return [], None
    writes = prepared.writes
    clip_replacements: tuple[catalog_publication.ClipMeasurementReplacement, ...] = ()
    parent_sidecar_guard: PathGuard | None = None
    if prepared.parent_clip_samples is not None:
        # Read with the boundary held, so the binding names the sidecar bytes that publish with it.
        parent_sidecar_rel = f"{prepared.video_rel}.md"
        parent_source, parent_sidecar_guard = read_guarded_text(root, root / parent_sidecar_rel)
        clip_replacements = (
            catalog_publication.ClipMeasurementReplacement(
                item_identity=parent_sidecar_rel,
                content_hash=content_hash(parent_source),
                samples=prepared.parent_clip_samples,
            ),
        )

    def graph_replacement_provider():
        return graph_producer.replacements_for_planned_markdown(
            root,
            before_corpus=semantic_contract.build_corpus_context(root),
            writes=tuple(writes),
        )

    handoff: DeferredGraphCompletion | None = None
    intent_count = len(publication_intents_out) if publication_intents_out is not None else 0
    try:
        try:
            prepared_catalog = catalog_publication.prepare_planned_markdown_batch(
                root,
                writes=tuple(writes),
                clip_replacements=clip_replacements,
                graph_replacement_provider=graph_replacement_provider,
            )
        except catalog_publication.CatalogPublicationError as error:
            raise catalog_publication.CatalogCommitError(
                "GOVERNANCE_CATALOG_PUBLICATION_BLOCKED",
                str(error),
            ) from error
        if prepared_catalog is not None and _has_owned_scene_frames(prepared.video):
            raise catalog_publication.CatalogCommitError(
                "GOVERNANCE_CATALOG_PUBLICATION_BLOCKED",
                "exact-v4 scene-frame replacement requires a removal successor",
            )
        # Outside exact-v4 a commit only adds: the caller removed the frames of earlier bytes first
        # (`remove_scene_frames`), and frames of the current bytes stay (keep-every-slide-change D5).
        batch_kwargs: dict[str, object] = {}
        if deferred:
            batch_kwargs["post_commit_fanout"] = False
            # A store-mode batch commits its graph rows with its pages, so nothing is deferred.
            if not store_mode.store_mode_active(root):
                batch_kwargs["defer_graph_completion"] = True
                batch_kwargs["publication_intents_out"] = publication_intents_out
        written = batch_atomic_write(
            writes,
            vault_root=root,
            required_guards=(
                prepared.parent_identity_guard,
                *((parent_sidecar_guard,) if parent_sidecar_guard is not None else ()),
            ),
            completion_guards=(
                prepared.parent_content_guard,
                *((parent_sidecar_guard,) if parent_sidecar_guard is not None else ()),
            ),
            **batch_kwargs,
        )
        if deferred:
            handoff = (
                written
                if isinstance(written, DeferredGraphCompletion)
                else DeferredGraphCompletion(tuple(written), None, None)
            )
        try:
            catalog_publication.publish_markdown_batch(prepared_catalog)
        except catalog_publication.CatalogPublicationError as error:
            if publication_intents_out is not None and len(publication_intents_out) > intent_count:
                from . import file_watcher

                # The caller never completes this batch's fan-out, so its self-write suppression ends here.
                file_watcher.abort_publication_intents(
                    publication_intents_out[intent_count:],
                    force_paths=[write.path for write in writes],
                )
            raise catalog_publication.CatalogCommitError(
                "GOVERNANCE_CATALOG_PUBLICATION_UNCERTAIN",
                str(error),
            ) from error
    except catalog_publication.CatalogCommitError:
        raise
    except Exception as e:  # noqa: BLE001 — sidecars are the findability layer, not the vectors
        log.warning("scene frame batch write failed for %s: %s", prepared.video.name, e)
        return [], None
    return prepared.written, handoff


def write_scene_frames(
    vault_root: Path,
    video_path: Path,
    scenes_with_images: list[tuple[embeddings.Scene, object]],
    *,
    parent_clip_samples: tuple[projected_retrieval.ProjectionClipSample, ...] | None = None,
    indices: Sequence[int] | None = None,
    today: dt.date | None = None,
    video_sha256: str | None = None,
) -> list[tuple[Path, Path]]:
    """Persist one JPEG + pending sidecar per scene → `[(jpg_path, sidecar_path)]`.

    The synchronous form: it prepares, commits and fans out in the caller's own boundary
    context. The media worker prepares before it takes the boundary and completes the fan-out
    after releasing it (`prepare_scene_frames`, `commit_scene_frames`).
    """
    from .vault_store import media as store_media

    if store_media.off_store_thread(vault_root):
        # A store-mode vault commits the frames and their sidecars on the store thread, as the
        # media sidecar commit does, inside the vault boundary that the store thread takes.
        return store_media.on_store_thread(
            vault_root,
            lambda: write_scene_frames(
                vault_root,
                video_path,
                scenes_with_images,
                parent_clip_samples=parent_clip_samples,
                indices=indices,
                today=today,
                video_sha256=video_sha256,
            ),
            operation="background_media_scene_frame_commit",
        )
    prepared = prepare_scene_frames(
        vault_root,
        video_path,
        scenes_with_images,
        parent_clip_samples=parent_clip_samples,
        indices=indices,
        today=today,
        video_sha256=video_sha256,
    )
    if prepared is None:
        return []
    try:
        written, _handoff = commit_scene_frames(prepared)
    finally:
        prepared.close()
    return written


def nearest_frame(vault_root: Path, video_rel: str, ts: float) -> tuple[str, float] | None:
    """The persisted frame nearest `ts` for a video → `(jpg_rel, frame_ts)`, or None.

    Resolved purely from filenames (no index) — used by `find` to attach a
    viewable frame to a CLIP-lane video hit. Where two frames share a time, the one with the
    higher index wins: re-detection gave it to the frame that replaced an unmarked one.
    """
    d = vault_root / (video_rel + FRAMES_DIR_SUFFIX)
    if not d.is_dir():
        return None
    best: tuple[float, int, str, float] | None = None
    try:
        entries = list(d.iterdir())
    except OSError:
        return None
    for f in entries:
        parsed = parse_frame_name(f.name)
        if parsed is None:
            continue
        index, milliseconds = parsed
        fts = milliseconds / 1000.0
        key = (abs(fts - ts), -index, f.name, fts)
        if best is None or key < best:
            best = key
    if best is None:
        return None
    return f"{video_rel}{FRAMES_DIR_SUFFIX}/{best[2]}", best[3]
