"""Commit with the core's transaction what Python planned: the proof of the transaction apart from any command.

No command of the core decides a save yet. Python therefore plans the save as always, and in place of
`write.commit` its change goes, as a core's plan, to the engine's test binary (`save/proof.rs`). What the store
holds afterwards is the transaction's work alone. A change that a plan cannot say is `Unplanned`, and Python commits
it, as it does a change that the core refuses.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
from collections import Counter
from collections.abc import Iterator, Mapping
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

BINARY = "EVERMATTER_SAVE_TEST_BINARY"
_PLAN, _ANSWERS = "EVERMATTER_SAVE_PLAN", "EVERMATTER_SAVE_ANSWERS"
_FENCING_TOKEN = 1
#: Every field of a change that a plan has a form for. Any other one must be empty.
_PLANNED = frozenset({"origin", "reason", "puts", "expect", "meta_entries", "relationship_change", "anchor_landings", "moves",
                      "binary_moves", "binary_deletes", "binaries"})
#: What a plan says of a relation change. The guards become `seen` (`_relations`), and the others must be empty.
_RELATED = frozenset({"actor", "reason", "identities", "added", "retired",
                      "expected_outgoing", "expected_retirement", "supersession_check"})


class Unplanned(Exception):
    """The change holds something that the core's plan has no form for yet."""


def _log(old: str, new: str) -> dict[str, str]:
    from evermatter import indexes

    at = old.index(indexes.LOG_SEPARATOR) + len(indexes.LOG_SEPARATOR)
    added = new[at : at + len(new) - len(old)]
    shape = re.fullmatch(r"\n([^\n]+)\n\n(.*)\n\n", added, re.DOTALL)
    if shape is None or old[:at] + added + old[at:] != new:
        raise Unplanned("the log gains more than one entry")
    return {"edit": "log", "heading": shape[1], "text": shape[2]}


def _index(old: str, new: str) -> Iterator[dict[str, str]]:
    from evermatter import indexes

    before, after = old.split("\n"), new.split("\n")
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        section = next((line for line in reversed(before[:i1]) if line.startswith("## ")), None)
        if tag == "insert" and j2 - j1 == 1 and section:
            edit = "capture" if section == indexes.SOURCES_RECENT_HEADER else "recent"
            yield {"edit": edit, "section": section, "line": after[j1]}
        elif tag == "replace" and i2 - i1 == j2 - j1 and section:
            for was, now in zip(before[i1:i2], after[j1:j2], strict=True):
                counts = [re.fullmatch(r"(.+) \((\d+)\)", line) for line in (was, now)]
                if all(counts) and counts[0][1] == counts[1][1] and int(counts[1][2]) == int(counts[0][2]) + 1:
                    yield {"edit": "heading", "heading": counts[0][1]}
                    continue
                rows = [re.fullmatch(r"- ([^:]+): (\d+(?: \(.+\))?)", line) for line in (was, now)]
                if not all(rows) or rows[0][1] != rows[1][1]:
                    raise Unplanned(f"an index line changes: {was!r}")
                yield {"edit": "counted", "row": rows[1][1], "value": rows[1][2]}
        elif tag == "delete":
            continue  # a line past the cap, which the core drops by itself or shows as a difference
        elif tag != "equal":
            raise Unplanned("an index page changes in more than its lines")


def _history(entry: dict[str, Any], folder: str) -> dict[str, Any]:
    if entry["prior"].keys() != {"source"} or entry["version"] != 1:
        raise Unplanned("a history entry of another form")
    units = [(unit["unit_ref"], unit["before_fingerprint"], unit["after_fingerprint"]) for unit in entry["affected_units"]]
    return {
        "kind": "history", "of": entry["path"], "folder": folder, "memory": entry["parent_ref"].rsplit("/", 1)[1],
        "transition": entry["transition_id"], "at": entry["at"], "operation": entry["operation"],
        "after_sha256": entry["after_hash"], "units": units, "reason": entry["reason"], **entry["actor"],
        "binding": entry["binding"], "release": entry["exomem_version"], "source": entry["prior"]["source"],
    }


