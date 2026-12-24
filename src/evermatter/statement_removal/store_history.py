"""Cut older values of the record store in place, under one removal event, in one transaction.

A trial cut that is undone gives the new check numbers. The event is written while the history is whole, the real
cut follows, and the whole history is checked from its first event before the commit.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .. import structured_collections, vault
from ..collection_store import (
    governance,
    history,
    index_migrations,
    legacy_originals,
    removals,
    timeline_index,
    typed_storage,
)
from ..collection_store.writer import CollectionWriter
from . import store_held, store_text
from .marks import changed_since, path_key, spans
from .report import KEPT_DECLARED, KEPT_PATHS, KEPT_VALUE, named
from .store_marks import (
    Description,
    HeldText,
    Marked,
    Original,
    PastValue,
    Path,
    Reason,
    ReceiptText,
    RowValue,
    of_kind,
)
from .store_text import Group
from .wordings import REMOVED, Wordings


@dataclass
class Done:
    """What one cut did, by kind and the number of each place, and what it had to leave."""

    counts: dict[str, dict[str, int]] = field(default_factory=dict)
    kept: list[tuple[str, str]] = field(default_factory=list)

    def count(self, what: str, place: str) -> None:
        self.counts.setdefault(what, {})[path_key(place)] = 1

    def keep(self, place: str, why: str) -> None:
        if (place, why) not in self.kept:
            self.kept.append((place, why))


class _Undone(Exception):
    """Ends the transaction of a trial."""


def triggers(conn: Any) -> list[tuple[Any, ...]]:
    return sorted(conn.execute("SELECT name,tbl_name,sql FROM sqlite_master WHERE type='trigger'"))


def numbers(conn: Any, cid: str) -> tuple[dict[str, str], dict[str, str]]:
    """The number of what the store holds now of each event and of each description of the collection."""
    events = {txn["event_hash"]: history.removed_event_number(conn, txn)
              for txn in history.transactions(conn, cid) if txn["operation"] != removals.OPERATION}
    descriptions = {f"{version}:{stored}": history.removed_description_number(conn, cid, version)
                    for version, stored in conn.execute(
                        "SELECT manifest_version,manifest_hash FROM collection_manifests WHERE collection_id=?",
                        (cid,)).fetchall()}
    return events, descriptions


def check(writer: CollectionWriter, cid: str, marked: Marked, wordings: Wordings) -> None:
    """Refuse a mark that does not fit what it names, by a cut that is undone."""
    try:
        with writer._mutation():
            _Cut(writer, cid, marked, wordings).apply()
            raise _Undone
    except _Undone:
        pass


def cut(writer: CollectionWriter, cid: str, marked: Marked, wordings: Wordings, *,
        before_commit: Callable[[str, Done], None] = lambda _transition, _done: None) -> Done:
    """Cut every mark on older, retracted, held or imported content. ``before_commit`` gets the removal's transition."""
    conn = writer.connection
    with writer._mutation():
        manifest = writer._collection(cid)[1]
        guards = triggers(conn)
        held = [store_held.read(conn, cid, name) for name in {place.held: None for place, _ in of_kind(marked, HeldText)}]
        writer._preflight_views([row["view_path"] for row in held])
        before = numbers(conn, cid)
        conn.execute("SAVEPOINT removal_trial")
        _Cut(writer, cid, marked, wordings).apply()
        after = numbers(conn, cid)
        conn.execute("ROLLBACK TO removal_trial")
        conn.execute("RELEASE removal_trial")
        # The number of an import covers none of the rows that it wrote, so a removal always names it.
        imports = {digest for digest, in conn.execute(
            f"SELECT event_hash FROM txns WHERE collection_id=? AND {legacy_originals.is_checkpoint('txns')}", (cid,))}
        events, descriptions = ([f"{key}:{new}" for key, new in now.items() if new != then[key] or key in imports]
                                for then, now in zip(before, after, strict=True))
        receipts = writer.record_control_transition(removals.OPERATION, {cid: {
            "counts": {"format": removals.FORMAT},
            "ids": {removals.EVENTS: events, removals.DESCRIPTIONS: descriptions}}}, why=REMOVED)
        real = _Cut(writer, cid, marked, wordings)
        real.apply()
        if triggers(conn) != guards:
            raise RuntimeError("the history triggers differ from those before the cut")
        # From the first event, since a handle that is warm passes over an event that no removal names.
        history.verify(conn, cid, proofs=history.PrefixProofs())
        if real.rows:
            timeline_index.refresh(index_migrations.AccountedWriter(conn, writer._execute), manifest,
                                   lambda: sorted(real.rows))
        writer._history_reselection(cid)
        for path in real.shown:
            writer._execute("UPDATE projection_state SET state='pending' WHERE path=? AND state='current'", (path,))
        for row in held:
            store_held.show_again(writer, manifest, row)
        writer.handle.release_cache.touch(cid)
        before_commit(receipts[-1]["transition_id"], real.done)
    return real.done


