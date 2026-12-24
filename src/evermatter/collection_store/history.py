"""Pure canonical history, shared by inspection, row history and generated pages."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections import OrderedDict, deque
from contextlib import contextmanager
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path

from .. import context_refs, mutation_terminal, records
from . import chain, removals, timeline, tokens, typed_storage, types, version_sources

# A6 fixes the generated history page limits.
MAIN_ENTRIES = 200
PAGE_ENTRIES = 500
# The history release cache admits sixteen exact reader signatures per handle.
MAX_READER_WINDOWS = 16


def _rows(cursor):
    names = tuple(column[0] for column in cursor.description)
    for row in cursor:
        yield dict(zip(names, row, strict=True))


def _fail(txn, reason):
    raise chain.StoreChainError(txn["commit_seq"], reason)


class PrefixProofs:
    """Bounded scalar proofs; the handle's accounted-change boundary owns invalidation."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.store = (0, None)
        self.collections = OrderedDict()
        # Each collection's removal events up to `store`. A collection's own proof can be older than `store`, or
        # leave the bounded table, so these stay.
        self.removals = {}

    def remember(self, cid, proof):
        self.collections[cid] = proof
        self.collections.move_to_end(cid)
        while len(self.collections) > 128:
            self.collections.popitem(last=False)


def _refuse_unbound_effects(conn, txn):
    """Fail the first effect, in ordinal order, that does not name its immutable version and predecessor.

    One statement joins every effect of the event to its version and predecessor, and returns only a
    failure, so a sound event costs one step however many rows it wrote.
    """
    moved = txn["operation"] == "view_move"
    reason = conn.execute(
        "SELECT reason FROM (SELECT e.ordinal AS ordinal, CASE "
        "WHEN i.row_id IS NULL OR v.row_id IS NULL OR i.collection_id IS NOT :collection "
        "OR i.item_key IS NOT e.item_key OR v.payload_hash IS NOT e.hash_after "
        "OR e.version_after IS NOT CASE WHEN :moved THEN e.version_before "
        "WHEN e.version_before IS NULL THEN 1 ELSE e.version_before + 1 END "
        "OR (NOT :moved AND v.txn_id IS NOT :txn) THEN 'effect version binding differs' "
        "WHEN p.payload_hash IS NOT e.hash_before THEN 'effect predecessor payload differs' END AS reason "
        "FROM audit_effects e LEFT JOIN item_rows i ON i.row_id=e.row_id "
        "LEFT JOIN version_identity v ON v.row_id=e.row_id AND v.row_version=e.version_after "
        "LEFT JOIN version_identity p ON p.row_id=e.row_id AND p.row_version=e.version_before "
        "WHERE e.txn_id=:txn) WHERE reason IS NOT NULL ORDER BY ordinal LIMIT 1",
        {"collection": txn["collection_id"], "moved": moved, "txn": txn["txn_id"]}).fetchone()
    if reason is not None:
        _fail(txn, reason[0])


def _effect_material(conn, txn, *, removed=False, check=None):
    """Each effect's key, hash and sources, proving its stored version decodes to the hash it names.

    For a ``removed`` event the stored version may differ from that hash, and its own number joins as ``values``.

    Reads one statement per payload layout that the event's versions use, in ordinal order, never one
    per effect. Every row's descriptor, epoch and format are read once for the whole event.
    """
    groups = conn.execute(
        "SELECT v.encoding, v.payload_generation, i.collection_id FROM audit_effects e "
        "JOIN version_identity v ON v.row_id=e.row_id AND v.row_version=e.version_after "
        "JOIN item_rows i ON i.row_id=e.row_id WHERE e.txn_id=? "
        "GROUP BY v.encoding, v.payload_generation, i.collection_id ORDER BY MIN(e.ordinal)",
        (txn["txn_id"],)).fetchall()
    material = {}
    for encoding, generation, collection_id in groups:
        if encoding == typed_storage.JSON_V1:
            layout = metadata = None
            payload = "LEFT JOIN item_versions t ON t.row_id=v.row_id AND t.row_version=v.row_version"
            columns = "t.values_json,t.body"
        else:
            layout = typed_storage.version_layout(conn, collection_id, generation)
            metadata = typed_storage.shared_metadata(conn, layout)
            payload = (f"LEFT JOIN {layout.version_table} t ON t.row_id=v.row_id "  # noqa: S608
                       "AND t.row_version=v.row_version")
            columns = f"t.body,{','.join(f't.{name}' for name in (*layout.value_columns, 'r'))},t.row_id"
        cursor = conn.execute(
            f"SELECT e.ordinal,e.item_key,e.hash_after,v.payload_hash,v.schema_version,"  # noqa: S608
            "(SELECT json_group_array(json_array(s.ordinal,s.source_ref)) FROM item_sources s "
            f"WHERE s.row_id=e.row_id AND s.row_version=e.version_after),{columns} "
            "FROM audit_effects e JOIN version_identity v ON v.row_id=e.row_id AND v.row_version=e.version_after "
            f"JOIN item_rows i ON i.row_id=e.row_id {payload} "
            "WHERE e.txn_id=? AND v.encoding=? AND v.payload_generation IS ? AND i.collection_id=? "
            "ORDER BY e.ordinal", (txn["txn_id"], encoding, generation, collection_id))
        for ordinal, key, hash_after, payload_hash, schema_version, sources, *stored in cursor.fetchall():
            if check is not None:
                check()
            if layout is None:
                values, body = json.loads(stored[0]), stored[1]
            else:
                if stored[-1] is None:
                    raise typed_storage.TypedStorageError("typed version payload is absent")
                body = stored[0]
                values = typed_storage.decode_row(layout, stored[1:-1], connection=conn, metadata=metadata)
            stored_number = tokens.payload_hash(schema_version, key, values, body)
            if payload_hash != hash_after or not removed and stored_number != payload_hash:
                _fail(txn, "immutable version differs from its audit effect")
            material[ordinal] = {"key": key, "payload_hash": hash_after,
                                 "sources": [ref for _, ref in sorted(json.loads(sources))],
                                 **({"values": stored_number} if removed else {})}
    return [material[ordinal] for ordinal in sorted(material)]


def _retract_material(conn, txn):
    """A retraction's key, retracted version and payload hash, proven against that immutable version.

    The row is read from ``item_rows``, since a later re-admission makes it current again.
    """
    found = conn.execute(
        "SELECT e.item_key,e.version_before,e.hash_before,e.effect,e.version_after,e.hash_after,"
        "i.collection_id,i.item_key,p.payload_hash FROM audit_effects e "
        "LEFT JOIN item_rows i ON i.row_id=e.row_id "
        "LEFT JOIN version_identity p ON p.row_id=e.row_id AND p.row_version=e.version_before "
        "WHERE e.txn_id=? ORDER BY e.ordinal", (txn["txn_id"],)).fetchall()
    if len(found) != 1:
        _fail(txn, "a retraction has exactly one effect")
    key, version, digest, effect, after, hash_after, collection, row_key, predecessor = found[0]
    if (effect != "retract" or version is None or after is not None or hash_after is not None
            or collection != txn["collection_id"] or row_key != key or predecessor != digest):
        _fail(txn, "retraction effect differs from its immutable predecessor")
    return {"key": key, "retracted_version": version, "payload_hash": digest}


@dataclass(frozen=True)
class _Form:
    """What an event of one kind writes. A named event must hold each part of it, and nothing beside it.

    ``receipts`` are the names that its receipt can give the write, ``effects`` the kinds that its effects can have.
    An event with effects has exactly one, or with ``many`` one for each row that its receipt lists. With ``versions``
    each effect stores a version, and only such an event can bind sources and state time facts. An event is ``first``
    when no description stands before it, a ``control`` event leaves the collection's generation as it is, and an event
    from an older history keeps its ``original`` text.
    """

    receipts: tuple[str | None, ...]
    effects: tuple[str, ...] = ()
    many: bool = False
    versions: bool = False
    first: bool = False
    control: bool = False
    original: bool = False


#: Every kind of event that a store can hold, by its operation and by whether it brings a collection description.
#: An event that a removal names and that is not listed here is refused, so a new kind of event joins this list.
_FORMS = {
    ("create", True): _Form(("create",), first=True),
    ("revise", True): _Form(("revise",)),
    ("append", False): _Form(("append", "add"), ("insert", "resume"), versions=True),
    ("update", False): _Form(("update",), ("update", "resume"), versions=True),
    ("triage", False): _Form(("triage",), ("update", "resume"), versions=True),
    ("bulk_upsert", False): _Form(("bulk_upsert",), ("insert", "update"), many=True, versions=True),
    # An edited view changes a row, or the description when it is the view of that.
    ("view_edit", False): _Form(("update", "triage"), ("update", "resume"), versions=True),
    ("view_edit", True): _Form(("revise",)),
    ("retract", False): _Form(("retract",), ("retract",)),
    ("view_move", False): _Form(("update",), ("update",)),
    ("view_frame_edit", False): _Form(("view_frame_edit",)),
    ("rebaseline", False): _Form(("rebaseline",)),
    # An import brings each event of the older history, then the checkpoint that wrote the rows without an effect.
    ("legacy_import", False): _Form((None,), first=True, original=True),
    ("legacy_import", True): _Form((None,), first=True),
    **{(operation, False): _Form((operation,), control=True) for operation in mutation_terminal.CONTROL_OPERATIONS},
}


