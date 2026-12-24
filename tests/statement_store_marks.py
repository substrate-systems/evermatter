"""Marks on every place of a collection that holds some words, built as a caller that searched the store would."""

from __future__ import annotations

import json

from evermatter import record_history, vault
from evermatter.collection_store import conversion, legacy_originals, removals, typed_storage
from evermatter.statement_removal.store_marks import (
    ArchivedFile,
    Description,
    HeldText,
    KeptVersion,
    LogText,
    Original,
    PastValue,
    Reason,
    ReceiptText,
    RowValue,
    StoreMark,
)


def in_text(place, text, words):
    """One mark for each time that the words stand in a text, with all of the text around it."""
    at = text.find(words)
    while at >= 0:
        yield StoreMark(place, words, text[:at], text[at + len(words):])
        at = text.find(words, at + len(words))


def leaves(value, path=()):
    if isinstance(value, dict):
        for name, entry in value.items():
            yield from leaves(entry, (*path, name))
    elif isinstance(value, list):
        for number, entry in enumerate(value):
            yield from leaves(entry, (*path, number))
    elif isinstance(value, str):
        yield path, value


def every(writer, cid, words):
    """Every mark on ``words`` in one collection: in the store, in its archive and in the files from before an import."""
    conn, found = writer.connection, []

    def values(make, content):
        for path, text in leaves(content):
            found.extend(in_text(make(path), text, words))

    for row_id, key, newest, version in conn.execute(
            "SELECT i.row_id,i.item_key,i.row_version,v.row_version FROM item_rows i JOIN version_identity v "
            "ON v.row_id=i.row_id WHERE i.collection_id=? ORDER BY 1,4", (cid,)).fetchall():
        content, body = typed_storage.version_values(conn, row_id, version)
        values(lambda path, key=key, version=version, newest=newest: RowValue(key, version, newest, path), content)
        found += in_text(RowValue(key, version, newest), body, words)
    for key, name, transition, value in conn.execute(
            "SELECT i.item_key,p.field_path,t.transition_id,p.value_json FROM timeline_points p JOIN item_rows i ON "
            "i.row_id=p.row_id JOIN txns t ON t.txn_id=p.txn_id WHERE i.collection_id=? AND p.value_json IS NOT NULL",
            (cid,)).fetchall():
        values(lambda path, key=key, transition=transition: PastValue(key, transition, path), {name: json.loads(value)})
    for transition, why, receipt, original in conn.execute(
            "SELECT transition_id,why,receipt_json,legacy_event_json FROM txns WHERE collection_id=? AND operation<>?",
            (cid, removals.OPERATION)).fetchall():
        reason = why if original is None else json.loads(original)["rationale"]
        found += in_text(Reason(transition), reason, words)
        values(lambda path, transition=transition: ReceiptText(transition, path),
               {name: value for name, value in json.loads(receipt).items() if value != reason})
    current, frame = conn.execute("SELECT manifest_version,log_frame_json FROM collections WHERE collection_id=?",
                                  (cid,)).fetchone()
    for version, text in conn.execute("SELECT manifest_version,manifest_text FROM collection_manifests WHERE "
                                      "collection_id=?", (cid,)).fetchall():
        found += in_text(Description(version, current), text, words)
    if frame is not None:
        for part in ("text", "suffix"):
            found += in_text(LogText(part), json.loads(frame).get(part) or "", words)
    for held, candidate, raw, kind in conn.execute(
            "SELECT held_id,candidate_json,held_bytes,kind FROM held_candidates WHERE collection_id=?", (cid,)).fetchall():
        values(lambda path, held=held: HeldText(held, path), json.loads(candidate))
        if kind == "write-refusal":
            found += in_text(HeldText(held, ("why",)), vault.parse_frontmatter(bytes(raw).decode())[0]["why"], words)
        else:
            found += in_text(HeldText(held), bytes(raw).decode(), words)
    for _path, kind, key, _sha in legacy_originals.projections(conn, cid).fetchall():
        identity = key if kind == "item" else "source"
        if (kept := legacy_originals.get(conn, cid, kind, identity)) is not None:
            found += in_text(Original(kind, identity), kept[1].decode(), words)
    for file in sorted((writer.root / record_history.history_root() / cid).glob("*/*.json")):
        entry = json.loads(file.read_bytes())
        values(lambda path, file=file: KeptVersion(file.parent.name, file.stem, path),
               {name: entry[name] for name in ("why", "prior")})
    for listed in sorted(conversion.archive_folder(writer.root, cid, 0).parent.glob("*/manifest.json")):
        for entry in json.loads(listed.read_bytes())["files"]:
            text = (listed.parent / "files" / entry["path"]).read_text("utf-8")
            found += in_text(ArchivedFile(int(listed.parent.name), entry["path"]), text, words)
    return found
