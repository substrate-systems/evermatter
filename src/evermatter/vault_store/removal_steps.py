"""The named steps of ``places.STEPS`` that a removal runs after its commit (OpenSpec remove-saved-source, D4).

A step returns once it has read that its place is empty, and raises ``Unfinished`` otherwise. Each one can repeat. The
copies in media stores are in ``removal_replicas``.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from contextlib import closing, suppress
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from . import (
    ownership,
    places,
    projector,
    relationship_files,
    removal,
    removal_stays,
    state_registry,
    write,
)
from .removal_work import (
    Task,
    Unfinished,
    check,
    clear_database,
    delete_rows,
    found,
    full_text,
    optimize,
    table_kinds,
    truncate,
)

if TYPE_CHECKING:
    from ..collection_store.store_database import Connection
    from ..collection_store.writer import CollectionWriter
    from ..embedding_index import EmbeddingIndex

_WITHIN = "IN (SELECT value FROM json_each(?1))"
#: One unit on the store thread deletes this many original files after one look at who still files them.
ORIGINALS_PER_UNIT = 50


def _own(task: Task, step: str) -> Iterator[tuple[Path, places.Database]]:
    """The databases of the state folder that ``step`` clears."""
    for key, path in found(task.state_dir):
        entry = state_registry.STATE[key]
        if isinstance(entry, places.Database) and entry.step == step:
            yield path, entry


# -------------------------------------------------------------------------------------------- files in the vault folder


def files(task: Task) -> None:
    """Wait for the projector, which deletes the removed files and writes the changed ones. A file that it left because
    its bytes differ is recorded as returned. The store does not hold the further parts of a text or the receipts of
    corrections, so they go here."""
    from .. import held_fs, source_corrections

    pages = [*task.pages, *task.rewritten, *task.marker.work.get("related", ())]
    paths = json.dumps([*pages, *map(relationship_files.path_for, pages), *(path for path, _ in task.originals)])
    with task.read() as conn:
        # A reason tells no number of files: one of them can lie in a folder that the access file closes.
        waiting, held = conn.execute(
            f"SELECT EXISTS (SELECT 1 FROM store_projection_queue WHERE path {_WITHIN} OR from_path {_WITHIN}), "  # noqa: S608
            f"EXISTS (SELECT 1 FROM store_held WHERE path {_WITHIN} AND path NOT IN (SELECT value FROM json_each(?2)))",
            (paths, json.dumps(task.paths)),
        ).fetchone()
        free = json.loads(task.binds(conn)["free"])
    if waiting:
        raise Unfinished("files wait to be written or deleted")
    if held:
        raise Unfinished("changed files wait for the owner, and the service did not write over them")
    for rel, sha256, _ in task.marker.work.get("pages", ()):
        if rel in free and ownership.classify(rel) is ownership.Ownership.NONE:
            task.store(lambda _writer, rel=rel, sha256=sha256: _delete_part(task.root, rel, sha256))
    with held_fs.acquire(projector.anchor(task.root)).require() as filesystem:
        for rel in (*free, *map(relationship_files.path_for, set(free) & set(task.pages))):
            disk = projector.observe(filesystem, rel, keep_body=True)
            if disk is not None:
                task.store(lambda writer, rel=rel, disk=disk: _note_if_returned(writer, rel, disk))
    for identity in task.identities:
        source_corrections.forget(task.root, identity)


def _delete_part(root: Path, rel: str, sha256: str) -> None:
    _delete_exact(root, rel, sha256)
    with suppress(OSError):  # another file still lies in the folder
        (root / rel).parent.rmdir()


def _delete_exact(root: Path, rel: str, sha256: str) -> None:
    from .. import held_fs

    with held_fs.acquire(projector.anchor(root)).require() as filesystem:
        disk = projector.observe(filesystem, rel)
        if disk is not None and disk.sha256 == sha256:
            projector.unlink_exact(filesystem, rel, disk)


def imports(task: Task) -> None:
    """Delete each staged copy of the Source whose import is done. Any other one is on the list of what stays."""
    contents = task.marker.work["contents"]
    with task.read() as conn:
        kept = removal.filing(conn, contents)
    going, _ = removal_stays.imports(task.root, contents, kept)
    for rel, sha256 in going:
        # This thread holds the vault boundary, which a filing holds too, and not the store thread: it can be a long file.
        with projector._holding_boundary(task.root, "source_removal"):
            with task.read() as conn:
                shared = removal.filing(conn, (sha256,))
            if not shared and removal_stays.import_done(task.root, removal_stays.stage_of(rel)):
                _delete_exact(task.root, rel, sha256)
        if task.stopped():
            raise Unfinished("the service stopped")


def _note_if_returned(writer: CollectionWriter, rel: str, disk: projector.OnDisk) -> None:
    with writer.handle.transaction(collection_free=True) as tx:
        if removal.returned_file(tx, rel, disk.sha256, disk.body):
            removal.note_returned(tx, removal.file_keys(rel, disk.sha256, disk.body))


def exports(task: Task) -> None:
    """Delete the exported edits of the removed pages: ``<date>/<path>``, and ``<name>.<n><suffix>`` for a later one."""
    from . import held

    folder = task.state_dir / held.EXPORT_FOLDER
    for day in folder.iterdir() if folder.is_dir() else ():
        for rel in task.pages:
            target = day / rel
            name = PurePosixPath(rel)
            for copy in target.parent.iterdir() if target.parent.is_dir() else ():
                number = copy.name.removeprefix(f"{name.stem}.").removesuffix(name.suffix)
                if copy.name == name.name or (copy.name == f"{name.stem}.{number}{name.suffix}" and number.isdecimal()):
                    copy.unlink(missing_ok=True)


# ----------------------------------------------------------------------------------- the activity log and the index page


def mentions(task: Task) -> None:
    """Clear what the activity log and the index page say about the Source. A date, the kind of change and the path stay."""
    from .. import vault
    from ..kbdir import managed_join, managed_relative

    names = {
        managed_relative(form)
        for path in (*task.paths, *task.marker.work.get("earlier", ()))
        for form in (path, path.removesuffix(".md"))
    }
    logs = [vault.relative_posix(path, task.root) for path in vault._operation_log_paths(task.root)]
    for rel in (*logs, managed_join("index.md")):
        clean = _without_descriptions if rel in logs else _without_bullets
        while task.store(lambda writer, rel=rel, clean=clean: _rewrite(task, writer, rel, clean, names)):
            pass


def _rewrite(task: Task, writer: CollectionWriter, rel: str, clean, names: set[str]) -> bool:
    """Commit one page without the description. Returns whether it changed."""
    row = writer.connection.execute("SELECT body, sha256 FROM store_pages WHERE path = ?", (rel,)).fetchone()
    if row is None:
        return False
    text = bytes(row[0]).decode("utf-8")
    cleared = clean(text, names)
    if cleared == text:
        return False
    if rel not in task.rewritten:
        # Before the commit, so that a stop between the two never hides that this page's old words are still indexed.
        with writer.handle.transaction(collection_free=True) as tx:
            task.update_in(tx, lambda work: work["rewritten"].append(rel))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "cleared the description of a removed Source",
        puts=(write.PagePut(rel, cleared.encode("utf-8")),), expect={rel: write.Expect(sha256=row[1])},
    ))
    return True


def _without_descriptions(text: str, names: set[str]) -> str:
    """The log with each entry of a removed page cut to its heading. Any other section is the owner's and stays."""
    from .. import vault

    kept, at = [], 0
    for entry in vault._LOG_ENTRY_HEADER_RE.finditer(text):
        if entry.group(3).strip() not in names:
            continue
        # The writers quote each line of a body, so a line that starts a section is never part of one.
        following = re.compile(r"^## ", re.MULTILINE).search(text, entry.end())
        end = len(text) if following is None else following.start()
        newline = "\r\n" if entry.group(0).endswith("\r") else "\n"
        kept.append(text[at:entry.end()])
        kept.append(newline.removeprefix("\r") + newline if text[entry.end():end].strip() else text[entry.end():end])
        at = end
    return "".join((*kept, text[at:]))