def replace_row(conn: Any, table: str, stored: Mapping[str, Any], where: Mapping[str, Any]) -> None:
    """Write new values into one stored row. Every in-place change of a removal goes through here."""
    changed = conn.execute(
        f"UPDATE {table} SET {','.join(f'{name}=?' for name in stored)} "  # noqa: S608 - names of the store's own schema
        f"WHERE {' AND '.join(f'{name}=?' for name in where)}", (*stored.values(), *where.values())).rowcount
    if changed != 1:
        raise RuntimeError("a cut changed another number of rows than one")


class _Cut:
    """One application of every mark. It runs twice, and both times against the same content."""

    def __init__(self, writer: CollectionWriter, cid: str, marked: Marked, wordings: Wordings) -> None:
        self.writer, self.conn, self.cid = writer, writer.connection, cid
        self.marked, self.wordings = marked, wordings
        self.row, self.manifest, self.declared = writer._collection(cid)
        self.done = Done()
        #: The rows whose values changed, and the files that show a changed original.
        self.rows: set[int] = set()
        self.shown: set[str] = set()
        self._lifted: dict[str, list[tuple[str, str]]] = {}

    def apply(self) -> None:
        self._versions()
        for place, marks in of_kind(self.marked, PastValue):
            self._past(place, marks)
        self._events()
        for place, marks in of_kind(self.marked, Description):
            self._description(place, marks)
        self._held()
        for place, marks in of_kind(self.marked, Original):
            self._original(place, marks)
        for taken in self._lifted.values():
            for _name, sql in taken:
                self.conn.execute(sql)
        self._lifted = {}

    def _replace(self, table: str, stored: Mapping[str, Any], where: Mapping[str, Any]) -> None:
        if table not in self._lifted:
            self._lifted[table] = self.conn.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? AND name=?",
                (table, f"{table}_append_only_update")).fetchall()
            for name, _sql in self._lifted[table]:
                self.conn.execute(f'DROP TRIGGER "{name}"')
        replace_row(self.conn, table, stored, where)

    # Rows.

    def _versions(self) -> None:
        versions: dict[tuple[str, int], list[Group]] = {}
        for place, marks in of_kind(self.marked, RowValue):
            versions.setdefault((place.item, place.version), []).append((place.path, marks))
        for (key, version), groups in versions.items():
            self._version(key, version, groups)

    def _item(self, key: str) -> tuple[int, int, bool, str]:
        found = self.conn.execute("SELECT row_id,row_version,retracted_txn IS NOT NULL,encoding FROM item_rows "
                                  "WHERE collection_id=? AND item_key=?", (self.cid, key)).fetchone()
        if found is None:
            raise changed_since()
        return found[0], found[1], bool(found[2]), found[3]

    def _version(self, key: str, version: int, groups: list[Group]) -> None:
        row_id, current, retracted, current_encoding = self._item(key)
        if version == current and not retracted:
            return  # Current content changes by a new version only.
        identity = self.conn.execute("SELECT encoding,payload_generation FROM version_identity "
                                     "WHERE row_id=? AND row_version=?", (row_id, version)).fetchone()
        if identity is None:
            raise changed_since()
        old, old_body = typed_storage.version_values(self.conn, row_id, version)
        values, body = store_text.applied(old, old_body, self._allowed(key, old, old_body, groups), self._is_text)
        if (values, body) == (old, old_body):
            return
        where = {"row_id": row_id, "row_version": version}
        written = typed_storage.canonical_json(values)
        if identity[0] == typed_storage.JSON_V1:
            self._replace("item_versions", {"values_json": written, "body": body}, where)
        else:
            layout = typed_storage.version_layout(self.conn, self.cid, identity[1])
            cells = typed_storage.encode_row(layout, values, connection=self.conn)
            self._replace(layout.version_table,
                          {"body": body, **dict(zip((*layout.value_columns, "r"), cells, strict=True))}, where)
        if retracted and version == current:
            self._replace("item_rows", {
                "body": body, "governance_json": self._metadata(row_id, values),
                **({"values_json": written} if current_encoding == typed_storage.JSON_V1 else {})}, {"row_id": row_id})
            self.done.count("retracted rows cut", key)
        self.rows.add(row_id)
        self.done.count("row versions cut", f"{key}:{version}")

    def _row_name(self, key: str) -> str:
        return f"collection {self.cid} row {named(key, self.wordings)}"

    def _is_text(self, path: Path) -> bool:
        return store_text.holds_text(self.manifest.schema.fields, path)

    def _allowed(self, key: str, values: Any, body: str, groups: list[Group]) -> list[Group]:
        """The marks without those on a value that the collection does not let a row be without."""
        texts = [group for group in groups if not group[0] or self._is_text(group[0])]
        empty = [group for group in groups if group not in texts]
        checked, allowed = bool(empty) and self._valid(key, values), []
        for group in empty:
            left, _ = store_text.applied(values, body, [*allowed, group], self._is_text)
            if store_text.may_be_empty(self.manifest.schema, group[0]) and (not checked or self._valid(key, left)):
                allowed.append(group)
            else:
                self.done.keep(self._row_name(key), KEPT_VALUE)
        return [*texts, *allowed]

    def _valid(self, key: str, values: Any) -> bool:
        try:
            self.writer._validate(self.manifest, self.declared, key, values, operation="revise", validate_graph=False)
        except (structured_collections.CollectionError, ValueError):
            return False
        return True

    def _metadata(self, row_id: int, values: Any) -> str:
        """The row's own tags and classes can name what was cut. Where they cannot be read, the old ones stay."""
        held, = self.conn.execute("SELECT governance_json FROM item_rows WHERE row_id=?", (row_id,)).fetchone()
        inherited, = self.conn.execute("SELECT governance_json FROM collection_manifests WHERE collection_id=? "
                                       "AND manifest_version=?", (self.cid, self.row["manifest_version"])).fetchone()
        try:
            return governance.row_metadata(self.manifest.schema, values, inherited)
        except (structured_collections.CollectionError, ValueError):
            return held

    def _past(self, place: PastValue, marks: Any) -> None:
        row_id = self._item(place.item)[0]
        name = place.path[0]
        found = self.conn.execute(
            "SELECT p.txn_id,p.value_json FROM timeline_points p JOIN txns t ON t.txn_id=p.txn_id "
            "WHERE p.row_id=? AND p.field_path=? AND t.transition_id=? AND p.value_json IS NOT NULL",
            (row_id, name, place.transition)).fetchone()
        if found is None:
            raise changed_since()
        values, _ = store_text.applied({name: json.loads(found[1])}, None, [(place.path, marks)], self._is_text)
        if not self._is_text(place.path) and not store_text.may_be_empty(self.manifest.schema, place.path):
            self.done.keep(self._row_name(place.item), KEPT_VALUE)
            return
        self._replace("timeline_points",
                      {"value_json": typed_storage.canonical_json(values[name]) if name in values else None},
                      {"row_id": row_id, "field_path": name, "txn_id": found[0]})
        self.rows.add(row_id)
        self.done.count("earlier values cut", f"{place.item}:{place.transition}")

    # Events and descriptions.

    def _event(self, transition: str) -> dict[str, Any]:
        found = next(history._rows(self.conn.execute(
            "SELECT * FROM txns WHERE collection_id=? AND transition_id=?", (self.cid, transition))), None)
        if found is None or found["operation"] == removals.OPERATION:
            raise changed_since()
        return found

    def _events(self) -> None:
        for place, marks in of_kind(self.marked, ReceiptText):
            event = self._event(place.transition)
            receipt, _ = store_text.applied(json.loads(event["receipt_json"]), None, [(place.path, marks)], lambda _: True)
            if place.path[0] == "affected_paths":
                self.done.keep(f"collection {self.cid} event {place.transition}", KEPT_PATHS)
                continue
            self._replace("txns", {"receipt_json": typed_storage.canonical_json(receipt)}, {"txn_id": event["txn_id"]})
            self.done.count("receipts cut", place.transition)
        for place, marks in of_kind(self.marked, Reason):
            event = self._event(place.transition)
            original = None if event["legacy_event_json"] is None else json.loads(event["legacy_event_json"])
            reason = event["why"] if original is None else original["rationale"]
            spans(reason, marks)
            receipt = _without_reason(json.loads(event["receipt_json"]), reason)
            changed = {"receipt_json": typed_storage.canonical_json(receipt),
                       "why": REMOVED if event["why"] == reason else event["why"]}
            if original is not None:
                changed["legacy_event_json"] = json.dumps(_without_reason(original, reason), ensure_ascii=False,
                                                          separators=(",", ":"))
            self._replace("txns", changed, {"txn_id": event["txn_id"]})
            self.done.count("reasons cut", place.transition)

    def _description(self, place: Description, marks: Any) -> None:
        found = self.conn.execute("SELECT manifest_text,schema_json,governance_json FROM collection_manifests "
                                  "WHERE collection_id=? AND manifest_version=?", (self.cid, place.version)).fetchone()
        if found is None:
            raise changed_since()
        if place.version == self.row["manifest_version"]:
            return
        accepted, refused = store_text.fitting(
            marks, lambda chosen: store_text.cut_description(found[0], chosen) is not None)
        if refused:
            self.done.keep(f"collection {self.cid} description {place.version}", KEPT_DECLARED)
        if not accepted:
            return
        text = store_text.cut_description(found[0], accepted)
        data = vault.parse_frontmatter(text, strict=True)[0]
        self._replace("collection_manifests", {
            "manifest_text": text, "schema_json": typed_storage.canonical_json(data["item_schema"]),
            "governance_json": governance.manifest_metadata(text),
        }, {"collection_id": self.cid, "manifest_version": place.version})
        self.done.count("descriptions cut", str(place.version))

    # What stands beside the history.

    def _held(self) -> None:
        entries: dict[str, list[Group]] = {}
        for place, marks in of_kind(self.marked, HeldText):
            entries.setdefault(place.held, []).append((place.path, marks))
        for held, groups in entries.items():
            row = store_held.read(self.conn, self.cid, held)
            self._replace("held_candidates", store_held.without(self.writer, self.manifest, row, groups, self.wordings),
                          {"held_id": held})
            self.done.count("held entries cut", held)

    def _original(self, place: Original, marks: Any) -> None:
        kept = legacy_originals.get(self.conn, self.cid, place.kind, place.identity)
        if kept is None:
            raise changed_since()
        left = store_text.cut_document(store_text.readable(kept[1]), marks).encode()
        legacy_originals.replace(self.conn, self.cid, place.kind, place.identity, left)
        self.shown.update(path for path, kind, key, _sha in legacy_originals.projections(self.conn, self.cid)
                          if kind == place.kind and place.identity == (key if kind == "item" else "source"))
        self.done.count("imported originals cut", f"{place.kind}:{place.identity}")


def _without_reason(value: Any, reason: str) -> Any:
    if isinstance(value, dict):
        return {name: _without_reason(item, reason) for name, item in value.items()}
    if isinstance(value, list):
        return [_without_reason(item, reason) for item in value]
    return REMOVED if value == reason else value
