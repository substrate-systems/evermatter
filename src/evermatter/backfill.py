"""Bulk media back-fill — make pre-existing KB binaries searchable.

`evermatter backfill-media` walks the whole managed root tree (not just
`Evidence/`), and for every media file (image/audio/video/pdf):
  1. writes a `.md` sidecar if missing — so `find()` can surface it (a CLIP/text match maps
     to `<file>.md`, which must exist);
  2. extracts text (OCR / ASR / PDF) if not already done — text-searchable;
  3. CLIP-embeds images — searchable by visual content.

Coverage is the whole KB so a binary filed anywhere a note can live (an invoice
under `Finance/`, a screenshot under `Sources/`) becomes searchable — not only
the `Evidence/` claim-backing tree. Config/cruft dirs are pruned
(`vault.VAULT_SCAN_SKIP_DIRS`).

Idempotent: re-running only does outstanding work. Runs on CPU or GPU (engines auto-detect).
The *incremental* path (new uploads) is handled live by the server; this is the deliberate
one-shot pass over content that predates the feature — or for a friend's existing vault.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import asdict, dataclass
from functools import partial
from itertools import chain
from pathlib import Path

from . import (
    embeddings,
    extract,
    index_sync,
    media_engines,
    media_jobs,
    media_store,
    media_types,
    preserve,
    prior_claims,
    prior_extraction,
    recall_policy,
    rename_journal,
    runtime_resources,
    scene_frames,
    semantic_segments,
    speaker_names,
)
from .kbdir import managed_root, managed_root_label, outside_managed_root
from .vault import (
    MISSING_CONTENT_HASH,
    VAULT_SCAN_SKIP_DIRS,
    FrontmatterError,
    PathGuard,
    PathGuardError,
    PlannedWrite,
    in_append_only_tree,
    parse_frontmatter,
    post_commit_batch_fanout,
    read_frontmatter_header,
    read_guarded_text,
)

log = logging.getLogger(__name__)

_EXTRACTED_BY_RE = re.compile(r"(?m)^extracted_by:\s*(.+?)\s*$")
_NOT_DONE = {"none", "pending"}
# Each bulk queue lookup uses one SQLite parameter per binary.
_REQUEST_LOOKUP_BATCH = 128


def iter_kb_files(root: Path, *, subtree: bool = False):
    """Yield every file under `root`, pruning config/cruft/index dirs.

    Replaces a bare `rglob("*")` so a whole-KB walk never descends into
    `.git`, the embedding sqlite dir, `_Schema`, etc. (`VAULT_SCAN_SKIP_DIRS`).
    Shared with the live media worker's KB scans.

    `root` is the managed root unless `subtree` says it is a folder below it. In a `root` vault the
    managed root's own entries then skip what `kbdir.outside_managed_root` names, so that no scan
    here, and no sidecar a scan leads to, reaches content outside the managed root.
    """
    stack = [root]
    while stack:
        d = stack.pop()
        top = d is root and not subtree
        try:
            children = list(d.iterdir())
        except OSError:
            continue
        for child in children:
            if top and outside_managed_root(child.name):
                continue
            if child.is_dir():
                if child.name not in VAULT_SCAN_SKIP_DIRS:
                    stack.append(child)
            elif child.is_file():
                yield child


def _iter_media_files(vault_root: Path, root: Path):
    """Yield media files under `root` (pruned walk), then the shared originals that no file holds.
    `.md` sidecars and other non-media files are filtered out by `extract.media_type_for`."""
    from . import media_processing

    shared = (item.path for item in media_processing.unplaced_originals(vault_root) if item.local_path is not None)
    for f in chain(iter_kb_files(root), shared):
        if extract.media_type_for(f):
            yield f


def _sidecar_for(binary: Path) -> Path:
    name = binary.name
    if name.lower().endswith(".md"):
        return binary.with_name(name[:-3] + "-notes.md")
    return binary.with_name(name + ".md")


def _is_automatic_media_candidate(vault_root: Path, binary: Path) -> bool:
    """Whether a media path may receive automatic recall-derived work.

    A renamed import file that no Source page binds yet is left for the next `apply` to settle.
    """
    return not rename_journal.is_held(vault_root, binary) and not recall_policy.is_structured_only_path(
        vault_root, _sidecar_for(binary)
    )


def _purge_suppressed_clip(clip_index, vault_root: Path, binary: Path) -> None:
    try:
        sidecar = _sidecar_for(binary).relative_to(vault_root).as_posix()
    except ValueError:
        return
    clip_index.purge_markdown_paths_if_present([sidecar])


def _extracted_engine(sidecar: Path) -> str | None:
    """The sidecar's raw `extracted_by:` value, or None when absent/unreadable."""
    try:
        head = sidecar.read_text("utf-8")[:800]
    except OSError:
        return None
    m = _EXTRACTED_BY_RE.search(head)
    return m.group(1).strip() if m else None


