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

from evermatter import vault
from evermatter.stored_rows import reader

from .cases import ANY, READ, CaseError

_ALONE = "An invented text for a comparison stands alone."
_WHY = "An invented reason for a comparison."
_RECORDS, _PLANNING = "records", "planning"
Steps = list[dict[str, Any]]


def _step(tool: str, arguments: dict[str, Any], expect: str = ANY) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments, "expect": expect}


def _reply(step: int, *path: str | int) -> dict[str, Any]:
    """This field of an earlier step's reply, as `cases.saves` reads it."""
    return {"$reply": [step, *path]}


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
        self._store, self._chance = store, random.Random(seed)
        self._collections: dict[str, list[tuple[str, dict[str, Any], bool]]] = {_RECORDS: [], _PLANNING: []}
        with closing(reader(store)) as conn:
            self._pages = [path for (path,) in conn.execute(
                "SELECT path FROM identities WHERE status = 'valid' AND '/' || path LIKE '%/Notes/%' ORDER BY path")]
            for kind, name, text, schema, filled in conn.execute(
                "SELECT c.type_name, c.collection_id, m.manifest_text, m.schema_json, EXISTS (SELECT 1 FROM item_rows r "
                "WHERE r.collection_id = c.collection_id AND r.retracted_txn IS NULL) "
                "FROM collections c JOIN collection_manifests m USING (collection_id, manifest_version) ORDER BY c.collection_id"
            ):
                self._collections[kind].append((name, _with_tables(json.loads(schema), text), bool(filled)))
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

    def note_replaced(self, number: int) -> Steps:
        """A page that stood there before the run, replaced by a new one."""
        page = self._page()
        return [_step("supersede_note", {
            "note": page, "title": f"Invented page {number}, which replaces another", "why": _WHY, "unlinked_reason": _ALONE,
            "content": f"An invented text number {number}, in place of an earlier one.\n\n"
                       f"## Observations\n\n- [finding] The invented rope number {number} was measured again #invented\n"})]

    def episode(self, number: int) -> Steps:
        return [_step("save_episode", {
            "subject": f"Invented subject {number}", "summary": f"An invented remark number {number}, which only compares a save.",
            "worked_on": ["Counted the invented ropes"], "decided": ["The ropes hang by length"]})]


#: How many saves of each kind a round has. A round begins with one of each, so that a run that is cut short has them too.
_ROUND: dict[Callable[[_Draw, int], Steps], int] = {
    _Draw.observation: 20, _Draw.record: 5, _Draw.plan: 3, _Draw.note: 5, _Draw.episode: 5, _Draw.note_change: 5,
    _Draw.record_change: 3, _Draw.plan_change: 3, _Draw.record_withdrawn: 1,
    _Draw.note_replaced: 1,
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