def effects(conn, txn, *, removed=False, check=None):
    """Reconstruct precisely the native v1 event's effect material; see `_effect_material` for ``removed``."""
    receipt = json.loads(txn["receipt_json"])
    if txn["operation"] == "retract":
        return _retract_material(conn, txn)
    if txn["operation"] in mutation_terminal.CONTROL_OPERATIONS:
        return {name: receipt[name] for name in ("counts", "ids")}
    if txn["operation"] == "rebaseline":
        return {name: receipt[name] for name in
                ("acknowledged_gap_codes", "gap_fingerprint", "checkpoint_snapshot_hash")}
    _refuse_unbound_effects(conn, txn)
    if txn["operation"] == "view_move":
        first = conn.execute("SELECT version_before FROM audit_effects WHERE txn_id=? ORDER BY ordinal LIMIT 1",
                             (txn["txn_id"],)).fetchone()
        if first is None:
            raise IndexError("a view move has no effect")
        return {"old_path": receipt["affected_paths"][0], "path": receipt["affected_paths"][1],
                "generation": txn["generation_before"], "version": first[0]}
    material = _effect_material(conn, txn, removed=removed, check=check)
    if txn["operation"] != "bulk_upsert" and len(material) > 1:
        # Its number reads the first one only, so a second one would be proven by nothing.
        _fail(txn, "an event that changes one row has several effects")
    return material if txn["operation"] == "bulk_upsert" else material[0] if material else None


def _imported_envelope(conn, txn, *, removed=False):
    """An imported event's envelope, proven against its transaction row and its kept original text.

    A removal can cut that original, so a ``removed`` event's original need not fit the number in the envelope.
    """
    envelope = json.loads(txn["receipt_json"])
    original = txn["legacy_event_json"]
    if original is not None:
        event = json.loads(original)
        profile = "planning" if txn["profile_operation"] is not None else "records"
        if (not records._valid_audit_event(event, profile)
                or not removed and envelope["legacy_event_sha256"] != hashlib.sha256(original.encode()).hexdigest()
                or event["transition_id"] != txn["transition_id"]):
            _fail(txn, "imported original envelope differs")
    for name in ("collection_id", "transition_id", "generation_before", "generation_after",
                 "manifest_version_before", "manifest_version_after", "prev_event_hash", "actor", "why",
                 "profile_operation"):
        if envelope[name] != txn[name]:
            _fail(txn, "imported envelope binding differs")
    if envelope["imported_at"] != txn["committed_at"]:
        _fail(txn, "imported time binding differs")
    if txn.get("timeline_version") is not None:
        _fail(txn, "an imported event carries a timeline marker")
    return envelope


def _imported_versions(conn, txn, *, check=None):
    """Each version an import checkpoint created: its key, version, stored number and the number of its values."""
    if txn["legacy_event_json"] is not None:
        return
    for row_id, key, version, payload, schema_version in conn.execute(
            "SELECT v.row_id,i.item_key,v.row_version,v.payload_hash,v.schema_version FROM version_identity v "
            "JOIN item_rows i ON i.row_id=v.row_id WHERE v.txn_id=?", (txn["txn_id"],)):
        if check is not None:
            check()
        values, body = typed_storage.version_values(conn, row_id, version)
        yield row_id, key, version, payload, tokens.payload_hash(schema_version, key, values, body)


def _event_material(conn, txn, *, removed=False, check=None):
    """The fields that a native event's own number covers, rebuilt from the stored rows."""
    manifest = conn.execute(
        "SELECT manifest_hash FROM collection_manifests WHERE collection_id=? AND manifest_version=?",
        (txn["collection_id"], txn["manifest_version_after"])).fetchone()
    if manifest is None:
        _fail(txn, "event manifest is absent")
    event = {name: txn[name] for name in
             ("transition_id", "collection_id", "operation", "generation_before", "generation_after",
              "manifest_version_before", "manifest_version_after", "prev_event_hash", "committed_at",
              "why", "request_hash")}
    event.update(manifest_hash=manifest[0], effects=effects(conn, txn, removed=removed, check=check))
    if txn.get("event_version", 1) == 2:
        event.update(version_sources.event_fields(conn, txn))
    if txn.get("timeline_version") is not None:
        # `verify` finds a fact whose transaction carries no marker, set-based.
        event["timeline"] = timeline.stored_member(conn, txn)
    return event


@contextmanager
def _material(txn):
    """Report stored material that cannot be read as a defect of the event it belongs to."""
    try:
        yield
    except (KeyError, IndexError, TypeError, ValueError) as error:
        _fail(txn, f"invalid event material ({type(error).__name__})")


def verify_event(conn, txn, *, check=None):
    """Verify one immutable envelope without reading any activity file."""
    with _material(txn):
        if txn["operation"] == "legacy_import":
            from . import legacy_import

            digest = legacy_import._event_hash(_imported_envelope(conn, txn))
            for _, _, _, payload, stored in _imported_versions(conn, txn, check=check):
                if stored != payload:
                    _fail(txn, "imported version payload differs")
        else:
            digest = tokens.event_hash(_event_material(conn, txn, check=check), version=txn.get("event_version", 1))
        if digest != txn["event_hash"]:
            _fail(txn, "event hash differs from immutable material")


def removed_event_number(conn, txn):
    """The number of what the store holds of ``txn``'s event now, for a removal that names it.

    The fixed list of format 1: the event's stored number and the fields that number covers; its effects, each
    version by its stored number and the number of its values, with its sources; its time facts; and for an
    imported event the number of its original text. Each is read by name and by value, so a column or another
    stored form of values that a later schema brings leaves the number as it is.
    """
    with _material(txn):
        if txn["operation"] == "legacy_import":
            original = txn["legacy_event_json"]
            material = {
                "event": _imported_envelope(conn, txn, removed=True),
                "original": None if original is None else hashlib.sha256(original.encode()).hexdigest(),
                "versions": sorted(({"key": key, "version": version, "payload_hash": payload, "values": stored,
                                     "sources": [ref for ref, in conn.execute(
                                         "SELECT source_ref FROM item_sources WHERE row_id=? AND row_version=? "
                                         "ORDER BY ordinal", (row_id, version))]}
                                    for row_id, key, version, payload, stored in _imported_versions(conn, txn)),
                                   key=lambda entry: (entry["key"], entry["version"])),
            }
        else:
            material = {"event": _event_material(conn, txn, removed=True)}
        return removals.number("event", {"stored": txn["event_hash"], "version": txn.get("event_version", 1),
                                         **material})


def removal_proves(conn, txn):
    """Whether a complete removal names this event with the number of what the store holds of it now."""
    ids = [txn_id for txn_id, in conn.execute(
        "SELECT txn_id FROM txns WHERE collection_id=? AND operation=? ORDER BY txn_id",
        (txn["collection_id"], removals.OPERATION))]
    named = _load_removals(conn, ids)[0].events.get(txn["event_hash"])
    return named is not None and removed_event_number(conn, txn) == named.new


def _descriptions(conn, cid, versions):
    """The stored collection descriptions of ``versions``, by version."""
    return {version: {"collection_id": cid, "manifest_version": version, "text": text, "stored": digest,
                      "fields": fields, "natural_key": natural, "txn_id": txn_id}
            for version, text, digest, fields, natural, txn_id in conn.execute(
                "SELECT manifest_version,manifest_text,manifest_hash,schema_json,natural_key_json,txn_id "
                "FROM collection_manifests WHERE collection_id=? "
                "AND manifest_version IN (SELECT value FROM json_each(?))", (cid, json.dumps(sorted(versions))))}


def removed_description_number(conn, cid, version):
    """The number of what the store holds of one collection description now: its text and its declared fields."""
    found = _descriptions(conn, cid, (version,)).get(version)
    if found is None:
        raise ValueError("the collection has no such description")
    return _description_number(found)


def _description_number(found):
    return removals.number("description", {
        "collection_id": found["collection_id"], "version": found["manifest_version"], "stored": found["stored"],
        "text": found["text"], "fields": json.loads(found["fields"]),
        "natural_key": None if found["natural_key"] is None else json.loads(found["natural_key"])})


def _verify_description(conn, txn, version):
    """Prove that the text of the description ``txn`` introduced fits its stored number.

    Every writer that ever stored a description stored the SHA-256 of that text, so no form is excepted.
    """
    found = _descriptions(conn, txn["collection_id"], (version,)).get(version)
    if found is None:
        _fail(txn, "event manifest is absent")
    if hashlib.sha256(found["text"].encode()).hexdigest() != found["stored"]:
        _fail(txn, "a collection description differs from its stored number")