def _ocr_done(sidecar: Path) -> bool:
    """True if the sidecar already has extracted text (a real engine in extracted_by)."""
    v = _extracted_engine(sidecar)
    return v is not None and v not in _NOT_DONE and not v.startswith("failed:")


def _tracks_are_the_labels(page: str) -> bool:
    """Whether the page declares its recording's tracks and each is single-voice: a track's name is then
    its speaker's label, and the diarizer has nothing to split, so no reading of it carries `+diarized`."""
    tracks = preserve.declared_speech_tracks(page)
    return bool(tracks) and all(track.single_voice for track in tracks)


def _needs_rediarize(sidecar: Path, media_type: str | None) -> bool:
    """True for an audio/video sidecar transcribed BEFORE diarization was enabled: a
    completed ASR engine (not pending/failed/no-audio) without the `+diarized` marker —
    that marker is the re-diarize done-state, which keeps the pass idempotent. A recording of
    single-voice tracks is done once its page is read by them or holds speakers: names that a person
    gave those speakers must survive the pass."""
    if media_type not in ("audio", "video"):
        return False
    v = _extracted_engine(sidecar)
    if v is None or v in _NOT_DONE or v.startswith("failed:") or v == "no-audio":
        return False
    if v.endswith("+diarized"):
        return False
    page = sidecar.read_text("utf-8")
    return not (_tracks_are_the_labels(page) and ("+tracks" in v or parse_frontmatter(page)[0].get("speakers")))


def _person_named_speakers(sidecar: Path) -> bool:
    """True when a person named a speaker on the page: a re-reading would label that speaker `Speaker A` again."""
    return any(
        entry["basis"] == speaker_names.BASIS_PERSON
        for entry in prior_extraction.names_of(sidecar.read_text("utf-8"))
    )


def _needs_retime(sidecar: Path, media_type: str | None, *, diarize: bool | None = None) -> bool:
    """True for an audio/video sidecar transcribed BEFORE timed transcripts: a
    completed ASR engine (not pending/failed/no-audio) without the `+timed`
    marker — that marker is the re-time done-state, keeping the pass idempotent. The pass then leaves alone
    a page whose speakers a person named (`_person_named_speakers`)."""
    if media_type not in ("audio", "video"):
        return False
    v = _extracted_engine(sidecar)
    if v is None or v in _NOT_DONE or v.startswith("failed:") or v == "no-audio":
        return False
    if "+timed" in v:
        return False  # already timed — the done-marker
    # A diarized transcript can only be re-timed with diarization ACTIVE: a plain
    # re-extraction would DROP the speaker labels the sidecar already holds.
    # Refuse rather than silently downgrade — the user re-runs with EVERMATTER_DIARIZE
    # (or --rediarize), which regenerates the labels alongside the timestamps.
    if v.endswith("+diarized") and not (extract._diarize_enabled() if diarize is None else diarize):
        return False
    return True