def _gains(old: str, new: str) -> list[tuple[int, str]]:
    """The anchors that ``old`` gains, each at a byte of it: the end of a unit's line, or a line of its own."""
    before, after, gains = old.splitlines(keepends=True), new.splitlines(keepends=True), []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        at = len("".join(before[:i1]).encode())
        if tag == "insert":
            gains.append((at, "".join(after[j1:j2])))
        elif tag == "replace" and i2 - i1 == j2 - j1:
            for was, now in zip(before[i1:i2], after[j1:j2], strict=True):
                text = was.rstrip("\r\n")
                gains.append((at + len(text.encode()), now[len(text):].removesuffix(was[len(text):])))
                at += len(was.encode())
        elif tag != "equal":
            raise Unplanned("a page that gains an anchor loses text")
    return gains


def _superseded(new: str, created: list[str]) -> dict[str, str] | None:
    """What the older page of a supersession says now, from which the engine makes its text. None for another change."""
    link = re.search(r'^superseded_by:\n  - "\[\[(.+)\]\]"\n---$', new, re.MULTILINE)
    second = re.search(r"^updated: (.+)$", new, re.MULTILINE)
    return {"by": created[-1], "link": link[1], "second": second[1]} if created and link and second else None


def _prepared(text: str, after: list[Any]) -> dict[str, Any] | None:
    """The prepared transition in ``text``, whose digest covers the first of the puts ``after`` it."""
    from evermatter import relation_review

    record = json.loads(text)
    sealed = record.pop("auxiliary_hash", None)
    if sealed is None:
        return None
    files = [{"path": put.rel, "content_hash": hashlib.sha256(put.body).hexdigest()} for put in after]
    for end in range(len(files)):  # the pages that gain an anchor and the page itself stand after the covered files
        if relation_review._canonical_hash({"schema_version": 1, "writes": files[:end]}) == sealed:
            return {"fields": record, "covers": [file["path"] for file in files[:end]]}
    raise Unplanned("a prepared transition over other files")


def _moved(move: Any, held: tuple[int, str, str], expected: Any) -> dict[str, Any]:
    """The move of one page: where it goes, and what its own text gains by it."""
    from evermatter import page_lineage, semantic_writes, vault

    if move.on_disk or move.on_disk_sha256 is not None:
        raise Unplanned("a page whose file has moved already")
    old = held[2]
    new = old if move.body is None else move.body.decode()
    links, lineage = [], None
    # A writer leaves the links alone, or gives each one that names the page its new name.
    renamed = semantic_writes.rewrite_wikilinks_for_move(old, move.src, move.dst)[0]
    for text in dict.fromkeys((old, renamed)):
        entry = (vault.parse_frontmatter(new)[0].get(page_lineage.LINEAGE_FIELD) or [None])[-1]
        extra = {key: value for key, value in entry.items() if key != page_lineage.PATH_KEY} if isinstance(entry, dict) else {}
        if new != text and (set(extra) - {page_lineage.OPERATION_KEY} or page_lineage.append_entry(text, move.src, extra) != new):
            continue
        lineage = None if new == text else {"operation": extra.get(page_lineage.OPERATION_KEY)}
        if text != old:
            links = _renamed_links(old, move.src, move.dst)
        break
    else:
        raise Unplanned("a page that moves changes in more than its earlier places and its links to itself")
    linked = expected and expected.linked_from
    return {"kind": "moved", "page": move.src, "base": held[:2], "to": move.dst, "links": links, "lineage": lineage,
            "linked_from": None if linked is None else sorted(linked)}


