"""Hold the uploaded file of a save for both writers, and state it as the core reads it.

`src/source/filed.rs` reads the file of a Source, and `src/source/evidence_filed.rs` that of an original.

The upload is claimed once, whoever saves: the core copies the file from the stage where its bytes wait, or this process
saves from the same stage after the core gave the save back. What the claim owes, the upload's status and its place in
the hold, is settled once, by what became of the file.
"""

from __future__ import annotations

import logging
import mimetypes
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from . import (
    add,
    client_artifacts,
    corpus_aware,
    document_containers,
    held_uploads,
    media_previews,
    media_processing,
    media_types,
    mutation_terminal,
    preserve,
    save_state_evidence,
    source_inspection,
    source_taxonomy,
    write_intake_inputs,
    write_intake_pins,
)
from .cli_ops import OpError
from .save_route import Filed

if TYPE_CHECKING:
    from .writer_lease import LeaseManager

logger = logging.getLogger(__name__)

#: The largest file that the core copies, which it does inside the time that a save has. `filed.rs` names the same.
MAX_BYTES = 8 << 20
#: How many calls hold a file here at once. The intake's own bound is for its short checks of fetched files, which a save
#: that waits for the store must not refuse.
_SLOTS = threading.BoundedSemaphore(2)


class _Command(NamedTuple):
    """How one public command keeps a file."""

    lane: str
    """The lane that its upload is held for."""
    is_plain: Callable[[Mapping[str, Any]], bool]
    """Whether a call that names one upload names nothing that decides about files in another way."""
    state: Callable[[Path, client_artifacts.StagedArtifact], dict[str, Any] | None]
    """The held file as the core reads it, or None for one that only this process keeps."""
    follower: Callable[..., Callable[[dict[str, Any]], None]]


def hold(manager: LeaseManager, root: Path, wire: Mapping[str, Any]) -> AbstractContextManager[Filed]:
    """Hold the file of a save of a Source."""
    return _hold(_Command("source", _is_source, state, _follower), manager, root, wire)


def hold_evidence(manager: LeaseManager, root: Path, wire: Mapping[str, Any]) -> AbstractContextManager[Filed]:
    """Hold the file of a save of an original. `client_artifacts.preserve_artifacts` takes it where the core does not."""
    return _hold(_Command("evidence", _is_evidence, evidence_state, _evidence_follower), manager, root, wire)


@contextmanager
def _hold(command: _Command, manager: LeaseManager, root: Path, wire: Mapping[str, Any]) -> Iterator[Filed]:
    """Hold the file that this call names. A call that names anything but one upload stays with this process whole."""
    attempt = write_intake_inputs.current_source_attempt(root)
    if isinstance(attempt, write_intake_inputs.BorrowedSource):  # the intake holds it, and settles it
        yield _filed(command, manager, root, wire, attempt)
        return
    if attempt is not None or not _is_one_upload(wire) or not command.is_plain(wire):
        yield Filed(None, _nothing)
        return
    with ExitStack() as held:
        borrowed = None
        try:
            borrowed = held.enter_context(
                write_intake_inputs.borrow_source(root, wire["files"], slots=_SLOTS, lane=command.lane))
        except OpError:  # too many are held at once. This process's own save has no such bound
            logger.debug("an upload could not be held for the save core", exc_info=True)
        if borrowed is None:
            yield Filed(None, _nothing)
            return
        held.enter_context(write_intake_inputs.source_attempt(root, borrowed))
        artifacts = [*borrowed.files.values()]
        try:
            yield _filed(command, manager, root, wire, borrowed)
        finally:
            if any(map(_is_settled, artifacts)):  # by this process's own save, which settles what it was given
                borrowed.files.clear()


def _is_one_upload(wire: Mapping[str, Any]) -> bool:
    """Whether the call names one held upload. Any other handle would be fetched here, before its command looks at it."""
    files = wire["files"]
    return (isinstance(files, list) and len(files) == 1 and isinstance(files[0], Mapping)
            and held_uploads.is_held_reference(files[0].get("download_url")))