def _is_frame_child(sidecar: Path) -> bool:
    """True for a scene-frame child sidecar (`preserve.is_scene_frame`). Such images never
    get their own ClipIndex rows — the parent video's per-scene vectors own visual
    search — but they DO get sidecars/OCR like any image."""
    try:
        return preserve.is_scene_frame(sidecar.read_text("utf-8"))
    except OSError:
        return False


def _scene_frame_options(sidecar: Path) -> dict[str, bool]:
    """The `extract_text` option that keeps the second OCR reader off a video's scene frame."""
    return {"scene_frame": True} if _is_frame_child(sidecar) else {}


def _scenes_done(vault_root: Path, video: Path, rel: str, clip_index) -> bool:
    """True when the video has picture vectors and each vector time has a frame of its current bytes.

    The bytes are those the video's page records, so the check reads stored values and never hashes
    the video; processing the video hashes it before it removes a frame.
    """
    vector_times = clip_index.frame_timestamps(rel)
    if not vector_times:
        return False
    try:
        frames = scene_frames.frame_set(
            vault_root, video, digest=scene_frames.recorded_video_sha256(vault_root, _sidecar_for(video))
        )
    except (OSError, ValueError):
        return False  # a video that cannot be read is not done; processing it reports why
    return scene_frames.is_complete(vector_times, frames)


def _commit_scene_work(vault_root: Path, video: Path, work) -> list[tuple[Path, Path]]:
    """Commit a video's scene work by the worker's rules (`scene_work.commit`, D5), file mode only.

    A failed batch stops the rest. `backfill-media` never trashes a frame.
    """
    from . import scene_work

    def remove(chunk: list) -> bool:
        scene_frames.remove_scene_frames(vault_root, video, chunk)
        return True

    def add(batch: list, digest: str | None) -> list[tuple[Path, Path]] | None:
        out = scene_frames.write_scene_frames(
            vault_root,
            video,
            [(scene, jpeg) for scene, jpeg, _index in batch],
            parent_clip_samples=work.clip_samples if work.exact_v4 else None,
            indices=[index for _scene, _jpeg, index in batch],
            video_sha256=digest,
        )
        # A batch of frames that could not be encoded writes nothing and is no failure.
        return out if out or all(jpeg is None for _scene, jpeg, _index in batch) else None

    return scene_work.commit(vault_root, video, work, remove=remove, add=add).written


@dataclass
class BackfillStats:
    scanned: int = 0
    sidecars_created: int = 0
    extracted: int = 0
    extract_failed: int = 0
    rediarized: int = 0
    retimed: int = 0
    clip_indexed: int = 0
    scene_frames_written: int = 0
    skipped: int = 0
    artifact_pages_created: int = 0


def _iter_unpaged_artifacts(vault_root: Path, root: Path):
    """Yield stored non-media artifacts that have no page beside them.

    Media is excluded because `ensure_media_sidecar` and reconciliation already
    own those. `.md` files are excluded because a markdown file in an
    append-only tree is either a page already or an artifact whose page is
    `<stem>-notes.md`, and the latter is handled by the same helper.
    """
    for candidate in iter_kb_files(root):
        if extract.media_type_for(candidate):
            continue
        rel = candidate.relative_to(vault_root).as_posix()
        if in_append_only_tree(rel) is None:
            continue
        if candidate.name.lower().endswith(".md"):
            continue
        if _sidecar_for(candidate).exists() or rename_journal.is_held(vault_root, candidate):
            continue
        yield candidate


def backfill_artifact_pages(
    vault_root: Path, *, dry_run: bool = False, log_fn=log.info
) -> int:
    """Give every stored non-media artifact the page that makes it citable.

    Whether an artifact received a page used to depend on whether its extension
    was extractable, so a `.csv`, `.eml`, or `.json` preserved earlier has bytes
    and nothing else. `backfill_media` cannot reach them — it walks media files
    only — and without a page they are absent from find, from the graph, and
    from every `sources:` citation. Idempotent.
    """
    kb = managed_root(vault_root)
    if not kb.is_dir():
        return 0
    created = 0
    for artifact in _iter_unpaged_artifacts(vault_root, kb):
        rel = artifact.relative_to(vault_root).as_posix()
        if dry_run:
            log_fn(f"would write a page for {rel}")
            created += 1
            continue
        try:
            _, wrote = preserve.ensure_artifact_page(vault_root, artifact)
        except (OSError, ValueError) as error:
            log_fn(f"could not write a page for {rel}: {error}")
            continue
        if wrote:
            created += 1
            log_fn(f"wrote a page for {rel}")
    return created