def _side_file(vault: Path, conn: sqlite3.Connection, change: Any) -> dict[str, Any] | None:
    """The side file of the one page that goes to the bin or comes back, or None for a change that does neither."""
    from evermatter import (
        compiled_history,
        extraction_parts,
        kbdir,
        originals,
        trash_metadata,
    )
    from evermatter import vault as vault_module
    from evermatter.vault_store import derivation, sensitivity_lineage

    folder, suffix = f"{kbdir.managed_join(trash_metadata.TRASH_SUBPATH)}/", trash_metadata.METADATA_SUFFIX
    files = [*change.binary_moves, *change.binary_deletes]
    if not any(rel.startswith(folder) for move in change.moves for rel in (move.src, move.dst)):
        if files:
            raise Unplanned("the change has a file that is no page")
        return None
    if len(change.moves) != 1:
        raise Unplanned("several pages go to the bin or come back at once")
    if derivation._OWN_ROWS.get() is not None:
        raise Unplanned("a page under a policy goes to the bin or comes back")
    (move,) = change.moves
    goes = move.dst.startswith(folder)
    if goes and move.src.startswith(folder):
        raise Unplanned("a page moves inside the bin")
    if any(rel.startswith(f"{compiled_history.history_root()}/") for rel in (move.src, move.dst)):
        raise Unplanned("a history entry goes to the bin or comes back")
    if move.body is not None:
        raise Unplanned("a page changes on its way to the bin or back")
    page = (move.dst if goes else move.src) + suffix
    if len(files) != 1 or len(change.binary_moves) != goes or (files[0].dst if goes else files[0].rel) != page:
        raise Unplanned("a page goes to the bin or comes back without its side file alone")
    (held,) = conn.execute("SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", (move.src,)).fetchone() or (None,)
    if held is None:
        raise Unplanned("the change is refused")
    if originals.note_original(vault_module.parse_frontmatter(held)[0]) is not None:
        raise Unplanned("a page that is bound to a file")
    if (vault / extraction_parts.folder_for(Path(move.src))).is_dir():
        raise Unplanned("a page with parts")
    # The core reads no file of the vault, so what stands on the disk is asked here.
    if any(_stands(vault, rel, move.src) for rel in ((move.dst, page) if goes else (move.dst,))):
        raise Unplanned("a file stands at the new place")
    source = files[0].src if goes else page
    try:
        text = (vault / source).read_bytes().decode()
    except (OSError, UnicodeDecodeError):
        raise Unplanned("the side file is missing or is no text") from None
    row = conn.execute("SELECT revision, sha256 FROM store_binaries WHERE path = ?", (page,)).fetchone()
    if goes and hashlib.sha256(text.encode()).hexdigest() != files[0].sha256 or not goes and (row is None or files[0].on_disk):
        raise Unplanned("the change is refused")
    if not goes and _original(text) not in (None, move.dst):
        raise Unplanned("a page comes back to another place than its own")
    return {"folder": folder, "suffix": suffix, "page": page, "text": text,
            "claims": sensitivity_lineage.claim_rules(vault).digest(),
            "way": {"placed": source} if goes else {"dropped": list(row)}}


def _placed_record(vault: Path, rel: str) -> str:
    """The text of the record at ``rel``, which Python's own batch has placed in the vault before its commit.

    The core writes no file in the vault. A step that places a staged file after the commit takes the place of this one."""
    return (vault / rel).read_bytes().decode()


def _pack(vault: Path, conn: sqlite3.Connection, change: Any) -> dict[str, Any] | None:
    """The record of the one installed pack that the change replaces, or None for a change without one."""
    from evermatter.domain_packs import record

    if not change.binaries:
        return None
    if len(change.binaries) != 1:
        raise Unplanned("several files that are no page")
    (written,) = change.binaries
    try:
        text = _placed_record(vault, written.rel)
        pack = json.loads(text)["pack"]["id"]
    except (OSError, ValueError, KeyError, TypeError):
        pack = None
    if not isinstance(pack, str) or record.record_rel(pack) != written.rel:
        raise Unplanned("a file that is no record of a pack")
    held = conn.execute("SELECT revision, sha256 FROM store_binaries WHERE path = ?", (written.rel,)).fetchone()
    if held is None:
        raise Unplanned("the first record of a pack")
    if hashlib.sha256(text.encode()).hexdigest() != written.sha256:
        raise Unplanned("the change is refused")
    return {"kind": "pack", "folder": record.directory(), "id": pack, "base": list(held), "text": text}


def _original(text: str) -> str | None:
    """Where the side file says that its page stood, or None when it does not say it, which the core refuses."""
    try:
        return json.loads(text)["original_path"]
    except (ValueError, KeyError, TypeError):
        return None


def _stands(vault: Path, rel: str, moving: str) -> bool:
    """Whether the disk has a file at ``rel``, or one whose name differs only in letter case or Unicode form."""
    from evermatter.vault_store import path_keys

    place = vault / rel
    if not place.parent.is_dir():
        return False
    beside = ((place.parent / name).relative_to(vault).as_posix() for name in os.listdir(place.parent))
    return any(path_keys.key(each) == path_keys.key(rel) and each != moving for each in beside)


