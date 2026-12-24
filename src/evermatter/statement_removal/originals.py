"""Saved originals: removed whole with everything read out of them, or kept unchanged and named."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .. import (
    archive_members,
    document_containers,
    extraction_parts,
    index_sync,
    media_jobs,
    media_previews,
    memory_refs,
    onnx_asr_runtime,
    prior_extraction,
    privacy_log,
    scene_frames,
    source_custody,
)
from .. import originals as filed
from ..collection_store import connection
from ..vault import FrontmatterError
from . import compaction, deletion, kept_places
from .marks import require_shown
from .progress import Progress
from .report import Outcome, named, stays
from .wordings import REMOVED, Wordings

_KEPT = "the person keeps it: its bytes and its read text are unchanged and hold the words; mark it to remove it whole"


@dataclass(frozen=True)
class Family:
    """One original with every file that exists because of it."""

    original: str
    companion: str | None
    #: Read-out text and pictures: container payloads, part pages, older readings and scene frames.
    derived: tuple[str, ...]
    #: Bytes that only this original's own list names: the members of an export brought in whole.
    members: tuple[str, ...]
    documents: tuple[dict[str, Any], ...]

    @property
    def pages(self) -> tuple[str, ...]:
        """The pages whose history and built data go with it; ask before the removal and clean them after it."""
        return tuple(path for path in (*self.derived, *([self.companion] if self.companion else [])) if path.endswith(".md"))


def family(root: Path, original: str) -> Family:
    """Everything that follows one original. Raises ``FrontmatterError`` or ``UnicodeError`` for an unreadable page."""
    found = filed.bound_companion(root, original)
    companion, fields = (None, {}) if found is None else (found[0], dict(found[1]))
    derived: list[str] = []
    documents = [fields]
    payloads = deletion.tree(root, PurePosixPath(document_containers.child_path(original, "_")).parent.as_posix())
    for path in payloads if document_containers.is_container(original) else ():
        derived.append(path)
        if path.endswith(".md"):
            documents.append(deletion.fields_of(deletion.read(root, path)))
            derived += _texts(root, path)
    if companion is not None:
        derived += _texts(root, companion)
    derived += scene_frames.list_scene_frame_children(root, root / original)
    return Family(original, companion, tuple(dict.fromkeys(derived)), _members(root, original), tuple(documents))


def _texts(root: Path, companion: str) -> Iterator[str]:
    """The part pages and the older readings of one companion, whether or not each still exists."""
    data = deletion.read(root, companion)
    text = "" if data is None else data.decode("utf-8")
    yield from _parts(root, companion, deletion.fields_of(data))
    page = PurePosixPath(companion)
    listed = [f"{link}.md" for link in prior_extraction.links_of(text)]
    prefix = f"{page.name.removesuffix('.md')}.prior-"
    present = [path for path in deletion.tree(root, page.parent.as_posix())
               if PurePosixPath(path).parent == page.parent and PurePosixPath(path).name.startswith(prefix)
               and PurePosixPath(path).name.removeprefix(prefix).removesuffix(".md").isdecimal()]
    for prior in dict.fromkeys((*listed, *present)):
        # A listed link is text of the page, so only a name that an older reading of this page can have is followed.
        if PurePosixPath(prior).name.startswith(prefix):
            yield prior
            yield from _parts(root, prior, deletion.fields_of(deletion.read(root, prior)))


def _parts(root: Path, page: str, fields: dict[str, Any]) -> Iterator[str]:
    yield from (extraction_parts.part_path(PurePosixPath(page), number).as_posix()
                for number in range(2, extraction_parts.count_of(fields) + 1))
    yield from deletion.tree(root, extraction_parts.folder_for(PurePosixPath(page)).as_posix())


def _members(root: Path, original: str) -> tuple[str, ...]:
    """The member files of an export, without those that another export in the same folder also lists."""
    manifest = archive_members.read_manifest(root, original)
    if manifest is None:
        return ()
    folder = PurePosixPath(original).parent
    shared = {
        member["blob"]
        for path in deletion.tree(root, folder.as_posix())
        if path != original and path.endswith(archive_members.MANIFEST_SUFFIX) and PurePosixPath(path).parent == folder
        and (other := archive_members.read_manifest(root, path)) is not None
        for member in other.members
    }
    return tuple(dict.fromkeys((folder / member["blob"]).as_posix()
                               for member in manifest.members if member["blob"] not in shared))


def clean(
    root: Path, found: Iterable[str], wordings: Wordings, *, marked: Mapping[str, bool] | None = None,
    progress: Progress,
) -> list[Outcome]:
    """Handle each original that holds the words: ``found`` names all by path, ``marked`` those to remove whole.

    The value of a mark says that the original was shown in full; one without a read-out text has none to show.

    The caller holds the memory's write boundary. ``progress`` holds the names of separate stores that still keep a
    copy and the check numbers of shared bytes; the caller saves it whenever an entry is set, because the removed
    page was the only other record of them.
    """
    root, marked = Path(root), marked or {}
    require_shown({path: shown or not _has_text(root, path) for path, shown in marked.items()})
    with privacy_log.withholding(wordings.holds):
        if marked and not source_custody.advance_retirement_generation(root):
            return [Outcome("originals", "open", "the state folder must be writable")]
        outcomes = [outcome for path in dict.fromkeys((*found, *marked))
                    for outcome in _one(root, path, wordings, path in marked, progress)]
        store = media_jobs.job_store_path(root)
        if marked and store.exists():
            outcomes += compaction.after_cut(store, "originals", True, progress)
        outcomes += [*deletion.shared_bytes(root, progress), *deletion.recorded_copies(progress)]
    return outcomes or [Outcome("originals", "done")]


def _one(
    root: Path, path: str, wordings: Wordings, marked: bool, progress: Progress
) -> list[Outcome]:
    try:
        members = family(root, path)
    except (UnicodeError, FrontmatterError):
        return [Outcome(f"original {named(path, wordings)}", "open", "its page cannot be read; repair it first")]
    identity = members.documents[0].get("exomem_id")
    name = f"original {named(path, wordings, memory_id=identity if isinstance(identity, str) else None)}"
    feeds = collections_fed_by(root, members)
    if feeds:
        return [_kept(root, members, name, wordings, "a collection derives its rows from it, so it stays"),
                *(Outcome(f"collection {collection}", "stays", f"its rows are derived from {name} and stay with it")
                  for collection in feeds)]
    if archive_members.POOL_DIRNAME in PurePosixPath(path).parts:
        return [Outcome(name, "open" if marked else "stays",
                        "it is a part of an export brought in whole; mark the export that lists it")]
    if not marked and members.companion is None and not deletion.exists(root, path):
        return []
    if not marked:
        return [_kept(root, members, name, wordings, _KEPT)]
    if (refusal := source_custody.erase_refusal_at(root, path)) is not None:
        return [Outcome(name, "stays", refusal[1])]
    return _remove(root, members, name, progress)


def _kept(root: Path, members: Family, name: str, wordings: Wordings, need: str) -> Outcome:
    """An original without a readable text may hold the words, as one that was found by its picture or sound."""
    texts, path = _read_text(root, members), root / members.original
    letters = wordings.holds(texts) or wordings.in_file(path)
    whole = wordings.stand_in(texts) or wordings.in_file(path, whole=True) is not False
    return stays(name, whole or not letters, need, texts)


def _has_text(root: Path, path: str) -> bool:
    try:
        return bool(_read_text(root, family(root, path)))
    except (UnicodeError, FrontmatterError):
        return True


def _read_text(root: Path, members: Family) -> dict[str, str]:
    return {page: data.decode("utf-8", "replace") for page in members.pages
            if (data := deletion.read(root, page)) is not None}


def _remove(root: Path, members: Family, name: str, progress: Progress) -> list[Outcome]:
    """The companion page and the original go last: from them a stopped removal finds the rest again."""
    if not _end_media_work(root, members):
        return [Outcome(name, "open", "the media worker is using it; call again")]
    deletion.record_copies(root, members.documents, "a removed original", progress)
    deletion.record_shared_bytes(root, members.documents, progress)
    for path in (members.original, *members.derived):
        kept_places.note_people(root, path, progress)
    everything = [*members.derived, *members.members, *([members.companion] if members.companion else []), members.original]
    index_sync.delete_after_remove(root, everything)
    media_previews.retire(root, everything)
    left = deletion.delete(root, [*members.derived, *members.members])
    if not left:
        left = deletion.delete(root, [members.original])
        left += [] if left or members.companion is None else deletion.delete(root, [members.companion])
    if left:
        return [Outcome(name, "open", f"{len(left)} of its files are still there; call again")]
    deletion.remove_empty_folders(root, {PurePosixPath(path).parent.as_posix() for path in (*members.derived, *members.members)}
                                  - {PurePosixPath(members.original).parent.as_posix()})
    # The previews ask whether their original still exists, so those that waited for it go now.
    media_previews.retire(root, everything)
    return [Outcome(name, "done")]


def _end_media_work(root: Path, members: Family) -> bool:
    """Drop what the media queue holds of the family; False while a worker has one of its files."""
    paths = [path for path in (members.original, *members.derived) if not path.endswith(".md")]
    if media_jobs.job_store_path(root).exists():
        store = media_jobs.MediaJobStore(root)
        for result in store.pending_results(limit=100_000):
            if result.job.binary_path.relative_to(root).as_posix() in paths:
                store.terminalize_result(result, state=media_jobs.FAILED, error=REMOVED)
        if not store.forget_files(paths):
            return False
    for path in paths:
        onnx_asr_runtime.discard_progress(root, path)
    return True


def collections_fed_by(root: Path, members: Family) -> list[str]:
    """The ids of the derived collections whose import log reads this original."""
    store = connection.store_path(root)
    if not store.exists():
        return []
    names = {members.original, members.companion}
    identity = members.documents[0].get("exomem_id")
    if isinstance(identity, str):
        names.add(memory_refs.memory_ref(identity))
    with closing(connection.open_reader(store)) as conn:
        rows = conn.execute("SELECT DISTINCT c.collection_id, j.binding_json FROM import_jobs j "
                            "JOIN collections c USING(collection_id) WHERE c.derived = 1").fetchall()
    feeds = set()
    for collection, binding in rows:
        source = json.loads(binding)["source"]["ref"]
        if source in names or members.original in _listed(root, source):
            feeds.add(collection)
    return sorted(feeds)


def _listed(root: Path, export: str) -> set[str]:
    manifest = archive_members.read_manifest(root, export)
    folder = PurePosixPath(export).parent
    return set() if manifest is None else {(folder / member["blob"]).as_posix() for member in manifest.members}