#: The other side of `_FORMS`: each stored part has the event and the row that it belongs to. A statement finds a part
#: without them. It takes the collection, the transaction that is not stored yet, the numbers of the named events, and
#: the operations of which no form has an effect or a version.
_LOOSE = {
    "a stored row is without its versions": (
        "SELECT 1 FROM item_rows i WHERE i.collection_id=:cid AND (NOT EXISTS (SELECT 1 FROM version_identity v "
        "WHERE v.row_id=i.row_id AND v.row_version=i.row_version AND v.payload_hash=i.payload_hash "
        "AND v.schema_version=i.schema_version) OR EXISTS (SELECT 1 FROM version_identity v WHERE v.row_id=i.row_id "
        "AND (v.row_version>i.row_version OR v.schema_version<>i.schema_version))) LIMIT 1"),
    # CROSS JOIN reads the versions once: no index finds them by their event.
    "a stored version is without its row": (
        "SELECT 1 FROM version_identity v CROSS JOIN txns t ON t.txn_id=v.txn_id WHERE t.collection_id=:cid "
        "AND NOT EXISTS (SELECT 1 FROM item_rows i WHERE i.row_id=v.row_id AND i.collection_id=:cid) LIMIT 1"),
    "a stored version does not follow the one before it": (
        "SELECT 1 FROM item_rows i JOIN version_identity v ON v.row_id=i.row_id WHERE i.collection_id=:cid "
        "AND v.row_version>1 AND NOT EXISTS (SELECT 1 FROM version_identity p WHERE p.row_id=v.row_id "
        "AND p.row_version=v.row_version-1 AND p.txn_id<v.txn_id) LIMIT 1"),
    # The own number of an import covers none of the versions that it wrote, so only a removal's number can.
    "no event's number reads a stored version": (
        "SELECT 1 FROM item_rows i JOIN version_identity v ON v.row_id=i.row_id "
        "LEFT JOIN txns t ON t.txn_id=v.txn_id AND t.collection_id=i.collection_id "
        "LEFT JOIN audit_effects e ON e.txn_id=v.txn_id AND e.row_id=v.row_id AND e.version_after=v.row_version "
        "WHERE i.collection_id=:cid AND v.txn_id IS NOT :unstored AND NOT CASE WHEN t.operation IS NULL THEN 0 "
        "WHEN t.operation='legacy_import' THEN t.legacy_event_json IS NULL AND v.row_version=1 "
        "AND t.event_hash IN (SELECT value FROM json_each(:named)) "
        "ELSE e.txn_id IS NOT NULL AND t.operation NOT IN (SELECT value FROM json_each(:versionless)) END LIMIT 1"),
    "no event's number reads a stored description": (
        "SELECT 1 FROM collection_manifests m LEFT JOIN txns t ON t.txn_id=m.txn_id AND t.collection_id=m.collection_id "
        "WHERE m.collection_id=:cid AND m.txn_id IS NOT :unstored AND (t.manifest_version_after IS NOT m.manifest_version "
        "OR t.manifest_version_before IS t.manifest_version_after) LIMIT 1"),
    # A source that a write bound outside a wider operation names that write, so it cannot stand under another one.
    "no event's number reads a stored source": (
        "SELECT 1 FROM item_rows i JOIN version_source_bindings b ON b.row_id=i.row_id "
        "LEFT JOIN txns t ON t.txn_id=b.auth_txn_id AND t.collection_id=i.collection_id "
        "WHERE i.collection_id=:cid AND b.auth_txn_id IS NOT :unstored AND (t.event_version IS NOT 2 "
        "OR t.operation='legacy_import' OR EXISTS (SELECT 1 FROM txns o WHERE o.transition_id=b.dep_operation "
        "AND o.txn_id<>b.auth_txn_id)) UNION ALL SELECT 1 FROM txns t JOIN version_source_bindings b "
        "ON b.auth_txn_id=t.txn_id WHERE t.collection_id=:cid "
        "AND (t.event_version IS NOT 2 OR t.operation='legacy_import') LIMIT 1"),
    # A row is away exactly while the event that took it out names its newest version, and one that came back names the
    # version that was out.
    "no event's number reads a retraction": (
        "SELECT 1 FROM item_rows i WHERE i.collection_id=:cid "
        "AND (i.retracted_txn IS NULL OR i.retracted_txn IS NOT :unstored) "
        "AND i.retracted_txn IS NOT (SELECT t.txn_id FROM audit_effects e JOIN txns t ON t.txn_id=e.txn_id "
        "WHERE e.row_id=i.row_id AND e.version_before=i.row_version AND t.operation='retract') "
        "UNION ALL SELECT 1 FROM item_rows i JOIN audit_effects e ON e.row_id=i.row_id "
        "WHERE i.collection_id=:cid AND e.effect='insert' AND e.version_before IS NOT NULL AND NOT EXISTS ("
        "SELECT 1 FROM audit_effects b JOIN txns t ON t.txn_id=b.txn_id WHERE b.row_id=e.row_id "
        "AND b.txn_id<e.txn_id AND b.version_before=e.version_before AND t.operation='retract') LIMIT 1"),
    "no event's number reads a stored effect": (
        "SELECT 1 FROM txns t JOIN audit_effects e ON e.txn_id=t.txn_id WHERE t.collection_id=:cid "
        "AND t.operation IN (SELECT value FROM json_each(:effectless)) UNION ALL SELECT 1 FROM item_rows i "
        "JOIN audit_effects e ON e.row_id=i.row_id LEFT JOIN txns t ON t.txn_id=e.txn_id "
        "AND t.collection_id=i.collection_id WHERE i.collection_id=:cid AND e.txn_id IS NOT :unstored "
        "AND t.txn_id IS NULL LIMIT 1"),
}


def _operations_without(part):
    """The operations of which no form in `_FORMS` has ``part``, for a statement of `_LOOSE`."""
    having = {operation for (operation, _), form in _FORMS.items() if getattr(form, part)}
    return json.dumps(sorted({operation for operation, _ in _FORMS} - having))


def _verify_belongs(conn, cid, commit_seq, named, pending=None):
    """Prove that every part of the collection's history has its event and its row, once a removal stands in it.

    Without a removal the own number of each event proves that. A named event is proven in the form that it has now.
    If it was given another operation, or lost an effect or a whole row, it would still fit a number made for that form,
    and what it wrote would be free. What the ``pending`` transaction writes is read here only once that is stored.
    """
    known = {"cid": cid, "unstored": None if pending is None else pending["txn_id"], "named": json.dumps(sorted(named)),
             "effectless": _operations_without("effects"), "versionless": _operations_without("versions")}
    for reason, statement in _LOOSE.items():
        if conn.execute(statement, known).fetchone() is not None:
            raise chain.StoreChainError(commit_seq, reason)


def _verify_form(conn, txn):
    """Prove that a named event has written exactly what `_FORMS` says of its kind.

    A removal's number is made over what the event holds now, so it cannot show that a part is gone or was added.
    An event that was rewritten whole into another complete kind still passes: only its first number proved the kind,
    and nobody can make that number again once a removal has replaced a word of the event.
    """
    before, after = txn["manifest_version_before"], txn["manifest_version_after"]
    describes = before != after
    form = _FORMS.get((txn["operation"], describes))
    if form is None or (txn["legacy_event_json"] is not None) != form.original:
        _fail(txn, "a removal names an event of no known form")
    previous = conn.execute(
        "SELECT manifest_version_after FROM txns WHERE collection_id=? AND txn_id<? ORDER BY txn_id DESC LIMIT 1",
        (txn["collection_id"], txn["txn_id"])).fetchone()
    if (before != (None if previous is None else previous[0]) or (before is None) != form.first
            or describes and after != (before or 0) + 1
            or txn["generation_after"] != txn["generation_before"] + (not form.control)):
        _fail(txn, "an event does not follow the one before it")
    if describes and conn.execute(
            "SELECT txn_id FROM collection_manifests WHERE collection_id=? AND manifest_version=?",
            (txn["collection_id"], after)).fetchone() != (txn["txn_id"],):
        _fail(txn, "an event is without the description that it brought")
    effects = conn.execute(
        "SELECT ordinal,item_key,effect,dependency_current_complete IS NOT NULL,dependency_prior_complete IS NOT NULL "
        "FROM audit_effects WHERE txn_id=? ORDER BY ordinal", (txn["txn_id"],)).fetchall()
    if len(effects) > 1 and not form.many:
        _fail(txn, "an event that changes one row has several effects")
    if (bool(effects) != bool(form.effects) or [ordinal for ordinal, *_ in effects] != list(range(len(effects)))
            or any(effect not in form.effects for _, _, effect, *_ in effects)):
        _fail(txn, "an event has other effects than an event of its form")
    receipt = json.loads(txn["receipt_json"])
    if (receipt.get("operation") not in form.receipts or not (form.many or txn["operation"] == "legacy_import")
            and receipt.get("audit_correlation", receipt.get("transition_id")) != txn["transition_id"]):
        _fail(txn, "an event has another form than its receipt")
    if form.many:
        listed = [row["item_key"] for row in receipt["rows"] if row.get("transition_id") == txn["transition_id"]]
    else:
        listed = [receipt.get("item_key", receipt.get("plan_id"))] if form.effects else []
    if sorted(listed) != sorted(key for _, key, *_ in effects):
        _fail(txn, "an event has other rows than its receipt")
    version = txn.get("event_version", 1)
    if (version not in (1, 2) or version == 2 and not form.versions
            or any(flag != (version == 2) for *_, current, prior in effects for flag in (current, prior))):
        _fail(txn, "an event has another version than its effects")
    marker = txn.get("timeline_version")
    if marker is not None and (marker != timeline.EVENT_VERSION or not form.versions
                               or not timeline.stored_member(conn, txn)):
        _fail(txn, "an event is without the time facts that it marks")


def _verify_removed(conn, cid, removed, *, pending=None, check=None):
    """Prove every event and description that a complete removal names against its newest number."""
    if removed.events or removed.descriptions:
        _verify_belongs(conn, cid, max(
            named.commit_seq for named in (*removed.events.values(), *removed.descriptions.values())), removed.events, pending)
    if removed.events:
        found = {}
        for txn in _rows(conn.execute(
                "SELECT * FROM txns WHERE collection_id=? AND event_hash IN (SELECT value FROM json_each(?))",
                (cid, json.dumps(sorted(removed.events))))):
            # Every event with a named number is proven here and nowhere else, and the store does not keep numbers unique.
            if found.setdefault(txn["event_hash"], txn) is not txn:
                _fail(txn, "two events hold one stored number")
        for old, named in removed.events.items():
            if check is not None:
                check()
            txn = found.get(old)
            if txn is None or txn["txn_id"] >= named.before:
                raise chain.StoreChainError(named.commit_seq, "a removal names no earlier event of its collection")
            if txn["operation"] == removals.OPERATION:
                raise chain.StoreChainError(named.commit_seq, "a removal names a removal")
            with _material(txn):
                _verify_form(conn, txn)
            if removed_event_number(conn, txn) != named.new:
                _fail(txn, "event differs from what its removal left")
    if removed.descriptions:
        found = _descriptions(conn, cid, removed.descriptions)
        for version, named in removed.descriptions.items():
            description = found.get(version)
            if description is None or description["txn_id"] >= named.before:
                raise chain.StoreChainError(named.commit_seq, "a removal names no earlier description of its collection")
            try:
                fits = description["stored"] == named.old and _description_number(description) == named.new
            except ValueError:
                fits = False
            if not fits:
                raise chain.StoreChainError(named.commit_seq, "a description differs from what its removal left")


