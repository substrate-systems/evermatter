"""Draw saves for a run on a copy of a real store: invented texts, on the pages and collections that a seed picks there.

The case file that this makes names real pages and quotes a line of some, so it is as private as the copy itself.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import uuid
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from read_conformance.fixtures import FOLDERS, ROOT

from evermatter import (
    homes,
    note_types,
    page_fields,
    relation_registry,
    relationship_roles,
    source_formats,
    source_taxonomy,
    topic_carriers,
    vocabulary_topics,
)
from evermatter import semantic_language_registry as language
from evermatter.stored_rows import reader
from evermatter.vocabulary import registry, registry_specs

from .cases import ANY, READ, CaseError

_ALONE = "An invented text for a comparison stands alone."
_WHY = "An invented reason for a comparison."
_RECORDS, _PLANNING = "records", "planning"
_ENTITY_TYPES = "entity-types"
_RELATIONS = "relations"
_REGISTRIES = (_ENTITY_TYPES, "source-kinds", "domains")  # those whose saves the core makes and a comparison can use
#: Invented words of a relation: what it does, and how a sentence says that.
_DOINGS = {"planes": "Makes the face flat of", "splices": "Joins two ends of", "prunes": "Cuts the twigs of", "sieves": "Parts the fine from",
           "binds": "Holds the leaves of", "tars": "Keeps the water out of", "shades": "Keeps the sun off", "whets": "Makes the edge sharp of"}
_WAYS = ("slowly", "twice", "by hand", "at noon", "in spring", "from below", "with care")
_NOTE_TYPES = "note-types"
#: The shipped types that a drawn type stands below, and the words of an invented text, some of which YAML quotes.
_PARENTS = ("insight", "failure", "pattern", "experiment", "production-log", "research-note", "procedure")
_WORDS = ("rope", "ladder", "kiln", "on", "1e3", "2026-03-06", "# mark", "key: value", "Wände", "it's", "- step", "\"edge\"", "no")
_VALUES, _STATUSES = "planning-values", "statuses"
#: What a new Planning value of each field needs to say, and each lifecycle class that a new status can have.
_ATTRIBUTES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("status", {"class": "open", "awaits": True}), ("kind", {"parents": ["work-item", "initiative"]}), ("horizon", {}),
    ("commitment", {"agreed": True}), ("status", {"class": "done"}), ("priority", {}), ("health", {}),
    ("status", {"class": "dropped"}), ("commitment", {"agreed": False}), ("kind", {"parents": ["outcome"]}),
)
_CLASSES = ("live", "retired", "pending", "superseded", "abandoned")
#: The registries without shipped entries, whose saves a method of their own draws.
_PLACED = (homes.SPEC, topic_carriers.SPEC, vocabulary_topics.SPEC)
Steps = list[dict[str, Any]]
#: The areas in which a caller's own page has no place, and the pages that all saves share.
_CLOSED, _SHARED, _LOG = ("Sources", "Evidence", "Entities"), ("index.md", "log.md"), "log.md"


def _step(tool: str, arguments: dict[str, Any], expect: str = ANY) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments, "expect": expect}


def _reply(step: int, *path: str | int) -> dict[str, Any]:
    """This field of an earlier step's reply, as `cases.saves` reads it."""
    return {"$reply": [step, *path]}


def _own_relations(overlay: bytes) -> list[str]:
    """The active relations of a vault that a save may touch: the engine leaves one with endpoints to Python."""
    try:
        rows = (yaml.safe_load(overlay) or {}).get("extensions") or {}
        return sorted(key for key, row in rows.items() if row.get("status", "active") == "active" and not row.get("endpoints"))
    except (yaml.YAMLError, AttributeError, TypeError):
        return []  # Python answers what it thinks of such an overlay


