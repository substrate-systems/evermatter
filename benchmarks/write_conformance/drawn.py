"""Draw saves for a run on a copy of a real store: invented texts, on the pages and collections that a seed picks there.

The case file that this makes names real pages and quotes a line of some, so it is as private as the copy itself.
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from evermatter import (
    entity_types,
    memory_refs,
    note_types,
    project_keys,
    sensitivity_classes,
    vault,
)
from evermatter.stored_rows import reader

from .cases import ANY, READ, CaseError
from .cases_pack_export import UNCHECKED

_ALONE = "An invented text for a comparison stands alone."
_WHY = "An invented reason for a comparison."
_RECORDS, _PLANNING = "records", "planning"
#: What makes a manifest one that an export may refuse or list: a link or a name of another part, an address, a mark and a
#: view. An export of any other shows only the names that the copy's own index finds in it.
_BOUND = re.compile(r"\[\[|://|&|^\s*(?:references|relation|capture|sensitivity|views):", re.MULTILINE)
Steps = list[dict[str, Any]]
#: The edits of a note in the order of a run. `replace_section` without a place makes a new section.
_EDITS = ("replace_text", "set_tags", "replace_section", "replace_section append", "replace_section prepend",
          "replace_section replace", "set_fields", "edit_observation", "supersede_observation",
          "edit_observation links", "link_observation")
_OBSERVED = r"(- \[(?![ xX]?\]|\[)[^\]]+\] .+)"  # no task and no link
#: What a page must say for an edit: a line of prose or an observation, the name of a section, or an observation.
_WANTED = {"replace_text": r"((?:\w|- \[).{20,})", "replace_section": r"#{2,3} (\S.*?)\s*",
           "edit_observation": _OBSERVED, "supersede_observation": _OBSERVED, "link_observation": _OBSERVED}
_SHIPPED = note_types.Basis(None)
#: The folder of each shipped type of note, as the root layout has it.
_AREAS = tuple(sorted({f"{note_types.folder_below_notes(kind.folder)[0]}/" for key in _SHIPPED.keys(note_types.compiled)
                       if (kind := _SHIPPED.resolve(key).note_type) and kind.folder}))


def _step(tool: str, arguments: dict[str, Any], expect: str = ANY) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments, "expect": expect}


def _reply(step: int, *path: str | int) -> dict[str, Any]:
    """This field of an earlier step's reply, as `cases.saves` reads it."""
    return {"$reply": [step, *path]}


def _upload(lane: str, name: str, number: int) -> dict[str, Any]:
    """An uploaded file with invented words, as `cases.saves` reads it. Each sixth is a text. Where no media worker runs, as
    beside a copy, the core leaves a text to Python, and a run of texts alone would judge nothing of the core."""
    if number % 6 == 0:
        return {"$upload": [lane, f"{name}.txt", f"An invented list number {number}, which only compares a save.\n"]}
    return {"$upload": [lane, f"{name}.csv", f"rope,fathoms\ninvented {number},{number % 9 + 1}\n"]}


def _registered(text: str) -> tuple[list[str], list[str]]:
    """The projects whose entry Python can edit, a block mapping, and each repository that only such projects list."""
    registry, root = project_keys._registry_from_data(yaml.safe_load(text)), yaml.compose(text, Loader=yaml.SafeLoader)
    if registry is None:
        return [], []
    blocks = {key.value for name, entries in root.value if name.value == "projects"
              for key, entry in entries.value if isinstance(entry, yaml.MappingNode) and not entry.flow_style}
    listings = registry.binding_listings(project_keys.BINDING_REPOSITORIES)
    return ([key for key in registry.project_to_folder if key in blocks],
            [f"https://{listed}" for listed, names in listings.items() if blocks.issuperset(names)])