def _removal_part(txn):
    with _refused_list(txn):
        return removals.part(txn)


@contextmanager
def _refused_list(txn):
    try:
        yield
    except (AttributeError, KeyError, TypeError) as error:
        _fail(txn, f"invalid removal ({type(error).__name__})")
    except ValueError as error:
        _fail(txn, str(error))


def _load_removals(conn, txn_ids):
    """What the removal events ``txn_ids`` of one collection name together, and each one's part of its list."""
    if not txn_ids:
        return removals.Removed(), {}
    rows = list(_rows(conn.execute(
        "SELECT txn_id,commit_seq,receipt_json FROM txns WHERE txn_id IN (SELECT value FROM json_each(?)) "
        "ORDER BY txn_id", (json.dumps(txn_ids),))))
    parts = [_removal_part(row) for row in rows]
    with _refused_list(rows[-1]):
        return removals.combine(parts), {found.txn_id: found for found in parts}


def verify(conn, cid, *, proofs=None, pending=None, check=None):
    """Verify a collection prefix and store chain, optionally including the writer's final insert.

    The persisted watermark is derived evidence. A cold handle verifies from genesis;
    an invalid watermark never turns intact canonical history into a reported gap.

    An event or description that a stored removal names is proven against the newest removal's number, whether
    it lies before the watermark or after it. A removal counts once its last part is stored. A pending or open
    removal does not count, because its cut follows it, and the watermark stays before it, so the next call
    proves what the cut left.
    ``check`` raises to stop between events; ``proofs`` then keeps only what an earlier whole pass proved.
    """
    proofs = proofs if proofs is not None else PrefixProofs()
    sequence, head = proofs.store
    noted = dict(proofs.removals)
    for txn in _rows(conn.execute("SELECT * FROM txns WHERE commit_seq>? ORDER BY commit_seq", (sequence,))):
        if check is not None:
            check()
        if txn["commit_seq"] != sequence + 1:
            _fail(txn, "store sequence gap")
        sequence += 1
        try:
            head = tokens.store_head_hash(head, sequence, txn["event_hash"])
        except ValueError:
            _fail(txn, "malformed store hash")
        if head != txn["store_head_hash"]:
            _fail(txn, "store head differs")
        if txn["operation"] == removals.OPERATION:
            noted[txn["collection_id"]] = (*noted.get(txn["collection_id"], ()), txn["txn_id"])
    if chain.recorded_head(conn) != (sequence, head):
        raise chain.StoreChainError(sequence, "store_meta head disagrees with txns")
    prefix = proofs.collections.get(cid, (0, None, 0))
    through, business, generation = prefix
    watermark = conn.execute("SELECT verified_through_txn FROM collections WHERE collection_id=?", (cid,)).fetchone()[0]
    if watermark is not None and conn.execute(
            "SELECT 1 FROM txns WHERE txn_id=? AND collection_id=?", (watermark, cid)).fetchone() is None:
        through, business, generation = 0, None, 0
    removed, parts = _load_removals(conn, [txn_id for txn_id in noted.get(cid, ()) if txn_id > through])
    proven, cold, described, last = (through, business, generation), through == 0, set(), None
    txns = conn.execute("SELECT * FROM txns WHERE collection_id=? AND txn_id>? ORDER BY txn_id", (cid, through))
    # A store before the timeline schema has no marker column and no facts.
    unmarked = (timeline.unmarked_facts(conn, cid, through)
                if any(column[0] == "timeline_version" for column in txns.description) else frozenset())

    def describe(txn):
        # An imported event from before its checkpoint stands under no stored description; the checkpoint has version 1.
        version = txn["manifest_version_after"]
        if version is not None and version not in described and (cold or version != txn["manifest_version_before"]):
            described.add(version)
            if version not in removed.descriptions:
                _verify_description(conn, txn, version)

    for txn in _rows(txns):
        if check is not None:
            check()
        if txn["event_hash"] not in removed.events:
            verify_event(conn, txn, check=check)
        describe(txn)
        if last is not None and not last.last and txn["txn_id"] not in parts:
            _fail(txn, "a removal's list is not complete")
        last = parts.get(txn["txn_id"])
        if txn["txn_id"] in unmarked:
            _fail(txn, "a timeline fact without its marker")
        if txn["prev_event_hash"] != business or txn["generation_before"] != generation:
            _fail(txn, "collection predecessor differs")
        if txn["generation_after"] != generation:
            if txn["generation_after"] != generation + 1:
                _fail(txn, "collection generation gap")
            business, generation = txn["event_hash"], txn["generation_after"]
        through = txn["txn_id"]
        if removed.open_at is None or through < removed.open_at:
            proven = through, business, generation
    _verify_removed(conn, cid, removed, pending=pending, check=check)
    if pending is not None:
        verify_event(conn, pending)
        describe(pending)
        if pending["operation"] == removals.OPERATION:
            if not _removal_part(pending).follows(last):
                _fail(pending, "a removal's list is not complete")
            noted[cid] = (*noted.get(cid, ()), pending["txn_id"])
        elif last is not None and not last.last:
            _fail(pending, "a removal's list is not complete")
        if (pending["commit_seq"] != sequence + 1 or pending["prev_event_hash"] != business
                or pending["generation_before"] != generation
                or pending["store_head_hash"] != tokens.store_head_hash(head, sequence + 1, pending["event_hash"])):
            _fail(pending, "pending predecessor differs")
        if pending["generation_after"] != generation:
            if pending["generation_after"] != generation + 1:
                _fail(pending, "pending generation gap")
            business, generation = pending["event_hash"], pending["generation_after"]
        if pending["operation"] != removals.OPERATION:
            proven = pending["txn_id"], business, generation
        sequence, head = pending["commit_seq"], pending["store_head_hash"]
    current = conn.execute("SELECT audit_head,generation FROM collections WHERE collection_id=?", (cid,)).fetchone()
    if tuple(current) != (business, generation):
        raise chain.StoreChainError(sequence, "collection head disagrees with transactions")
    proofs.store, proofs.removals = (sequence, head), noted
    proofs.remember(cid, proven)
    return proven[0]


def transactions(conn, cid, *, newest=True, after=0, ids=None, through=None):
    order = "DESC" if newest else "ASC"
    selected = " AND txn_id IN (SELECT value FROM json_each(?))" if ids is not None else ""
    bounded = " AND txn_id<=?" if through is not None else ""
    args = (cid, after, *((json.dumps(ids),) if ids is not None else ()), *((through,) if through is not None else ()))
    return _rows(conn.execute(
        f"SELECT * FROM txns WHERE collection_id=? AND txn_id>?{selected}{bounded} ORDER BY txn_id {order}", args))


def parent_transition(conn, txn):
    if txn["prev_event_hash"] is None:
        return "absent" if txn["operation"] == "create" else "baseline"
    parent = conn.execute("SELECT transition_id FROM txns WHERE collection_id=? AND event_hash=?",
                          (txn["collection_id"], txn["prev_event_hash"])).fetchone()
    if parent is None:
        _fail(txn, "public predecessor is absent")
    return parent[0]


def audit(writer, row, *, complete=True):
    """Preserve imported provenance independently of present-day visibility."""
    from .. import record_governance

    verify(writer.connection, row["collection_id"], proofs=writer.handle.release_cache.history)
    incomplete = {"status": "history_incomplete", "gaps": []}
    if not complete:
        return incomplete
    standing = _standing_on_removals(writer, row["collection_id"])
    if row["legacy_audit_status"] is None:
        return {"status": "ok" if row["audit_head"] else "baseline", "gaps": [], **standing}
    checkpoint = writer.connection.execute("SELECT receipt_json FROM txns WHERE txn_id=?", (row["created_txn"],)).fetchone()
    captured = json.loads(checkpoint[0])
    paths = captured.get("bounded_inspection_paths")
    if not isinstance(paths, list) or any(not isinstance(path, str) or not writer._operation.allows_history_path(path)
                                          for path in paths):
        return incomplete
    result = record_governance._inspection_audit(captured.get("bounded_inspection"))
    acknowledged = writer.connection.execute(
        "SELECT * FROM txns WHERE collection_id=? AND operation='rebaseline' ORDER BY txn_id DESC LIMIT 1",
        (row["collection_id"],))
    latest = next(_rows(acknowledged), None)
    if latest is not None:
        receipt = json.loads(latest["receipt_json"])
        result = {"status": "acknowledged_gap", "gaps": [], "discontinuity": {
            "provenance_continuity": False, "prior_head": parent_transition(writer.connection, latest),
            "acknowledged_gap_codes": receipt["acknowledged_gap_codes"], "rationale": latest["why"],
            "checkpoint_transition": latest["transition_id"], "gap_fingerprint": receipt["gap_fingerprint"],
            "checkpoint_snapshot_hash": receipt["checkpoint_snapshot_hash"]}}
        result["discontinuities"] = [result["discontinuity"]]
    elif result["status"] != row["legacy_audit_status"]:
        return incomplete
    return {**result, **standing}