def _is_source(wire: Mapping[str, Any]) -> bool:
    """A correction or an adoption claims its file itself. A call without a title or a kind is refused before any file is
    claimed."""
    return (
        all(isinstance(wire.get(name), str) and wire[name].strip() for name in ("title", "source_kind"))
        and all(value is None or name == "expected_sha256" for name, value in (wire.get("options") or {}).items())
    )


def _is_evidence(wire: Mapping[str, Any]) -> bool:
    """An adoption and an archive claim their file themselves, and what a client heard in a file is Python's to keep. A
    call without a folder is refused before any file is claimed."""
    return (
        all(isinstance(wire.get(name), str) and wire[name].strip() for name in ("scope", "category"))
        and all(wire.get(name) is None for name in ("name", "text", "upload", "sensitivity"))
        and all(value is None for value in (wire.get("options") or {}).values())
    )


def _is_settled(artifact: client_artifacts.StagedArtifact) -> bool:
    """Whether a save released the file: it is gone from its stage, or it waits there for the end of the call."""
    return not artifact.path.exists() or any(file.path == artifact.path for file in write_intake_pins.waiting())


def _filed(
    command: _Command, manager: LeaseManager, root: Path, wire: Mapping[str, Any], borrowed: write_intake_inputs.BorrowedSource,
) -> Filed:
    if len(borrowed.refusals) != 1 or len(borrowed.files) != 1 or borrowed.refusals[0] is not None:
        return Filed(None, _nothing)
    [artifact] = borrowed.files.values()
    try:
        stated = command.state(root, artifact)
    except Exception as error:  # noqa: BLE001 - nothing is saved yet, so the save is served here
        logger.warning("an upload could not be stated to the save core (%s)", type(error).__name__,
                       exc_info=logger.isEnabledFor(logging.DEBUG))
        stated = None
    if stated is None:
        return Filed(None, _nothing)
    return Filed(stated, command.follower(manager, root, wire, borrowed, artifact))


def _is_small_upload(artifact: client_artifacts.StagedArtifact) -> bool:
    """Whether the file is an upload of its own, of which nothing is said beside its name and its type."""
    record = (artifact.held.record or {}) if artifact.held is not None else None
    return not (
        record is None or record.get("import_key") is not None or artifact.pinned is not None
        or artifact.diarize is not None or artifact.tracks is not None or artifact.size > MAX_BYTES
        or len(artifact.file_id) > client_artifacts._MAX_FILE_ID_CHARS
        or len(artifact.content_type or "") > client_artifacts._MAX_CONTENT_TYPE_CHARS)


def _is_plain_file(stored: str) -> bool:
    """Whether a worker reads a file of this name as it stands, or not at all. Of any other kind this process asks more
    before or after the save."""
    is_plain = media_types.media_type_for(stored) is None or Path(stored).suffix.lower() in media_types.TEXT_EXTS
    return is_plain and not document_containers.is_container(stored) and not media_previews.supports(stored)


def state(root: Path, artifact: client_artifacts.StagedArtifact) -> dict[str, Any] | None:
    """The held file of a Source."""
    from .governance import principal

    if not _is_small_upload(artifact):
        return None
    name = artifact.filename
    try:
        if add.source_artifact_name(name) != name:
            return None
    except add.AddError:
        return None
    suffix = add.source_artifact_suffix(name)
    stored = f"a{suffix}"
    if not suffix or not _is_plain_file(stored):
        return None
    # What the vault does with an original is the same for each caller, as in `save_route.Route.state`.
    with principal.request_scope(principal.owner_principal(surface="library")):
        tree = save_state_evidence.state(root)
    return {
        "path": str(artifact.path), "size": artifact.size, "sha256": artifact.sha256,
        "content_type": artifact.content_type, "file_id": artifact.file_id, "name": name, "suffix": suffix,
        "media": media_types.media_type_for(stored), "tree": tree,
    }