def _notes(conn: Any) -> tuple[str, str, list[str]]:
    """The managed root of the store's vault, the parent of its areas and the paths of its notes. A vault in the root layout
    has no `Notes/` parent, so its notes are known by the areas that the shipped types declare."""
    paths = [path for (path,) in conn.execute("SELECT path FROM identities WHERE status = 'valid' ORDER BY path")]
    if nested := [path for path in paths if "/Notes/" in f"/{path}"]:
        root = nested[0].partition("Notes/")[0]
        return root, f"{root}Notes/", nested
    return "", "", [path for path in paths if path.startswith(_AREAS)]


def _loose(conn: Any, notes: list[str], root: str) -> tuple[list[str], list[str], list[str]]:
    """The notes to which no page links, the same of the pages in folders of the vault's own that say no type, and the pages
    without a type that lie in the bin beside the file that says where they came from."""
    linked = {str(key).casefold() for (key,) in conn.execute("SELECT DISTINCT bucket_key FROM inbound_links")}

    def is_loose(path: str) -> bool:
        bare = path.removesuffix(".md")
        return not {each.casefold() for each in (bare, bare.removeprefix(root), PurePosixPath(bare).name)} & linked

    own = re.compile(rf"{re.escape(root)}(?!_|Sources/|Evidence/|Entities/|Notes/|Records/|Planning/|Collections/)[^/]+/.+\.md")
    papers, binned, typed = [], [], set(notes)
    for path, text, has_side in conn.execute(
        "SELECT p.path, CAST(p.body AS TEXT), EXISTS (SELECT 1 FROM store_binaries b WHERE b.path = p.path || '.meta.json') "
        "FROM store_pages p WHERE p.path LIKE '%.md' ORDER BY p.path"
    ):
        if re.search(r"\A---\r?\n(?:.*\r?\n)*?(?:type|evermatter_id|exomem_id) *:", text):
            continue
        if path.startswith(f"{root}_trash/"):
            binned += [path] if has_side else []
        elif own.fullmatch(path) and path not in typed and PurePosixPath(path).name not in ("index.md", "log.md", "_collection.md") and is_loose(path):
            papers.append(path)
    return [path for path in notes if is_loose(path)], papers, binned


def _with_tables(schema: dict[str, Any], manifest: str) -> dict[str, Any]:
    """The schema with the columns of each child table as the properties of its rows. Only the manifest's text has them."""
    recipe = vault.parse_frontmatter(manifest)[0].get("record_presentation") or {}
    for table in recipe.get("tables") or ():
        schema["fields"][table["field"]]["items"].setdefault("properties", {
            column["field"]: {"type": column["type"]} for column in table["columns"]})
    return schema


#: The clock of a drawn instant. A row that is kept as a document has it as the caller wrote it.
_CLOCKS = ("T10:00:00Z", " 10:00:00,120+02:00", "T10:00:00.5-00:00")


