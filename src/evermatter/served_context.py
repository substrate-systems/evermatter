"""Private metadata of final composed maps responses, never usage telemetry."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import memory_refs, read_door, recall_delivery, sidecar_store, state_paths, vault_skills
from .governance import principal, raw_protection

log = logging.getLogger(__name__)

SIDECAR_NAME = ".served-context.sqlite"
# Engineering bounds from the served-context-record contract, not vault vocabulary.
INSERT_TIMEOUT_SECONDS = 0.025
# The row of a recall that the read door served is written after its reply left: no caller waits for the write. One write
# may make two inserts, and each waits this long at most for another writer of the file. The comparison of that reply
# waits for the row longer than both together.
DOOR_INSERT_TIMEOUT_SECONDS = 1.0
DOOR_ROW_SECONDS = 3.0
_DOOR_ROW_POLL_SECONDS = 0.02
SERVED_CONTEXT_RETENTION_DAYS = 30
SERVED_CONTEXT_MAX_ROWS = 100_000
_SCHEMA = """CREATE TABLE IF NOT EXISTS served_context (
    id TEXT PRIMARY KEY, timestamp REAL NOT NULL, principal TEXT NOT NULL,
    view TEXT NOT NULL, session_key TEXT, map_generation TEXT, map_unchanged INTEGER NOT NULL,
    stance_state TEXT, stance_refs TEXT NOT NULL, slice_state TEXT, slice_refs TEXT NOT NULL,
    next_action_state TEXT, upkeep TEXT NOT NULL, task_context TEXT NOT NULL DEFAULT '{}',
    positions TEXT NOT NULL DEFAULT '{}', skills_generation TEXT, skills_turn_refs TEXT NOT NULL DEFAULT '[]',
    standing_rules TEXT NOT NULL DEFAULT '{}', matching_lines TEXT NOT NULL DEFAULT '{}'
)"""
# One row per skills catalogue generation: the references of the skills it offered, kept once however many responses carried it.
_OFFERS_SCHEMA = """CREATE TABLE IF NOT EXISTS catalogue_offers (
    generation TEXT PRIMARY KEY, refs TEXT NOT NULL, recorded_at REAL NOT NULL
)"""
# One row per read of a skill's `SKILL.md` through the MCP skills extension: the client reads it when the agent or the
# person uses the skill. The row names the skill by the ref its catalogue line carries, so it joins the offers.
_INVOCATIONS_SCHEMA = """CREATE TABLE IF NOT EXISTS skill_invocations (
    id TEXT PRIMARY KEY, timestamp REAL NOT NULL, principal TEXT NOT NULL, view TEXT NOT NULL, ref TEXT NOT NULL
)"""
_INVOCATIONS_TIME = "CREATE INDEX IF NOT EXISTS skill_invocations_by_time ON skill_invocations (timestamp)"


def sidecar_path(root: Path) -> Path:
    return state_paths.vault_state_dir(root) / SIDECAR_NAME


def _connect(root: Path, timeout: float | None = None) -> sqlite3.Connection:
    path = sidecar_path(root)
    sidecar_store.ensure_sidecar_parent(path)
    new = not path.exists()
    connection = sqlite3.connect(path, timeout=INSERT_TIMEOUT_SECONDS if timeout is None else timeout)
    try:
        if new:
            connection.execute("PRAGMA journal_mode=WAL")
        # A lost final metadata row on power loss is allowed; the read never waits on a FULL fsync.
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute(_SCHEMA)
        connection.execute(_OFFERS_SCHEMA)
        connection.execute(_INVOCATIONS_SCHEMA)
        connection.execute(_INVOCATIONS_TIME)
        # Existing private rows predate task identities, positions, the rules in force and the catalogue; absence means unrecorded, never an empty response.
        columns = {row[1] for row in connection.execute("PRAGMA table_info(served_context)")}
        if "task_context" not in columns:
            connection.execute("ALTER TABLE served_context ADD COLUMN task_context TEXT NOT NULL DEFAULT '{}'")
        if "positions" not in columns:
            connection.execute("ALTER TABLE served_context ADD COLUMN positions TEXT NOT NULL DEFAULT '{}'")
        if "skills_generation" not in columns:
            connection.execute("ALTER TABLE served_context ADD COLUMN skills_generation TEXT")
        if "skills_turn_refs" not in columns:
            connection.execute("ALTER TABLE served_context ADD COLUMN skills_turn_refs TEXT NOT NULL DEFAULT '[]'")
        if "standing_rules" not in columns:
            connection.execute("ALTER TABLE served_context ADD COLUMN standing_rules TEXT NOT NULL DEFAULT '{}'")
        if "matching_lines" not in columns:
            connection.execute("ALTER TABLE served_context ADD COLUMN matching_lines TEXT NOT NULL DEFAULT '{}'")
    except BaseException:
        connection.close()
        raise
    return connection


def _existing_session_key(root: Path, session: str | None) -> str | None:
    """Reuse a usable heat salt read-only; never create heat or a conversation identity."""
    from . import working_set_heat

    if not session:
        return None
    path = working_set_heat.sidecar_path(root)
    if not path.is_file():
        return None
    # Read the already published salt, without loading, seeding or touching the heat ring.
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=INSERT_TIMEOUT_SECONDS)) as connection:
            row = connection.execute("SELECT value FROM heat_meta WHERE key = 'salt'").fetchone()
    except (OSError, sqlite3.Error):
        return None
    if row is None or not row[0]:
        return None
    return working_set_heat.attribution_for(root, session=session, salt=str(row[0])).session or None


def metadata(packet: dict[str, Any]) -> dict[str, Any]:
    """Only explicit response metadata crosses into the record; no arbitrary fields or prose."""
    from .working_set_runtime import held_session_generation

    map_block = packet.get("map") or {}
    stance = packet.get("stance") or {}
    slice_block = packet.get("turn_slice") or {}
    upkeep = packet.get("upkeep") or {}
    # Closed response identity fields. Upkeep supplies no queue id for some kinds, so retain its ref too.
    identities = []
    for item in upkeep.get("items", ()):
        identity = {key: item[key] for key in ("id", "queue_item_id", "ref", "fingerprint") if item.get(key) is not None}
        context_ref = ((item.get("context_route") or {}).get("args") or {}).get("ref")
        if context_ref:
            from .upkeep import is_upkeep_ref, parse_upkeep_ref

            identity["context_ref"] = context_ref
            if is_upkeep_ref(context_ref):
                identity["queue_item_id"] = parse_upkeep_ref(context_ref)
        identities.append(identity)
    task = packet.get("task_context") or {}
    positions = packet.get("positions") or {}
    rules = packet.get("standing_rules") or {}
    matching = packet.get("matching_lines") or {}
    skills = packet.get("skills") or {}
    def identity_of(item):
        # Only these response identity fields belong in private metadata, never source or prompt prose.
        return {key: item[key] for key in ("ref", "source_ref", "source_version", "read_ref") if key in item}

    def routes(items):
        recorded = []
        for item in items:
            recorded.append(identity_of(item))
            if item.get("recording_passage"):
                # A later read of the cited recording is a read of what this reply served.
                recorded[-1]["recording_passage"] = identity_of(item["recording_passage"])
        return recorded

    def leads(items):
        # A later read can be credited to a listed link only if the record names what was offered; titles stay out.
        recorded = routes(items)
        for route, item in zip(recorded, items, strict=True):
            if item.get("links"):
                route["links"] = [{"relation": link.get("relation"), "target_ref": link.get("target_ref"),
                                   "tier": link.get("tier")}
                                  for link in item["links"]]
            if item.get("links_omitted"):
                route["links_omitted"] = item["links_omitted"]
            if item.get("links_truncated"):
                route["links_truncated"] = True
        return recorded

    return {
        "task_context": {
            "state": task.get("state"), "candidates": leads(task.get("candidates", ())),
            "methods": {"reset": (task.get("methods") or {}).get("reset"),
                        "items": routes((task.get("methods") or {}).get("items", ()))},
        } if task else {},
        # Unit refs only, never the position text or the page title.
        "positions": {
            "state": positions.get("state"), **({"reason": positions["reason"]} if positions.get("reason") else {}),
            "refs": [item["ref"] for item in positions.get("items", ())],
            "overflow_refs": list(positions.get("overflow_refs", ())),
        } if positions else {},
        # Unit refs only, the rules' and the ones they replaced, never their text or their page titles.
        "standing_rules": {
            "state": rules.get("state"), **({"reason": rules["reason"]} if rules.get("reason") else {}),
            "supersession": rules.get("supersession"),
            "refs": [item["ref"] for item in rules.get("items", ())],
            "replaced_refs": [item["replaced"]["ref"] for item in rules.get("items", ()) if item.get("replaced")],
            "overflow_refs": list(rules.get("overflow_refs", ())),
        } if rules else {},
        # Unit refs only, as for the positions. A reply in which no line matched carries no such block.
        "matching_lines": {
            "state": matching.get("state", "absent"), **({"reason": matching["reason"]} if matching.get("reason") else {}),
            "refs": [item["ref"] for item in matching.get("items", ())],
            "overflow_refs": list(matching.get("overflow_refs", ())),
        },
        # The catalogue's generation as a client holds it, and the skills chosen for this turn in any state. References only.
        "skills_generation": held_session_generation(skills),
        "skills_turn_refs": [
            item["ref"] for item in skills.get("turn_items", ()) if item.get("kind") == vault_skills.KIND_SKILL and item.get("ref")
        ],
        "map_generation": map_block.get("generation", (packet.get("generation") or {}).get("map_generation")),
        "map_unchanged": map_block.get("unchanged") is True,
        "stance_state": stance.get("state"), "stance_refs": [item["ref"] for item in stance.get("items", ())],
        "slice_state": slice_block.get("state"),
        "slice_refs": [{"ref": item["ref"], "match": item.get("match")} for item in slice_block.get("items", ())],
        "next_action_state": (packet.get("next_action") or {}).get("state"), "upkeep": identities,
    }


def _recorded_refs(values: dict[str, Any]) -> Iterator[str]:
    """References that the row saved, using only its named identity fields."""
    yield from values["stance_refs"]
    yield from (item["ref"] for item in values["slice_refs"])
    positions = values["positions"]
    yield from positions.get("refs", ())
    yield from positions.get("overflow_refs", ())
    rules = values["standing_rules"]
    for key in ("refs", "replaced_refs", "overflow_refs"):
        yield from rules.get(key, ())
    for key in ("refs", "overflow_refs"):
        yield from values["matching_lines"].get(key, ())
    task = values["task_context"]
    for item in (*task.get("candidates", ()), *((task.get("methods") or {}).get("items", ()))):
        for carried in (item, item.get("recording_passage") or {}):
            for key in ("ref", "source_ref", "read_ref"):
                if key in carried:
                    yield carried[key]
        for link in item.get("links", ()):
            if isinstance(link.get("target_ref"), str):
                yield link["target_ref"]
    for item in values["upkeep"]:
        for key in ("ref", "context_ref"):
            if key in item:
                yield item[key]


def append(root: Path, packet: dict[str, Any], *, session: str | None = None, purpose: str | None = None) -> str | None:
    """One best-effort insert, no retries or propagated failures; retention runs elsewhere."""
    row = _described(root, packet, session=session, purpose=purpose)
    return None if row is None else _insert(root, row, packet)


def _described(
    root: Path, packet: dict[str, Any], *, session: str | None, purpose: str | None,
) -> dict[str, Any] | None:
    """The row of one reply but for what the reply holds, which is not fixed before the reply is fitted."""
    try:
        from . import skills_context
        from .context_views import CallerView

        who = principal.effective_principal()
        view = CallerView.current(root, purpose=purpose)
        return {
            "identifier": uuid.uuid4().hex, "at": time.time(), "audience": who.audience_id, "view": view.binding,
            "session": session, "purpose": purpose,
            "offered": (skills_context.offered_refs(root, view, packet["skills"])
                        if metadata(packet)["skills_generation"] else None),
        }
    except Exception:  # noqa: BLE001 - a private record must never fail a read or expose row fields in logs
        return None


def _insert(root: Path, row: dict[str, Any], packet: dict[str, Any]) -> str | None:
    """Insert `row` with what `packet` holds. The read door writes no state, so it leaves the row to its worker."""
    try:
        values = metadata(packet)
    except Exception:  # noqa: BLE001 - as above
        return None
    row = {**row, "values": values, "offered": row["offered"] if values["skills_generation"] else None}
    if (attempt := read_door.ATTEMPT.get()) is not None:
        if attempt.shadow or attempt.sampled:
            attempt.context_receipt = row
        attempt.leave("served_context", **row)
    elif not read_door.asked_again():
        if (identifier := record(root, **row)) is None:
            return None
        if read_door.marking():
            read_door.context_receipt(_receipt_mark(identifier, values, persisted=True))
    elif read_door.marking():
        read_door.context_receipt(_receipt_mark(row["identifier"], values, persisted=False))
    return row["identifier"]


#: What a packet says when its row was not written, and the fields that name and describe the row.
_UNRECORDED = "served_context_unrecorded"
_RECEIPT = ("served_context_id", "served_context_evidence")  # nosemgrep: ep-word-set -- the packet's own field names


def _receipt_mark(identifier: str, values: dict[str, Any], *, persisted: bool) -> str:
    digest = read_door.mark({"kind": "served_context", "values": values})
    return f"{read_door.CONTEXT_RECEIPT}{identifier}:{int(persisted)}:{digest}"


_JSON_COLUMNS = (
    "stance_refs", "slice_refs", "upkeep", "task_context", "positions", "skills_turn_refs", "standing_rules", "matching_lines",
)
_VALUE_COLUMNS = ("map_generation", "map_unchanged", "stance_state", "slice_state", "next_action_state", "skills_generation")


def comparison_receipt(root: Path, identifier: Any, evidence: list[str], *,
                       attempt: read_door.Attempt | None = None) -> bool:
    """Verify that this id belongs to this reply's receipt, and read the row back when it was written.

    The row of an ``attempt`` that the door served may still be on its way. The worker's own row is there before its reply
    leaves, but for a moment the file cannot be read, while another writer closes it. So each is waited for. A row that
    never comes, or that says something else, verifies nothing.
    """
    if not isinstance(identifier, str) or not identifier:
        return False
    if attempt is not None:
        expected = attempt.context_receipt
        if expected is None or expected["identifier"] != identifier:
            return False
        witness = _receipt_mark(identifier, expected["values"], persisted=not attempt.shadow)
    else:
        prefix = read_door.CONTEXT_RECEIPT + identifier + ":"
        found = [mark for mark in evidence if mark.startswith(prefix)]
        if len(found) != 1:
            return False
        witness = found[0]
    if witness.startswith(f"{read_door.CONTEXT_RECEIPT}{identifier}:0:"):
        return True
    until = time.monotonic() + DOOR_ROW_SECONDS
    while (row := _row(root, identifier)) is None:
        if time.monotonic() >= until:
            return False
        time.sleep(_DOOR_ROW_POLL_SECONDS)
    try:
        if attempt is not None and (row["principal"], row["view"]) != (expected["audience"], expected["view"]):
            return False
        values = {**{key: row[key] for key in _VALUE_COLUMNS}, **{key: json.loads(row[key]) for key in _JSON_COLUMNS}}
        values["map_unchanged"] = bool(values["map_unchanged"])
        return witness == _receipt_mark(identifier, values, persisted=True)
    except ValueError:
        return False


def _row(root: Path, identifier: str) -> sqlite3.Row | None:
    """The row with this id, or None while it is not there or cannot be read."""
    try:
        with closing(sqlite3.connect(sidecar_path(root).as_uri() + "?mode=ro", uri=True,
                                     timeout=INSERT_TIMEOUT_SECONDS)) as connection:
            connection.row_factory = sqlite3.Row
            return connection.execute("SELECT * FROM served_context WHERE id = ?", (identifier,)).fetchone()
    except (OSError, sqlite3.Error):
        return None


def record(
    root: Path, *, identifier: str, at: float, audience: str, view: str, session: str | None, purpose: str | None,
    values: dict[str, Any], offered: list[str] | None, timeout: float | None = None,
) -> str | None:
    """Insert the row of one reply that `append` described, here or in the read door. Its identifier, or None.

    `timeout` is how long another writer of the file is waited for: a caller's own time, unless it says otherwise.
    """
    try:
        session_key = _existing_session_key(root, session)
        with closing(_connect(root, timeout)) as connection, connection:
            if offered is not None:
                try:
                    # Once per generation: a repeated one costs this probe. A failed insert leaves the row, which the
                    # readout then counts as unrecorded rather than as offering nothing.
                    connection.execute(
                        "INSERT OR IGNORE INTO catalogue_offers (generation, refs, recorded_at) VALUES (?, ?, ?)",
                        (values["skills_generation"], json.dumps(offered), at),
                    )
                except sqlite3.Error:
                    log.debug("catalogue offers not recorded", exc_info=True)
            connection.execute(
                # Named columns: a column that a later release added sits wherever its migration put it.
                "INSERT INTO served_context (id, timestamp, principal, view, session_key, map_generation, map_unchanged,"
                " stance_state, stance_refs, slice_state, slice_refs, next_action_state, upkeep, task_context, positions,"
                " skills_generation, skills_turn_refs, standing_rules, matching_lines)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (identifier, at, audience, view, session_key,
                 values["map_generation"], int(values["map_unchanged"]), values["stance_state"],
                 json.dumps(values["stance_refs"]), values["slice_state"], json.dumps(values["slice_refs"]),
                 values["next_action_state"], json.dumps(values["upkeep"]), json.dumps(values["task_context"]),
                 json.dumps(values["positions"]), values["skills_generation"], json.dumps(values["skills_turn_refs"]),
                 json.dumps(values["standing_rules"]), json.dumps(values["matching_lines"])),
            )
    except Exception:  # noqa: BLE001 - a private record must never fail a read or expose row fields in logs
        return None
    from .vault_store import unit_anchors

    unit_anchors.hand_off(root, _recorded_refs(values), principal.effective_principal().with_purpose(purpose),
                         expires_after=SERVED_CONTEXT_RETENTION_DAYS * 86400)
    return identifier


def record_invocation(root: Path, *, ref: str, audience: str, binding: str) -> None:
    """One best-effort row for a read of a skill's `SKILL.md`: no retries, and a failed insert never fails the read."""
    try:
        with closing(_connect(root)) as connection, connection:
            connection.execute(
                "INSERT INTO skill_invocations (id, timestamp, principal, view, ref) VALUES (?, ?, ?, ?, ?)",
                (uuid.uuid4().hex, time.time(), audience, binding, ref),
            )
    except Exception:  # noqa: BLE001 - a private record must never fail a read or expose row fields in logs
        log.debug("skill invocation not recorded", exc_info=True)


