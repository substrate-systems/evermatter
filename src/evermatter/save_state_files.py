"""Hold the uploaded file of a save for both writers, and state it as the core reads it.

`src/source/filed.rs` reads the file of a Source, and `src/source/evidence_filed.rs` that of an original.

The upload is claimed once, whoever saves: the core copies the file from the stage where its bytes wait, or this process
saves from the same stage after the core gave the save back. What the claim owes, the upload's status and its place in
the hold, is settled once, by what became of the file.
"""

from __future__ import annotations

import logging
import mimetypes
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from . import (
    add,
    capture_metadata,
    cli_ops,
    client_artifacts,
    corpus_aware,
    document_containers,
    evidence_title,
    held_uploads,
    media_capacity,
    media_engines,
    media_previews,
    media_processing,
    media_types,
    mutation_terminal,
    picture_terms,
    preserve,
    save_protocol,
    save_settle,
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
    fits: Callable[[Path, client_artifacts.StagedArtifact], bool]
    """Whether the core keeps such a file, told without its bytes."""
    state: Callable[[Path, client_artifacts.StagedArtifact], dict[str, Any] | None]
    """The held file as the core reads it, or None for one that only this process keeps."""
    follower: Callable[..., Callable[[dict[str, Any]], None]]
    follow_part: Callable[..., None]
    """Does for the row of one file of several what this process does after it kept that file."""


def _command(public: str) -> _Command:
    if public == "save_source":
        return _Command("source", _is_source, _fits_source, state, _follower, _follow_source_part)
    return _Command("evidence", _is_evidence, _fits_evidence, evidence_state, _evidence_follower, _follow_evidence_part)


def hold(manager: LeaseManager, root: Path, wire: Mapping[str, Any], *, key: str | None = None) -> AbstractContextManager[Filed]:
    """Hold the file of a save of a Source."""
    return _hold(_command("save_source"), manager, root, wire, key)


def hold_evidence(manager: LeaseManager, root: Path, wire: Mapping[str, Any], *, key: str | None = None) -> AbstractContextManager[Filed]:
    """Hold the file of a save of an original. `client_artifacts.preserve_artifacts` takes it where the core does not."""
    return _hold(_command("save_evidence"), manager, root, wire, key)


@contextmanager
def _hold(command: _Command, manager: LeaseManager, root: Path, wire: Mapping[str, Any], key: str | None) -> Iterator[Filed]:
    """Hold eligible uploads, including those the intake already holds."""
    # Python also draws the upload's commit credit when it derives the page.
    resumed = key is not None and manager.idempotency.batch_open(key)
    plain = command.is_plain(wire) and media_capacity.held_commit_credit() is None
    if not (plain or resumed):
        yield Filed(None, _nothing)
        return
    attempt = write_intake_inputs.current_source_attempt(root)
    if resumed and (attempt is not None or not _is_uploads(wire)):
        raise save_settle.not_known()
    if isinstance(attempt, write_intake_inputs.BorrowedSource):  # the intake holds it, and settles it
        # A fresh preborrowed batch has no recoverable holds of its own.
        yield _filed(command, manager, root, wire, attempt) if len(attempt.refusals) == 1 else Filed(None, _nothing)
        return
    if attempt is not None or not _is_uploads(wire):
        yield Filed(None, _nothing)
        return
    is_batch = len(wire["files"]) > 1
    if is_batch and not resumed and not (
            key is not None and manager.idempotency.is_first_ask(key) and _all_fit(command, root, wire)):
        yield Filed(None, _nothing)  # the leaf claims the uploads itself, as for each call that the core never sees
        return
    with ExitStack() as held:
        borrowed = None
        try:
            if is_batch and not resumed:
                manager.idempotency.begin_parts(key, len(wire["files"]))
            borrowed = held.enter_context(
                write_intake_inputs.borrow_source(
                    root, wire["files"], slots=_SLOTS, lane=command.lane,
                    **({"batch_key": key, "settled": _settled_files(manager, root, wire, key)} if is_batch else {})))
        except (OpError, sqlite3.Error):  # too many are held at once, for one. This process's own save has no such bound
            logger.debug("an upload could not be held for the save core", exc_info=True)
        if borrowed is None:
            if resumed:
                raise save_settle.not_known()
            if is_batch:
                manager.idempotency.python_part(key)
            yield Filed(None, _nothing)
            return
        held.enter_context(write_intake_inputs.source_attempt(root, borrowed))
        if is_batch:
            uploads = [borrowed.files.get(index) for index in range(len(borrowed.refusals))]
            manager.idempotency.name_parts(
                key, [None if file is None else {"name": file.filename, "status": file.upload_status} for file in uploads])
            try:
                yield Filed(None, _nothing, partial(_parts, command, manager, root, wire, borrowed, key, plain=plain))
            except Exception as error:
                if (named := _names_stored(manager, key, len(uploads), error)) is None:
                    raise
                raise named from error
            finally:
                # A settled file that the leaf never reached is stored too: nothing may put its original back as an upload.
                for index, settled in manager.idempotency.settled_parts(key).items():
                    if borrowed.refusals[index] is None:
                        [borrowed.refusals[index]] = settled.result["leaf_result"]["files"]
            return
        artifacts = [*borrowed.files.values()]
        try:
            yield _filed(command, manager, root, wire, borrowed)
        finally:
            if any(map(_is_settled, artifacts)):  # the leaf settled its own custody
                borrowed.files.clear()


def _all_fit(command: _Command, root: Path, wire: Mapping[str, Any]) -> bool:
    """Whether the core keeps each file of the call, told before the first is claimed.

    Python derives the pages of a call at its end, so files of both writers in one call would wait for each other. The
    core commits each file, so it sees the bytes of an earlier file of this call, where Python sees none.
    """
    try:
        found = [client_artifacts.peek_held(root, file, lane=command.lane) for file in wire["files"]]
        return all(file is not None and command.fits(root, file) for file in found) \
            and len({file.sha256 for file in found}) == len(found)
    except save_protocol.FAILED as error:  # nothing is claimed yet, and the leaf refuses what is wrong with a file
        logger.debug("the uploads of a call were not looked at (%s)", type(error).__name__, exc_info=True)
        return False


def _settled_files(manager: LeaseManager, root: Path, wire: Mapping[str, Any], key: str) -> dict[int, client_artifacts.StagedArtifact]:
    """The files that an earlier attempt of the call stored. Their answers are settled, and their holds may have ended."""
    return {
        index: _stored_part(root, wire, key, index, settled.result, manager.idempotency.settled_file(key, index))
        for index, settled in manager.idempotency.settled_parts(key).items()}


def _stored(root: Path, row: Mapping[str, Any], reference: str, name: str, status: str | None) -> client_artifacts.StagedArtifact:
    """The file of a settled save. What follows a stored file reads its bytes, and the upload's copy may be gone, so this
    one's path is the file in the vault: nobody may release it by its path."""
    return client_artifacts.StagedArtifact(
        row["file_id"], root / row["stored_path"], row["size"], row["hash"], row.get("content_type"), name,
        reference=reference, upload_status=status)


def _stored_part(
    root: Path, wire: Mapping[str, Any], key: str, index: int, terminal: Mapping[str, Any], kept: Mapping[str, Any],
) -> client_artifacts.StagedArtifact:
    """`_stored` for one file of several, whose claim ``kept`` the name and the status of its upload."""
    [row] = terminal["leaf_result"]["files"]
    stored = _stored(root, row, wire["files"][index]["download_url"], kept["name"], kept["status"])
    # Its release looks at the hold alone, which its path does not name.
    return replace(stored, held=held_uploads.of_batch(
        root, stored.reference, batch_part=client_artifacts.batch_part(key, index), size=stored.size, sha256=stored.sha256,
        content_type=stored.content_type, filename=stored.filename))


def follow_settled(manager: LeaseManager, root: Path, public: str, wire: Mapping[str, Any], terminal: dict[str, Any]) -> None:
    """Do for the one file of a settled save what the `follow` of `Filed` does, and release its upload."""
    [file] = wire["files"]
    [row] = terminal["leaf_result"]["files"]
    reference = file["download_url"]
    taken = held_uploads.taken(root, reference)
    artifact = _stored(root, row, reference, file.get("file_name") or Path(row["stored_path"]).name,
                       None if taken is None else taken[1])
    staged = {} if taken is None else {0: replace(artifact, path=taken[0])}
    borrowed = write_intake_inputs.BorrowedSource(staged, [None])
    _command(public).follower(manager, root, wire, borrowed, staged.get(0, artifact))(terminal)
    client_artifacts._release_staged(root, borrowed.files, borrowed.refusals)


def follow_settled_part(
    manager: LeaseManager, root: Path, public: str, wire: Mapping[str, Any], terminal: dict[str, Any],
    *, key: str, index: int, kept: Mapping[str, Any],
) -> None:
    """`follow_settled` for one file of several, in a call that nobody sends again. `_parts` does it for one that goes on."""
    [row] = terminal["leaf_result"]["files"]
    artifact = _stored_part(root, wire, key, index, terminal, kept)
    # An original has no title of its own, and each Source of several has one that names its file.
    title = client_artifacts._batch_title(wire["title"], artifact.filename) if public == "save_source" else None
    _command(public).follow_part(manager, root, wire, title, row, artifact)
    client_artifacts._release_staged(root, {0: artifact}, [row], release_batch=True)


def _names_stored(manager: LeaseManager, key: str, count: int, error: Exception) -> OpError | None:
    """The refusal ``error`` of a call that goes on after a stop, with the files that the call stored before it.

    None for a fault without a code, and for a call that got further: its answer says already that a file is stored.
    """
    from . import writer_lease

    stored = manager.idempotency.settled_parts(key)
    if not stored or isinstance(error, save_settle.Pending) or writer_lease.active_mutation_committed():
        return None
    if (refusal := cli_ops.public_refusal(error)) is None:
        return None
    names = ", ".join(manager.idempotency.settled_file(key, index)["name"] for index in sorted(stored))
    rest = [index for index in range(count) if index not in stored]
    writer_lease.mark_active_mutation_committed()
    named = writer_lease.parts_unapplied(
        mutation_terminal.unapplied_parts(rest), code=refusal["code"], message=refusal["message"],
        remediation=refusal.get("remediation") or "",
        fate=f"Already saved: {names}." + (" The other files of this call are not saved." if rest else ""))
    named.details = {**(getattr(error, "details", None) or {}), **named.details}
    return named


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
        # The core titles the page of a call of one file by its caption, and a page of several has no title.
        and not (isinstance(wire["files"], list) and len(wire["files"]) > 1
                 and evidence_title.capture_title(None, wire.get("description")) is not None)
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
    borrowed: write_intake_inputs.BorrowedSource, key: str, ask: AskPart, *, plain: bool,
) -> Iterator[None]:
    """Have the loop over the files of this call, which is this process's own, put each file to the core first.

    Once this process keeps one file, it keeps each later one too: its claim then says so and names no part.
    """

    settled = manager.idempotency.settled_parts(key)
    is_handed_back = False

    def part(index: int, title: str | None) -> dict[str, Any] | None:
        nonlocal is_handed_back
        artifact = borrowed.files[index]
        call = {**wire, "files": [wire["files"][index]], **({"title": title} if "title" in wire else {})}
        state = _stated(command, root, artifact) if plain and not is_handed_back and index not in settled else None
        terminal = ask(index, call, state, "claimed_before" if is_handed_back else "args_unported")
        if terminal is None:
            if not is_handed_back:
                manager.idempotency.python_part(key)
                is_handed_back = True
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
    """Whether a worker reads a file of this name as it stands, or not at all, or it is a photo, for which `_preview` and
    `_evidence_steps` do the rest. Of any other kind this process asks more before or after the save."""
    if document_containers.is_container(stored):
        return False
    if media_types.media_type_for(stored) is None:
        return not media_previews.supports(stored)
    if not _is_photo(stored) and (Path(stored).suffix.lower() not in media_types.TEXT_EXTS or media_previews.supports(stored)):
        return False
    # Without a worker `media_processing.reconcile_media` writes the page again right after the save, to say so. Python
    # derives the rows of both writes at once, and after a commit of the core they would be derived twice.
    return media_processing._runtime_unavailable(root) is None