def _renamed_links(text: str, old: str, new: str) -> list[tuple[int, str]]:
    """Each link of ``text`` to its own page, at its byte, with the name that it takes."""
    from evermatter import semantic_writes, vault

    links = []
    renamed = semantic_writes.rewrite_wikilinks_for_move(text, old, new)[0]
    for was, now in zip(vault.rewritable_link_ranges(text), vault.rewritable_link_ranges(renamed), strict=True):
        if text[slice(*was)] != renamed[slice(*now)]:
            name = renamed[now[0] + 2 : now[1] - 2].partition("|")[0].partition("#")[0]
            links.append((len(text[: was[0]].encode()), name))
    return links


def _relations(conn: sqlite3.Connection, change: Any) -> dict[str, Any] | None:
    if change is None:
        return None
    if other := [name for name in change.__dataclass_fields__ if name not in _RELATED and getattr(change, name)]:
        raise Unplanned(f"the relation change has {', '.join(other)}")
    (revision,) = conn.execute("SELECT revision FROM store_mode").fetchone()
    # Python's guards name what the command saw. The caller holds the boundary, so the store still shows it.
    return {
        "actor": change.actor, "reason": change.reason, "seen_at": revision,
        "units": [_unit(unit) for unit in change.identities],
        "added": [(edge.id, edge.source_unit_id, *edge.key) for edge in change.added],
        "retired": [(edge.id, edge.successor_id) for edge in change.retired],
        "seen": [guard[0] for guard in (change.expected_outgoing, change.expected_retirement) if guard],
    }


def _unit(unit: Any) -> tuple[str, ...]:
    return (unit.id, *unit.locator)


def _inputs(vault: Path, conn: sqlite3.Connection, change: Any, bodies: Mapping[str, bytes]) -> dict[str, Any]:
    """What the core derives the written pages with: Python's own statement, with a place for each page."""
    from evermatter import save_state_rows

    stated = save_state_rows.state(vault, conn)
    stated["places"] = save_state_rows.with_places(vault, stated["places"], {
        **{put.rel: put.body for put in change.puts}, **{move.dst: bodies[move.dst] for move in change.moves}})
    return stated