def finalize(root: Path, packet: dict[str, Any], *, session: str | None = None, purpose: str | None = None) -> None:
    """Record only after terminal egress; a repeated postfilter preserves its single row.

    The connector still fits the reply to its caller's size. There the packet gets its id before that, and the row holds
    what the fitted reply kept.
    """
    if ("map" not in packet or packet.get("abstained") or "served_context_id" in packet
            or _UNRECORDED in packet.get("diagnostics", ())):
        return
    queue = recall_delivery.holding()
    if queue is None:
        _name(packet, append(root, packet, session=session, purpose=purpose))
        return
    row = _described(root, packet, session=session, purpose=purpose)

    def insert(fitted: dict[str, Any]) -> None:
        if row is None or _insert(root, row, fitted) is None:
            _name(fitted, None)

    queue.hold("served_context_id", insert, attach=lambda released: _name(released, row and row["identifier"]))


def _name(packet: dict[str, Any], identifier: str | None) -> None:
    """Give the packet the id of its row, or the note that it has none."""
    if identifier is not None:
        packet["served_context_id"] = identifier
        packet["served_context_evidence"] = _composition_evidence()
    else:
        packet.pop("served_context_id", None)
        packet.pop("served_context_evidence", None)
        noted = packet.setdefault("diagnostics", [])
        if _UNRECORDED not in noted:
            noted.append(_UNRECORDED)
        read_door.context_receipt(read_door.RECEIPT_UNWRITTEN)


