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
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from . import (
    add,
    client_artifacts,
    corpus_aware,
    document_containers,
    evidence_title,
    held_uploads,
    media_capacity,
    media_previews,
    media_processing,
    media_types,
    mutation_terminal,
    preserve,
    save_protocol,
    save_state_evidence,
    source_inspection,
    source_result_attribution,
    write_intake_inputs,
    write_intake_pins,
)
from .cli_ops import OpError
from .save_route import AskPart, Filed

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
    follow_part: Callable[..., None]
    """Does for the row of one file of several what this process does after it kept that file."""


def hold(manager: LeaseManager, root: Path, wire: Mapping[str, Any]) -> AbstractContextManager[Filed]:
    """Hold the file of a save of a Source."""
    return _hold(_Command("source", _is_source, state, _follower, _follow_source_part), manager, root, wire)


def hold_evidence(manager: LeaseManager, root: Path, wire: Mapping[str, Any]) -> AbstractContextManager[Filed]:
    """Hold the file of a save of an original. `client_artifacts.preserve_artifacts` takes it where the core does not."""
    return _hold(_Command("evidence", _is_evidence, evidence_state, _evidence_follower, _follow_evidence_part), manager, root, wire)


@contextmanager
def _hold(command: _Command, manager: LeaseManager, root: Path, wire: Mapping[str, Any]) -> Iterator[Filed]:
    """Hold eligible uploads, including those the intake already holds."""
    # Python also draws the upload's commit credit when it derives the page.
    if not command.is_plain(wire) or media_capacity.held_commit_credit() is not None:
        yield Filed(None, _nothing)
        return
    attempt = write_intake_inputs.current_source_attempt(root)
    if isinstance(attempt, write_intake_inputs.BorrowedSource):  # the intake holds it, and settles it
        yield _filed(command, manager, root, wire, attempt)
        return
    if attempt is not None or not _is_uploads(wire):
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


def _is_uploads(wire: Mapping[str, Any]) -> bool:
    """Whether the call names held uploads alone. Any other handle would be fetched here, before its command looks at it."""
    files = wire["files"]
    return isinstance(files, list) and 0 < len(files) <= client_artifacts.MAX_FILES and all(
        isinstance(file, Mapping) and held_uploads.is_held_reference(file.get("download_url")) for file in files)


def _is_source(wire: Mapping[str, Any]) -> bool:
    """A correction or an adoption claims its file itself. A call without a title or a kind is refused before any file is
    claimed."""
    return (
        all(isinstance(wire.get(name), str) and wire[name].strip() for name in ("title", "source_kind"))
        and all(value is None or name == "expected_sha256" for name, value in (wire.get("options") or {}).items())
    )


def _is_evidence(wire: Mapping[str, Any]) -> bool:
    """Check for a plain upload. Protection from a related Source is read at commit."""
    return (
        client_artifacts.current_evidence_source_access() is None
        and all(isinstance(wire.get(name), str) and wire[name].strip() for name in ("scope", "category"))
        and all(wire.get(name) is None for name in ("name", "text", "upload", "sensitivity"))
        and all(value is None for value in (wire.get("options") or {}).values())
    )


def _is_settled(artifact: client_artifacts.StagedArtifact) -> bool:
    """Whether a save released the file: it is gone from its stage, or it waits there for the end of the call."""
    return not artifact.path.exists() or any(file.path == artifact.path for file in write_intake_pins.waiting())


def _filed(
    command: _Command, manager: LeaseManager, root: Path, wire: Mapping[str, Any], borrowed: write_intake_inputs.BorrowedSource,
) -> Filed:
    if len(borrowed.refusals) > 1:
        if command.lane == "source" and len({file.sha256 for file in borrowed.files.values()}) < len(borrowed.files):
            # The core's first commit would expose its digest before Python would derive it.
            return Filed(None, _nothing)
        return Filed(None, _nothing, partial(_parts, command, manager, root, wire, borrowed))
    if len(borrowed.refusals) != 1 or len(borrowed.files) != 1 or borrowed.refusals[0] is not None:
        return Filed(None, _nothing)
    [artifact] = borrowed.files.values()
    if (stated := _stated(command, root, artifact)) is None:
        return Filed(None, _nothing)
    return Filed(stated, command.follower(manager, root, wire, borrowed, artifact))