def _standing_on_removals(writer, cid):
    """How many events and descriptions a removal's number proves, and no longer their own.

    That each of them was the same event before rests on the removal alone, so whoever inspects the history is told.
    """
    removed, _parts = _load_removals(writer.connection, writer.handle.release_cache.history.removals.get(cid, ()))
    if not removed.events and not removed.descriptions:
        return {}
    return {"removed": {"events": len(removed.events), "descriptions": len(removed.descriptions)}}


def event_paths(txn):
    receipt = json.loads(txn["receipt_json"])
    if txn["legacy_event_json"] is not None:
        original = json.loads(txn["legacy_event_json"])
        return tuple(original[name] for name in ("manifest_path", "source_path", "canonical_path"))
    return tuple(receipt.get("affected_paths", ()))


def agent_event(conn, manifest, txn):
    """Use the established content-free agent event envelope."""
    if txn["legacy_event_json"] is not None:
        return records._project_agent_audit_event(json.loads(txn["legacy_event_json"]))
    receipt = json.loads(txn["receipt_json"])
    found = conn.execute("SELECT item_key,version_before,version_after,hash_before,hash_after FROM audit_effects "
                         "WHERE txn_id=? ORDER BY ordinal LIMIT 1", (txn["txn_id"],)).fetchone()
    before_manifest = conn.execute("SELECT manifest_hash FROM collection_manifests WHERE collection_id=? AND manifest_version=?",
                                   (manifest.collection_id, txn["manifest_version_before"])).fetchone()
    after_manifest = conn.execute("SELECT manifest_hash FROM collection_manifests WHERE collection_id=? AND manifest_version=?",
                                  (manifest.collection_id, txn["manifest_version_after"])).fetchone()
    key = found[0] if found is not None else None
    paths = receipt.get("affected_paths", ())
    operation = txn["profile_operation"] or txn["operation"]
    if operation == "view_edit":
        # The existing Records audit wire names accepted item edits as updates.
        operation = "update"
    event = {"transition_id": txn["transition_id"], "parent_id": parent_transition(conn, txn),
             "operation": operation, "item_key": key,
             "canonical_path": paths[0] if paths else manifest.path,
             "before_manifest_hash": before_manifest[0] if before_manifest else None,
             "after_manifest_hash": after_manifest[0] if after_manifest else None,
             "before_item_hash": receipt.get("before_item_hash"), "after_item_hash": receipt.get("after_item_hash"),
             "before_container_hash": receipt.get("before_container_hash"),
             "after_container_hash": receipt.get("after_container_hash"), "rationale": txn["why"]}
    if txn["operation"] == "rebaseline":
        event.update({name: receipt[name] for name in ("continuity", "acknowledged_gap_codes", "gap_fingerprint",
                                                      "checkpoint_snapshot_hash", "minimum_reader_version")})
    return event


def agent_history(writer, manifest):
    from .. import structured_collections as collections
    from ..governance import egress
    from . import governance

    row = writer._collection_row(manifest)
    manifest = writer._collection_manifest(row)[0]
    assessment = audit(writer, row)
    events, complete = [], assessment["status"] != "history_incomplete"
    control_release = {}
    field_plan = writer._operation.field_plan(manifest)
    if not field_plan.holds_every_field(manifest):
        return {"status": "history_incomplete", "complete": False, "truncated": False, "events": []}

    def released(row_id):
        item = writer.connection.execute("SELECT item_key FROM item_rows WHERE row_id=? AND collection_id=?",
                                        (row_id, manifest.collection_id)).fetchone()
        if item is None:
            return False
        subject = next(writer._operation.iter_subjects(manifest.collection_id, row_key=item[0], retained=True), None)
        return subject is not None and writer._operation.decision(subject).level >= 6

    for txn in transactions(writer.connection, manifest.collection_id):
        if txn["operation"] in mutation_terminal.CONTROL_OPERATIONS:
            # Store reconciliation can name other collections; other controls name this whole collection.
            store_wide = txn["operation"] == "store_reconcile"
            if store_wide not in control_release:
                scope = (tuple(cid for cid, in writer.connection.execute("SELECT collection_id FROM collections"))
                         if store_wide else (manifest.collection_id,))
                try:
                    if not egress.unrestricted_content_access(writer.root, writer._operation.who):
                        writer._operation.refuse()
                    for cid in scope:
                        writer._operation.require_collection(cid)
                        writer._operation.require_complete_fields(cid)
                    control_release[store_wide] = True
                except collections.CollectionError:
                    control_release[store_wide] = False
            if not control_release[store_wide]:
                complete = False
                continue
        if any(not writer._operation.allows_history_path(path) for path in event_paths(txn)):
            complete = False
            continue
        targets = writer.connection.execute("SELECT row_id FROM audit_effects WHERE txn_id=?", (txn["txn_id"],))
        if any(row_id is not None and not released(row_id) for row_id, in targets):
            complete = False
            continue
        if txn["legacy_event_json"] is not None:
            legacy_event = json.loads(txn["legacy_event_json"])
            key = legacy_event.get("item_key")
            if key is not None:
                current = writer.connection.execute("SELECT row_id FROM item_rows WHERE collection_id=? AND item_key=?",
                                                     (manifest.collection_id, key)).fetchone()
                if current is None:
                    # Only unrestricted readers can release an imported event with no current row metadata.
                    identity = governance.row_prefix(types.type_for_manifest(manifest).item_type, manifest.collection_id) + key
                    permitted = (egress.unrestricted_content_access(writer.root, writer._operation.who)
                                 and governance.content_available(
                                     legacy_event["canonical_path"], identity,
                                     writer._operation.access, writer._operation.access_blocked,
                                     writer._operation.tombstones))
                else:
                    permitted = released(current[0])
                if not permitted:
                    complete = False
                    continue
        if txn["operation"] == "legacy_import" and txn["legacy_event_json"] is None:
            continue
        events.append(agent_event(writer.connection, manifest, txn))
        if len(events) > records._MAX_AGENT_AUDIT_HISTORY:
            break
    truncated = len(events) > records._MAX_AGENT_AUDIT_HISTORY
    # The existing audit envelope fixes these provenance status tokens.
    verified = complete and assessment["status"] not in {"gap", "history_incomplete"}
    return {"status": assessment["status"] if complete else "history_incomplete", "complete": verified,
            "truncated": truncated, "events": events[:records._MAX_AGENT_AUDIT_HISTORY],
            **{name: assessment[name] for name in ("discontinuity", "discontinuities") if name in assessment}}


def _natural_key_item(writer, manifest, natural_key):
    """The item key of the row that `natural_key` names: the current row that holds it, else the retracted one.

    A retraction clears the row's stored natural key but not its identity, which derives from that key,
    so the retracted row is found by the key its natural key derives. A caller to whom any natural-key
    field is withheld cannot match: each match would confirm a hidden value, so that caller, like a key
    that names no row, is refused RECORD_NOT_FOUND, and before the key's shape can name a hidden field.
    """
    from .. import record_history
    from .. import structured_collections as collections

    if writer._operation.field_plan(manifest).natural_key_withheld:
        raise collections.CollectionError("RECORD_NOT_FOUND", "record key does not exist")
    serialized = record_history.natural_key_text(manifest, natural_key)
    cid, conn = manifest.collection_id, writer.connection
    found = conn.execute("SELECT item_key FROM items WHERE collection_id=? AND natural_key=?",
                         (cid, serialized)).fetchone()
    if found is None:
        found = conn.execute("SELECT item_key FROM item_rows WHERE collection_id=? AND item_key=? "
                             "AND retracted_txn IS NOT NULL",
                             (cid, collections.derived_item_key(manifest, natural_key))).fetchone()
    if found is None:
        raise collections.CollectionError("RECORD_NOT_FOUND", "record key does not exist")
    return found[0]