def without_receipt(reply: dict[str, Any]) -> dict[str, Any]:
    """A copy of a packet or a reply less all that ``finalize`` put into it."""
    bare = {name: value for name, value in reply.items() if name not in _RECEIPT}
    for name in ("diagnostics", "notes"):
        held = bare.get(name)
        if isinstance(held, dict):
            bare[name] = without_receipt(held)
        elif isinstance(held, list) and _UNRECORDED in held:
            bare[name] = [note for note in held if note != _UNRECORDED]
        if name in bare and not bare[name]:
            del bare[name]
    return bare


def _composition_evidence() -> dict[str, str]:
    # These are closed states of the served-context response schema, not vault vocabulary.
    return {
        "scope": "server_composition", "client_receipt": "unknown", "opening": "unknown",
        "citation": "unknown", "use": "unknown", "historical_text": "not_retained",
    }


def sweep(root: Path, *, now: float | None = None) -> int:
    """Only maintenance removes rows, by age and then by the retained-row bound; returns the rows it removed."""
    if not sidecar_path(root).is_file():
        return 0
    cutoff = (time.time() if now is None else now) - SERVED_CONTEXT_RETENTION_DAYS * 86400
    with closing(_connect(root)) as connection, connection:
        before = connection.total_changes
        connection.execute("DELETE FROM served_context WHERE timestamp < ?", (cutoff,))
        connection.execute(
            "DELETE FROM served_context WHERE id IN "
            "(SELECT id FROM served_context ORDER BY timestamp DESC, id DESC LIMIT -1 OFFSET ?)",
            (SERVED_CONTEXT_MAX_ROWS,),
        )
        removed = connection.total_changes - before
        # The invocation rows keep the same age and count bounds as the served-context rows, and are not counted among them.
        connection.execute("DELETE FROM skill_invocations WHERE timestamp < ?", (cutoff,))
        connection.execute(
            "DELETE FROM skill_invocations WHERE id IN "
            "(SELECT id FROM skill_invocations ORDER BY timestamp DESC, id DESC LIMIT -1 OFFSET ?)",
            (SERVED_CONTEXT_MAX_ROWS,),
        )
        # An offers row lives while a retained row names its generation, so the table stays within the row retention.
        connection.execute(
            "DELETE FROM catalogue_offers WHERE generation NOT IN "
            "(SELECT skills_generation FROM served_context WHERE skills_generation IS NOT NULL)"
        )
        return removed