def evidence_state(root: Path, artifact: client_artifacts.StagedArtifact) -> dict[str, Any] | None:
    """The held file of an original, with what `preserve.preserve` looks up in its name and its bytes."""
    name = artifact.filename
    if (not _is_small_upload(artifact) or preserve._sanitize_filename(name) != name or not Path(name).suffix
            or not _is_plain_file(name)):
        return None
    media = media_types.media_type_for(name)
    if media is not None and media_processing._runtime_unavailable(root) is not None:
        # Without a worker `media_processing.reconcile_media` writes the page again right after the save, to say so. Python
        # derives the rows of both writes at once, and after a commit of the core they would be derived twice.
        return None
    with artifact.path.open("rb") as stream:
        inspection = source_inspection.inspect_source(stream, filename=name, size=artifact.size)
    kind = preserve._sidecar_kind(inspection)
    # The core gives the page no class of its own.
    if (held := source_taxonomy.load_taxonomy(root).kinds.get(kind)) is None or held.sensitivity:
        return None
    return {
        "path": str(artifact.path), "size": artifact.size, "sha256": artifact.sha256,
        "content_type": (artifact.content_type or "").strip() or mimetypes.guess_type(name)[0],
        "file_id": artifact.file_id, "name": name, "media": media, "kind": kind,
        "inspected": None if inspection is None else {
            "status": inspection.status, "format": inspection.dataset_format, "rows": inspection.rows, "body": inspection.body},
    }


def _follower(
    manager: LeaseManager, root: Path, wire: Mapping[str, Any], borrowed: write_intake_inputs.BorrowedSource,
    artifact: client_artifacts.StagedArtifact,
) -> Callable[[dict[str, Any]], None]:
    def follow(terminal: dict[str, Any]) -> None:
        """What `client_artifacts._commit_staged_sources` does after its commit, and `commands.op_capture_source`."""
        from . import commands

        leaf = terminal["leaf_result"]
        [row] = leaf["files"]
        borrowed.refusals[0] = row  # the file is stored from here on, whatever fails below
        # The core has no vectors, so what the page is near to is found here, by the text that `add.add` gives a file.
        row["warnings"] += corpus_aware.capture_warnings(
            root, self_path=row["page"], title=wire["title"],
            body=add._describe_artifact(artifact.filename, artifact.sha256, artifact.size))
        client_artifacts._schedule_media(
            manager, root, row["stored_path"], row["warnings"], kept="the original", operation="capture_source_media")
        terminal["warnings_count"] = mutation_terminal._warning_count(leaf)
        client_artifacts._name_tables(root, row, artifact)
        commands._note_committed_artifact_targets(leaf)

    return follow


def _evidence_follower(
    manager: LeaseManager, root: Path, _wire: Mapping[str, Any], borrowed: write_intake_inputs.BorrowedSource,
    artifact: client_artifacts.StagedArtifact,
) -> Callable[[dict[str, Any]], None]:
    def follow(terminal: dict[str, Any]) -> None:
        """What `client_artifacts.preserve_artifacts` does after its commit, and `commands.op_preserve_artifacts`. The file
        is stored, so a step that fails is logged and the next one follows: nothing here may tell the caller otherwise."""
        from . import commands, due_state

        leaf = terminal["leaf_result"]
        row = leaf["files"][0]
        borrowed.refusals[0] = row

        def media() -> None:
            said: list[str] = []
            with due_state.batch_scope(root):  # the call is one batch, whose advice comes once, at its end
                client_artifacts._schedule_media(manager, root, row["stored_path"], said, kept="evidence",
                                                 operation="preserve_artifacts_media")
            row["warnings"][:0] = said  # the core's own is that of `_add_citation`, which Python adds last

        def let_go() -> None:
            files = {**borrowed.files}
            borrowed.files.clear()  # whatever fails, the upload is spent, and nobody lets it go a second time
            client_artifacts._release_staged(root, files, borrowed.refusals)

        def advise() -> None:
            terminal["leaf_result"] = commands._carrying_batch_advisories(root, leaf)

        def count() -> None:
            terminal["warnings_count"] = mutation_terminal._warning_count(leaf)

        for step in (media, lambda: client_artifacts._name_tables(root, row, artifact), let_go, count,
                     lambda: commands._note_committed_artifact_targets(leaf), advise):
            try:
                step()
            except Exception as error:  # noqa: BLE001 - the file is stored, whatever its save goes without
                logger.warning("a step after a stored file failed (%s)", type(error).__name__,
                               exc_info=logger.isEnabledFor(logging.DEBUG))

    return follow


def _nothing(_terminal: dict[str, Any]) -> None:
    """This process made the save, so nothing is left to do for it."""