def _stated(command: _Command, root: Path, artifact: client_artifacts.StagedArtifact) -> dict[str, Any] | None:
    try:
        return command.state(root, artifact)
    except save_protocol.FAILED as error:  # nothing is saved yet, so the save is served here
        logger.warning("an upload could not be stated to the save core (%s)", type(error).__name__,
                       exc_info=logger.isEnabledFor(logging.DEBUG))
        return None


@contextmanager
def _parts(
    command: _Command, manager: LeaseManager, root: Path, wire: Mapping[str, Any],
    borrowed: write_intake_inputs.BorrowedSource, ask: AskPart,
) -> Iterator[None]:
    """Have the loop over the files of this call, which is this process's own, put each file to the core first."""

    def part(index: int, title: str | None) -> dict[str, Any] | None:
        artifact = borrowed.files[index]
        call = {**wire, "files": [wire["files"][index]], **({"title": title} if "title" in wire else {})}
        # The core titles the page of a call of one file by its caption, and a page of several has no title.
        is_titled = title is None and evidence_title.capture_title(None, wire.get("description")) is not None
        terminal = ask(call, None if is_titled else _stated(command, root, artifact))
        if terminal is None:
            return None
        leaf: dict[str, Any] = terminal["leaf_result"]
        [borrowed.refusals[index]] = leaf["files"]  # the file is stored from here on, whatever fails below
        command.follow_part(manager, root, wire, title, borrowed.refusals[index], artifact)
        return leaf

    with write_intake_inputs.source_attempt(root, replace(borrowed, part=part)):
        yield


def _is_small_upload(artifact: client_artifacts.StagedArtifact) -> bool:
    """Whether the file is an upload of its own, of which nothing is said beside its name and its type."""
    record = (artifact.held.record or {}) if artifact.held is not None else None
    return not (
        record is None or record.get("import_key") is not None or artifact.pinned is not None
        or artifact.diarize is not None or artifact.tracks is not None or artifact.size > MAX_BYTES
        or len(artifact.file_id) > client_artifacts._MAX_FILE_ID_CHARS
        or len(artifact.content_type or "") > client_artifacts._MAX_CONTENT_TYPE_CHARS)


def _is_plain_file(root: Path, stored: str) -> bool:
    """Whether the file needs any work the core's save omits."""
    media = media_types.media_type_for(stored)
    # Python derives the saved page and its blocked-media update together.
    is_plain = media is None or (Path(stored).suffix.lower() in media_types.TEXT_EXTS
                                 and media_processing._runtime_unavailable(root) is None)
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
    if not suffix or not _is_plain_file(root, stored):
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
            or not _is_plain_file(root, name)):
        return None
    media = media_types.media_type_for(name)
    with artifact.path.open("rb") as stream:
        inspection = source_inspection.inspect_source(stream, filename=name, size=artifact.size)
    return {
        "path": str(artifact.path), "size": artifact.size, "sha256": artifact.sha256,
        "content_type": (artifact.content_type or "").strip() or mimetypes.guess_type(name)[0],
        "file_id": artifact.file_id, "name": name, "media": media, "kind": preserve._sidecar_kind(inspection),
        "inspected": None if inspection is None else {
            "status": inspection.status, "format": inspection.dataset_format, "rows": inspection.rows, "body": inspection.body},
    }


def _run(*steps: Callable[[], object]) -> None:
    """Run what follows a stored file. A step that fails is logged and the next one follows: the file is stored, so nothing
    here may tell the caller otherwise."""
    for step in steps:
        try:
            step()
        except save_protocol.FAILED as error:
            logger.warning("a step after a stored file failed (%s)", type(error).__name__,
                           exc_info=logger.isEnabledFor(logging.DEBUG))