class _Draw:
    """One store's pages and collections, and the saves on them."""

    def __init__(self, store: Path, seed: int) -> None:
        self._store = store
        self._begin(seed)
        self._collections: dict[str, list[tuple[str, dict[str, Any], bool]]] = {_RECORDS: [], _PLANNING: []}
        with closing(reader(store)) as conn:
            self._pages = [path for (path,) in conn.execute(
                "SELECT path FROM identities WHERE status = 'valid' AND ('/' || path LIKE '%/Notes/%' "
                # A vault at its own root has no folder around the folders of its notes.
                "OR path LIKE ? || '/%' OR path LIKE ? || '/%') ORDER BY path",
                (FOLDERS[ROOT].insights, FOLDERS[ROOT].patterns))]
            for kind, name, schema, filled in conn.execute(
                "SELECT c.type_name, c.collection_id, m.schema_json, EXISTS (SELECT 1 FROM item_rows r "
                "WHERE r.collection_id = c.collection_id AND r.retracted_txn IS NULL) "
                "FROM collections c JOIN collection_manifests m USING (collection_id, manifest_version) ORDER BY c.collection_id"
            ):
                self._collections[kind].append((name, json.loads(schema), bool(filled)))
            overlay = conn.execute(
                "SELECT body FROM store_pages WHERE '/' || path LIKE '%/\\_Schema/relation-registry.yaml' ESCAPE '\\' ORDER BY path").fetchone()
            #: The pages that a row may cite, and those of them whose custody Python keeps, whose saves the core hands back.
            #: An index page stands in where the store has no other one.
            cited = conn.execute(
                "SELECT p.path, EXISTS (SELECT 1 FROM store_pages c WHERE i.exomem_id != '' AND c.path LIKE '%/' || i.exomem_id || '.json') "
                "FROM store_pages p LEFT JOIN identities i USING (path) "
                "WHERE '/' || p.path LIKE '%/Sources/%.md' ORDER BY p.path").fetchall()
            cited = [one for one in cited if PurePosixPath(one[0]).name != "index.md"] or cited
            self._cited = [path for path, _ in cited]
            self._free = [path for path, is_kept in cited if not is_kept] or self._cited
            words = f"_Schema/{language.CATEGORY_SPEC.stem}.yaml"
            row = conn.execute("SELECT body FROM store_pages WHERE '/' || path LIKE '%/' || ?", (words,)).fetchone()
            #: The entries of the vault itself in each registry of the semantic language, and those that a drawn case adds.
            self._words = {
                name: [key for key, entry in registry.effective_entries(spec, row and bytes(row[0]).decode("utf-8")).items()
                       if entry.origin == "vault" and entry.status == "active"]
                for name, spec in registry_specs().items() if spec.stem == language.CATEGORY_SPEC.stem}
            self._word_saves = 0
            #: The folders that hold the folders of the record collections.
            self._shelves = [PurePosixPath(path).parent.parent.as_posix() for (path,) in conn.execute(
                "SELECT manifest_path FROM collections WHERE type_name = ? ORDER BY collection_id", (_RECORDS,))]
            typed = conn.execute(
                "SELECT path, json_extract(frontmatter_json, '$.type') FROM store_pages WHERE path LIKE '%.md' ORDER BY path").fetchall()
            held = conn.execute(f"SELECT body FROM store_pages WHERE '/' || path LIKE '%/_Schema/{_NOTE_TYPES}.yaml'").fetchone()
        #: The hash that a first save of a relation expects, and the active relations of the vault, with those drawn so far.
        self._relations_hash = hashlib.sha256(overlay[0]).hexdigest() if overlay else "none"
        self._own = _own_relations(overlay[0]) if overlay else []
        known, notes = note_types.Basis(None), {*self._pages}
        compiled = known.keys(lambda one: note_types.writable(one) and not one.profile)
        #: Where a note of a type stands, and the folders of a page without one.
        self._typed = sorted({(self._folder(path), kind) for path, kind in typed if path in notes and kind in compiled})
        shared = {self._folder(path) for path, _ in typed if PurePosixPath(path).name == _LOG}
        self._untyped = sorted({self._folder(path) for path, kind in typed if kind is None and path not in notes
                                and self._is_open(path)} - shared)
        self._type_spec = registry_specs()[_NOTE_TYPES]
        self._held_types = registry._build(self._type_spec, bytes(held[0]).decode("utf-8") if held else None)  # noqa: SLF001
        #: The types that a change may take: those that the vault added and nobody retired, then those of earlier cases.
        self._types = [entry.key for entry in self._held_types.active if entry.origin == "vault"]
        if not self._pages or not all(self._collections.values()):
            raise CaseError("the copy has no note, no record collection or no plan collection to save in")
        self._topics = sorted(entry.key for entry in registry.effective_entries(source_taxonomy.DOMAIN_SPEC, None).values()
                              if entry.status == "active")
        texts = {spec.name: self._text(f"_Schema/{spec.stem}.yaml") for spec in _PLACED}
        self._hashes = {name: registry.NO_OVERLAY_HASH if text is None else registry.content_hash(text)
                        for name, text in texts.items()}
        #: The active entries of the vault's own, and later those that a case drew, each with its attributes.
        self._placed = {name: {key: row.get("attributes") or {} for key, row in self._rows(text, "entries").items()
                            if row.get("status", "active") == "active"} for name, text in texts.items()}
        carried = {row.get("match") for row in self._rows(texts[topic_carriers.SPEC.name], "entries").values()}
        tied = {((row.get("attributes") or {}).get("registry"), (row.get("attributes") or {}).get("key"))
                for row in self._rows(texts[vocabulary_topics.SPEC.name], "entries").values()}
        #: What a carrier or a tie can name once: a project without topics, and a shipped entry.
        self._projects = [key for key, row in sorted(self._rows(self._text("_Schema/project-keys.yaml"), "projects").items())
                          if key not in carried and not row.get("domain")]
        self._tieable = [(spec.name, key) for spec in registry_specs().values() if spec not in _PLACED
                         for key, entry in registry.effective_entries(spec, None).items()
                         if entry.status == "active" and (spec.name, key) not in tied]
        self._chance.shuffle(self._projects)
        self._chance.shuffle(self._tieable)

        #: The entry of a registry that the last case of its kind made.
        self._made: dict[str, tuple[str, dict[str, Any]]] = {}

    def _turn(self, kind: str) -> int:
        """The number of this case among those of its kind. The numbers of a round's cases can share a divisor with it."""
        self._turns[kind] += 1
        return self._turns[kind] - 1

    @staticmethod
    def _folder(path: str) -> str:
        return str(PurePosixPath(path).parent)

    @staticmethod
    def _is_open(path: str) -> bool:
        folders = PurePosixPath(path).parts[:-1]
        return bool(folders) and PurePosixPath(path).name not in _SHARED and not any(part.startswith((".", "_")) or part in _CLOSED for part in folders)

    def _text(self, name: str) -> str | None:
        """The text of the page that ends in this path, if the store has one."""
        with closing(reader(self._store)) as conn:
            row = conn.execute("SELECT body FROM store_pages WHERE substr('/' || path, -length(?1)) = ?1", (f"/{name}",)).fetchone()
        return bytes(row[0]).decode("utf-8") if row else None

    @staticmethod
    def _rows(text: str | None, section: str) -> dict[str, dict[str, Any]]:
        rows = (yaml.safe_load(text or "") or {}).get(section) or {}
        return {str(key): row for key, row in rows.items() if isinstance(row, dict)}

    def _begin(self, seed: int) -> None:
        """What hangs on the seed alone, whatever the store holds."""
        self._chance = random.Random(seed)
        #: How many cases of a kind are drawn.
        self._turns: Counter[str] = Counter()
        #: The fields of a page that no case has retired yet, and the entries of the vault's own that the cases have made:
        #: their formats and roles.
        self._fields = [entry.key for entry in registry.pack_entries(page_fields.PACK)]
        random.Random(seed).shuffle(self._fields)
        self._gone: list[str] = []
        self._formats: list[str] = []
        self._roles: list[str] = []

    def _page(self) -> str:
        return self._chance.choice(self._pages)

    def _link(self) -> str:
        return f"[[{PurePosixPath(self._page()).stem}]]"

    def observation(self, number: int) -> Steps:
        text = f"An invented remark number {number}, which only compares a save"
        note = self._page()
        plain = {"note": note, "category": "finding", "unlinked_reason": _ALONE}
        if number % 4 == 1:
            return [_step("add_observation", {"note": note, "category": "decision", "text": f"{text}, beside {self._link()}"})]
        if number % 4 == 3:  # a second save finds the page as the first one left it
            return [_step("add_observation", {**plain, "text": text}), _step("add_observation", {**plain, "text": f"{text} once more"})]
        return [_step("add_observation", {**plain, "text": text})]

    def _value(self, field: dict[str, Any], number: int) -> Any:
        if choices := field.get("enum"):
            return self._chance.choice(choices)
        day = f"2026-11-{1 + number % 28:02d}"
        made: dict[str, Callable[[], Any]] = {
            "string": lambda: f"Invented entry {number}", "date": lambda: day, "datetime": lambda: f"{day}T10:00:00Z",
            "integer": lambda: number, "number": lambda: number + 0.5, "boolean": lambda: number % 2 == 0,
            "link": self._link, "object": dict, "array": lambda: [self._value(field["items"], number)] if "items" in field else [],
        }
        if field["type"] not in made:
            raise CaseError(f"no value is drawn for a field of the type {field['type']}")
        return made[field["type"]]()

    def _row(self, number: int) -> tuple[str, dict[str, Any], dict[str, Any]]:
        """A collection, a new row for it, and a change of that row in a field that is no part of its key."""
        name, schema, _ = self._chance.choice(self._collections[_RECORDS])
        key, fields = set(schema.get("natural_key") or ()), schema["fields"]
        row = {field: self._value(of, number) for field, of in fields.items() if field in key or of.get("required")}
        free = [field for field in fields if field not in key]
        chosen = self._chance.choice(free or [*fields])
        return name, row, {chosen: self._value(fields[chosen], number + 1)}

    def record(self, number: int) -> Steps:
        name, row, _ = self._row(number)
        return [_step("add_record", {"collection": name, "item": row, "why": _WHY})]

    def record_change(self, number: int) -> Steps:
        if number % 2:  # a row that stood there before the run
            name, schema, _ = self._chance.choice([one for one in self._collections[_RECORDS] if one[2]] or self._collections[_RECORDS])
            key = set(schema.get("natural_key") or ())
            free = [field for field in schema["fields"] if field not in key] or [*schema["fields"]]
            chosen = self._chance.choice(free)
            return [
                _step("query_records", {"collection": name, "limit": 1}, READ),
                _step("edit_record", {"collection": name, "record": _reply(0, "rows", 0, "id"),
                                      "changes": {chosen: self._value(schema["fields"][chosen], number)}, "why": _WHY}),
            ]
        name, row, changes = self._row(number)
        return [
            _step("add_record", {"collection": name, "item": row, "why": _WHY}),
            _step("edit_record", {"collection": name, "record": _reply(0, "id"), "changes": changes, "why": _WHY}),
        ]

    def record_withdrawn(self, number: int) -> Steps:
        name, row, _ = self._row(number)
        return [
            _step("add_record", {"collection": name, "item": row, "why": _WHY}),
            _step("manage_memory", {"operation": "records.retract", "arguments": {
                "collection": name, "item_id": _reply(0, "id"), "why": _WHY}}),
        ]

    def refused_row(self, number: int) -> Steps:
        """A new row that is refused, for a field that no collection has, and what Python kept of it thrown away."""
        name, row, _ = self._row(number)
        return [
            _step("add_record", {"collection": name, "item": {**row, f"invented_{number}": number}, "why": _WHY}),
            _step("manage_memory", {"operation": "records.discard", "arguments": {
                "collection": name, "held": _reply(0, "error", "retry", "arguments", "held"), "why": _WHY}}),
        ]

    def rows_saved_together(self, number: int) -> Steps:
        """A call of 1 to 12 rows from one page, or from one for each. In every third case one of them replaces a row that
        was there before, and in every fifth one the pages may be those whose custody Python keeps.

        The reply names no row that could prove the save, so the step claims none, and the stores show what it did."""
        if not self._cited:
            raise CaseError("the copy has no page of Sources that a row could cite")
        pages = self._cited if number % 5 == 4 else self._free
        replaces = number % 3 == 0
        those = [one for one in self._collections[_RECORDS] if not replaces or one[1].get("natural_key")] or self._collections[_RECORDS]
        name, schema, filled = self._chance.choice([one for one in those if one[2]] or those if replaces else those)
        key, fields = [*(schema.get("natural_key") or ())], schema["fields"]
        # A row that lacks a part of its natural key gets a random one.
        loose = {field for field in key if not fields[field].get("required")}

        def row(at: int) -> dict[str, Any]:
            drawn = self._chance.random
            return {field: self._value(of, number * 100 + at) for field, of in fields.items() if of.get("required")
                    or (drawn() < 0.5 if field in loose else field in key or drawn() < 0.3)}

        items = [row(at) for at in range(self._chance.randint(1, 12))]
        before, container = _step("query_records", {"collection": name, "limit": 1}, READ), _reply(0, "snapshot")
        if replaces:
            old: dict[str, Any] = {field: _reply(0, "rows", 0, field) for field in key}
            if not filled:
                first = {**row(99), **{field: self._value(fields[field], number * 100 + 99) for field in key}}
                before, container = _step("add_record", {"collection": name, "item": first, "why": _WHY}), _reply(0, "after_container_hash")
                old = {field: first[field] for field in key}
            items[self._chance.randrange(len(items))].update(old)
        page = self._chance.choice(pages)
        rows: list[dict[str, Any]] = [{"item": item} for item in items]
        if number % 2:
            for each in rows:
                each["source"] = self._chance.choice(pages)
        elif number % 4 == 0:
            rows[-1]["body"] = f"An invented remark number {number}, which only compares a save.\n"
        return [before, _step("manage_memory", {"operation": "records.bulk_upsert", "arguments": {
            "collection": name, "why": _WHY, "rows": rows, "expected_container_hash": container, "on_reject": "skip",
            **({} if number % 2 else {"source": page})}}, READ)]

    def new_collection(self, number: int) -> Steps:
        """A collection. The reply to a creation names no row that could prove it, so the save is no claim (`cases_links`)."""
        title = f"Invented ropes {number}"
        more = "dated: {starts: spliced}\n" if number % 2 else ""
        manifest = (f"---\ntype: collection\nexomem_id: {uuid.UUID(int=self._chance.getrandbits(128), version=4)}\ntitle: {title}\n"
                    "semantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: active\nview_mode: summary\n"
                    f"storage: {{strategy: sqlite, source: Items, format_version: 1}}\n{more}item_schema:\n  natural_key: [rope]\n"
                    "  fields:\n    rope: {type: string, required: true}\n    spliced: {type: date}\n    metres: {type: number}\n---\n")
        return [_step("manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": f"{self._chance.choice(self._shelves)}/{title}/_collection.md", "manifest_text": manifest,
            "why": _WHY}}, READ)]  # as in `cases_totals`: a new collection stores no row and no page that could prove the save

    def vocabulary(self, number: int) -> Steps:
        """An entry of a registry that the vault may have changed before, so the save goes on from what stands there.

        The scorer proves a save by a page or a record that the reply names, and this reply names neither. So the save is no
        claim, as in `cases_schema`. A refusal still fails the run.
        """
        subject = _REGISTRIES[self._turn("vocabulary") % len(_REGISTRIES)]
        row: dict[str, Any] = {"label": f"Invented thing {number}", "aliases": [f"invented item {number}"]}
        if subject == _ENTITY_TYPES:
            row |= {"guidance": "An invented thing of a comparison.", "attributes": {"folder": f"Inventions{number}"}}
        return [
            _step("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": subject}}, READ),
            _step("manage_memory", {"operation": "schema.save", "arguments": {
                "subject": subject, "proposal": {"upsert": {f"invented-{number}": row}}, "expected_hash": _reply(0, "content_hash"),
                "why": _WHY}}, READ),
        ]

    def _relation(self, number: int) -> tuple[str, dict[str, Any]]:
        """A new relation below a shipped one, which has none of the parts that the engine leaves to Python."""
        doing = self._chance.choice([*_DOINGS])
        way = self._chance.choice(_WAYS)
        shipped = relation_registry.core_registry().core
        parent = self._chance.choice(sorted(shipped))
        attributes: dict[str, Any] = {"direction": shipped[parent].direction}
        if number % 2:
            attributes["origins"] = ["semantic_relation", "markdown_relation"]
        if number % 4 == 1:
            attributes["behaviours"] = [self._chance.choice(sorted(
                relation_registry.RELATION_BEHAVIOURS - {relation_registry.NOT_INHERITED_BEHAVIOUR}))]
        if number % 5 == 0 and self._own:
            attributes["inverse"] = self._chance.choice(self._own)
        if number % 7 == 0:
            attributes["scope"] = {"page_types": ["insight", "pattern"]}
        row = {"parent": parent, "description": f"{_DOINGS[doing]} {way}, as invented thing {number} does",
               "aliases": [f"{doing} {way} {number}"], "attributes": attributes}
        if number % 8 == 4:
            row |= {"label": f"{doing} {number}", "aliases": [*row["aliases"], f"{doing} {number}"]}
        return f"invented.{doing}_{number}", row

    def _relation_changed(self, number: int) -> dict[str, Any]:
        """A change of a relation that is there: another name for it, a label, or its end."""
        key = self._chance.choice(self._own)
        name = f"{self._chance.choice([*_DOINGS])} {self._chance.choice(_WAYS)} again {number}"
        if number % 4 == 0:
            self._own.remove(key)
            return {"deprecate": {key: relation_registry.core_registry().generic_key}}
        return {"alias": {key: [name]}, **({"upsert": {key: {"label": name}}} if number % 4 == 2 else {})}

    def relation_saved(self, number: int) -> Steps:
        """A type of relation, new in two cases of three. It is proposed, and then saved with the hash that the reply names.
        Only the full reply of a save names what it stored, which proves it (`stored_rows.unproved`)."""
        def saved(proposal: dict[str, Any], after: Any) -> dict[str, Any]:
            return _step("manage_memory", {"operation": "schema.save", "detail": "full", "arguments": {
                "subject": _RELATIONS, "proposal": proposal, "expected_hash": after, "why": _WHY}})

        first: dict[str, Any] | None = None
        after = _reply(0, "expected_hash")
        if number % 3 == 0:
            if not self._own:  # nothing is there to propose a change of, so the first step makes it
                key, row = self._relation(number)
                first = saved({"upsert": {key: row}}, self._relations_hash)
                after = _reply(0, "diagnostics", "leaf_result", "saved", "content_hash")
                self._own.append(key)
            proposal = self._relation_changed(number)
        else:
            key, row = self._relation(number)
            proposal = {"upsert": {key: row}}
            self._own.append(key)
        asked = _step("inspect_memory", {"operation": "schema.preview", "arguments": {"subject": _RELATIONS, "proposal": proposal}}, READ)
        return [first or asked, saved(proposal, after)]

    def semantic_language_saved(self, number: int) -> Steps:
        """A word of the semantic language. Each third case changes one of the vault's own, or one that a case before made.

        Python shows a new kind to its owner before it saves one, so the engine leaves that save, one in seven, to Python."""
        self._word_saves += 1
        given = [name for name, keys in self._words.items() if keys]
        text = {"description": f"An invented word number {number}, which only compares a save."}
        if self._word_saves % 3 == 0 and given:
            subject = self._chance.choice(given)
            key = self._chance.choice(self._words[subject])
            by_alias = "aliases" in registry_specs()[subject].fields and self._chance.random() < 0.5
            proposal = {"alias": {key: [f"invented saying {number}"]}} if by_alias else {"upsert": {key: text}}
        else:
            subject = [*self._words][(self._word_saves + self._word_saves // 3) % len(self._words)]
            key = f"invented_{number}"
            proposal = {"upsert": {key: text | self._word(subject, number)}}
            if subject != language.KIND_SPEC.name:
                self._words[subject].append(key)
        return [
            _step("inspect_memory", {"operation": "schema.preview", "arguments": {"subject": subject, "proposal": proposal}}, READ),
            # The reply of a registry names no page or row that could prove the save. As a read, a refusal still fails the run.
            _step("manage_memory", {"operation": "schema.save", "arguments": {
                "subject": subject, "proposal": proposal, "expected_hash": _reply(0, "expected_hash"), "why": _WHY}}, READ),
        ]

    def _word(self, subject: str, number: int) -> dict[str, Any]:
        """What a new entry of the registry has beside its description."""
        takes, shipped = registry_specs()[subject].attributes, language.core_registry()
        attributes: dict[str, Any] = {}
        if "labels" in takes:
            attributes["labels"] = {"en": f"Invented word {number}", "de": f"Erfundenes Wort {number}"}
        if "members" in takes:
            attributes["members"] = {"kinds": self._chance.sample(sorted(shipped.core_kinds), 2)}
        if "traits" in takes and self._chance.random() < 0.5:
            known = {trait for category in shipped.core_categories.values() for trait in category.traits}
            attributes["traits"] = [self._chance.choice(sorted(known))]
        return {"attributes": attributes, **({"aliases": [f"invented term {number}"]} if "aliases" in registry_specs()[subject].fields else {})}

    def _invented(self, count: int) -> str:
        return " ".join(self._chance.choices(_WORDS, k=count))

    def note_type_saved(self, number: int) -> Steps:
        """A new type of notes, or with every third number a change of one that the vault or an earlier case has.

        A case before this one leaves its type in the vault. Only while there is none, the first step makes one, on the
        overlay that the vault had at the start."""
        def asked(operation: str, key: str, row: dict[str, Any], **more: Any) -> dict[str, Any]:
            tool = "inspect_memory" if operation == "preview" else "manage_memory"
            # The reply of a registry names no row or page as the proof of a save, so it is `READ` as in `cases_schema`.
            return _step(tool, {"operation": f"schema.{operation}", "arguments": {
                "subject": _NOTE_TYPES, "proposal": {"upsert": {key: row}}, **more}}, READ)

        parent = self._chance.choice((None, *_PARENTS))
        name = f"Invented {self._chance.choice(('sheets', 'studies', 'logs'))} {number}"
        attributes: dict[str, Any] = {
            **({"role": "compiled"} if parent is None else {}), "folder": self._chance.choice((name, f"Notes/{name}")),
            **({"sources": self._chance.choice(("optional", "required"))} if self._chance.random() < 0.5 else {}),
            **({"time_bounded": self._chance.random() < 0.5} if self._chance.random() < 0.5 else {}),
        }
        new = {"label": f"{self._invented(2)} {number}", "description": self._invented(self._chance.randint(1, 30)),
               "attributes": attributes, **({"parent": parent} if parent else {})}
        key = f"invented-type-{number}"
        field = self._chance.choice(("label", "description", "guidance"))
        change = {field: f"{self._invented(self._chance.randint(1, 30))} {number}"}
        if number % 3 == 0 and not self._types:
            self._types.append(key)
            # The reply of a save names no hash on a copy, so this is the one of the text that Python then writes.
            made = registry.apply_delta(self._type_spec, self._held_types, {"upsert": {key: new}})[0]
            after = registry.content_hash(self._type_spec.adapter.render(made))
            return [asked("save", key, new, expected_hash=self._held_types.content_hash, why=_WHY),
                    asked("save", key, change, expected_hash=after, why=_WHY)]
        if number % 3 == 0:
            key, row = self._chance.choice(self._types), change
        else:
            self._types.append(key)
            row = new
        return [asked("preview", key, row), asked("save", key, row, expected_hash=_reply(0, "expected_hash"), why=_WHY)]

    def _own_entries(self, subject: str) -> list[str]:
        """The active entries that the store has of its own in this registry."""
        with closing(reader(self._store)) as conn:
            row = conn.execute("SELECT body FROM store_pages WHERE '/' || path LIKE ? ORDER BY length(path), path LIMIT 1",
                               (f"%/_Schema/{subject}.yaml",)).fetchone()
        try:
            document = yaml.safe_load(bytes(row[0]).decode("utf-8")) if row else None
        except (yaml.YAMLError, UnicodeDecodeError):
            return []
        entries = document.get("entries") if isinstance(document, dict) else None
        if not isinstance(entries, dict):
            return []
        return sorted(key for key, row in entries.items()
                      if isinstance(key, str) and isinstance(row, dict) and row.get("status", "active") == "active")

    def _entry_saved(self, subject: str, number: int, turn: int, key: str, row: dict[str, Any]) -> Steps:
        """A proposal and the save of it. Each third case changes an entry that stands there before it.

        A store without an entry of its own has the one that the case before made. The whole row then goes with the change,
        so that the case also stands alone.
        """
        if turn % 3 == 2:
            again = {"label": f"Invented word {number}", "description": f"An invented word number {number}."}
            if own := self._own_entries(subject):
                key, row = self._chance.choice(own), again
            else:
                key, row = self._made.get(subject, (key, row))
                row = {**row, **again}
        else:
            self._made[subject] = key, row
        proposal = {"upsert": {key: row}}
        return [
            _step("inspect_memory", {"operation": "schema.preview", "arguments": {"subject": subject, "proposal": proposal}}, READ),
            _step("manage_memory", {"operation": "schema.save", "arguments": {
                "subject": subject, "proposal": proposal, "expected_hash": _reply(0, "expected_hash"), "why": _WHY}}, READ),
        ]

    def planning_value_saved(self, number: int) -> Steps:
        turn = self._turn(_VALUES)
        field, attributes = _ATTRIBUTES[turn % len(_ATTRIBUTES)]
        row = {"label": f"Invented choice {number}", **({"attributes": attributes} if attributes else {})}
        return self._entry_saved(_VALUES, number, turn, f"{field}.invented-{number}", row)

    def status_saved(self, number: int) -> Steps:
        turn = self._turn(_STATUSES)
        row = {"label": f"Invented state {number}", "attributes": {"class": _CLASSES[turn % len(_CLASSES)]},
               **({"aliases": [f"invented stage {number}"]} if turn % 2 else {})}
        return self._entry_saved(_STATUSES, number, turn, f"invented-{number}", row)

    def _placed_saved(self, spec: registry.RegistrySpec, number: int, turn: int, attributes: dict[str, Any], change: dict[str, Any]) -> Steps:
        """A proposal and its save: a new entry, and in every third case the ``change`` of one that is there before.

        Where the vault has no entry of its own, the first step of such a case makes one."""
        subject, own, key = spec.name, self._placed[spec.name], f"invented-{number}"
        row = {"description": f"An invented entry number {number}.", "attributes": attributes}

        def save(row: dict[str, Any], after: Any) -> dict[str, Any]:
            return _step("manage_memory", {"operation": "schema.save", "detail": "full", "arguments": {
                "subject": subject, "proposal": {"upsert": {key: row}}, "expected_hash": after, "why": _WHY}})

        if turn % 3 == 0 and not own:
            own[key] = attributes
            return [save(row, self._hashes[subject]), save(change, _reply(0, "diagnostics", "leaf_result", "saved", "content_hash"))]
        if turn % 3 == 0:
            key, row = self._chance.choice(sorted(own)), change
        else:
            own[key] = attributes
        return [_step("inspect_memory", {"operation": "schema.preview", "arguments": {
            "subject": subject, "proposal": {"upsert": {key: row}}}}, READ), save(row, _reply(0, "expected_hash"))]

    def home_saved(self, number: int) -> Steps:
        """A home for topics of its own, or other words for one."""
        turn = self._turn(homes.SPEC.name)
        folder, topics = f"Invented yard {number}", [f"yard-{number}", f"another-yard-{number}"]
        return self._placed_saved(homes.SPEC, number, turn, {
            "topics": topics[:1 + turn % 2], "folder": f"Notes/{folder}" if turn % 2 else folder,
        }, {"label": f"Yard {number}", "description": f"An invented yard, said again in case {number}."})

    def carrier_saved(self, number: int) -> Steps:
        """A topic for an invented tag, or for a project of the vault that has none, or other words for a carrier."""
        turn = self._turn(topic_carriers.SPEC.name)
        topic = self._chance.choice(self._topics)
        named = {"match": f"invented-rope-{number}", "kind": topic_carriers.KIND_TAG}
        if turn % 3 == 1 and self._projects:
            named = {"match": self._projects.pop(), "kind": topic_carriers.KIND_PROJECT}
        return self._placed_saved(topic_carriers.SPEC, number, turn, {
            **named, "topics": [topic], "origin": {topic: self._chance.choice(sorted(topic_carriers.ORIGINS))},
        }, {"description": f"An invented carrier, said again in case {number}."})

    def vocabulary_topic_saved(self, number: int) -> Steps:
        """A tie of a shipped entry that has none, or other topics for a tie."""
        turn = self._turn(vocabulary_topics.SPEC.name)
        subject, key = self._tieable.pop()
        return self._placed_saved(vocabulary_topics.SPEC, number, turn, {
            "topics": self._chance.sample(self._topics, 1 + turn % 2), "registry": subject, "key": key,
        }, {"description": f"An invented tie, said again in case {number}.", "attributes": {
            "topics": self._chance.sample(self._topics, 2)}})

    def _proposed(self, subject: str, proposal: dict[str, Any]) -> Steps:
        given = {"subject": subject, "proposal": proposal}
        return [
            _step("inspect_memory", {"operation": "schema.preview", "arguments": given}, READ),
            _step("manage_memory", {"operation": "schema.save", "detail": "full", "arguments": {  # the hash in it proves the save
                **given, "expected_hash": _reply(0, "expected_hash"), "why": _WHY}}),
        ]

    def page_field_saved(self, number: int) -> Steps:
        """A shipped field goes out of service, which is all that a vault may do to one. Only a restore puts it back, so
        every third case restores the version before. There are as many of these saves as shipped fields, and that one."""
        subject = page_fields.SPEC.name
        if self._turn(page_fields.SPEC.name) % 3 == 2:
            self._fields.append(self._gone.pop())
            return [
                _step("inspect_memory", {"operation": "schema.history", "arguments": {"subject": subject}}, READ),
                _step("manage_memory", {"operation": "schema.restore", "detail": "full", "arguments": {
                    "subject": subject, "version": _reply(0, "versions", 0, "version"),
                    "expected_hash": _reply(0, "content_hash"), "why": _WHY}}),
            ]
        if not self._fields:
            raise CaseError(f"case {number}: every field of a page is out of service already")
        self._gone.append(self._fields.pop(0))
        return self._proposed(subject, {"deprecate": {self._gone[-1]: None}})

    def source_format_saved(self, number: int) -> Steps:
        """A format of the vault's own, made after the pattern of a shipped one, so that each parser has its turn."""
        turn = self._turn(source_formats.SPEC.name)
        if turn % 3 == 2:
            key = self._chance.choice(self._formats)
            if turn % 2:
                self._formats.remove(key)
                return self._proposed(source_formats.SPEC.name, {"deprecate": {key: None}})
            row: dict[str, Any] = {"description": f"An invented export, told again in {number}."}
            return self._proposed(source_formats.SPEC.name, {"upsert": {key: row}})
        shipped = registry.pack_entries(source_formats.PACK)
        facts = dict(shipped[turn % len(shipped)].attributes)
        facts["file_glob"] = f"invented-{number}-*{PurePosixPath(facts['file_glob']).suffix}"
        facts |= {name: f"invented-word-{number}" for name in ("untitled", "attachment", "suffix_word") if name in facts}
        self._formats.append(f"invented-export-{number}")
        return self._proposed(source_formats.SPEC.name, {"upsert": {self._formats[-1]: {
            "label": f"Invented export {number}", "attributes": facts}}})

    def role_saved(self, number: int) -> Steps:
        turn = self._turn(relationship_roles.SPEC.name)
        if turn % 3 == 2:
            key = self._chance.choice(self._roles)
            if turn % 2:
                self._roles.remove(key)
                return self._proposed(relationship_roles.SPEC.name, {"deprecate": {key: None}})
            return self._proposed(relationship_roles.SPEC.name, {"alias": {key: [f"invented helper {number}"]}})
        self._roles.append(f"invented-maker-{number}")
        row: dict[str, Any] = {"label": f"Invented maker {number}", "aliases": [f"Größe {number}", f"mender{number}"]}
        if turn % 3 == 1:
            row |= {"description": "Who made an invented thing.", "attributes": {"bare": [f"mender{number}"]}}
        return self._proposed(relationship_roles.SPEC.name, {"upsert": {self._roles[-1]: row}})

    def plan(self, number: int) -> Steps:
        item = {"title": f"Invented aim {number}", "kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "quarter"}
        return [_step("add_plan_item", {
            "collection": self._chance.choice(self._collections[_PLANNING])[0], "item": item, "why": _WHY})]

    def plan_change(self, number: int) -> Steps:
        [added] = self.plan(number)
        return [added, _step("edit_plan_item", {
            "collection": added["arguments"]["collection"], "plan_item": _reply(0, "id"), "why": _WHY,
            **({"status": "active"} if number % 2 else {"changes": {"title": f"Invented aim {number}, said again"}})})]

    def note(self, number: int) -> Steps:
        text = f"An invented page number {number}, which only compares a save."
        alone: dict[str, Any] = {"unlinked_reason": _ALONE}
        if number % 2:
            text, alone = f"{text} It stands beside {self._link()}.", {}
        return [_step("create_note", {
            "title": f"Invented page {number}", "type": "pattern" if number % 3 == 0 else "insight",
            "content": f"{text}\n\n## Observations\n\n- [finding] The invented rope number {number} held #invented\n", **alone})]

    def file_created(self, number: int) -> Steps:
        """A page that the caller writes, in a folder where such a page stood before. Each links to an older page."""
        title, form = f"Invented leaf {number}", number % 5
        text = f"An invented leaf number {number}, which only compares a save. It stands beside {self._link()}."
        if form == 4 and self._untyped:
            path = f"{self._chance.choice(self._untyped)}/{title}.md"
            field = {"frontmatter": {"title": title}} if number % 2 else {}
            return [_step("manage_memory", {"operation": "files.create", "arguments": {
                "path": path, "content": f"# {title}\n\n{text}\n", **field}})]
        folder, kind = self._chance.choice(self._typed or [(self._folder(self._page()), "insight")])
        if form == 1:
            text = f"{text}\n\nIt also names {self._link()}."
        if form == 3:  # more than a thousand characters
            text = "\n\n".join([text, *(f"The invented rope number {rope} of {number} held for {rope + 2} days." for rope in range(30))])
        units = [f"- [finding] The invented leaf number {number} was green #invented"]
        if form in (1, 2):
            units.append(f"- [decision] Leaf number {number} stays where it is #invented")
        relation = f"\n## Relations\n\n- supports {self._link()}\n" if form == 2 else ""
        content = (f"---\ntype: {kind}\ntitle: {title}\nstatus: active\ncreated: 2026-01-02\nupdated: 2026-01-02\ntags: [invented]\n---\n"
                   f"# {title}\n\n{text}\n\n## Observations\n\n" + "\n".join(units) + f"\n{relation}")
        return [_step("manage_memory", {"operation": "files.create", "arguments": {
            "path": f"{folder}/{title}.md", "content": content}})]

    def _line(self, page: str) -> str | None:
        """A line of prose or an observation that stands once in the page."""
        with closing(reader(self._store)) as conn:
            row = conn.execute("SELECT body FROM store_pages WHERE path = ?", (page,)).fetchone()
        text = bytes(row[0]).decode("utf-8") if row else ""
        body = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.DOTALL)
        found = [line for line in body.splitlines() if len(line) > 20 and re.match(r"\w|- \[", line) and text.count(line) == 1]
        return self._chance.choice(found) if found else None

    def note_change(self, number: int) -> Steps:
        page = self._page()
        plain = {"note": page, "why": _WHY, "unlinked_reason": _ALONE}
        if number % 4 == 1:
            return [_step("edit_note", {**plain, "action": "set_tags", "tags": ["invented", f"entry-{number}"]})]
        if number % 4 == 3 or (line := self._line(page)) is None:
            return [_step("edit_note", {**plain, "action": "replace_section", "heading": f"Invented section {number}",
                                        "new_text": "An invented text for a section.", "create_missing": True})]
        return [_step("edit_note", {**plain, "action": "replace_text", "old_text": line, "new_text": f"{line} So it was invented."})]

    def episode(self, number: int) -> Steps:
        return [_step("save_episode", {
            "subject": f"Invented subject {number}", "summary": f"An invented remark number {number}, which only compares a save.",
            "worked_on": ["Counted the invented ropes"], "decided": ["The ropes hang by length"]})]


#: How many saves of each kind a round has. A round begins with one of each, so that a run that is cut short has them too.
_ROUND: dict[Callable[[_Draw, int], Steps], int] = {
    _Draw.observation: 20, _Draw.record: 5, _Draw.plan: 3, _Draw.note: 5, _Draw.episode: 5, _Draw.note_change: 5,
    _Draw.record_change: 3, _Draw.plan_change: 3, _Draw.record_withdrawn: 1, _Draw.refused_row: 1,
    _Draw.new_collection: 1, _Draw.vocabulary: 1, _Draw.relation_saved: 1, _Draw.semantic_language_saved: 1,
    _Draw.note_type_saved: 1, _Draw.file_created: 1, _Draw.rows_saved_together: 1,
    _Draw.planning_value_saved: 1, _Draw.status_saved: 1,
    _Draw.home_saved: 1, _Draw.carrier_saved: 1, _Draw.vocabulary_topic_saved: 1,
    _Draw.page_field_saved: 1, _Draw.source_format_saved: 1, _Draw.role_saved: 1,
}
ROUND = sum(_ROUND.values())


def write(store: Path, seed: int, count: int, file: Path) -> None:
    """Write the first ``count`` cases of the ``seed`` into ``file``, one round after the other."""
    draw, chance = _Draw(store, seed), random.Random(seed)
    lines: list[str] = []
    while len(lines) < count:
        rest = [kind for kind, times in _ROUND.items() for _ in range(times - 1)]
        chance.shuffle(rest)
        for kind in (*_ROUND, *rest):
            number = 1000 + len(lines)
            steps = kind(draw, number)
            lines.append(json.dumps({"id": f"{steps[-1]['tool']}/{number}", "steps": steps}, ensure_ascii=False))
    file.write_text("\n".join(lines[:count]) + "\n", encoding="utf-8")