def row_history(writer, manifest, *, item_key=None, natural_key=None, limit=None, continuation=None):
    """Merge retained legacy corrections with canonical versions in the existing envelope.

    The row is named by its `item_key` or its `natural_key`.
    """
    from .. import record_governance, record_history, registry_history
    from .. import structured_collections as collections
    from ..governance import egress

    page_size, after = record_history._page_bounds(limit, continuation)
    cid, conn = manifest.collection_id, writer.connection
    manifest = writer._collection_manifest(writer._collection_row(manifest))[0]
    if natural_key is not None:
        item_key = _natural_key_item(writer, manifest, natural_key)
    subject = next(writer._operation.iter_subjects(cid, row_key=item_key, retained=True), None)
    if not writer._operation.reads_whole_row(cid, subject):
        raise collections.CollectionError("RECORD_NOT_FOUND", "record key does not exist")
    # A retracted row keeps its history, so this lookup reads the table of every row.
    item = conn.execute("SELECT row_id FROM item_rows WHERE collection_id=? AND item_key=?",
                        (cid, item_key)).fetchone()
    if item is None:
        raise collections.CollectionError("RECORD_NOT_FOUND", "record key does not exist")
    item = {"row_id": item[0]}
    assessment = audit(writer, writer._collection_row(manifest))
    relative = record_history.history_dir(cid, item_key)
    names = registry_history.kept_names(writer.root, relative, suffix=record_history._SUFFIX) or []
    unchanged = registry_history.kept_names(writer.root, relative, suffix=record_history._UNCHANGED) or []
    legacy = {}
    missing, withheld = 0, False
    candidates = []
    cursor = conn.execute(
        "SELECT t.* FROM audit_effects e JOIN txns t ON t.txn_id=e.txn_id WHERE e.row_id=? "
        "UNION ALL SELECT * FROM txns WHERE collection_id=? AND legacy_event_json IS NOT NULL "
        "AND json_extract(legacy_event_json,'$.item_key')=? ORDER BY txn_id DESC",
        (item["row_id"], cid, item_key))
    for txn in _rows(cursor):
        if txn["legacy_event_json"] is not None:
            event = json.loads(txn["legacy_event_json"])
            if event.get("item_key") != item_key or event["operation"] in record_history._CREATIONS:
                continue
            if any(not writer._operation.allows_history_path(path) for path in event_paths(txn)):
                withheld = True
                continue
            legacy[event["transition_id"]] = event
            continue
        effect = conn.execute("SELECT version_before,version_after,hash_before,hash_after,effect FROM audit_effects "
                              "WHERE txn_id=? AND row_id=?", (txn["txn_id"], item["row_id"])).fetchone()
        # A re-admission with unchanged content is still an event of its own, so only an update is skipped,
        # unless it records a timeline fact: a write that changed only past points is a revision.
        if effect is None or effect[0] is None or (effect[2] == effect[3] and effect[4] != "insert"
                                                   and txn.get("timeline_version") is None):
            continue
        if any(not writer._operation.allows_history_path(path) for path in event_paths(txn)):
            withheld = True
            continue
        moment = dt.datetime.fromisoformat(txn["committed_at"].replace("Z", "+00:00"))
        # The position includes the immutable sequence, so same-second corrections paginate distinctly.
        version = registry_history.version_id(moment + dt.timedelta(microseconds=txn["commit_seq"]), txn["transition_id"])
        candidates.append({"version": version, "txn": txn, "effect": effect})
    accounted = set()
    for name in unchanged:
        tag = name.rsplit("-", 1)[-1].split(".", 1)[0]
        matches = [transition for transition in legacy if transition.startswith(tag)]
        if len(matches) == 1:
            accounted.add(matches[0])
        elif matches:
            withheld = True  # An old empty marker cannot disambiguate colliding transition prefixes.
            accounted.update(matches)
    for name in names:
        tag = name.rsplit("-", 1)[-1].split(".", 1)[0]
        matches = [transition for transition in legacy if transition.startswith(tag)]
        if not matches:
            continue
        version = name[:-len(record_history._SUFFIX)]
        text = None
        transition = matches[0] if len(matches) == 1 else None
        if transition is None:
            # Only a prefix collision needs retained payloads before the selected page.
            text = registry_history.read_kept(writer.root, relative, name)
            try:
                retained = json.loads(text) if text is not None else None
            except ValueError:
                retained = None
            transition = retained.get("transition_id") if isinstance(retained, dict) else None
        if transition not in legacy:
            withheld = True
            continue
        accounted.add(transition)
        candidates.append({"version": version, "name": name, "text": text})
    missing = len(set(legacy) - accounted)
    # Import precedes every native correction, even when legacy file clocks are newer.
    # The public version is a position, so locate that position in canonical order.
    position = next((index + 1 for index, revision in enumerate(candidates) if revision["version"] == after), len(candidates))
    older = candidates if after is None else candidates[position:]
    page, line = [], None
    links = ({declaration.path[0] for declaration in collections.declared_links(manifest.schema)}
             | types.reference_fields(manifest))
    for candidate in older[:page_size]:
        version = candidate["version"]
        if "name" in candidate:
            text = candidate["text"]
            if text is None:
                text = registry_history.read_kept(writer.root, relative, candidate["name"])
            try:
                retained = json.loads(text) if text is not None else None
            except ValueError:
                retained = None
            if isinstance(retained, dict) and not writer._operation.allows_history_path(retained.get("path", "")):
                withheld = True
                revision = {"version": version, "status": "unreadable"}
            else:
                revision = record_history._revision(text, version)
        else:
            txn, effect = candidate["txn"], candidate["effect"]
            values, body = typed_storage.version_values(conn, item["row_id"], effect[0])
            # A link or reference field holds its refs in the stored scheme; a read shows them in the current one, as a
            # query does.
            values = {name: context_refs.emitted_values(value) if name in links else value
                      for name, value in values.items()} if isinstance(values, dict) else values
            receipt = json.loads(txn["receipt_json"])
            if line is None:
                # One set-based read of the row's versions and facts serves every revision of the page.
                versions, facts = timeline.histories(conn, [item["row_id"]])[item["row_id"]]
                line, stated = timeline.fold(versions, facts), {version.txn_id: version.stated for version in versions}
            revision = {"version": version, "status": "available", "at": txn["committed_at"],
                "operation": txn["profile_operation"] or txn["operation"], "why": txn["why"],
                "transition_id": txn["transition_id"], "before_item_hash": receipt.get("before_item_hash"),
                "after_item_hash": receipt.get("after_item_hash"),
                **({"named_item_hash": receipt["named_item_hash"]} if "named_item_hash" in receipt else {}),
                "prior": {"values": values, "body": body, "payload_hash": effect[2]},
                **timeline.revision(line, txn["txn_id"], txn["committed_at"], stated.get(txn["txn_id"])),
                "binding": None, "actor": {"audience": txn["actor"]}}
        page.append(record_history.project_revision(writer.root, writer._operation.policy, writer._operation.who, revision))
    truncated = len(older) > len(page)
    result = {"collection_id": cid, "item_key": item_key,
              "status": "unverified" if withheld or assessment["status"] in {"gap", "history_incomplete"}
                        else "unavailable_legacy" if missing else "complete",
              **({"unavailable": missing} if missing else {}), "retained": len(candidates), "returned": len(page),
              "truncated": truncated, "continuation": page[-1]["version"] if truncated else None, "revisions": page}
    return egress.project(record_governance._RecordEnvelope(result), egress.LEVEL_FULL, kind="record_history") or {}


def main_path(manifest):
    return (Path(manifest.path).parent / "_history.md").as_posix()


def page_path(manifest, number):
    return (Path(manifest.path).parent / "_history" / f"{number:04d}.md").as_posix()


def page_subject(path):
    """Generated history has this canonical metadata, independent of editable file bytes."""
    from ..governance.membership import MetadataSubject

    # The page cites nothing of its own: each event it lists is decided by its row's classes (`PageContext._allows`).
    return MetadataSubject(path, (path,), (), (), (), (), sensitivity=())


@dataclass(frozen=True, slots=True)
class _Window:
    through_txn: int = 0
    released_count: int = 0
    newest: tuple[int, ...] = ()
    unresolved: bool = False
    digests: tuple[tuple[str, str, str], ...] = ()
    queued: tuple[int, int, int] | None = None


@dataclass(frozen=True, slots=True)
class _FileInputs:
    """The file-held inputs of a history release; ``key`` names the access state and tombstones for a page's epoch."""

    policy: object
    tombstones: frozenset
    access: dict
    access_blocked: bool
    key: tuple

    @property
    def digest(self):
        """One digest over every input; it moves when any of them does."""
        from .. import layout

        digest = hashlib.sha256(json.dumps([self.policy.fingerprint, *self.key]).encode()).hexdigest()
        # A `root` vault reads a governance path selector through its registered areas, which no policy file holds.
        return layout.fold_selector_identity(digest)


def _file_inputs(root):
    """Read a release's file-held inputs once; a page's epoch and the repair key both come from here, so they cannot drift."""
    from .. import access
    from ..governance import lifecycle, policy

    loaded, tombstones = policy.load(root), lifecycle.tombstoned_paths(root)
    access_fingerprint, rules, blocked = access._policy_state(root)
    return inputs_of(loaded, tombstones, access_fingerprint, rules, blocked)


def inputs_of(loaded, tombstones, access_fingerprint, rules, blocked):
    """The file-held inputs of a history release from inputs already read, such as an operation's snapshot."""
    return _FileInputs(loaded, tombstones, rules, blocked, (access_fingerprint, blocked, tuple(sorted(tombstones))))


def release_inputs(root):
    """One digest over every file-held input of a history release; it moves when any of them does.

    The store thread keys its history repair on this, so a changed policy, access file, blocked flag
    or tombstone marks the pages pending without a census render. It reads no history.
    """
    return _file_inputs(root).digest


