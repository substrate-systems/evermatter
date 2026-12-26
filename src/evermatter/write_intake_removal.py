"""The saves of the intake that carry a removed Source (OpenSpec remove-saved-source, D4).

A save carries the Source when it names one of the removed pages as its target, or brings the saved address, the
captured text, the original or the external identity again. A save that only cites the Source, or holds words of it,
belongs to the person and stays. An open, failed or kept save that carries it ends as failed and keeps no content. An
applied save keeps its state for a repeated request and drops an outcome that names the Source.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import duplicates, memory_refs, source_capture, vault, write_intake, write_intake_pins
from .write_intake import APPLIED, APPLYING, FAILED

#: The columns that stay on a closed save. The close resets each other column, so a column of a later release that
#: holds content is cleared without a change here.
_KEPT = frozenset({  # nosemgrep: ep-word-set -- columns of the intake's own table.
    "seq", "id", "command", "principal", "surface", "scope", "attempts", "accepted_at", "next_attempt_at", "named_at",
    "told_at", "generation", "declaration_change",
})
#: An applied save also keeps what a repeated request finds it by.
_KEPT_APPLIED = _KEPT | {
    "state", "origin", "origin_ttl", "updated_at", "finished_at", "commit_reached", "replay_key", "replay_digest",
    "replay_runs", "resend_digest", "resend_claim",
}


class StillApplied(Exception):
    """A save that carries the Source is being applied. It ends by itself, and the store refuses its commit."""


@dataclass(frozen=True, slots=True)
class Removed:
    """What identifies a removed Source in a save: its memory ids, the keys of its paths (`path_keys`), and digests.

    `names` are the texts by which an outcome names it: the ids, and the paths that nothing new holds.
    """

    at: float
    ids: frozenset[str]
    paths: frozenset[str]
    names: frozenset[str]
    addresses: frozenset[str]
    contents: frozenset[str]
    captures: frozenset[str]

    def target(self, value: object) -> bool:
        """Whether a declared target of a save is a removed page, its address or its external identity."""
        from .vault_store import path_keys, removal

        if isinstance(value, Mapping):
            return capture_digest(value) in self.captures
        if not isinstance(value, str) or not value.strip():
            return False
        if (identity := memory_refs.parse_memory_ref(value)) is not None:
            return identity in self.ids
        if (address := duplicates.canonical_url(value)) is not None and removal.digest(address) in self.addresses:
            return True
        return any(path_keys.key(form) in self.paths for form in _spellings(value))

    def content(self, value: str) -> bool:
        return (duplicates.text_payload_sha256(value) in self.contents
                or hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest() in self.contents)


def _spellings(path: str) -> Iterator[str]:
    from .kbdir import managed_join, managed_relative

    path = path.strip().replace("\\", "/")
    for rel in {path, managed_join(managed_relative(path))}:
        yield rel
        if not rel.lower().endswith(".md"):
            yield rel + ".md"


def capture_digest(identity: object) -> str | None:
    """One digest for each spelling of an external identity, or None for a value that is none."""
    try:
        valid = dict(source_capture.validate_identity(identity))
    except source_capture.SourceCaptureError:
        return None
    return hashlib.sha256(json.dumps(valid, sort_keys=True).encode("utf-8")).hexdigest()


def payload_of(rel: str, raw: bytes) -> str | None:
    """The digest of the text or the original that a removed page holds, also for a retired copy or one in Trash."""
    from .kbdir import managed_join

    if vault.in_append_only_tree(rel) is None:
        rel = managed_join(f"Sources/{rel.rpartition('/')[2]}")
    payload = duplicates.derive_page_payload(rel, raw, retired=True)
    return None if payload is None else payload.sha256


def carries(vault_root: Path, row: Mapping[str, Any], removed: Removed) -> bool:
    """Whether the stored call of ``row`` brings the Source, or changes one of its pages."""
    from . import commands, write_intake_kept
    from .command_surface import resolve_command

    if any(sha256 in removed.contents for sha256 in _file_digests(vault_root, row)):
        return True
    arguments = json.loads(row["arguments"]) if row["arguments"] else {}
    tool = (json.loads(row["surface"]) if row["surface"] else {}).get("tool")
    leaf = write_intake_kept._leaf_of(  # noqa: SLF001 - the same reading of a stored call as a redeem
        row["command"], arguments, row.get("argument_form") or "leaf", tool)
    # A call that no route reads any more still shows what its own fields say.
    leaf = arguments if leaf is None else leaf
    command = resolve_command(row["command"], commands.product_commands_for("mcp"))
    custody = None if command is None else commands.save_custody(command, leaf)
    if custody is not None and any(map(removed.target, custody.target_values(leaf))):
        return True
    return any(isinstance(value, str) and removed.content(value) for value in leaf.values())


def _file_digests(vault_root: Path, row: Mapping[str, Any]) -> Iterator[str]:
    manifest = json.loads(row["input_manifest"]) if row.get("input_manifest") else {}
    for file in manifest.get("files", ()):
        yield str(file.get("sha256")).removeprefix("sha256:")
    if pins := write_intake_pins.pinned_ids(row.get("file_states")):
        contents = write_intake_pins.kept_contents(vault_root, row["file_states"])
        if contents is None:
            raise OSError(f"the record of one of {len(pins)} kept files cannot be read")
        for digests in contents.values():
            yield from (digest.removeprefix("sha256:") for digest in digests)


def close(vault_root: Path, removed: Removed) -> int:
    """Close each save accepted before the removal that carries the Source. Returns how many it changed.

    It reads the stored calls without the write lock and then changes each row only as it read it.
    """
    try:
        with write_intake._store(vault_root, mode="read") as conn:  # noqa: SLF001
            carrying, naming, busy = _find(vault_root, conn, removed)
    except FileNotFoundError:
        return 0
    pins: tuple[str, ...] = ()
    if carrying or naming:
        with write_intake._write(vault_root) as conn:  # noqa: SLF001
            pins = write_intake_pins.held_by(conn, *(row["id"] for row in carrying))
            for row in carrying:
                _reset(conn, row, closed=True)
            for row in naming:
                _reset(conn, row, closed=False)
    write_intake_pins.release(vault_root, pins)
    if carrying:
        write_intake.release_inputs(vault_root)
        for row in carrying:
            _forget(vault_root, row)
        write_intake._note_failed(vault_root)  # noqa: SLF001
    if busy:
        raise StillApplied
    return len(carrying) + len(naming)


def kept_files(vault_root: Path, removed: Removed) -> bool:
    """Whether bytes of a closed save are left: a prepared file whose receipt ended, or a pinned one that no row keeps.

    A stop between the close and the release leaves such a pin. It goes here.
    """
    from . import private_state, reserved_paths, state_paths

    folder = state_paths.vault_state_dir(vault_root)
    if not write_intake.store_path(vault_root).is_file():
        return False
    pinned = folder / write_intake_pins.STORE_DIRNAME
    if pinned.is_dir():
        write_intake_pins.sweep_pending(vault_root, limit=1000, deadline=time.monotonic() + 5.0)
        # The lock under which a save places its files, so a pin without a row is no save's.
        with write_intake._write(vault_root) as conn:  # noqa: SLF001
            held = {pin for (states,) in conn.execute("SELECT file_states FROM intake WHERE file_states IS NOT NULL")
                    for pin in write_intake_pins.pinned_ids(states)} if _has_file_states(conn) else set()
            left = [record for record in pinned.glob("*.json")
                    if record.stem not in held and _digest_of(record) in removed.contents]
            private_state.remove(*(path for record in left for path in (record.with_suffix(".bin"), record)))
        if any(path.exists() for record in left for path in (record.with_suffix(".bin"), record)):
            return True
    if not (folder / reserved_paths.WRITE_INTAKE_INPUTS_DIRNAME).is_dir():
        return False
    write_intake.release_inputs(vault_root)
    with write_intake._store(vault_root, mode="read") as conn:  # noqa: SLF001
        return write_intake._has_table(conn, "intake_input_preparations") and conn.execute(  # noqa: SLF001
            "SELECT 1 FROM intake_input_preparations WHERE done = 1 LIMIT 1").fetchone() is not None


def _has_file_states(conn: sqlite3.Connection) -> bool:
    return any(name == "file_states" for _, name, *_ in conn.execute("PRAGMA table_info(intake)"))


def _digest_of(record: Path) -> str | None:
    try:
        return json.loads(record.read_text(encoding="utf-8")).get("sha256")
    except (OSError, ValueError, AttributeError):
        return None


def _forget(vault_root: Path, row: Mapping[str, Any]) -> None:
    """Tell the drainer and the idempotency store that the save is over, as any other failure does."""
    from .writer_lease import get_manager

    write_intake._note_finished(vault_root, row["origin"], row["id"], None, state=FAILED)  # noqa: SLF001
    if row.get("replay_key") is not None:
        scope = write_intake._refusal_scope(vault_root)  # noqa: SLF001
        get_manager().idempotency.drop_refusal(row["replay_key"], scope, row["id"])


#: What the close needs of a row once it is read, so that no list holds the arguments of every save.
_HEADER = ("id", "generation", "origin", "replay_key")


def _find(vault_root: Path, conn: sqlite3.Connection, removed: Removed) -> tuple[list[dict], list[dict], bool]:
    """The open and ended saves that carry the Source, the applied ones that name it, and whether one is applied now."""
    carrying: list[dict] = []
    naming: list[dict] = []
    busy = False
    for stored in conn.execute("SELECT * FROM intake WHERE accepted_at <= ? ORDER BY seq", (removed.at,)):
        row = dict(stored)
        header = {name: row.get(name) for name in _HEADER}
        if row["state"] == APPLIED:
            if row["outcome"] and any(_says(row["outcome"], name) for name in removed.names):
                naming.append(header)
        elif (row["arguments"] or row.get("input_manifest") or row.get("file_states")) and carries(
            vault_root, row, removed,
        ):
            if row["state"] == APPLYING:
                busy = True
            else:
                carrying.append(header)
    return carrying, naming, busy


def _says(text: str, name: str) -> bool:
    return name in text or json.dumps(name)[1:-1] in text


def _reset(conn: sqlite3.Connection, row: Mapping[str, Any], *, closed: bool) -> None:
    """Set each column that can hold content to its default, in the caller's transaction, unless the row moved on."""
    from .vault_store import removal

    now, fixed = time.time(), {}
    if closed:
        refusal = write_intake._report_json(removal.SourceRemoved("the save").as_public_dict())  # noqa: SLF001
        fixed = {"state": FAILED, "error_code": removal.CODE_REMOVED, "error": refusal, "updated_at": now,
                 "finished_at": now}
    kept = {*fixed, *(_KEPT if closed else _KEPT_APPLIED)}
    # The schema's own text for a default, so a counter returns to 0 and a text to nothing.
    empty = [f'"{name}" = {default or "NULL"}' for _, name, _, _, default, _ in conn.execute("PRAGMA table_info(intake)")
             if name not in kept]
    changes = ", ".join((*(f"{name} = ?" for name in fixed), *empty, "generation = generation + 1"))
    if not conn.execute(
        f"UPDATE intake SET {changes} WHERE id = ? AND generation = ? AND state != ?",  # noqa: S608 - the table's own columns
        (*fixed.values(), row["id"], row["generation"], APPLYING),
    ).rowcount:
        return
    if write_intake._has_table(conn, "intake_titles"):  # noqa: SLF001
        conn.execute("DELETE FROM intake_titles WHERE seq = (SELECT seq FROM intake WHERE id = ?)", (row["id"],))
    if closed and write_intake._has_table(conn, "intake_input_preparations"):  # noqa: SLF001
        conn.execute("UPDATE intake_input_preparations SET done = 1 WHERE receipt_id = ?", (row["id"],))
        conn.execute("DELETE FROM intake_input_aliases WHERE receipt_id = ?", (row["id"],))