class _BackfillSuperseded(Exception):
    """A newer sidecar or queued extraction owns publication."""


def _publish_speech_backfill(
    vault_root: Path, writes: tuple[PlannedWrite, ...], *, binary: Path, sidecar_guard: PathGuard,
) -> list[Path]:
    """Publish only while the request and sidecar still match the extraction's basis."""
    from .vault_store import media as store_media
    from .writer_lease import get_manager

    manager = get_manager()
    operation = "backfill_speech_commit"
    intents: list[object] = []

    def commit() -> list[Path]:
        try:
            sidecar_guard.recheck(vault_root)
        except PathGuardError as error:
            raise _BackfillSuperseded from error
        # The batch lookup avoids needless decode. Recheck the exact job here because
        # a foreground request can queue it during decoding without changing the page.
        if media_jobs.job_store_path(vault_root).is_file():
            store = media_jobs.MediaJobStore(vault_root, create=False)
            if store.explicit_speech_requests((binary,)):
                raise _BackfillSuperseded
        written = preserve.commit_media_sidecar_writes(
            vault_root, writes, post_commit_fanout=False, publication_intents_out=intents,
        )
        assert isinstance(written, list)
        return written

    manager.yield_to_waiting_writes(vault_root)
    written: list[Path] = []
    completed = False
    try:
        written = store_media.holding_boundary(
            vault_root, operation, commit,
            lambda: manager.mutation_guard(vault_root, operation=operation, holder_kind="background"),
        )
        completed = post_commit_batch_fanout(
            vault_root, written, None, None, publication_intents=intents,
            created_paths=[write.path for write in writes if write.create_only or write.expected_hash == MISSING_CONTENT_HASH],
        )
    finally:
        if not completed and intents:
            from . import file_watcher

            file_watcher.abort_publication_intents(intents, force_paths=written or [write.path for write in writes])
    return written