def _is_photo(stored: str) -> bool:
    return media_types.media_type_for(stored) == picture_terms.PICTURE_KIND


def _preview(stored: str, sha256: str) -> dict[str, str | None]:
    """Of a photo, the bytes that its page asks a preview for, by the setting that `media_previews.stamp_intent` reads.
    `preview_stands` reads the setting again before the file gets its place."""
    if not _is_photo(stored):
        return {}
    return {"preview_requested_sha256": sha256 if media_engines.preview_generation_enabled() else None}


def preview_stands(file: dict[str, Any]) -> bool:
    """Whether the preview setting is still the one that this state of a file was read under."""
    return "preview_requested_sha256" not in file or (
        file["preview_requested_sha256"] is not None) == media_engines.preview_generation_enabled()


def _fits_source(root: Path, artifact: client_artifacts.StagedArtifact) -> bool:
    name = artifact.filename
    try:
        if not _is_small_upload(artifact) or add.source_artifact_name(name) != name:
            return False
    except add.AddError:
        return False
    suffix = add.source_artifact_suffix(name)
    return bool(suffix) and _is_plain_file(root, f"a{suffix}")


def state(root: Path, artifact: client_artifacts.StagedArtifact) -> dict[str, Any] | None:
    """The held file of a Source."""
    from .governance import principal

    if not _fits_source(root, artifact):
        return None
    suffix = add.source_artifact_suffix(artifact.filename)
    stored = f"a{suffix}"
    # What the vault does with an original is the same for each caller, as in `save_route.Route.state`.
    with principal.request_scope(principal.owner_principal(surface="library")):
        tree = save_state_evidence.state(root)
    return {
        "path": str(artifact.path), "size": artifact.size, "sha256": artifact.sha256,
        "content_type": artifact.content_type, "file_id": artifact.file_id, "name": artifact.filename, "suffix": suffix,
        "media": media_types.media_type_for(stored), "tree": tree, **_preview(stored, artifact.sha256),
    }