def _without_bullets(text: str, names: set[str]) -> str:
    """The index page with each recent-activity bullet about a removed page cut after its path."""
    from .. import indexes
    from ..kbdir import managed_relative

    start = text.find(indexes.INDEX_RECENT_HEADER)
    if start == -1:
        return text
    end = text.find("\n## ", start + 1)
    end = len(text) if end == -1 else end
    lines = text[start:end].splitlines(keepends=True)
    for number, line in enumerate(lines):
        # A bullet names its page in its first code span (`add._activity_summary`).
        head, opened, rest = line.partition("`")
        span, closed, tail = rest.partition("`")
        if line.startswith("- ") and opened and closed and tail.strip() and managed_relative(span.strip()) in names:
            lines[number] = f"{head}`{span}`{line[len(line.rstrip()):]}"
    return text[:start] + "".join(lines) + text[end:]


# ------------------------------------------------------------------------------------ originals, pictures and recordings


def originals(task: Task) -> None:
    """Delete each original from the pool, with the copy that an integrity check kept, unless another page files it."""
    digests = list(dict.fromkeys(sha256 for _, sha256 in task.originals))
    for start in range(0, len(digests), ORIGINALS_PER_UNIT):
        batch = digests[start:start + ORIGINALS_PER_UNIT]
        task.store(lambda writer, batch=batch: _drop_originals(task.root, writer.connection, batch))


