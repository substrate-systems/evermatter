"""Draw saves for a run on a copy of a real store: invented texts, on the pages and collections that a seed picks there.

The case file that this makes names real pages and quotes a line of some, so it is as private as the copy itself.
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Callable
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from evermatter import entity_types, project_keys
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


def _step(tool: str, arguments: dict[str, Any], expect: str = ANY) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments, "expect": expect}


def _reply(step: int, *path: str | int) -> dict[str, Any]:
    """This field of an earlier step's reply, as `cases.saves` reads it."""
    return {"$reply": [step, *path]}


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


class _Draw:
    """One store's pages and collections, and the saves on them."""

    def __init__(self, store: Path, seed: int) -> None:
        self._store, self._chance = store, random.Random(seed)
        self._collections: dict[str, list[tuple[str, dict[str, Any], bool]]] = {_RECORDS: [], _PLANNING: []}
        with closing(reader(store)) as conn:
            self._pages = [path for (path,) in conn.execute(
                "SELECT path FROM identities WHERE status = 'valid' AND '/' || path LIKE '%/Notes/%' ORDER BY path")]
            self._entities = [path for (path,) in conn.execute(
                "SELECT path FROM identities WHERE status = 'valid' AND '/' || path LIKE '%/Entities/%/%' "
                "AND path NOT LIKE '%/index.md' ORDER BY path")]
            for kind, name, schema, filled in conn.execute(
                "SELECT c.type_name, c.collection_id, m.schema_json, EXISTS (SELECT 1 FROM item_rows r "
                "WHERE r.collection_id = c.collection_id AND r.retracted_txn IS NULL) "
                "FROM collections c JOIN collection_manifests m USING (collection_id, manifest_version) ORDER BY c.collection_id"
            ):
                self._collections[kind].append((name, json.loads(schema), bool(filled)))
            self._shelves = [path for path, text in conn.execute(
                "SELECT c.manifest_path, m.manifest_text FROM collections c JOIN collection_manifests m "
                "USING (collection_id, manifest_version) WHERE c.type_name = ? ORDER BY c.collection_id", (_RECORDS,))
                if not _BOUND.search(text)]
            registry = conn.execute("SELECT body FROM store_pages WHERE '/' || path LIKE '%/\\_Schema/project-keys.yaml' ESCAPE '\\'").fetchone()
        self._projects, self._bound = _registered(bytes(registry[0]).decode("utf-8")) if registry else ([], [])
        self._chance.shuffle(self._bound)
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

    def pack_export(self, number: int) -> Steps:
        """A pack of a collection that stands there, with a new skill that names it, or exported again in other words, so
        that its zip takes the place of the first one."""
        shelf = self._chance.choice(self._shelves) if self._shelves else None
        folder = self._pages[0].partition("Notes/")[0]
        skill = f"{folder}Skills/invented-tool-{number}/SKILL.md"
        has_skill = shelf is None or self._chance.random() < 0.5
        place = f"[[{shelf}]]" if shelf else "the shelf"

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
        return [export(f"Keeps the first invented tools of entry {number}."), last]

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


#: How many saves of each kind a round has. A round begins with one of each, so that a run that is cut short has them too.
_ROUND: dict[Callable[[_Draw, int], Steps], int] = {
    _Draw.observation: 20, _Draw.record: 5, _Draw.plan: 3, _Draw.note: 5, _Draw.episode: 5, _Draw.note_change: 5,
    _Draw.record_change: 3, _Draw.plan_change: 3, _Draw.record_withdrawn: 1,
    _Draw.entity: 1,
    _Draw.binding: 1, _Draw.binding_removed: 1,
    _Draw.pack_export: 1,
}
ROUND = sum(_ROUND.values())
#: They come after every other case of a draw. Python re-reads the notes after a change in the schema folder and refuses the
#: next save of a page once, with `MUTATION_WARMING`. The engine does not, so the twins would part there.
_LAST = (_Draw.binding, _Draw.binding_removed)


def write(store: Path, seed: int, count: int, file: Path) -> None:
    """Write the first ``count`` cases of the ``seed`` into ``file``, one round after the other."""
    draw, chance = _Draw(store, seed), random.Random(seed)
    lines: list[tuple[bool, str]] = []
    while len(lines) < count:
        rest = [kind for kind, times in _ROUND.items() for _ in range(times - 1)]
        chance.shuffle(rest)
        for kind in (*_ROUND, *rest):
            number = 1000 + len(lines)
            steps = kind(draw, number)
            lines.append((kind in _LAST, json.dumps({"id": f"{steps[-1]['tool']}/{number}", "steps": steps}, ensure_ascii=False)))
    file.write_text("\n".join(line for _, line in sorted(lines[:count], key=lambda each: each[0])) + "\n", encoding="utf-8")