def _fits_evidence(root: Path, artifact: client_artifacts.StagedArtifact) -> bool:
    name = artifact.filename
    return (_is_small_upload(artifact) and preserve._sanitize_filename(name) == name and bool(Path(name).suffix)
            and _is_plain_file(root, name))


def evidence_state(root: Path, artifact: client_artifacts.StagedArtifact) -> dict[str, Any] | None:
    """The held file of an original, with what `preserve.preserve` looks up in its name and its bytes."""
    if client_artifacts._EVIDENCE_SOURCE_ACCESS.get() is not None:
        return None  # the file takes the protection that its Source has at the commit, and only Python reads that there
    if not _fits_evidence(root, artifact):
        return None
    name = artifact.filename
    media = media_types.media_type_for(name)
    with artifact.path.open("rb") as stream:
        inspection = source_inspection.inspect_source(stream, filename=name, size=artifact.size)
    return {
        "path": str(artifact.path), "size": artifact.size, "sha256": artifact.sha256,
        "content_type": (artifact.content_type or "").strip() or mimetypes.guess_type(name)[0],
        "file_id": artifact.file_id, "name": name, "media": media, "kind": preserve._sidecar_kind(inspection),
        "inspected": None if inspection is None else {
            "status": inspection.status, "format": inspection.dataset_format, "rows": inspection.rows, "body": inspection.body},
        **_preview(name, artifact.sha256),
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
            body=add._describe_artifact(artifact.filename, artifact.sha256, artifact.size), strict=False)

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
    from . import media_store

    said: list[str] = []

    def camera() -> None:
        """What `preserve.preserve` says of a photo, from the file under the name that it has now."""
        original = root / row["stored_path"]
        if _is_photo(original.name) and capture_metadata.lacks_camera_metadata(root, original, original.name):
            said.append(preserve.NO_CAMERA_METADATA_WARNING)

    def media() -> None:
        try:
            client_artifacts._schedule_media(manager, root, row["stored_path"], said, kept="evidence",
                                             operation="preserve_artifacts_media")
        finally:
            row["warnings"][:0] = [*said, *also]  # the core's own is that of `_add_citation`, which Python adds last

    return (
        # In the order of `preserve`: the look at the file, then its job for the media store, which may take the bytes away.
        camera,
        lambda: media_store.enqueue_offload(root, root / row["stored_path"]),
        media,
        lambda: client_artifacts._name_tables(root, row, artifact),
    )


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
        camera, offload, media, tables = _evidence_steps(manager, root, row, artifact)

        def media_in_batch() -> None:
            with due_state.batch_scope(root):  # the call is one batch, whose advice comes once, at its end
                media()

        def let_go() -> None:
            files = {**borrowed.files}
            borrowed.files.clear()  # whatever fails, the upload is spent, and nobody lets it go a second time
            client_artifacts._release_staged(root, files, borrowed.refusals)

        def advise() -> None:
            terminal["leaf_result"] = commands._carrying_batch_advisories(root, leaf)

        _run(camera, offload, media_in_batch, tables, let_go, lambda: _count(terminal, leaf),
             lambda: commands._note_committed_artifact_targets(leaf), advise)

    return follow


def _count(terminal: dict[str, Any], leaf: Mapping[str, Any]) -> None:
    terminal["warnings_count"] = mutation_terminal._warning_count(leaf)


def _nothing(_terminal: dict[str, Any]) -> None:
    """This process made the save, so nothing is left to do for it."""