def _drop_originals(root: Path, conn: Connection, digests: list[str]) -> None:
    """Runs inside the vault boundary, which a filing of the same bytes also holds until the store has it."""
    held = removal.filing(conn, digests)
    for digest in digests:
        if digest not in held:
            _drop_original(root, digest)


def _drop_original(root: Path, digest: str) -> None:
    from .. import held_fs, original_fixity, original_pool

    original_fixity.kept_path(root, digest).unlink(missing_ok=True)
    try:
        with original_pool.open_object(root, digest, None) as source:
            version = source.version
        original_pool.evict_object(root, digest, expected_version=version)
    except held_fs.HeldFsError as error:
        if error.code != "MISSING":
            raise


def media(task: Task) -> None:
    """Drop what was made from the removed pictures and recordings, after the job that still works on one of them."""
    from .. import embeddings, media_previews, onnx_asr_runtime

    with task.read() as conn:
        free = json.loads(task.binds(conn)["free"])
    for path, entry in _own(task, "media"):
        if "jobs" in entry.tables:
            clear_database(task, path, entry, before=_no_running_job)
    embeddings.delete_clip_after_remove(task.root, free)
    media_previews.retire(task.root, free)
    previews = media_previews.store_path(task.root)
    for rel in free:
        if media_previews.supports(rel) and media_previews._record_path(previews, rel).exists():
            raise Unfinished("a preview is left")
        onnx_asr_runtime.discard_progress(task.root, rel)
    for path, entry in _own(task, "media"):
        # The face store's own writer has dropped the rows. This repeats its result, cleans the log and checks.
        clear_database(task, path, entry)


def _no_running_job(conn: Connection, binds: dict[str, str]) -> None:
    """A running job still writes its progress, so its row goes after it ends. A start of one waits for this lock."""
    if conn.execute(
        "SELECT 1 FROM jobs WHERE state = 'running' AND binary_rel IN (SELECT value FROM json_each(:free)) LIMIT 1", binds,
    ).fetchone():
        raise Unfinished("a job still works on the picture or the recording")


# ------------------------------------------------------------------------------------------------ answers and copies


def receipts(task: Task) -> None:
    """Replace each kept answer that names the Source by "outcome unknown", so that a repeat never saves it again."""
    from ..writer_lease import _OUTCOME_UNKNOWN_PAYLOAD, get_manager

    store = get_manager().idempotency
    if not store.path.is_file():
        return
    with task.read() as reader:
        names = task.binds(reader)["names"]
    naming = (
        "SELECT key, state FROM mutations WHERE result IS NOT NULL AND EXISTS "
        "(SELECT 1 FROM json_each(?) WHERE instr(result, CAST(value AS BLOB)))"
    )
    with closing(store._connect()) as conn:
        # The search reads every kept answer, so it takes no write lock.
        keys = [(_OUTCOME_UNKNOWN_PAYLOAD, key) for key, state in conn.execute(naming, (names,)) if state == "completed"]
        conn.executemany("UPDATE mutations SET result = ? WHERE key = ? AND state = 'completed'", keys)
        conn.commit()
        if conn.execute(naming, (names,)).fetchone():
            raise Unfinished("a save that names it has not finished")
        truncate(conn)


def journals(task: Task) -> None:
    """Forget each save of the core that names the Source: its journal, its outcome and its result.

    A journal holds the whole request and the earlier text of each page that its save replaced. The daily audit ends the
    same three after 30 days (`save_audit_expiry`), and it checks no save without them.
    """
    from .. import save_audit, save_findings, save_settle

    with task.read() as conn:
        names = json.loads(task.binds(conn)["names"])
    names += [name.removesuffix(".md") for name in names if name.endswith(".md")]
    # A JSON text holds a name with its quotation marks and backslashes escaped.
    forms = sorted({form for name in names for form in (name, json.dumps(name, ensure_ascii=False)[1:-1])})
    folder = save_audit.journals_of(task.root)
    files: dict[str, list[Path]] = {}
    holders: set[str] = set()
    for path in (*folder.glob("*.*"), *folder.glob(f"{save_findings.HELD_DIRNAME}/*.*")):
        if task.stopped():
            raise Unfinished("the service stopped")
        with suppress(FileNotFoundError):  # the core removes old journals while it saves
            held = path.read_bytes()
            token = path.name.partition(".")[0]
            files.setdefault(token, []).append(path)
            if any(form.encode() in held for form in forms):
                holders.add(token)

    def forget(writer: CollectionWriter) -> int:
        outcome, result = save_settle.OUTCOME, save_settle.RESULT
        # A token begins with its time. An older save without an outcome has ended, and none of it is in the store.
        running = f"{int((time.time() - _SAVE_ENDS_SECONDS) * 1000):012x}"
        with writer.handle.transaction(collection_free=True) as tx:
            named = {token for (token,) in tx.execute(
                "SELECT substr(key, ?) FROM store_meta WHERE key GLOB ? AND EXISTS "
                "(SELECT 1 FROM json_each(?) AS form WHERE instr(store_meta.value, form.value))",
                (len(result) + 1, f"{result}*", json.dumps(forms)),
            )}
            settled = {token for token in holders | named if token < running or tx.execute(
                "SELECT 1 FROM store_meta WHERE key = ?", (outcome + token,)).fetchone()}
            for token in settled:  # the journal goes first, so that a stop in between leaves the outcome for the next run
                for path in files.get(token, ()):
                    path.unlink(missing_ok=True)
            tx.executemany("DELETE FROM store_meta WHERE key = ?", [(kind + token,) for token in settled for kind in (outcome, result)])
        return len((holders | named) - settled)

    if task.store(forget):
        raise Unfinished("a save that names it has not finished")