def plan(vault: Path, conn: sqlite3.Connection, change: Any) -> dict[str, Any]:
    """``change`` in the form of a core's plan, on the vault's store that ``conn`` reads. Raises `Unplanned`."""
    from evermatter import compiled_history, entity_recurrence
    from evermatter.vault_store import write

    if change.origin is not write.Origin.GOVERNED or not change.reason.startswith("governed write: "):
        raise Unplanned("no governed write")
    if other := [name for name in change.__dataclass_fields__ if name not in _PLANNED and getattr(change, name)]:
        raise Unplanned(f"the change has {', '.join(other)}")
    named = {*change.expect, *(put.rel for put in change.puts),
             *(rel for move in change.moves for rel in (move.src, move.dst))}
    stored = {rel: row for rel in named if (row := conn.execute(
        "SELECT revision, sha256, CAST(body AS TEXT) FROM store_pages WHERE path = ?", (rel,)).fetchone())}
    sources = {move.src for move in change.moves}
    for rel, expected in change.expect.items():
        # The plan binds every page that it writes or read to the revision of this moment, which nothing can move:
        # the caller holds the vault's boundary.
        held = stored.get(rel)
        if (expected.projected or expected.pages_below is not None
                or (expected.linked_from is not None and rel not in sources)
                or (sources and expected.binaries_below is not None)):
            raise Unplanned("an expectation of more than a page's bytes")
        if (held is None) != expected.absent or (held and expected.sha256 not in (None, held[1])):
            raise Unplanned("the change is refused")
    if any(landing.previous is not None for landing in change.anchor_landings):
        raise Unplanned("a unit moves")
    # Python passes a page that keeps its bytes along with a change of its relations, and writes no row for it.
    puts = [put for put in change.puts if change.relationship_change is None or put.on_disk_mtime_ns is not None
            or put.rel not in stored or stored[put.rel][1] != hashlib.sha256(put.body).hexdigest()]
    folder = compiled_history.history_root()
    entries = [_history(json.loads(put.body), folder) for put in puts if put.rel.startswith(f"{folder}/")]
    keeps = {entry["of"]: entry["transition"] for entry in entries}
    gaining = {landing.identity.parent_path for landing in change.anchor_landings}
    created = [put.rel for put in puts if put.rel not in stored and put.rel.endswith(".md")]
    writes: list[dict[str, Any]] = []
    for at, put in enumerate(puts):
        if put.on_disk_mtime_ns is not None or put.media_allocation:
            raise Unplanned("a page whose file is written already")
        rel, text, held = put.rel, put.body.decode(), stored.get(put.rel)
        name = rel.rsplit("/", 1)[-1]
        if rel.startswith(f"{folder}/"):
            writes.append(entries.pop(0))
        elif rel.endswith(".json"):
            prepared = _prepared(text, puts[at + 1 :])
            writes.append({"kind": "prepared" if prepared else "state", "page": rel, "base": held and held[:2],
                           **(prepared or {"text": text})})
        elif held is None:
            writes.append({"kind": "create", "page": rel, "text": text})
        elif name in ("log.md", "index.md"):
            edits = [_log(held[2], text)] if name == "log.md" else list(_index(held[2], text))
            writes.append({"kind": "shared", "page": rel, "edits": edits})
        elif rel in keeps:
            writes.append({"kind": "replace", "page": rel, "base": held[:2], "text": text, "kept_by": keeps[rel]})
        elif rel in gaining:
            writes.append({"kind": "anchors", "page": rel, "base": held[:2], "gains": _gains(held[2], text)})
        elif marked := _superseded(text, created):
            writes.append({"kind": "superseded", "page": rel, "base": held[:2], **marked})
        else:
            raise Unplanned(f"no history entry keeps the text that goes from {rel}")
    bodies = {}
    side = _side_file(vault, conn, change)
    for move in change.moves:
        if move.src not in stored:
            raise Unplanned("the change is refused")
        writes.append({**_moved(move, stored[move.src], change.expect.get(move.src)), "side": side})
        bodies[move.dst] = stored[move.src][2].encode() if move.body is None else move.body
    if (pack := _pack(vault, conn, change)) is not None:
        writes.append(pack)
    written = {*(put.rel for put in puts), *sources}
    return {
        "operation": change.reason.removeprefix("governed write: "), "entities": entity_recurrence.entities_prefix(),
        "collection_free": True, "writes": writes, "meta": list(change.meta_entries),
        # A commit asks of each of these pages whether it still stands, in no order that means anything.
        "reads": sorted((rel, *held[:2]) for rel, held in stored.items() if rel not in written),
        "relations": _relations(conn, change.relationship_change),
        "landings": [(_unit(landing.identity), [ref for ref in (landing.old_ref, landing.legacy_ref) if ref is not None])
                     for landing in change.anchor_landings],
        "inputs": _inputs(vault, conn, change, bodies),
    }


def frame(
    store: Path, conn: sqlite3.Connection, planned: Mapping[str, Any], boundary: Mapping[str, str], private: Path,
    *, save: Mapping[str, Any], fencing_token: int = _FENCING_TOKEN,
) -> dict[str, Any]:
    """What the binary reads: the plan, and a stand-in for the worker's grant, whose gate is open in ``private``."""
    from evermatter import pointer_write, read_engine_client

    identity = dict(conn.execute("SELECT key, value FROM store_meta WHERE key IN ('store_id', 'instance_id')"))
    gate, journal = {"lock": str(private / "gate.lock"), "state": str(private / "gate.json")}, private / "journal"
    journal.mkdir(mode=0o700, exist_ok=True)
    (pointer_writes := private / pointer_write.STORE).mkdir(mode=0o700, exist_ok=True)
    Path(gate["lock"]).touch(mode=0o600)
    Path(gate["state"]).write_text(
        json.dumps({"epoch": 1, "open": True, "fencing_token": fencing_token, **identity}), encoding="utf-8")
    pinned = {"root": str(store.parent), **identity, "gate": gate,
              "files": {store.name: read_engine_client.file_identity(store)}}
    return {
        "store": pinned,
        "grant": {
            "store": pinned, "fencing_token": fencing_token, "follows": True, "coordinated": False, "boundary": dict(boundary),
            "expires_ns": time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 600_000_000_000, "journal": str(journal),
            "pointer_writes": str(pointer_writes),
            # The two processes write in turn, so the damage that this check prevents cannot occur.
            "sqlite_version": "3.51.3",
        },
        "save": {"args": {}, "turn_ns": None, "reads": [], "terminal": {}, **planned, **save},
    }