class _Draw:
    """One store's pages and collections, and the saves on them."""

    def __init__(self, store: Path, seed: int) -> None:
        self._store, self._chance, self._edits = store, random.Random(seed), 0
        self._collections: dict[str, list[tuple[str, dict[str, Any], bool]]] = {_RECORDS: [], _PLANNING: []}
        with closing(reader(store)) as conn:
            self._root, self._parent, self._pages = _notes(conn)
            self._entities = [path for (path,) in conn.execute(
                "SELECT path FROM identities WHERE status = 'valid' AND '/' || path LIKE '%/Entities/%/%' "
                "AND path NOT LIKE '%/index.md' ORDER BY path")]
            self._sources = [path for (path,) in conn.execute(
                "SELECT path FROM identities WHERE status = 'valid' AND '/' || path LIKE '%/Sources/%' ORDER BY path")]
            overlay = conn.execute("SELECT body FROM store_pages WHERE '/' || path LIKE '%/\\_Schema/' || ? ESCAPE '\\'",
                                   (sensitivity_classes.registry_path(store).name,)).fetchone()
            for kind, name, text, schema, filled in conn.execute(
                "SELECT c.type_name, c.collection_id, m.manifest_text, m.schema_json, EXISTS (SELECT 1 FROM item_rows r "
                "WHERE r.collection_id = c.collection_id AND r.retracted_txn IS NULL) "
                "FROM collections c JOIN collection_manifests m USING (collection_id, manifest_version) "
                # The program fills a derived collection by itself, and the core leaves a row of it to Python.
                "WHERE NOT c.derived ORDER BY c.collection_id"
            ):
                self._collections[kind].append((name, _with_tables(json.loads(schema), text), bool(filled)))
            self._loose, self._papers, self._binned = _loose(conn, self._pages, self._root)
            named = {(source, PurePosixPath(target.split("#")[0].strip()).name.casefold().removesuffix(".md"))
                     for source, target in conn.execute("SELECT source_path, raw_target FROM inbound_links ORDER BY source_path")}
            stored = {path for (path,) in conn.execute("SELECT path FROM store_pages")}
            self._shelves = {path: identity for path, identity, text in conn.execute(
                "SELECT c.manifest_path, c.collection_id, m.manifest_text FROM collections c JOIN collection_manifests m "
                "USING (collection_id, manifest_version) WHERE c.type_name = ? ORDER BY c.collection_id", (_RECORDS,))
                if not _BOUND.search(text)}
            registry = conn.execute("SELECT body FROM store_pages WHERE '/' || path LIKE '%/\\_Schema/project-keys.yaml' ESCAPE '\\'").fetchone()
        self._projects, self._bound = _registered(bytes(registry[0]).decode("utf-8")) if registry else ([], [])
        self._chance.shuffle(self._bound)
        for kept in (self._loose, self._papers, self._binned):
            self._chance.shuffle(kept)
        # No other save of the run may link to a page that goes, or write to it. Most pages stay for the others.
        self._loose = self._loose[:len(self._pages) // 3]
        gone = {*self._loose}
        self._pages = [page for page in self._pages if page not in gone]
        linking: dict[str, set[str]] = {}
        for source, name in named:
            linking.setdefault(name, set()).add(source)
        by = {page: linking.get(PurePosixPath(page).stem.casefold(), set()) - {page} for page in self._pages}
        #: The notes to move. Python alone moves one that a file beside the store links to, and `cases_move` has that case.
        self._movable = [page for page in self._pages if by[page] <= stored] or list(self._pages)
        #: Those of them that another page links to, by their names.
        self._linked = [page for page in self._movable if by[page]]
        # A class that the store's own registry says something of can be out of force there.
        own = (yaml.safe_load(bytes(overlay[0])) or {}).get("entries") or {} if overlay else {}
        self._classes = [key for key in sensitivity_classes.active_keys(None) if key not in own]
        self._classed: dict[str, list[str]] = {}
        #: Where the store holds a note that an earlier case has moved.
        self._stood: dict[str, str] = {}
        if not self._pages or not all(self._collections.values()):
            raise CaseError("the copy has no note, no record collection or no plan collection to save in")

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
            "string": lambda: f"Invented entry {number}", "date": lambda: day, "datetime": lambda: f"{day}{_CLOCKS[number % len(_CLOCKS)]}",
            "integer": lambda: number, "number": lambda: number + 0.5, "boolean": lambda: number % 2 == 0,
            "link": self._link, "object": lambda: self._cells(field, number), "array": lambda: [self._value(field["items"], number)] if "items" in field else [],
        }
        if field["type"] not in made:
            raise CaseError(f"no value is drawn for a field of the type {field['type']}")
        return made[field["type"]]()

    def _cells(self, field: dict[str, Any], number: int) -> dict[str, Any]:
        """An object with a value for most of the names that are declared for it, in any order, or one that no name is
        declared for, which a store that keeps a cell for each value keeps apart from them."""
        if field.get("properties") is None:
            return {"zone": {"y": -0.0, "x": [number, None]}, "Zone": number + 0.5, "anchors": {}}
        names = [name for name in field["properties"] if self._chance.random() < 0.8]
        self._chance.shuffle(names)
        return {name: self._value(field["properties"][name], number) for name in names}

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

    def _body(self, page: str) -> str:
        with closing(reader(self._store)) as conn:
            row = conn.execute("SELECT body FROM store_pages WHERE path = ?", (page,)).fetchone()
        return bytes(row[0]).decode("utf-8") if row else ""

    def _said(self, page: str, wanted: str) -> str | None:
        """What the ``wanted`` form finds in a line of the page's text, of the lines that stand there once."""
        text = self._body(page)
        body = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.DOTALL)
        found = [match[1] for line in body.splitlines() if text.count(line) == 1 and (match := re.fullmatch(wanted, line))]
        return self._chance.choice(found) if found else None

    def _page_that_says(self, wanted: str) -> tuple[str, str | None]:
        """A page with such a line and what was found in it, or after many pages without one the last of them."""
        for _ in range(200):
            if (found := self._said(page := self._page(), wanted)) is not None:
                return page, found
        return page, None

    def note_change(self, number: int) -> Steps:
        """Each edit that the core makes, one after the other, on what a page of the copy says already."""
        form = _EDITS[self._edits % len(_EDITS)]
        self._edits += 1
        action, _, position = form.partition(" ")
        page, found = self._page_that_says(_WANTED.get(action, r"(.*)"))
        plain = {"note": page, "why": _WHY, "unlinked_reason": _ALONE, "action": action}
        if action == "set_tags":
            return [_step("edit_note", {**plain, "tags": ["invented", f"entry-{number}"]})]
        if action == "set_fields":
            return [_step("edit_note", {**plain, "fields": {"keeper": f"Invented keeper {number}"}})]
        if action == "replace_section" and position and found is not None:
            return [_step("edit_note", {**plain, "heading": found, "position": position,
                                        "new_text": f"An invented text number {number} for this section."})]
        if action in ("edit_observation", "supersede_observation", "link_observation") and found is not None:
            named = "observation" if action == "edit_observation" else "unit"
            new = {} if action == "link_observation" else {"text": f"An invented finding number {number}"}
            if position or not new:
                del plain["unlinked_reason"]
                new |= {"kind": "hypothesis", "links": [{"relation": "supports", "page": self._page()}]}
            return [_step("read_page", {"page": page, "part": "units"}, READ),
                    _step("edit_note", {**plain, named: _reply(0, "units", 0, "unit_ref"), **new})]
        if action == "replace_text" and found is not None:
            return [_step("edit_note", {**plain, "old_text": found, "new_text": f"{found} So it was invented."})]
        return [_step("edit_note", {**plain, "action": "replace_section", "heading": f"Invented section {number}",
                                    "new_text": "An invented text for a section.", "create_missing": True})]

    def _moved(self, number: int) -> tuple[str, str]:
        """A note that stands, two of three times one that another page links to, and a new path for it: another folder, another
        name, or both in the folder of a note of the same kind."""
        page = self._chance.choice(self._linked if self._linked and number % 3 else self._movable)
        # Without what an earlier move of the draw added, so that no path grows with their number.
        folder = re.sub(r"/Invented shelf \d+\Z", "", str(PurePosixPath(page).parent))
        name = re.sub(r" \d{4,}\Z", "", PurePosixPath(page).stem)
        way = self._chance.randrange(3)
        if way == 0:
            return page, f"{folder}/Invented shelf {number}/{name}.md"
        if way == 2:
            kind = folder.removeprefix(self._parent).partition("/")[0]
            beside = [str(PurePosixPath(other).parent) for other in self._pages if other.startswith(f"{self._parent}{kind}/")]
            folder = self._chance.choice(beside or [folder])
        return page, f"{folder}/{name} {number}.md"

    def move(self, number: int) -> Steps:
        page, to = self._moved(number)
        first = []
        if number % 3 and page not in self._linked:  # nothing in the store links to a note yet
            first.append(_step("create_note", {
                "title": f"Invented signpost {number}", "type": "insight",
                "content": f"The way goes to [[{page.removesuffix('.md')}]].\n\n## Observations\n\n- [finding] Sign {number} held #invented\n"}))
            self._linked.append(page)
        for pages in (self._pages, self._movable, self._linked):  # the later cases find the page where it stands by then
            pages[:] = [to if path == page else path for path in pages]
        self._stood[to] = self._stood.pop(page, page)
        if page in self._classed:
            self._classed[to] = self._classed.pop(page)
        return [*first, _step("manage_memory", {"operation": "files.move", "arguments": {
            "old_path": page, "new_path": to, **({"update_wikilinks": False} if number % 8 == 0 else {})}})]

    def move_back(self, number: int) -> Steps:
        page, to = self._moved(number)
        return [
            _step("manage_memory", {"operation": "files.move", "arguments": {"old_path": page, "new_path": to}}),
            _step("manage_memory", {"operation": "files.move", "arguments": {
                "old_path": _reply(0, "paths", 1), "new_path": _reply(0, "paths", 0)}}),
        ]

    def _other_classes(self, page: str) -> list[str]:
        """One class or two in any order, other than those that the page has by now."""
        if page not in self._classed:
            with closing(reader(self._store)) as conn:
                (body,) = conn.execute("SELECT body FROM store_pages WHERE path = ?", (self._stood.get(page, page),)).fetchone()
            header = re.match(r"\ufeff?---\r?\n(.*?)^---", bytes(body).decode("utf-8"), flags=re.DOTALL | re.MULTILINE)
            said = (yaml.safe_load(header[1]) or {}).get(sensitivity_classes.FIELD) if header else None
            self._classed[page] = said if isinstance(said, list) else []
        while True:
            chosen = self._chance.sample(self._classes, self._chance.choice((1, 1, 2)))
            if set(chosen) != set(self._classed[page]):
                return chosen

    def classification(self, number: int) -> Steps:
        """The classes of a page that stood there before the run, a note or a source: set, taken back, cleared or changed."""
        def classified(**more: Any) -> dict[str, Any]:
            return _step("manage_memory", {"operation": "files.classify", "arguments": {
                "path": page, "reason": f"{_WHY} It has the number {number}.", **more}})

        if number % 2 and not self._sources:
            page: Any = _reply(0, "path")
            return [_step("save_source", {"title": f"Invented letter {number}", "source_kind": "letter",
                                          "content": f"An invented letter number {number}, which only compares a save.\n"}),
                    classified(sensitivity=self._chance.sample(self._classes, self._chance.choice((1, 2))))]
        page = self._chance.choice(self._sources) if number % 2 else self._page()
        first = self._other_classes(page)
        steps, turn = [classified(sensitivity=first)], self._chance.randrange(4)
        if turn == 1:  # the page then has again what it had
            return [*steps, classified(revert_record=_reply(0, "pointer_write"))]
        self._classed[page] = first
        if turn > 1:
            self._classed[page] = [] if turn == 2 else self._other_classes(page)
            steps.append(classified(sensitivity=self._classed[page]))
        return steps

    def note_replaced(self, number: int) -> Steps:
        """A page that stood there before the run, replaced by a new one."""
        page = self._page()
        return [_step("supersede_note", {
            "note": page, "title": f"Invented page {number}, which replaces another", "why": _WHY, "unlinked_reason": _ALONE,
            "content": f"An invented text number {number}, in place of an earlier one.\n\n"
                       f"## Observations\n\n- [finding] The invented rope number {number} was measured again #invented\n"})]

    def source(self, number: int) -> Steps:
        # Each sixth has a link, and the core leaves a source with one to Python.
        beside = f"\nIt came beside {self._link()}.\n" if number % 6 == 0 else ""
        return [_step("save_source", {
            "title": f"Invented letter {number}", "source_kind": "letter", "why": _WHY,
            "content": f"An invented letter number {number}, which only compares a save.\n{beside}"})]

    def source_file(self, number: int) -> Steps:
        return [_step("save_source", {
            "title": f"Invented list {number}", "source_kind": "app-note", "why": _WHY,
            "files": [_upload("source", f"invented-list-{number}", number)]})]

    def evidence(self, number: int) -> Steps:
        return [_step("save_evidence", {
            "scope": "Invented harbor", "category": "Invented logs", "name": f"invented-log-{number}.log",
            "text": f"The invented lamp number {number} burned all night.\n", **self._about(number)})]

    def evidence_file(self, number: int) -> Steps:
        return [_step("save_evidence", {
            "scope": "Invented harbor", "category": "Invented logs",
            "files": [_upload("evidence", f"invented-sheet-{number}", number)], **self._about(number)})]

    def _about(self, number: int) -> dict[str, Any]:
        """For every other save, words of its own for the page beside the file. Some hold a link, which goes to Python."""
        if not number % 2:
            return {}
        beside = self._link() if number % 6 == 1 else "the invented lamp"
        return {"title": f"Invented sheet {number}", "description": f"It hung beside {beside}."}

    def episode(self, number: int) -> Steps:
        return [_step("save_episode", {
            "subject": f"Invented subject {number}", "summary": f"An invented remark number {number}, which only compares a save.",
            "worked_on": ["Counted the invented ropes"], "decided": ["The ropes hang by length"]})]

    def pack_export(self, number: int) -> Steps:
        """A pack of a collection that stands there, half of them with a new skill that names it. Each sixth is exported again
        in other words, so that its zip takes the place of the first one, and that export is Python's."""
        shelf = self._chance.choice([*self._shelves]) if self._shelves else None
        skill = f"{self._root}Skills/invented-tool-{number}/SKILL.md"
        has_skill = shelf is None or number % 6 != 5 and self._chance.random() < 0.5
        # A save in the root layout writes a path as the shortest text that names the page, and an export refuses that text:
        # it takes an exact path or a reference. So a skill there names the collection by its reference, which a save keeps.
        place = f"[[{shelf if self._root else memory_refs.memory_ref(self._shelves[shelf])}]]" if shelf else "the shelf"

        def export(words: str) -> dict[str, Any]:
            return _step("manage_memory", {"operation": "pack.export", "arguments": {
                "pack": f"invented-pack-{number}", "accept": [*UNCHECKED], "selection": {
                    "version": "1.0.0", "title": f"Invented pack {number}", "description": words,
                    **({"collections": [shelf]} if shelf else {}), **({"skills": [skill]} if has_skill else {})}}}, READ)  # no row proves it

        last = export(f"Keeps the invented tools of entry {number}.")
        if has_skill:
            return [_step("manage_memory", {"operation": "files.create", "arguments": {"path": skill, "content": (
                f"---\nname: invented-tool-{number}\ndescription: Use when the invented tool {number} is kept.\n---\n\n"
                f"# Invented tool {number}\n\n1. Put it back in {place}.\n")}}), last]
        return [export(f"Keeps the first invented tools of entry {number}."), last] if number % 6 == 5 else [last]

    def entity(self, number: int) -> Steps:
        """A new Entity of any type: beside a note, as a part of an Entity that stood there, or with its own words alone."""
        def made(kind: str, name: str, **more: Any) -> dict[str, Any]:
            return _step("manage_memory", {"operation": "connections.create_entity", "arguments": {
                "entity_type": kind, "name": name, "summary": f"An invented thing number {number}, which only compares a save.",
                **more}})

        kind, name = self._chance.choice(entity_types.core_registry().active_ids), f"Invented thing {number}"
        if number % 3 == 0:
            return [made(kind, name, connections=[self._page()], tags=["invented"])]
        if number % 3 == 1 and self._entities:
            return [made(kind, name, relations=[{"kind": "part_of", "target": self._chance.choice(self._entities)}])]
        if number % 3 == 1:
            whole = made(kind, f"Invented whole {number}")
            return [whole, made(kind, name, relations=[{"kind": "part_of", "target": _reply(0, "path")}])]
        return [made(kind, name, aliases=[f"Made-up thing {number}"], why_in_kb=f"The invented list has {number} of them.",
                     tags=["invented", f"entry-{number}"])]

    def accepted(self, number: int) -> Steps:
        """The first relation that the service suggests, with the first kind that it offers. A new page with a link in its
        text sees to it that there is one."""
        first = (1, "groups", 0, "items", 0)
        return [_step("create_note", {"title": f"Invented page {number}", "type": "insight", "content": (
                    f"An invented page number {number} stands beside {self._link()}.\n\n## Observations\n\n"
                    f"- [finding] The invented chain number {number} held #invented\n")}),
                _step("list_review_items", {"queue": "relation_suggestions", "limit": 1}, READ),
                _step("decide_review_item", {"review_item": _reply(*first, "id"), "decision": "accept", "why": _WHY,
                                             "relation": _reply(*first, "options", 0, "key")})]

    def _paper(self, number: int) -> dict[str, Any]:
        """A new page that says no type, in a folder of its own."""
        lines = [f"# Invented paper {number}", "", f"An invented list number {number}, which only compares a save."]
        path = f"{self._root}Invented papers/Invented paper {number}.md"
        return _step("manage_memory", {"operation": "files.create", "arguments": {
            "path": path, "content": ("\r\n" if number % 4 == 0 else "\n").join([*lines, ""]), "parents": True}})

    def delete(self, number: int) -> Steps:
        """A page that stood there and that no page links to, or one that the case makes: a note, or a page without a type."""
        def gone(path: Any) -> dict[str, Any]:
            return _step("manage_memory", {"operation": "files.delete", "arguments": {
                "path": path, "confirm": True, "force_superseded": True}})

        if self._loose and number % 3:
            return [gone(self._loose.pop())]
        [made] = self.note(number) if number % 2 else [self._paper(number)]
        return [made, gone(_reply(0, "path"))]

    def recover(self, number: int) -> Steps:
        """A page without a type from the bin: one that lay there, or one that the case puts there.

        Only a list of the bin says where a page lies, because its name there holds the time of the delete.
        """
        def back(entry: Any) -> dict[str, Any]:
            return _step("manage_memory", {"operation": "files.recover", "arguments": {"trash_path": entry}})

        if self._binned and number % 3:
            return [back(self._binned.pop())]
        if self._papers and number % 3:
            steps, path = [], self._papers.pop()
        else:
            made = self._paper(number)
            steps, path = [made], made["arguments"]["arguments"]["path"]
        return [
            *steps,
            _step("manage_memory", {"operation": "files.delete", "arguments": {"path": path, "confirm": True}}),
            _step("inspect_memory", {"operation": "files.trash", "arguments": {}}, READ),
            back({"$entry": [len(steps) + 1, PurePosixPath(path).stem]}),
        ]

    def _target(self, number: int) -> str:
        """A repository or a folder that no project lists."""
        return self._chance.choice((
            f"https://example.org/tools/lantern-{number}.git", f"git@example.org:tools/kite-{number}.git",
            f"example.org/tools/oar-{number}", f"/srv/work/my lantern {number}", f"D:\\example\\kite {number}"))

    def _bind(self, number: int) -> Steps:
        """A bind to a project of the store, or to one that a new page brings into a registry without any.

        The reply names no row that could prove the save, so the step claims none. Its rows are compared as those of any step.
        """
        steps, project = [], f"invented-{number}"
        if self._projects:
            project = self._chance.choice(self._projects)
        else:
            [page] = self.note(number)
            steps = [{**page, "arguments": {**page["arguments"], "project": project}}]
            self._projects.append(project)  # for the later cases, which so save no page after a binding
        return [*steps, _step("manage_memory", {"operation": "schema.bind_project", "arguments": {
            "project": project, "target": self._target(number)}}, READ)]

    def binding(self, number: int) -> Steps:
        return self._bind(number)

    def binding_removed(self, number: int) -> Steps:
        """An unbind of what stood in the registry before the run, or of what the step before it bound."""
        steps = [] if self._bound and self._chance.random() < 0.5 else self._bind(number)
        target = steps[-1]["arguments"]["arguments"]["target"] if steps else self._bound.pop()
        return [*steps, _step("manage_memory", {"operation": "schema.unbind_project", "arguments": {"target": target}}, READ)]

    def registry(self, number: int) -> Steps:
        """A new word in a registry whose shipped entries are fixed, which the store may have words of its own in. Each third
        changes that word once more."""
        subject = ("document-forms", "sync-providers")[number % 2]
        key = f"invented-{number}"
        entry = {"label": f"Invented word {number}", "description": f"It stands for the invented thing number {number}."}
        if subject == "sync-providers":
            entry["attributes"] = {"value": f".invented-{number}/ID", "evidence": "root-entry"}

        def saved(change: dict[str, Any], read: dict[str, Any]) -> dict[str, Any]:
            return _step("manage_memory", {"operation": "schema.save", "detail": "full", "arguments": {
                "subject": subject, "why": _WHY, "proposal": {"upsert": {key: change}}, "expected_hash": read}}, READ)

        steps = [_step("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": subject}}, READ),
                 saved(entry, _reply(0, "content_hash"))]
        if number % 3 == 0:
            steps.append(saved({"label": f"Invented word {number}, changed"}, _reply(1, *_SAVED_REGISTRY, "content_hash")))
        return steps

    def registry_restored(self, number: int) -> Steps:
        """The registry as it stood before its last change, which the step before made."""
        steps = self.registry(number)
        last = len(steps) - 1
        return [*steps, _step("manage_memory", {"operation": "schema.restore", "detail": "full", "arguments": {
            "subject": steps[last]["arguments"]["arguments"]["subject"], "why": _WHY,
            "version": _reply(last, *_SAVED_REGISTRY, "history", "version"),
            "expected_hash": _reply(last, *_SAVED_REGISTRY, "content_hash")}}, READ)]