class PageContext:
    """One release projector; retained windows contain only bounded scalar evidence."""

    def __init__(self, conn, root, manifest, *, cache=None, through=None, contract=None, check=None):
        from ..governance import membership
        from ..vault_store import sensitivity_lineage
        from . import governance

        self.conn, self.root, self.manifest, self.cache = conn, root, manifest, cache
        self.through = through
        # Raises to stop a pass over the history; a window is kept only once its pass has ended.
        self.check = check
        found = _file_inputs(root)
        self.policy, self.tombstones, self.access, self.access_blocked = (
            found.policy, found.tombstones, found.access, found.access_blocked)
        # The `release_inputs` of this context's own read, so a proof of its render names what it rendered from.
        self.inputs = found.digest
        # A failed policy read cannot turn its empty scopes into permission to publish history.
        if self.policy.blocked:
            governance.OperationAuthorization.refuse()
        self.membership = membership
        if contract is None:
            contract = governance.subject_factory(conn, manifest.collection_id, "unbound")
        (self.path, self.source, self.layout, self.view_mode, self.metadata, self.declared,
         self.make, raw, version, digest) = contract
        self.manifest_subject = self.make(self.path, None, self.path, "collection", raw, version, digest, "manifest")
        basis = self.manifest_subject.basis
        # An event shows a row's earlier versions, so it reads the classes they held too (the history companion).
        self.history_classes = "NULL"
        self.lineage = None
        self.lineage_epoch = None
        # A window keeps decisions that a row's inherited classes made, which move without a row write.
        if self.policy.class_scope_ids and sensitivity_lineage.owner_tables_present(conn):
            self.history_classes = sensitivity_lineage.row_classes_sql("i.row_id", "i.row_version", history=True)
            rows_stamp = sensitivity_lineage.stamp(conn, sensitivity_lineage.ROWS_STAMP + manifest.collection_id)
            overlay = sensitivity_lineage.overlay(conn, root)
            # The page is shared by its admitted readers, including when the owner renders it.
            self.lineage = sensitivity_lineage.Gate(True, overlay)
            row_keys = tuple(sorted(key for key in overlay.withheld
                                    if key.startswith((sensitivity_lineage.ROW_KEY, sensitivity_lineage.HISTORY_KEY))))
            self.lineage_epoch = rows_stamp, overlay.unsettled, row_keys
        self.epoch = (self.path, self.source, self.layout, self.view_mode, version, digest,
                      basis.type_name, basis.type_version, basis.declaration_hash, basis.default_audience, found.key,
                      self.lineage_epoch)
        self.subjects, self.windows, self.reader_sets = OrderedDict(), OrderedDict(), OrderedDict()
        self.unresolved = False
        if cache is not None:
            cache.check()
        verify(conn, manifest.collection_id, proofs=None if cache is None else cache.history,
               check=check)

    def readers(self, path):
        from ..governance import projections
        from . import governance

        if path not in self.reader_sets:
            if not governance.content_available(path, None, self.access, self.access_blocked, self.tombstones):
                return ()
            page = page_subject(path)
            scopes = tuple(sorted(set(self.membership.evaluate_metadata(page, self.policy))
                                  | set(self.membership.evaluate_metadata(self.manifest_subject.basis.subject, self.policy))))
            self.reader_sets[path] = tuple(projections.page_reader_states(self.policy, scopes))
        self.reader_sets.move_to_end(path)
        readers = self.reader_sets[path]
        while len(self.reader_sets) > 128:
            self.reader_sets.popitem(last=False)
        return readers

    def _subject(self, row):
        from ..vault_store import sensitivity_lineage
        from . import governance

        row_id, key, version, digest, view_path, raw, classes = row
        if row_id in self.subjects:
            self.subjects.move_to_end(row_id)
            return self.subjects[row_id]
        meta = governance._metadata(raw)
        if meta["projects"] != self.metadata["projects"]:
            raise ValueError("canonical row project differs from its manifest")
        path = self.path if self.view_mode == "summary" else self.source if self.layout == "markdown-log" else view_path
        subject = self.make(governance.row_prefix(self.declared.item_type, self.manifest.collection_id) + key,
                            row_id, path, self.declared.item_type, raw, version, digest, "row",
                            classes=sensitivity_lineage.decoded(classes), history=True)
        self.subjects[row_id] = subject
        while len(self.subjects) > 128:
            self.subjects.popitem(last=False)
        return subject

    def _allows(self, subject, readers, historical=None):
        from ..governance.decisions import decide
        from . import governance

        if subject.basis.quarantined:
            return False
        if self.lineage is not None and subject.basis.domain == "row":
            if not self.lineage.serves_row(subject.row_id, history=subject.history):
                self.unresolved = True
                return False
        metadata = subject.basis.subject
        if historical is not None:
            metadata = replace(metadata, path=historical)
        if not governance.content_available(metadata.path, subject.basis.identity,
                                            self.access, self.access_blocked, self.tombstones):
            return False
        try:
            scopes = self.membership.evaluate_metadata(metadata, self.policy)
        except self.membership.ClassesUnproven:
            # The page serves every reader, so a row whose classes a class scope cannot place leaves it. A row the
            # tick has not derived yet marks the window unresolved, so the next row write decides it again; an
            # unknown class is proven, and a stamp moves when its source changes.
            if metadata.sensitivity is None:
                self.unresolved = True
            return False
        scopes, effective = governance.subject_policy(subject.basis, scopes, self.policy)
        return all(decide(scopes, audience=audience, purpose=purpose, policy=effective,
                          active_grants=self.policy.grants).level >= 6 for audience, purpose in readers)

    def _project(self, txn, effects, readers):
        if not readers:
            return None
        if txn["operation"] == removals.OPERATION:
            # A removal names its own collection alone, so the readers of the collection may see that it happened.
            if not self._allows(self.manifest_subject, readers):
                return None
            part = _removal_part(txn)
            return {"at": txn["committed_at"], "operation": txn["operation"], "actor": "agent", "why": txn["why"],
                    "paths": [], "effective": [], "removed": (len(part.events), len(part.descriptions))}
        # These opaque-scope protocol controls cannot be released from a current-data completeness check.
        if txn["operation"] in mutation_terminal.CONTROL_OPERATIONS:
            return None
        historical_paths = event_paths(txn)
        paths, omitted = [], False
        for row in effects:
            if row[0] is None:
                omitted = True
                continue
            subject = self._subject(row)
            if (not self._allows(subject, readers)
                    or any(not self._allows(subject, readers, path) for path in historical_paths)):
                omitted = True
                continue
            paths.append(subject.basis.subject.path)
        if effects and not paths:
            return None
        original = None
        if txn["legacy_event_json"] is not None:
            original = json.loads(txn["legacy_event_json"])
            key = original.get("item_key")
            if key is not None:
                row = self.conn.execute(
                    "SELECT i.row_id,i.item_key,i.row_version,i.payload_hash,i.view_path,i.governance_json,"
                    f"{self.history_classes} FROM item_rows i WHERE i.collection_id=? AND i.item_key=?",
                    (self.manifest.collection_id, key)).fetchone()
                if row is None:
                    self.unresolved = True
                    return None
                subject = self._subject(row)
                if (not self._allows(subject, readers)
                        or any(not self._allows(subject, readers, path) for path in historical_paths)):
                    return None
                # An item view follows its row through filename maintenance. A summary row's page is its
                # collection's, because conversion retired the item path. A log row's page is the log where it is
                # now, because a relayout moves the log away from the event's path.
                paths = [subject.basis.subject.path]
            elif (not self._allows(self.manifest_subject, readers)
                  or any(not self._allows(self.manifest_subject, readers, path) for path in historical_paths)):
                return None
        elif not effects and (not self._allows(self.manifest_subject, readers)
                              or any(not self._allows(self.manifest_subject, readers, path) for path in historical_paths)):
            return None
        return {"at": ("Imported " if txn["operation"] == "legacy_import" else "") + txn["committed_at"],
                "operation": original["operation"] if original else txn["profile_operation"] or txn["operation"],
                "actor": "agent", "why": None if omitted else original["rationale"] if original else txn["why"],
                "paths": paths,
                # A row this page withholds keeps its stated time too, as it keeps its why.
                "effective": [] if original or omitted else _stated_times(txn)}

    def events(self, readers, *, after=0, ids=None, newest=False):
        iterator = iter(transactions(self.conn, self.manifest.collection_id, newest=newest, after=after,
                                     ids=ids, through=self.through))
        while batch := list(islice(iterator, 64)):
            effects = {}
            for row in self.conn.execute(
                "SELECT e.txn_id,i.row_id,i.item_key,i.row_version,i.payload_hash,i.view_path,i.governance_json,"
                f"{self.history_classes} "
                "FROM audit_effects e LEFT JOIN item_rows i ON i.row_id=e.row_id "
                "WHERE e.txn_id IN (SELECT value FROM json_each(?)) ORDER BY e.txn_id,e.ordinal",
                (json.dumps([txn["txn_id"] for txn in batch]),),
            ):
                effects.setdefault(row[0], []).append(row[1:])
            for txn in batch:
                if self.check is not None:
                    self.check()
                yield txn["txn_id"], self._project(txn, effects.get(txn["txn_id"], ()), readers)

    def window(self, path):
        return self._window(self.readers(path))

    def _window(self, readers):
        key = (self.manifest.collection_id, self.epoch, self.policy.fingerprint, readers)
        if readers in self.windows:
            self.windows.move_to_end(readers)
            return self.windows[readers]
        previous = self.cache.history_windows.get(key) if self.cache is not None else None
        future = previous is not None and self.through is not None and previous.through_txn > self.through
        if future:
            previous = None
        previous = previous or _Window()
        through, count, newest = previous.through_txn, previous.released_count, deque(previous.newest, maxlen=MAIN_ENTRIES + PAGE_ENTRIES)
        self.unresolved = previous.unresolved
        for txn_id, event in self.events(readers, after=through):
            through = txn_id
            if event is not None:
                count += 1
                newest.appendleft(txn_id)
        window = (previous if through == previous.through_txn else
                  _Window(through, count, tuple(newest), self.unresolved,
                          previous.digests if tuple(newest) == previous.newest and count == previous.released_count else (),
                          previous.queued))
        self.windows[readers] = window
        while len(self.windows) > MAX_READER_WINDOWS:
            self.windows.popitem(last=False)
        if self.cache is not None and not future:
            self.cache.remember_history(key, window)
        return window

    def exists(self, path):
        if path == main_path(self.manifest):
            return True
        return self.window(path).released_count > MAIN_ENTRIES + (int(Path(path).stem) - 1) * PAGE_ENTRIES

    def _navigation(self, path, window):
        targets = []
        if path == main_path(self.manifest):
            if window.released_count > MAIN_ENTRIES:
                number = (window.released_count - MAIN_ENTRIES - 1) // PAGE_ENTRIES + 1
                targets.append((page_path(self.manifest, number), "Older history"))
        else:
            targets.append((main_path(self.manifest), "Latest history"))
            if (number := int(Path(path).stem)) > 1:
                targets.append((page_path(self.manifest, number - 1), "Older history"))
        # Different reader domains do not prove the target's partition; omit unproved navigation.
        return tuple((target, label) for target, label in targets
                     if self.readers(target) == self.readers(path) and self.exists(target))

    def _selections(self, paths):
        result, deep = {}, {}
        for path in paths:
            window = self.window(path)
            if path == main_path(self.manifest):
                result[path] = window.newest[:MAIN_ENTRIES]
                continue
            start = (int(Path(path).stem) - 1) * PAGE_ENTRIES
            length = min(PAGE_ENTRIES, max(0, window.released_count - MAIN_ENTRIES - start))
            first, last = window.released_count - start - length, window.released_count - start
            if last <= len(window.newest):
                result[path] = window.newest[first:last] if length else ()
            elif length:
                deep.setdefault(self.readers(path), []).append((path, start, start + length))
            else:
                result[path] = ()
        for readers, ranges in deep.items():
            values = {path: [] for path, _, _ in ranges}
            index = 0
            stop = max(end for _, _, end in ranges)
            for txn_id, event in self.events(readers):
                if event is None:
                    continue
                for path, start, end in ranges:
                    if start <= index < end:
                        values[path].append(txn_id)
                index += 1
                if index >= stop:
                    break
            result.update({path: tuple(reversed(ids)) for path, ids in values.items()})
        return result

    def _render_selected(self, path, ids):
        readers, window = self.readers(path), self.window(path)
        events = [event for _, event in self.events(readers, ids=ids, newest=True) if event is not None]
        navigation = self._navigation(path, window)
        text = _render(events, navigation)
        digest = hashlib.sha256(text.encode()).hexdigest()
        self._remember_digest(path, ids, navigation, digest)
        return int.from_bytes(bytes.fromhex(digest)[:6], "big"), text

    def render_many(self, paths):
        return {path: self._render_selected(path, ids) for path, ids in self._selections(paths).items()}

    def _remember_digest(self, path, ids, navigation, digest):
        window = self.window(path)
        latest = (window.released_count - MAIN_ENTRIES + PAGE_ENTRIES - 1) // PAGE_ENTRIES
        if path not in (main_path(self.manifest), page_path(self.manifest, latest)):
            return
        selection = hashlib.sha256(json.dumps((ids, navigation)).encode()).hexdigest()
        digests = (*tuple(item for item in window.digests if item[0] != path), (path, selection, digest))[-2:]
        window = replace(window, digests=digests)
        readers = self.readers(path)
        self.windows[readers] = window
        while len(self.windows) > MAX_READER_WINDOWS:
            self.windows.popitem(last=False)
        if self.cache is not None:
            self.cache.remember_history((self.manifest.collection_id, self.epoch, self.policy.fingerprint, readers), window)

    def digests(self, paths):
        iterator = iter(paths)
        # Inspection can assess an explicit repair backlog without retaining all old page selections or text.
        while batch := tuple(islice(iterator, 64)):
            for path, ids in self._selections(batch).items():
                window = self.window(path)
                navigation = self._navigation(path, window)
                selection = hashlib.sha256(json.dumps((ids, navigation)).encode()).hexdigest()
                digest = next((digest for actual, key, digest in window.digests
                               if actual == path and key == selection), None)
                if digest is None:
                    _, text = self._render_selected(path, ids)
                    digest = hashlib.sha256(text.encode()).hexdigest()
                yield path, digest

    def digest(self, path):
        return next(self.digests((path,)))[1]