def move_on(writer: Any) -> None:
    """Python derives a save in a commit of its own, which moves the store's revision once more. This empty one does the
    same after a save of the core, so that the revisions of the later steps compare as they are.

    This process's caches follow it as they follow Python's own. Left behind, they would be read again from the rows, and
    one that had followed the core's commit wrongly would never show.
    """
    from evermatter.vault_store import derivation, read

    def stands() -> tuple:
        return read.vault_triple(writer.connection, writer.connection.execute("SELECT revision FROM store_mode").fetchone()[0])

    before = stands()
    with writer.handle.transaction(collection_free=True) as tx:
        tx.execute("UPDATE store_mode SET revision = revision + 1 WHERE id = 1")
    derivation.committed(writer, before, stands(), ())


def command(frame: Mapping[str, Any], private: Path, answers: int) -> tuple[list[str], dict[str, str]]:
    """The binary's command line and environment for one save. It answers one JSON line on the descriptor."""
    file = private / "plan.json"
    file.write_text(json.dumps(frame, ensure_ascii=False), encoding="utf-8")
    arguments = [os.environ[BINARY], "--exact", "save::proof::commit_a_plan", "--ignored", "--nocapture", "--quiet"]
    return arguments, {**os.environ, _PLAN: str(file), _ANSWERS: str(answers)}


class Transaction:
    """Python's own service whose saves the core's transaction commits, wherever a plan can say them."""

    def __init__(self) -> None:
        self.private = Path(tempfile.mkdtemp(prefix="wc-core-"))
        #: How many changes the core committed, and why Python committed the others.
        self.made: Counter[str] = Counter()

    def close(self) -> None:
        """No process of this core outlives its save."""

    kill = close

    def install(self, vault: Path) -> None:
        """Take the place of `write.commit` in this process, whose caches then follow the core's commits."""
        from evermatter import save_door
        from evermatter.collection_store import connection
        from evermatter.vault_store import foreign_commits, write

        connection.wal_reset_fixed = lambda *_version: True  # as in `frame`
        # This process hands on what each commit owes itself, as after a commit of its own.
        foreign_commits.unoffered = lambda _vault, _conn: False
        save_door.serve(vault, self)
        python = write.commit

        def commit(writer: Any, change: Any, **options: Any) -> Any:
            try:
                if options:
                    raise Unplanned("a commit with options")
                made = self._commit(vault, writer, plan(vault, writer.connection, change))
            except Unplanned as reason:
                self.made[f"Python: {reason}"] += 1
                return python(writer, change, **options)
            self.made["core"] += 1
            return made

        write.commit = commit

    def _commit(self, vault: Path, writer: Any, planned: dict[str, Any]) -> Any:
        from evermatter import save_protocol
        from evermatter.collection_store import connection
        from evermatter.vault_store import write

        # The caller holds the vault's own boundary, so the core takes one of its own.
        boundary = {name: str(self.private / name) for name in ("lock", "waiters", "holder", "generation")}
        conn, store = writer.connection, connection.store_path(vault)
        save = {"token": save_protocol.new_token(), "command": "create_note", "point": "none", "turn_ns": time.time_ns()}
        reader, answers = os.pipe()
        arguments, env = command(frame(store, conn, planned, boundary, self.private, save=save), self.private, answers)
        done = subprocess.run(arguments, env=env, pass_fds=[answers], capture_output=True, text=True, check=False)
        os.close(answers)
        with os.fdopen(reader) as said:
            answer = json.loads(said.read() or "{}")
        if refused := answer.get("refused"):
            raise Unplanned(f"the core refuses the change ({refused})")
        if "revision" not in answer:
            raise RuntimeError(f"the core did not commit: {answer} {done.stdout[-2000:]} {done.stderr[-2000:]}")
        revision = answer["revision"]
        # Python derives nothing after a commit of a pack's record alone, so no second commit follows it.
        if any(write["kind"] != "pack" for write in planned["writes"]):
            move_on(writer)
        audit = conn.execute(
            "SELECT path, operation = 'move' AND from_path IS NULL FROM store_audit WHERE revision = ? ORDER BY seq",
            (revision,)).fetchall()
        written, left = (tuple(path for path, is_left in audit if is_left == side) for side in (0, 1))
        return write.CommitResult(revision, written, left)