def _source_steps(
    manager: LeaseManager, root: Path, title: str, row: dict[str, Any], artifact: client_artifacts.StagedArtifact,
) -> tuple[Callable[[], object], ...]:
    """What `client_artifacts._commit_staged_sources` does for a file after its commit."""

    def near() -> None:
        # The core has no vectors, so what the page is near to is found here, by the text that `add.add` gives a file.
        row["warnings"] += corpus_aware.capture_warnings(
            root, self_path=row["page"], title=title,
            body=add._describe_artifact(artifact.filename, artifact.sha256, artifact.size))

    return (
        near,
        lambda: client_artifacts._schedule_media(
            manager, root, row["stored_path"], row["warnings"], kept="the original", operation="capture_source_media"),
        lambda: client_artifacts._name_tables(root, row, artifact),
    )


def _evidence_steps(
    manager: LeaseManager, root: Path, row: dict[str, Any], artifact: client_artifacts.StagedArtifact, *also: str,
) -> tuple[Callable[[], object], ...]:
    """What `client_artifacts.preserve_artifacts` does for a file after its commit, and what it ``also`` says of it."""

    def media() -> None:
        said: list[str] = []
        try:
            client_artifacts._schedule_media(manager, root, row["stored_path"], said, kept="evidence",
                                             operation="preserve_artifacts_media")
        finally:
            row["warnings"][:0] = [*said, *also]  # the core's own is that of `_add_citation`, which Python adds last

    return media, lambda: client_artifacts._name_tables(root, row, artifact)


def _follow_source_part(
    manager: LeaseManager, root: Path, _wire: Mapping[str, Any], title: str, row: dict[str, Any],
    artifact: client_artifacts.StagedArtifact,
) -> None:
    _run(*_source_steps(manager, root, title, row, artifact), lambda: source_result_attribution.bind(row, (row["ref"],)))


def _follow_evidence_part(
    manager: LeaseManager, root: Path, wire: Mapping[str, Any], _title: None, row: dict[str, Any],
    artifact: client_artifacts.StagedArtifact,
) -> None:
    also = [] if wire.get("title") is None else [client_artifacts.one_title_warning(len(wire["files"]))]
    _run(*_evidence_steps(manager, root, row, artifact, *also))


def _follower(
    manager: LeaseManager, root: Path, wire: Mapping[str, Any], borrowed: write_intake_inputs.BorrowedSource,
    artifact: client_artifacts.StagedArtifact,
) -> Callable[[dict[str, Any]], None]:
    def follow(terminal: dict[str, Any]) -> None:
        """The steps of the file, and those of `commands.op_capture_source`."""
        from . import commands

        leaf = terminal["leaf_result"]
        [row] = leaf["files"]
        borrowed.refusals[0] = row  # the file is stored from here on, whatever fails below
        _run(*_source_steps(manager, root, wire["title"], row, artifact), lambda: _count(terminal, leaf),
             lambda: commands._note_committed_artifact_targets(leaf))

    return follow


def _evidence_follower(
    manager: LeaseManager, root: Path, _wire: Mapping[str, Any], borrowed: write_intake_inputs.BorrowedSource,
    artifact: client_artifacts.StagedArtifact,
) -> Callable[[dict[str, Any]], None]:
    def follow(terminal: dict[str, Any]) -> None:
        """The steps of the file, and those of `commands.op_preserve_artifacts`."""
        from . import commands, due_state

        leaf = terminal["leaf_result"]
        row = leaf["files"][0]
        borrowed.refusals[0] = row
        media, tables = _evidence_steps(manager, root, row, artifact)

        def media_in_batch() -> None:
            with due_state.batch_scope(root):  # the call is one batch, whose advice comes once, at its end
                media()

        def let_go() -> None:
            files = {**borrowed.files}
            borrowed.files.clear()  # whatever fails, the upload is spent, and nobody lets it go a second time
            client_artifacts._release_staged(root, files, borrowed.refusals)

        def advise() -> None:
            terminal["leaf_result"] = commands._carrying_batch_advisories(root, leaf)

        _run(media_in_batch, tables, let_go, lambda: _count(terminal, leaf),
             lambda: commands._note_committed_artifact_targets(leaf), advise)

    return follow


def _count(terminal: dict[str, Any], leaf: Mapping[str, Any]) -> None:
    terminal["warnings_count"] = mutation_terminal._warning_count(leaf)


def _nothing(_terminal: dict[str, Any]) -> None:
    """This process made the save, so nothing is left to do for it."""