def render_page(conn, root, manifest, path, *, cache=None):
    return PageContext(conn, root, manifest, cache=cache).render_many((path,))[path]


def _stated_times(txn):
    """The stated effective times a write's receipt reports for its rows, also one that a correction inherits.

    A write whose every time has basis `written` shows none."""
    receipt = json.loads(txn["receipt_json"])
    blocks = [receipt.get("timeline"), *(receipt.get("rows") or ())]
    return sorted({block["effective_at"] for block in blocks
                   if isinstance(block, dict) and block.get("effective_basis") == timeline.STATED})


def _render(content, navigation):
    lines = ["# Collection history", "", "Generated history. Changes to this page are replaced.", ""]
    for path, label in navigation:
        lines.extend(("[[" + path + "|" + label + "]]", ""))
    for event in content:
        lines.extend((f"## {event['at']} {event['operation']}", "", f"Actor: {event['actor']}", ""))
        if event["why"] is not None:
            lines.extend(("Reason: " + event["why"].replace("\n", " "), ""))
        if event["effective"]:
            lines.extend(("Effective: " + ", ".join(event["effective"]), ""))
        if "removed" in event:
            lines.extend(("Events cut: {}. Descriptions cut: {}.".format(*event["removed"]), ""))
        for target in event["paths"]:
            lines.append("- [[" + target + "]]")
        if event["paths"]:
            lines.append("")
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class QueueSweep:
    key: tuple[str, str]
    through: int
    raw_count: int
    intervals: tuple[tuple[int, int], ...]
    interval_index: int = 0
    next_number: int = 1
    counts: tuple[tuple[tuple, int], ...] = ()
    prepared: tuple[int, bool] | None = None
    excess_domains: bool = False
    unresolved: bool = False

    @property
    def done(self):
        return self.interval_index == len(self.intervals)


def _sweep_key(context):
    digest = hashlib.sha256(json.dumps((context.epoch, context.policy.fingerprint)).encode()).hexdigest()
    return context.manifest.collection_id, digest


def _last_page(count):
    return max(0, (count - MAIN_ENTRIES + PAGE_ENTRIES - 1) // PAGE_ENTRIES)


def _intervals(ranges):
    merged = []
    for start, end in sorted(ranges):
        if start > end:
            continue
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = merged[-1][0], max(end, merged[-1][1])
        else:
            merged.append((start, end))
    return tuple(merged)


def _start_sweep(context):
    cid, cache = context.manifest.collection_id, context.cache
    through = context.conn.execute("SELECT COALESCE(MAX(txn_id),0) FROM txns WHERE collection_id=?", (cid,)).fetchone()[0]
    head = context.window(main_path(context.manifest))
    same = [(key, window) for key, window in cache.history_windows.items()
            if key[:3] == (cid, context.epoch, context.policy.fingerprint)]
    queued = head.queued
    cold = queued is None or not same or any(window.queued is None for _, window in same)
    raw = context.conn.execute("SELECT COUNT(*) FROM txns WHERE collection_id=? AND txn_id>? AND txn_id<=?",
                               (cid, 0 if cold else queued[0], through)).fetchone()[0]
    raw += 0 if cold else queued[2]
    counts, ranges = [(context.readers(main_path(context.manifest)), head.released_count)], []
    if cold:
        ranges.append((1, _last_page(raw)))
    else:
        ranges.append((_last_page(queued[2]) + 1, _last_page(raw)))
        for key, previous in same:
            current = context._window(key[3])
            count = current.released_count
            if key[3] != counts[0][0]:
                counts.append((key[3], count))
            if count != previous.queued[1]:
                older = max(0, previous.queued[1] - MAIN_ENTRIES)
                ranges.append((older // PAGE_ENTRIES + 1, _last_page(count)))
    intervals = _intervals(ranges)
    return QueueSweep(_sweep_key(context), through, raw, intervals,
                      next_number=intervals[0][0] if intervals else 1, counts=tuple(counts),
                      unresolved=any(window.unresolved for window in context.windows.values()))


def _advance_sweep(sweep):
    index, number = sweep.interval_index, sweep.next_number + 1
    if number > sweep.intervals[index][1]:
        index += 1
        number = sweep.intervals[index][0] if index < len(sweep.intervals) else number
    return replace(sweep, interval_index=index, next_number=number, prepared=None)


def queue_pages(writer, manifest, *, stopped, limit):
    """Queue a fixed discovery target, preserving positive intents and negative holes across cutoffs."""
    cache = writer.handle.release_cache
    context = PageContext(writer.connection, writer.root, manifest, cache=cache)
    key = _sweep_key(context)
    sweep = cache.queued_history_sweep()
    if sweep is not None and sweep.key != key:
        if sweep.key[0] != manifest.collection_id:
            return False
        sweep = None
    if sweep is None:
        sweep = _start_sweep(context)
    bounded = PageContext(writer.connection, writer.root, manifest, cache=cache, through=sweep.through)
    prepared = []
    while not sweep.done and len(prepared) < min(limit, 64):
        if stopped():
            break
        number = sweep.next_number
        if sweep.prepared is None:
            path = page_path(manifest, number)
            readers = bounded.readers(path)
            count = next((value for domain, value in sweep.counts if domain == readers), None)
            if count is None:
                window = bounded._window(readers)
                count = window.released_count
                sweep = replace(sweep, unresolved=sweep.unresolved or window.unresolved)
                if len(sweep.counts) < MAX_READER_WINDOWS:
                    sweep = replace(sweep, counts=(*sweep.counts, (readers, count)))
                else:
                    sweep = replace(sweep, excess_domains=True)
            sweep = replace(sweep, prepared=(number, count > MAIN_ENTRIES + (number - 1) * PAGE_ENTRIES))
            if stopped():
                break
        prepared.append((page_path(manifest, number), sweep.prepared[1]))
        sweep = _advance_sweep(sweep)
    if prepared:
        known = dict(writer.connection.execute(
            "SELECT path,state FROM projection_state WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps([path for path, _ in prepared]),)))
        for path, exists in prepared:
            if (exists or path in known) and known.get(path) != "pending":
                writer._pending_basis(path, manifest.collection_id, "history", 0)
    if sweep.done:
        if not sweep.excess_domains:
            for readers, count in sweep.counts:
                cache.stage_history_queue((manifest.collection_id, context.epoch, context.policy.fingerprint, readers),
                                          (sweep.through, count, sweep.raw_count))
        cache.stage_history_sweep(None)
    else:
        cache.stage_history_sweep(sweep)
    return sweep.done