def backfill_media(
    vault_root: Path,
    *,
    do_ocr: bool = True,
    do_clip: bool = True,
    rediarize: bool = False,
    retime: bool = False,
    dry_run: bool = False,
    log_fn=log.info,
) -> BackfillStats:
    """Back-fill sidecars + text + CLIP for every media file under <managed root>/. Idempotent.

    `rediarize` re-extracts audio/video whose transcript predates diarization (a completed
    ASR engine without `+diarized`) so they gain labeled turns + `speakers:` frontmatter.
    `retime` re-extracts audio/video whose transcript predates timed transcripts (no
    `+timed` marker) so they gain per-segment `[m:ss]` lines — the substrate for
    semantic segmentation. One re-extraction serves both flags when both are requested.
    """
    stats = BackfillStats()
    kb = managed_root(vault_root)
    if not kb.is_dir():
        log_fn(f"no {managed_root_label()} directory; nothing to back-fill")
        return stats
    # Non-media artifacts first: it is a cheap metadata pass, and it makes them
    # citable even if the expensive extraction below is disabled or fails.
    stats.artifact_pages_created = backfill_artifact_pages(
        vault_root, dry_run=dry_run, log_fn=log_fn
    )
    diarize_default = extract._diarize_enabled()
    if rediarize and not diarize_default:
        log_fn(
            "EVERMATTER_DIARIZE is off; re-diarizing only recordings that request speaker labels"
        )
    if retime and not semantic_segments.semantic_segments_enabled():
        log_fn(
            "--retime requested but EVERMATTER_SEMANTIC_SEGMENTS is not enabled; "
            "skipping re-timing (set EVERMATTER_SEMANTIC_SEGMENTS=1)"
        )
        retime = False
    # Warm the text-embedding model BEFORE any A/V extraction runs. Diarization
    # loads speechbrain, whose import poisons a LATER first-import of bge
    # (sentence-transformers) in the same process — flipping embeddings to
    # soft-disabled so the re-embed (and semantic-segment chunks) silently never
    # happens. Establishing bge's import first (as the service does at boot)
    # sidesteps the ordering hazard. Best-effort: embeddings stay soft.
    if (do_ocr or rediarize or retime) and not os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
        try:
            embeddings.get_model()
        except Exception:  # noqa: BLE001 — warm-up is best-effort
            log.warning("embedding warm-up failed; re-embedding may be skipped this run")
    # Fast media first (image/pdf OCR is quick) so screenshots/docs are searchable in
    # minutes; slow A/V transcription (Whisper) runs last instead of starving the queue.
    _order = {"image": 0, "pdf": 1, "audio": 2, "video": 3}
    files: list[Path] = []
    suppressed_sidecars: list[str] = []
    for media in _iter_media_files(vault_root, kb):
        sidecar = _sidecar_for(media)
        if not _is_automatic_media_candidate(vault_root, media):
            try:
                suppressed_sidecars.append(sidecar.relative_to(vault_root).as_posix())
            except ValueError:
                pass
            continue
        files.append(media)
    # A policy transition must evict stale rows even when CLIP is disabled or
    # unavailable. The model-free purge leaves an absent derived store absent.
    clip_store = embeddings.get_clip_index(vault_root)
    if suppressed_sidecars:
        if dry_run:
            log_fn(
                "would purge CLIP rows for "
                f"{len(suppressed_sidecars)} suppressed media file(s)"
            )
        else:
            clip_store.purge_markdown_paths_if_present(suppressed_sidecars)
    clip_index = clip_store if do_clip else None
    files.sort(
        key=lambda p: (_order.get(extract.media_type_for(p), 9), p.as_posix()),
    )
    stats.scanned = len(files)
    log_fn(f"scanning {len(files)} media file(s) under {managed_root_label()} (dry_run={dry_run})")
    requests = (media_jobs.MediaJobStore(vault_root, create=False)
                if do_ocr and media_jobs.job_store_path(vault_root).is_file() else None)
    queued_speech: set[Path] = set()
    canonical_root = vault_root.resolve()

    for i, f in enumerate(files, 1):
        if requests is not None and (i - 1) % _REQUEST_LOOKUP_BATCH == 0:
            queued_speech = requests.explicit_speech_requests(files[i - 1:i - 1 + _REQUEST_LOOKUP_BATCH])
        if not _is_automatic_media_candidate(vault_root, f):
            if dry_run:
                log_fn(
                    f"  [{i}/{len(files)}] "
                    f"{f.relative_to(vault_root).as_posix()} -> purge CLIP"
                )
            else:
                _purge_suppressed_clip(clip_store, vault_root, f)
            continue
        media_type = extract.media_type_for(f)
        try:
            rel = f.resolve().relative_to(canonical_root).as_posix()
        except (ValueError, OSError):
            continue
        sidecar = _sidecar_for(f)
        need_sidecar = not sidecar.exists()
        extract_here = do_ocr and canonical_root / rel not in queued_speech
        need_ocr = extract_here and not _ocr_done(sidecar)
        diarize = None
        if extract_here and (need_ocr or rediarize or retime) and not need_sidecar and media_type in media_engines.SPEECH_KINDS:
            try:
                with sidecar.open("rb") as page:
                    header = read_frontmatter_header(page, runtime_resources.SEMANTIC_SOURCE_MAX_BYTES)
                diarize = preserve.diarize_pin(header.decode("utf-8"))
            except (OSError, UnicodeError, FrontmatterError):
                log_fn(f"  [{i}/{len(files)}] {rel} -> could not read speech sidecar")
                stats.skipped += 1
                continue
        # Video idempotency keys on per-keyframe rows (has_frames), so a legacy
        # single-vector video (frame_ts NULL) is re-indexed per-keyframe, not skipped.
        # Images stay on has() (one row = done). Scene-frame children are excluded:
        # the parent video's per-scene vectors own visual search.
        need_clip = (
            do_clip and clip_index is not None and media_type in media_types.VISUAL_KINDS
            and not (clip_index.has_frames(rel) if media_type == "video" else clip_index.has(rel))
            and not (media_type == "image" and _is_frame_child(sidecar))
        )
        # Scene frames (EVERMATTER_VIDEO_SCENE_FRAMES): a video without persisted frames
        # re-processes once — one decode pass replaces its CLIP rows with scene-aware
        # vectors AND writes the representative JPEGs. Idempotent via _scenes_done.
        need_scenes = (
            do_clip and clip_index is not None and media_type == "video"
            and scene_frames.scene_frames_enabled() and not _scenes_done(vault_root, f, rel, clip_index)
        )
        # Re-diarize targets ONLY sidecars whose extraction is otherwise done (`not
        # need_ocr`): a pending/missing sidecar takes the normal OCR path, which
        # diarizes anyway when the flag is on.
        need_rediarize = (
            rediarize and extract_here and not need_ocr and (diarize_default if diarize is None else diarize)
            and _needs_rediarize(sidecar, media_type)
        )
        need_retime = (
            retime and extract_here and not need_ocr and _needs_retime(sidecar, media_type, diarize=diarize)
        )
        # The re-reading labels the speakers `Speaker A` again, and a name carries across a re-reading only by
        # the timed lines that this untimed page does not have (`speaker_names.carry`).
        if need_retime and _person_named_speakers(sidecar):
            need_retime = False
            log_fn(f"  [{i}/{len(files)}] {rel}: not re-timed, because a person named its speakers")
        if not (need_sidecar or need_ocr or need_clip or need_scenes or need_rediarize
                or need_retime):
            stats.skipped += 1
            continue
        if dry_run:
            todo = " ".join(t for t, on in
                            (("sidecar", need_sidecar), ("ocr", need_ocr), ("clip", need_clip),
                             ("scenes", need_scenes), ("rediarize", need_rediarize),
                             ("retime", need_retime)) if on)
            log_fn(f"  [{i}/{len(files)}] {rel} -> {todo}")
            stats.sidecars_created += need_sidecar
            stats.extracted += need_ocr
            stats.clip_indexed += need_clip
            stats.rediarized += need_rediarize
            stats.retimed += need_retime
            continue

        if need_sidecar:
            if not _is_automatic_media_candidate(vault_root, f):
                _purge_suppressed_clip(clip_store, vault_root, f)
                continue
            try:
                sidecar, created = preserve.ensure_media_sidecar(vault_root, f)
            except prior_claims.ReservedPathError as error:
                log_fn(f"  [{i}/{len(files)}] {rel} -> no sidecar: {error.reason}")
                stats.skipped += 1
                continue
            stats.sidecars_created += int(created)
        if need_ocr or need_rediarize or need_retime:
            if not _is_automatic_media_candidate(vault_root, f):
                _purge_suppressed_clip(clip_store, vault_root, f)
                continue
            try:
                speech_guard = None
                basis = ""
                options: dict[str, object] = {}
                if media_type in media_engines.SPEECH_KINDS:
                    basis, speech_guard = read_guarded_text(vault_root, sidecar)
                    if preserve.diarize_pin(basis) is not diarize:
                        stats.skipped += 1
                        continue
                    # The declared tracks, as written, as the worker passes them: a pin that cannot be
                    # read fails this file in extraction instead of reading the recording as one mix.
                    tracks = preserve.speech_tracks_pin(basis)
                    if tracks is not None:
                        options["tracks"] = tracks
                    # The language a caller pinned holds for every later run, this one included.
                    language, multilingual = preserve.asr_language_pin(basis)
                    if language is not None:
                        options["language"] = language
                    if multilingual:
                        options["multilingual"] = True
                if diarize is not None:
                    options.update(diarize=diarize, timestamps=True)
                with media_store.logical_view(vault_root, f) as view:
                    if media_type == "image":
                        options.update(_scene_frame_options(sidecar))
                    res = extract.extract_text(view, media_type=media_type, vault_root=vault_root, **options)
                if not _is_automatic_media_candidate(vault_root, f):
                    _purge_suppressed_clip(clip_store, vault_root, f)
                    continue
                # Each requested upgrade is judged by its engine marker (extract's
                # soft-fail contract). A failed upgrade disables its pass for the rest
                # (every further attempt would fail the same way); the sidecar is
                # written when first-time OCR ran or at least one upgrade materialized
                # — a fully-failed upgrade leaves bytes it already holds untouched.
                got_diarized = res.engine.endswith("+diarized") or (
                    "+tracks" in res.engine and _tracks_are_the_labels(basis)
                )
                got_timed = "+timed" in res.engine
                # A recording with no speech has nothing to label or time, which is not the diarizer or the
                # timed rendering being unavailable.
                if need_rediarize and not got_diarized and not res.no_speech:
                    log_fn(
                        f"  ! diarization unavailable (engine {res.engine}); "
                        "skipping re-diarization for the rest"
                    )
                    rediarize = False
                if need_retime and not got_timed and not res.no_speech:
                    log_fn(
                        f"  ! timed rendering unavailable (engine {res.engine}); "
                        "skipping re-timing for the rest"
                    )
                    retime = False
                upgrade_gained = (need_rediarize and got_diarized) or (
                    need_retime and got_timed
                )
                if need_ocr or upgrade_gained:
                    from . import media_processing

                    hints = media_processing.read_timestamp_hints(media_processing.held_path(vault_root, f))

                    commit_batch = (partial(_publish_speech_backfill, binary=f, sidecar_guard=speech_guard)
                                    if speech_guard is not None else None)
                    preserve.update_sidecar_extraction(
                        vault_root, sidecar, text=res.sidecar_text, engine=res.engine,
                        speakers=res.speakers, asr=res.asr, ocr=res.ocr, binary_hints=hints, commit_batch=commit_batch,
                        speaker_verification=res.speaker_verification if diarize is not None else None,
                    )
                    if need_ocr:
                        stats.extracted += 1
                    if need_rediarize and got_diarized:
                        stats.rediarized += 1
                    if need_retime and got_timed:
                        stats.retimed += 1
            except _BackfillSuperseded:
                stats.skipped += 1
                continue
            except extract.ExtractionUnavailable as e:
                log_fn(f"  ! extraction engine unavailable ({e}); skipping OCR for the rest")
                do_ocr = False
            except Exception:  # noqa: BLE001 — one bad file shouldn't abort the pass
                log.exception("backfill: extraction failed for %s", f.name)
                stats.extract_failed += 1
        if need_clip or need_scenes:
            if not _is_automatic_media_candidate(vault_root, f):
                _purge_suppressed_clip(clip_store, vault_root, f)
                continue
            try:
                from . import media_processing

                mtime = media_processing.held_path(vault_root, f).stat().st_mtime
                if media_type == "video" and need_scenes:
                    from . import scene_work

                    # Detects only when no frame names the current bytes; otherwise it rebuilds lost
                    # vectors or completes the frames at the stored vector times (D5).
                    page_sha256 = scene_frames.recorded_video_sha256(vault_root, sidecar)
                    scene_store = (
                        media_jobs.MediaJobStore(vault_root) if media_jobs.job_store_path(vault_root).is_file() else None
                    )
                    if scene_store is not None:
                        scene_store.settle_scene_state(rel, page_sha256)  # new bytes end an old verdict (D5)
                    with media_store.logical_view(vault_root, f) as view:
                        work = scene_work.plan(
                            view,
                            scene_frames.frame_set(vault_root, f),
                            clip_index.frame_timestamps(rel),
                            capacity=scene_frames.picture_sample_capacity(vault_root),
                        )
                    if not _is_automatic_media_candidate(vault_root, f):
                        _purge_suppressed_clip(clip_store, vault_root, f)
                        continue
                    if work.vectors is not None:
                        clip_index.upsert_frames(rel, work.vectors, mtime)
                        if need_clip:
                            stats.clip_indexed += 1
                    if work.missed:
                        (scene_store or media_jobs.MediaJobStore(vault_root)).record_scene_verdict(rel, page_sha256)
                        log_fn(f"  ! {rel}: {work.missed} stored frame time(s) are not in the video; it needs re-detection")
                    elif work.kind == scene_work.DETECT and scene_store is not None:
                        scene_store.clear_scene_verdict(rel)  # new frames for new bytes
                    if not _is_automatic_media_candidate(vault_root, f):
                        _purge_suppressed_clip(clip_store, vault_root, f)
                        continue
                    written = _commit_scene_work(vault_root, f, work)
                    stats.scene_frames_written += len(written)
                    if do_ocr and written:
                        do_ocr = _ocr_new_scene_frames(vault_root, written, stats, log_fn)
                    if (
                        written
                        and _is_automatic_media_candidate(vault_root, f)
                        and semantic_segments.semantic_segments_enabled()
                    ):
                        # Fold the fresh visual/OCR boundary events into the parent's
                        # semantic segments (mirrors the worker's trailing re-embed).
                        index_sync.upsert_after_write(vault_root, [sidecar])
                elif media_type == "video":
                    with media_store.logical_view(vault_root, f) as view:
                        vectors = embeddings.embed_video_frames(
                            view, capacity=scene_frames.picture_sample_capacity(vault_root)
                        )
                    if not _is_automatic_media_candidate(vault_root, f):
                        _purge_suppressed_clip(clip_store, vault_root, f)
                        continue
                    clip_index.upsert_frames(rel, vectors, mtime)
                    stats.clip_indexed += 1
                else:
                    with media_store.logical_view(vault_root, f) as view:
                        vector = embeddings.embed_image(view)
                    if not _is_automatic_media_candidate(vault_root, f):
                        _purge_suppressed_clip(clip_store, vault_root, f)
                        continue
                    clip_index.upsert(rel, vector, mtime)
                    stats.clip_indexed += 1
            except embeddings.ClipUnavailable as e:
                log_fn(f"  ! CLIP unavailable ({e}); skipping CLIP for the rest")
                do_clip = False
            except Exception:  # noqa: BLE001
                log.exception("backfill: CLIP failed for %s", f.name)
        if i % 25 == 0:
            log_fn(f"  …{i}/{len(files)} processed")

    log_fn(f"backfill done: {asdict(stats)}")
    return stats


def _ocr_new_scene_frames(
    vault_root: Path,
    written: list[tuple[Path, Path]],
    stats: BackfillStats,
    log_fn,
) -> bool:
    """OCR freshly written scene frames in-line (they postdate this run's file
    snapshot). Returns the updated `do_ocr` flag — False when the engine is
    unavailable, leaving the remaining sidecars `pending` for the live worker's
    restart scan to heal."""
    for jpg, frame_sidecar in written:
        if not _is_automatic_media_candidate(vault_root, jpg):
            continue
        try:
            res = extract.extract_text(jpg, media_type="image", **_scene_frame_options(frame_sidecar))
            if not _is_automatic_media_candidate(vault_root, jpg):
                continue
            preserve.update_sidecar_extraction(
                vault_root, frame_sidecar,
                text=res.sidecar_text, engine=res.engine,
                ocr=res.ocr,
            )
            stats.extracted += 1
        except extract.ExtractionUnavailable as e:
            log_fn(f"  ! extraction engine unavailable ({e}); scene frames left pending")
            return False
        except Exception:  # noqa: BLE001 — one bad frame shouldn't abort the pass
            log.exception("backfill: frame OCR failed for %s", jpg.name)
            stats.extract_failed += 1
    return True