def _unknown_usage() -> dict[str, Any]:
    return {
        "opened": {"state": "unknown", "reason": "Reads lack reliable conversation attribution; the heat ring has partial coverage."},
        "cited": {"state": "unknown", "reason": "Write-source heat events do not observe answer citations or client use."},
    }


def _current(root: Path, references: list[str]) -> list[dict[str, Any]]:
    """Where each reference points now, in order, duplicates kept."""
    pages = memory_refs.current_pages_read_only(root, references)
    current = []
    for reference in references:
        state, path = pages.get(reference, ("unavailable", None))
        current.append({"ref": reference, "state": state, **({"path": path} if path else {})})
    return current


def read(root: Path, *, served_context_id: str | None = None) -> dict[str, Any]:
    """Verify owner authority before even checking that a record exists."""
    who = principal.effective_principal()
    # Owner verification prevents disclosure of private rows; remote callers cannot supply this binding.
    # A false refusal costs the owner a readout, while an unchecked binding exposes all principals' context.
    if not raw_protection.has_unrestricted_access(root, who):
        return {"available": False, "reason": "owner_required"}
    path = sidecar_path(root)
    if not path.is_file():
        if served_context_id:
            return {"state": "absent", "served_context_id": served_context_id, "expiry": "unknown"}
        return {"state": "ready", "retained_rows": 0, "ref_occurrences": 0, "timestamp_range": None,
                "session_total": {"state": "unknown", "reason": "No retained records."}, "usage": _unknown_usage()}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=INSERT_TIMEOUT_SECONDS)) as connection:
        connection.row_factory = sqlite3.Row
        if served_context_id:
            row = connection.execute("SELECT * FROM served_context WHERE id = ?", (served_context_id,)).fetchone()
            if row is None:
                return {"state": "absent", "served_context_id": served_context_id, "expiry": "unknown"}
            record = dict(row)
            record.setdefault("task_context", "{}")
            record.setdefault("positions", "{}")
            record.setdefault("skills_turn_refs", "[]")
            record.setdefault("standing_rules", "{}")
            record.setdefault("matching_lines", "{}")
            # Closed JSON columns of this table's schema.
            for key in ("stance_refs", "slice_refs", "upkeep", "task_context", "positions", "skills_turn_refs", "standing_rules", "matching_lines"):  # nosemgrep: ep-word-set -- column names
                record[key] = json.loads(record[key])
            for key in ("task_context", "positions", "standing_rules", "matching_lines"):  # nosemgrep: ep-word-set -- column names
                if not record[key]:
                    # This audit state distinguishes older unrecorded metadata from an empty response block.
                    record[key] = {"state": "unknown", "reason": "not_recorded"}
            record["map_unchanged"] = bool(record["map_unchanged"])
            record["session_state"] = "present" if record["session_key"] else "absent"
            task = record["task_context"]
            task_items = [*task.get("candidates", ()), *((task.get("methods") or {}).get("items", ()))]
            refs = [*record["stance_refs"], *(item["ref"] for item in record["slice_refs"]),
                    *(item["read_ref"] for item in task_items if item.get("read_ref")),
                    *record["positions"].get("refs", ()), *record["standing_rules"].get("refs", ()),
                    *record["standing_rules"].get("replaced_refs", ()), *record["matching_lines"].get("refs", ()),
                    *record["skills_turn_refs"]]
            return {"state": "ready", "record": record, "current_resolution": _current(root, refs),
                    "served_context_evidence": _composition_evidence(),
                    "meaning": "Composed authorized response metadata; not proof of client receipt or use. Refs retain no historical text.",
                    "usage": _unknown_usage()}
        columns = {row[1] for row in connection.execute("PRAGMA table_info(served_context)")}
        task_count = (" + COALESCE(json_array_length(task_context, '$.candidates'), 0)"
                      " + COALESCE(json_array_length(task_context, '$.methods.items'), 0)"
                      if "task_context" in columns else "")
        positions_count = " + COALESCE(json_array_length(positions, '$.refs'), 0)" if "positions" in columns else ""
        rules_count = (" + COALESCE(json_array_length(standing_rules, '$.refs'), 0)"
                       " + COALESCE(json_array_length(standing_rules, '$.replaced_refs'), 0)"
                       if "standing_rules" in columns else "")
        matching_count = " + COALESCE(json_array_length(matching_lines, '$.refs'), 0)" if "matching_lines" in columns else ""
        # The offers table holds each generation's refs once, not once per row, so only the turn refs count as occurrences.
        turn_count = " + COALESCE(json_array_length(skills_turn_refs), 0)" if "skills_turn_refs" in columns else ""
        row = connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(json_array_length(stance_refs) + json_array_length(slice_refs)"
            + task_count + positions_count + rules_count + matching_count + turn_count + "), 0), "
            "MIN(timestamp), MAX(timestamp), COUNT(DISTINCT session_key), SUM(session_key IS NULL) FROM served_context"
        ).fetchone()
        missing = int(row[5] or 0)
        return {
            "state": "ready", "coverage": "Retained records, not all activations; inserts are best effort.",
            "retained_rows": row[0], "ref_occurrences": row[1],
            "timestamp_range": [datetime.fromtimestamp(value, UTC).isoformat() for value in row[2:4]] if row[0] else None,
            "session_total": {"state": "unknown", "reason": f"{missing} retained rows lack usable conversation identity."}
            if missing or not row[0] else {"state": "known", "retained_distinct_keys": row[4]},
            "usage": _unknown_usage(),
            "method_use": _method_use(root, path),
        }


def _method_use(root: Path, path: Path) -> dict[str, Any]:
    """Use evidence for each served method, joined only now that the owner asks; a failed join says so."""
    from . import find, method_use

    try:
        return method_use.report(root, path, resolver_for=lambda: find.shared_resolver(root))
    except Exception:  # noqa: BLE001 - the evidence is advisory: a failed join leaves the readout and says it failed
        log.warning("method use evidence unavailable", exc_info=True)
        return {"state": "unavailable", "reason": "The read or write logs or the retained rows could not be joined."}