#: Where the full reply of a save of a registry says what it left.
_SAVED_REGISTRY = ("diagnostics", "leaf_result", "saved")
#: How many saves of each kind a round has. A round begins with one of each, so that a run that is cut short has them too.
_ROUND: dict[Callable[[_Draw, int], Steps], int] = {
    _Draw.observation: 20, _Draw.record: 5, _Draw.plan: 3, _Draw.note: 5, _Draw.episode: 5, _Draw.note_change: len(_EDITS),
    _Draw.record_change: 3, _Draw.plan_change: 3, _Draw.record_withdrawn: 1,
    _Draw.entity: 1, _Draw.accepted: 1, _Draw.classification: 1,
    _Draw.delete: 1, _Draw.recover: 1,
    _Draw.move: 1, _Draw.move_back: 1,
    _Draw.binding: 1, _Draw.binding_removed: 1,
    _Draw.registry: 1, _Draw.registry_restored: 1,
    _Draw.pack_export: 1,
    _Draw.source: 1, _Draw.source_file: 1, _Draw.evidence: 1, _Draw.evidence_file: 1,
    _Draw.note_replaced: 1,
}
ROUND = sum(_ROUND.values())
#: They come after every other case of a draw. Python re-reads the notes after a change in the schema folder and refuses the
#: next save of a page once, with `MUTATION_WARMING`. The engine does not, so the twins would part there.
_LAST = (_Draw.binding, _Draw.binding_removed, _Draw.registry, _Draw.registry_restored)


KINDS = tuple(kind.__name__ for kind in _ROUND)


def write(store: Path, seed: int, count: int, file: Path, only: Sequence[str] = ()) -> None:
    """Write the first ``count`` cases of the ``seed`` into ``file``, one round after the other, or of ``only`` some kinds."""
    round_ = {kind: times for kind, times in _ROUND.items() if not only or kind.__name__ in only}
    draw, chance = _Draw(store, seed), random.Random(seed)
    lines: list[tuple[bool, str]] = []
    while len(lines) < count:
        rest = [kind for kind, times in round_.items() for _ in range(times - 1)]
        chance.shuffle(rest)
        for kind in (*round_, *rest):
            number = 1000 + len(lines)
            steps = kind(draw, number)
            lines.append((kind in _LAST, json.dumps({"id": f"{steps[-1]['tool']}/{number}", "steps": steps}, ensure_ascii=False)))
    file.write_text("\n".join(line for _, line in sorted(lines[:count], key=lambda each: each[0])) + "\n", encoding="utf-8")
