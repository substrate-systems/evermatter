"""Hold the uploaded file of a Source save for both writers, and state it as `src/source/filed.rs` reads it.

The upload is claimed once, whoever saves: the core copies the file from the stage where its bytes wait, or this process
saves from the same stage after the core gave the save back. What the claim owes, the upload's status and its place in
the hold, is settled once, by what became of the file.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import (
    add,
    client_artifacts,
    corpus_aware,
    document_containers,
    held_uploads,
    media_previews,
    media_types,
    mutation_terminal,
    save_state_evidence,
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


@contextmanager
def hold(manager: LeaseManager, root: Path, wire: Mapping[str, Any]) -> Iterator[Filed]:
    """Hold the file that this call names. A call that names anything but one upload stays with this process whole."""
    attempt = write_intake_inputs.current_source_attempt(root)
    if isinstance(attempt, write_intake_inputs.BorrowedSource):  # the intake holds it, and settles it
        yield _filed(manager, root, wire, attempt)
        return
    if attempt is not None or not _is_one_upload(wire):
        yield Filed(None, _nothing)
        return
    with ExitStack() as held:
        borrowed = None
        try:
            borrowed = held.enter_context(write_intake_inputs.borrow_source(root, wire["files"], slots=_SLOTS))
        except OpError:  # too many are held at once. This process's own save has no such bound
            logger.debug("an upload could not be held for the save core", exc_info=True)
        if borrowed is None:
            yield Filed(None, _nothing)
            return
        held.enter_context(write_intake_inputs.source_attempt(root, borrowed))
        artifacts = [*borrowed.files.values()]
        try:
            yield _filed(manager, root, wire, borrowed)
        finally:
            if any(map(_is_settled, artifacts)):  # by this process's own save, which settles what it was given
                borrowed.files.clear()


def _is_one_upload(wire: Mapping[str, Any]) -> bool:
    """Whether the call names one held upload and nothing that decides about files in another way.

    Only such a call is held before its command looks at it: any other handle would be fetched here, and a correction or
    an adoption claims its file itself. A call without a title or a kind is refused before any file is claimed.
    """
    files, options = wire["files"], wire.get("options") or {}
    return (
        isinstance(files, list) and len(files) == 1 and isinstance(files[0], Mapping)
        and held_uploads.is_held_reference(files[0].get("download_url"))
        and all(isinstance(wire.get(name), str) and wire[name].strip() for name in ("title", "source_kind"))
        and all(value is None or name == "expected_sha256" for name, value in options.items())
    )


def _is_settled(artifact: client_artifacts.StagedArtifact) -> bool:
    """Whether a save released the file: it is gone from its stage, or it waits there for the end of the call."""
    return not artifact.path.exists() or any(file.path == artifact.path for file in write_intake_pins.waiting())


def _filed(
    manager: LeaseManager, root: Path, wire: Mapping[str, Any], borrowed: write_intake_inputs.BorrowedSource,
) -> Filed:
    if len(borrowed.refusals) != 1 or len(borrowed.files) != 1 or borrowed.refusals[0] is not None:
        return Filed(None, _nothing)
    [artifact] = borrowed.files.values()
    try:
        stated = state(root, artifact)
    except Exception as error:  # noqa: BLE001 - nothing is saved yet, so the save is served here
        logger.warning("an upload could not be stated to the save core (%s)", type(error).__name__,
                       exc_info=logger.isEnabledFor(logging.DEBUG))
        stated = None
    return Filed(None, _nothing) if stated is None else Filed(stated, _follower(manager, root, wire, borrowed, artifact))


def state(root: Path, artifact: client_artifacts.StagedArtifact) -> dict[str, Any] | None:
    """The held file as the core reads it, or None for one that only this process keeps."""
    from .governance import principal

    record = (artifact.held.record or {}) if artifact.held is not None else None
    if (record is None or record.get("import_key") is not None or artifact.pinned is not None
            or artifact.diarize is not None or artifact.tracks is not None or artifact.size > MAX_BYTES
            or len(artifact.file_id) > client_artifacts._MAX_FILE_ID_CHARS
            or len(artifact.content_type or "") > client_artifacts._MAX_CONTENT_TYPE_CHARS):
        return None
    name = artifact.filename
    try:
        if add.source_artifact_name(name) != name:
            return None
    except add.AddError:
        return None
    suffix = add.source_artifact_suffix(name)
    stored = f"a{suffix}"
    media = media_types.media_type_for(stored)
    # A worker reads plain text as it stands. Of any other kind this process asks more before or after the save.
    is_plain = media is None or Path(stored).suffix.lower() in media_types.TEXT_EXTS
    if not suffix or not is_plain or document_containers.is_container(stored) or media_previews.supports(stored):
        return None
    # What the vault does with an original is the same for each caller, as in `save_route.Route.state`.
    with principal.request_scope(principal.owner_principal(surface="library")):
        tree = save_state_evidence.state(root)
    return {
        "path": str(artifact.path), "size": artifact.size, "sha256": artifact.sha256,
        "content_type": artifact.content_type, "file_id": artifact.file_id, "name": name, "suffix": suffix,
        "media": media, "tree": tree,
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


def _nothing(_terminal: dict[str, Any]) -> None:
    """This process made the save, so nothing is left to do for it."""