#: No save of the core runs this long.
_SAVE_ENDS_SECONDS = 3600.0


def projections(task: Task) -> None:
    """Check the copies that a sharing rule releases. No collector runs in the service, so they can only be named."""
    import sqlite3

    with task.read() as reader:
        names = task.binds(reader)["names"]
    folder = task.state_dir / ".authorization-projections"
    for rows in folder.glob("*/rows.sqlite"):
        with closing(sqlite3.connect(rows.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
            if conn.execute(
                "SELECT 1 FROM projection_items WHERE EXISTS "
                "(SELECT 1 FROM json_each(?) WHERE instr(item_identity, value)) LIMIT 1", (names,),
            ).fetchone():
                raise Unfinished("a copy for a sharing rule still names it")


# ------------------------------------------------------------------------------------------------------- the indexes


def embeddings(task: Task) -> None:
    """Drop the vectors, the text and the terms of the removed and the rewritten pages from each vector index."""
    from .. import embeddings as vectors
    from .. import recall_migration

    building = recall_migration.building_sidecar(task.root)
    recall_migration.retire(task.root, keep=building)
    index = vectors.get_embedding_index(task.root)
    for path, entry in _own(task, "embeddings"):
        _clear_vectors(task, index, path, entry)


def _clear_vectors(task: Task, index: EmbeddingIndex, path: Path, entry: places.Database) -> None:
    from ..embedding_index import StoreStamp

    with task.read() as conn:
        binds = task.binds(conn)
    # The index's own writer: its connection holds the triggers that also clear the terms of a deleted row.
    index.purge_paths_if_present(json.loads(binds["touched"]), connection_path=path)
    if path == index.path:
        # The stamp went with the rows, and the vector drain may have passed the page already.
        index.record_store_stamps({rel: StoreStamp("", 0, owed=True) for rel in json.loads(binds["kept"])})
    with closing(index._connect(path)) as conn:
        tables = table_kinds(conn)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            # A page that stays can have its new rows since the purge.
            delete_rows(conn, entry, tables, {**binds, "touched": binds["free"]})
            optimize(conn, tables)
        check(conn, entry, binds)
        truncate(conn)


def store(task: Task) -> None:
    """Write each full-text index of the store again, once no derivation can still touch a row with the old text."""
    with task.read() as conn:
        tables = table_kinds(conn)
    for index in full_text(tables):
        task.store(lambda writer, index=index: _optimize_store(task, writer, index))
        if task.stopped():
            raise Unfinished("the service stopped")
    from ..collection_store import connection

    entry = state_registry.STATE["collections.sqlite"]
    assert isinstance(entry, places.Database)
    # Without the guard, whose views would hide a row from this check. The answer names a table and never a row.
    with closing(connection.open_reader(connection.store_path(task.root), governed=False)) as conn:
        check(conn, entry, task.binds(conn))
    emptied, _ = task.store(lambda writer: writer.handle.checkpoint_frames())
    if not emptied:
        raise Unfinished("a reader still holds the store's log")


def _optimize_store(task: Task, writer: CollectionWriter, index: str) -> None:
    """One index in one transaction, so that a save waits for one index and not for all of them. The queue is read in
    the same transaction, because a delete after the command would only mark the words."""
    with writer.handle.transaction(collection_free=True) as tx:
        waiting, failed = tx.execute(
            f"SELECT COUNT(*), COUNT(failed_code) FROM store_derivation_queue WHERE path {_WITHIN}",  # noqa: S608
            (json.dumps([*task.paths, *task.rewritten]),),
        ).fetchone()
        if waiting:
            raise Unfinished("pages wait for the search index" + (", and some of them failed" if failed else ""))
        tx.execute(f'INSERT INTO "{index}"("{index}") VALUES (\'optimize\')')  # noqa: S608 - a name of the schema
