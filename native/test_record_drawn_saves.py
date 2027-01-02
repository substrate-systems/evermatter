"""What a row and a plan item hold, show and answer after a save of the engine, on drawn collections and calls.

The generator draws small collections and calls from a seed. Another writer changes rows, fields and linked pages between
the calls. Under pytest a Python server saves each call, and the engine saves it again on a copy of the store as it was at
that moment (`test_record_save_calls.Both`). Every table and every field of the reply must be equal. The other tests each
each notice one change of the engine.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_drawn_saves.py``. It takes the engine
from ``EVERMATTER_SAVE_TEST_BINARY``. ``DRAWN_SEEDS=1:9`` and ``DRAWN_CASES=6`` draw more.

``python native/test_record_drawn_saves.py hunt <seed> <collections> <saves> <nested or root> <new folder>`` serves the same calls
twice through the public door, as `write_conformance --candidate served` does, with the engine of
``EVERMATTER_READ_ENGINE_BINARY`` running on between the calls and the other writer also between its plan and its commit.
It compares the files and the log lines too, and takes much longer. Everything is invented.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent.parent / name) for name in ("benchmarks", "src")]

import pytest  # noqa: E402
from write_conformance import between, cli  # noqa: E402
from write_conformance.cases import OPEN, READ, SAVED, TIDE, Case, Replies, Step  # noqa: E402

pytestmark = pytest.mark.timeout(900)  # without a named test binary, cargo makes one first

if __name__ != "__main__":  # a process of the longer run serves its own vault
    from test_record_save_calls import (  # noqa: F401
        LEDGER,
        LEDGER_FIELDS,
        PHASE,
        UPKEEP,
        Both,
        binary,
        both,
        change_item,
        change_row,
        coordinator_url,
        manifest,
        new_item,
        new_row,
        ref,
        run,
        save,
        told,
        upkeep,
        vault_root,
    )

WHY = "An invented turn."
AGREED = {"commitment": "committed", "horizon": "quarter"}

# --- values, of which many are ones that a reader or a writer of text, numbers or dates takes for another -----------------

TEXTS = ["Quay lamp", "quay lamp", " Quay lamp", "Quay lamp ", "\u00c9tude pier", "E\u0301tude pier", "\ufb01n buoy", "", " ", "one\ntwo",
         "one\n\n  two\n", "- item", "# note", "key: value", '"quoted" text', "~", "null", "yes", "true", "0x1F", "1e3", "12:30:45",
         "2026-01-02", "012", "1_000", "=", "@at", "[a, b]", "---", "a\n---\nb", "a # b", "?", "\U0001f6a2 ship", "\u05e9\u05dc\u05d5\u05dd",
         "\u65e5\u672c \u8a9e", "\u00a0", "a\u00a0b", "x" * 90 + " " + "y" * 90, "word " * 40 + "\n  tail", "[[Quay lamp]]", "\u00df street", "9" * 30,
         "a\tb", "a\r\nb", "\u2028", "\ufeffx", "Zebra crossing", "apple pie", "*bold* | <b>", "\\ back", "\u0130stanbul"]
DATES = ["2026-01-02", "2026-03-02", "2026-03-08", "2026-03-09", "2026-03-10", "2026-03-11", "2025-12-28", "2025-12-29", "2024-02-29", "2027-01-01",
         "0001-01-01", "9999-12-31", "20260102", "2026-W01-1", "2026-02-30", "2026-3-1", "2026-01-02T00:00:00Z"]
TIMES = ["2026-03-01T23:30:00Z", "2026-03-02T00:00:00+14:00", "2026-03-08T12:00:00.5-03:00", "2026-03-29T02:30:00+01:00", "2026-10-25T02:30:00+02:00",
         "2025-12-31T23:59:59.999999Z", "2026-01-01T00:00:00-00:00", "2026-03-02T10:00:00", "2026-03-02 10:00:00Z", "2026-03-02T10:00Z",
         "2026-03-02T10:00:00.1234567Z", "0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00", "2026-03-02T24:00:00Z", "2026-03-02"]
NUMBERS = [0, 1, 3, 2.5, -2.5, 0.1, 0.2, 0.1 + 0.2, 1 / 3, 1.0, 0.0, -0.0, 100, 1200.0, 1e-4, 9.9e-5, 1e15, 1e16, 2**53 + 1, 2**63, 5e-324, 1e300,
           123456789012345.6, "1.5", True, 65_537 / 131_072]
WHOLES = [0, 1, 7, -3, 40, 2**31, 2**53 + 1, 2**63 - 1, -(2**63), 2**63, 10**30, 1.0, "3", True]
CHOICES = [["sloop", "ketch", "Ketch", "yes", ""], [2, 2.5, "2", True, 0, False], ["caf\u00e9 bar", "cafe\u0301 bar"], [1.5, "none", 10**6]]
ZONES = ["+02:00", "-05:00", "+00:00", "Z", "+23:59", "somewhere"]
#: How many values of each pool are ordinary ones.
CALM = {"string": 6, "date": 9, "datetime": 7, "number": 14, "integer": 8}
POOLS = {"string": TEXTS, "date": DATES, "datetime": TIMES, "number": NUMBERS, "integer": WHOLES}
REDUCTIONS = {"number": ["count", "sum", "avg", "min", "max", "latest"], "integer": ["count", "sum", "avg", "min", "max", "latest"],
              "boolean": ["count", "latest"]}
PLAN = {name: {"type": "string"} for name in ("kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "area", "parent")}
#: The pages that rows link to. Each keeps its id through every new name.
PAGES = {"Quay sketch": "The lamp stands left.", "Sluice sketch": "The gate stands open.", "Mole sketch": "The stones lie loose."}
_NAMES = ["Wharf", "Anchor", "Marsh", "Beacon", "Tiller", "Eider", "Zephyr", "Cobble", "Oakum", "Jetty", "Dory", "Sluice"]


#: The mark of how far the count of what is due follows the saves. A timer writes it, up to ten seconds after a save.
LATE = '".due-state-covered.json"'
#: When a file was written, and the digest over that and the columns beside it, which are compared on their own.
WRITTEN_AT = ("context-catalogue.sqlite/entries.source_signature", "context-catalogue.sqlite/entries.entry_digest")
#: What a page remembers of the page before it. Between two commits with no pause the projector may render once or twice.
HURRIED = ("install_json.previous_p", "install_json.source_", "reserved-identity-generations")


class Act:
    """What another writer does. It picks its own row or page when its turn comes, alike in both twins."""

    def __init__(self, do: Callable[[Any], None]) -> None:
        self.do = do


def _row(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


class Collection:
    """One collection with its calls. Whatever a call needs of the store it takes from the earlier replies."""

    def __init__(self, seed: str, number: int, *, is_plan: bool) -> None:
        self.draw = random.Random(seed)
        self.later = random.Random(f"{seed} later")  # for what is only drawn when a call is served
        self.is_plan, self.number = is_plan, number
        self.title = f"{_NAMES[number % len(_NAMES)]} {'aims' if is_plan else 'ledger'} {number}"
        self.identity = f"00000000-0000-4000-8000-0000000{number:05x}"
        self.calm = self.draw.choice([0.93, 0.98, 0.995])
        self.ids: list[str] = []
        self.gone: list[dict[str, Any]] = []
        self.sent: dict[str, dict[str, Any]] = {}
        self.moves: list[tuple[str, str]] = []
        self.held: list[tuple[str, dict[str, Any], str]] = []
        self.asked: dict[int, dict[str, Any]] = {}
        self.read = 0
        self.path = ""
        self.key = ["title"] if is_plan else ["vessel"]
        self.fields = self._plan_fields() if is_plan else self._row_fields()
        self.head = self._head()

    # --- what the manifest says

    def _row_fields(self) -> dict[str, Any]:
        draw = self.draw
        fields: dict[str, Any] = {
            "tons": {"type": "number"}, "crew": {"type": "integer"}, "afloat": {"type": "boolean"}, "built": {"type": "date"},
            "moored": {"type": "datetime"}, "rig": {"type": "enum", "enum": draw.choice(CHOICES)}, "note": {"type": "string"},
            "berths": {"type": "array", "items": {"type": draw.choice(["string", "number", "date", "integer"])}},
            "keeper": {"type": "object", "properties": {"name": {"type": "string", "required": True}, "since": {"type": "date"}}},
            "Zone": {"type": "date"}, "caf\u00e9": {"type": "string"}, "care": {"type": "link"}, "zz top": {"type": "number"},
            "papers": {"type": "array", "items": {"type": "link"}}, "ballast": {"type": "number", "unit": "kilogram"},
            "tags": {"type": "array", "items": {"type": "string"}}, "classes": {"type": "array", "items": {"type": "string"}},
            "sensitivity": {"type": "array", "items": {"type": "string"}}, "anchor": {"type": "datetime", "offset": "shift"}}
        kept = [name for name in draw.sample(list(fields), draw.randrange(6, 13)) if name != "ballast" or draw.random() < 0.15]
        if "anchor" in kept:
            fields["shift"] = {"type": "string"}
            kept.append("shift")
        made = {"vessel": {"type": "string", "required": True}, **{name: fields[name] for name in kept}}
        plain = [name for name in kept if fields[name]["type"] in ("string", "number", "integer", "boolean", "date", "datetime", "enum")
                 and "unit" not in fields[name]]
        if plain and draw.random() < 0.4:
            self.key = [*draw.sample(plain, min(len(plain), draw.randrange(1, 3))), "vessel"]
        names = list(made)
        draw.shuffle(names)
        return {name: made[name] for name in names}

    def _plan_fields(self) -> dict[str, Any]:
        draw = self.draw
        texts = {"type": "array", "items": {"type": "string"}}
        more = {"due": {"type": draw.choice(["date", "datetime"])}, "put_off": {"type": "date"}, "assignee": {"type": "string"},
                "weight": {"type": "number"}, "tags": texts, "motivation": texts, "results": {"type": "array", "items": {"type": "link"}}}
        kept = draw.sample(list(more), draw.randrange(2, 8))
        if draw.random() < 0.6:
            more |= {"window_start": {"type": "date"}, "window_end": {"type": "date"}}
            kept += ["window_start", "window_end"]
        names = [*PLAN, *kept]
        draw.shuffle(names)
        return {"title": {"type": "string", "required": True}, **{name: {**PLAN, **more}[name] for name in names}}

    def _head(self) -> dict[str, Any]:
        draw, head = self.draw, {}
        kinds = {name: spec["type"] for name, spec in self.fields.items()}
        if self.is_plan:
            if "due" in kinds and draw.random() < 0.7:
                head["dated"] = {"due": "due"}
                if "assignee" in kinds and "put_off" in kinds:
                    head["follow_up"] = {"owner": "assignee", "deferred_until": "put_off", "vault_owner_default": True}
            return head
        days = [name for name, kind in kinds.items() if kind in ("date", "datetime")]
        if days and draw.random() < 0.7:
            roles = draw.choice([["due"], ["starts", "ends"], ["starts", "due", "ends"]])
            head["dated"] = dict(zip(roles, draw.sample(days, len(days)), strict=False))
        if days and draw.random() < 0.7:
            head["rollups"] = self._totals(kinds, days)
        if draw.random() < 0.4:
            head["views"] = {"Large crews": {"query": {"columns": ["vessel"]}}}
        if draw.random() < 0.2:
            head["sensitivity"] = ["identity"]
        return head

    def _totals(self, kinds: dict[str, str], days: list[str]) -> dict[str, Any]:
        draw, found = self.draw, {}
        for number in range(draw.randrange(1, 4)):
            day = draw.choice(days)
            others = [name for name, kind in kinds.items() if name != day and kind not in ("array", "object") and "unit" not in self.fields[name]]
            values = {}
            for name in draw.sample(others, min(len(others), draw.randrange(4))):
                ops = REDUCTIONS.get(kinds[name], ["count", "min", "max", "latest"])
                values[name] = draw.sample(ops, draw.randrange(1, len(ops) + 1))
            found[f"total_{number}"] = {"bucket": draw.choice(["day", "week"]), "timestamp": day,
                                        "group_by": draw.sample(others, min(len(others), draw.choice([0, 0, 1, 2]))), "values": values}
        return found

    def manifest(self) -> str:
        head = "".join(f"{name}: {_row(value)}\n" for name, value in self.head.items())
        fields = "".join(f"    {_row(name)}: {_row(spec)}\n" for name, spec in self.fields.items())
        return (f"---\ntype: collection\nexomem_id: {self.identity}\ntitle: {self.title}\n"
                f"semantic_profile: {'planning' if self.is_plan else 'records'}\ncollection_version: 1\nschema_version: 1\n"
                f"lifecycle: active\nstorage: {{strategy: sqlite, source: Items, format_version: 1}}\n{head}"
                f"item_schema:\n  natural_key: {_row(self.key)}\n  fields:\n{fields}---\n")

    # --- what a call says

    def value(self, name: str, spec: dict[str, Any]) -> Any:
        draw = self.later
        kind, is_calm = spec["type"], draw.random() < self.calm
        if draw.random() < 0.06:
            return None
        if name == "shift":
            return draw.choice(ZONES[:4] if is_calm else ZONES)
        if name in ("sensitivity", "classes"):
            return draw.sample(["identity", "financial"] if is_calm else ["Identity", "unheard", " identity"], draw.randrange(3 if is_calm else 2))
        if kind == "link":
            names = [f"[[{page}]]" for page in PAGES] + [f"evermatter://memory/{_page_id(number)}" for number in range(len(PAGES))]
            return draw.choice(names if is_calm else [*names, "[[Quay sketch#Heading]]", "[[No such page]]", f"[[{TIDE}|the log]]", "https://example.org/a", "plain"])
        if kind == "enum":
            return draw.choice([*spec["enum"], *([] if is_calm else ["outside"])])
        if kind == "boolean":
            return draw.random() < 0.5 if is_calm else draw.choice([1, "true"])
        if name == "motivation":
            return [f"evermatter://memory/{_page_id(draw.randrange(len(PAGES)))}" for _ in range(draw.randrange(3))] if is_calm else ["[[Quay sketch]]"]
        if kind == "array":
            made = [self.value("", spec["items"]) for _ in range(draw.randrange(4))]
            return [each for each in made if each is not None] if is_calm else made
        if kind == "object":
            return {"since": self.value("", {"type": "date"}), "name": draw.choice(TEXTS[:4])} if is_calm else {"zz": -0.0, "name": "x"}
        return draw.choice(POOLS[kind][:CALM[kind]] if is_calm else POOLS[kind])

    def some(self, low: int, high: int) -> dict[str, Any]:
        names = [name for name in self.fields if name not in ("vessel", *PLAN, "title")]
        chosen = self.later.sample(names, min(len(names), self.later.randrange(low, high)))
        return {name: self.value(name, self.fields[name]) for name in chosen}

    def when(self) -> dict[str, Any]:
        draw = self.later
        if self.is_plan or draw.random() < 0.55:
            return {}
        if draw.random() > self.calm:
            return {"effective_at": draw.choice(["2026-03-12", "2026-02-30", "1969-07-20", "2026-02-01T10:00:00"])}
        return {"effective_at": draw.choice(["2026-01-05", "2026-02-01", "2026-02-01T10:00:00Z", "2026-02-01T10:00:00.25+02:00", "2026-03-09", "2026-03-10",
                                             "2026-03-10T09:00:00Z"])}

    def extra(self, *, has_body: bool = True) -> dict[str, Any]:
        draw, more = self.later, {}
        if has_body and draw.random() < 0.25:
            more["body"] = draw.choice([*TEXTS, "Seen from the pier.\r\n\n[[Quay sketch]] e\u0301 `<b>`\n", "line\n" * 50])
        if draw.random() < 0.3:
            more["detail"] = draw.choice(["full", "compact"])
        return more

    def plan_item(self, *, is_new: bool) -> dict[str, Any]:
        draw, made = self.later, self.some(0, 4)
        if draw.random() < 0.88:
            if is_new:
                kind, above = draw.choice([("outcome", ""), ("initiative", "outcome"), ("initiative", "outcome"), ("work-item", "initiative")])
                ups = [row for row in self.ids if self.sent.get(row, {}).get("kind") == above]
                made |= {"kind": kind if ups else "outcome", **draw.choice([
                    {}, {"status": "active", **AGREED}, {"status": "active", **AGREED}, {"status": "waiting", **AGREED},
                    {"status": "planned", "commitment": "considering", "horizon": "month"}, {"status": "completed", **AGREED}, {"status": "cancelled"}])}
                if ups and draw.random() < 0.95:
                    made["parent"] = self._ref(draw.choice(ups))
            else:
                made |= draw.choice([{"priority": "high"}, {"priority": "low"}, {"status": "active", **AGREED}, {"status": "completed"},
                                     {"lifecycle": "archived"}, {"lifecycle": "active"}, {"health": "at-risk"}, {}])
        else:
            for name, values in {"kind": ["outcome", "initiative", "area", "phase", None], "priority": ["urgent", None], "status": ["sunk", None],
                                 "health": [None, "on-track"], "parent": [None, ""], "area": [None, ""]}.items():
                if draw.random() < 0.25:
                    made[name] = draw.choice(values)
            if self.ids and draw.random() < 0.4:
                made[draw.choice(["parent", "area"])] = self._ref(draw.choice(self.ids))
        if is_new or draw.random() < 0.15:
            made["title"] = f"{draw.choice(TEXTS[:7])} {draw.randrange(60)}"
        return made

    def _ref(self, row: str) -> str:
        return f"evermatter://plan/{self.identity}/{row.partition('@')[0]}"

    def mixed(self, values: dict[str, Any]) -> dict[str, Any]:
        """The same values in another order: a caller sends the names as they come."""
        items = list(values.items())
        self.later.shuffle(items)
        return dict(items)

    def catch_up(self, replies: Replies) -> None:
        """Take from the replies since the last call how each row is named now."""
        for at in range(self.read, len(replies)):
            reply, asked = replies[at], self.asked.get(at, {})
            if not isinstance(reply, dict):
                continue
            if isinstance(reply.get("rows"), list) and asked.get("lists"):
                self.ids = [row["id"] for row in reply["rows"] if isinstance(row.get("id"), str)]
            elif isinstance(reply.get("id"), str) and "error" not in reply and "tool" in asked:
                if asked.get("record") in self.ids:
                    self.ids.remove(asked["record"])
                if asked["tool"] == "retract":
                    self.gone.append(self.sent.get(asked["record"], {}))
                else:
                    self.ids.append(reply["id"])
                    self.sent[reply["id"]] = {**self.sent.get(asked.get("record"), {}), **asked["values"]}
                    if isinstance(reply.get("timeline"), dict) and "transition_id" in reply["timeline"]:
                        self.moves.append((reply["id"], reply["timeline"]["transition_id"]))
            retry = (reply.get("error") or {}) if isinstance(reply.get("error"), dict) else {}
            held = ((retry.get("retry") or {}).get("arguments") or {}).get("held")
            if held and "tool" in asked:
                self.held.append((asked["tool"], asked, held))
        self.read = len(replies)

    # --- the calls

    def add(self, replies: Replies) -> dict[str, Any]:
        self.catch_up(replies)
        draw = self.later
        args = {"collection": self.title, "why": WHY, **self.extra(), **self.when()}
        if self.is_plan:
            item = self.plan_item(is_new=True)
        elif self.gone and draw.random() < 0.5:
            item = {**draw.choice(self.gone), **self.some(0, 3)}  # a row that was taken back comes back
        else:
            item = {**{name: self.value(name, self.fields[name]) for name in self.key if draw.random() < 0.95}, **self.some(2, 8),
                    "vessel": f"{draw.choice(TEXTS[:7])} {draw.randrange(12)}"}
        held = [entry for entry in self.held if entry[0] == "add_record"]
        if held and draw.random() < 0.5:
            self.held.remove(held[-1])
            args, item = {**args, "held": held[-1][2]}, {**self.some(1, 5), **({"vessel": "Mended barge"} if draw.random() < 0.3 else {})}
        elif not self.is_plan and draw.random() < 0.07:
            item["wood"], args["options"] = "ash", {"new_fields": ["wood"]}
        self.asked[len(replies)] = {"tool": "add_plan_item" if self.is_plan else "add_record", "values": item}
        return {**args, "item": self.mixed(item)}

    def edit(self, replies: Replies) -> dict[str, Any]:
        self.catch_up(replies)
        draw = self.later
        row = draw.choice(self.ids) if self.ids else f"{self.identity}@{'0' * 64}"
        args = {"collection": self.title, "why": WHY, "plan_item" if self.is_plan else "record": row,
                **self.extra(has_body=self.is_plan), **self.when()}
        known = self.sent.get(row, {})
        again = {name: known[name] for name in draw.sample(sorted(known), min(len(known), 2))} if draw.random() < 0.3 else {}
        if self.is_plan:
            if draw.random() < 0.3:
                args.pop("body", None)
                args["status"] = draw.choice(["active", "waiting", "completed", "cancelled", "planned", "candidate", "blocked", "sunk"])
                changes = {"status": args["status"]}
            else:
                changes = {**again, **self.plan_item(is_new=False)}
        else:
            changes = {**again, **self.some(1, 5)}
            if draw.random() < 0.12:
                changes["vessel"] = f"{draw.choice(TEXTS[:7])} {draw.randrange(12)}"
            held = [entry for entry in self.held if entry[0] == "edit_record"]
            mine = [move for name, move in self.moves if name == row]
            if held and draw.random() < 0.5:
                self.held.remove(held[-1])
                args["held"] = held[-1][2]
            elif mine and draw.random() < 0.3:
                args["options"] = {"corrects": draw.choice(mine)}
            elif draw.random() < 0.08:
                args["options"] = {"delete_fields": [draw.choice([name for name in self.fields if name not in changes and name != "vessel"] or ["note"])]}
        self.asked[len(replies)] = {"tool": "edit_plan_item" if self.is_plan else "edit_record", "values": changes, "record": row}
        return args if "status" in args else {**args, "changes": self.mixed(changes)}

    def retract(self, replies: Replies) -> dict[str, Any]:
        self.catch_up(replies)
        row = self.later.choice(self.ids) if self.ids else f"{self.identity}@{'0' * 64}"
        self.asked[len(replies)] = {"tool": "retract", "values": {}, "record": row}
        return {"operation": "records.retract", "arguments": {"collection": self.title, "item_id": row, "why": WHY}}

    def query(self, replies: Replies) -> dict[str, Any]:
        self.catch_up(replies)
        self.asked[len(replies)] = {"lists": True}
        return {"collection": self.title, "limit": 50}

    def filtered(self, replies: Replies) -> dict[str, Any]:
        self.catch_up(replies)
        name = self.later.choice([name for name, spec in self.fields.items() if spec["type"] not in ("array", "object")])
        return {"collection": self.title, "sort_by": name, "descending": self.later.random() < 0.5}

    def revised(self, replies: Replies) -> dict[str, Any]:
        """The fields or the totals change between two calls, by a revision that Python alone makes."""
        self.catch_up(replies)
        self.change_fields()
        guards = replies[-1].get("lifecycle_guards", {}) if isinstance(replies[-1], dict) else {}
        return {"operation": f"{self._family}.revise", "arguments": {
            "collection": self.title, "why": WHY, "manifest_text": self.manifest(), **guards}}

    @property
    def _family(self) -> str:
        return "plans" if self.is_plan else "records"

    def change_fields(self) -> None:
        draw = self.later
        for name in ("wood",):  # a call may have added it, and a revision takes no field away
            self.fields.setdefault(name, {"type": "string"})
        self.fields.setdefault(f"mast {len(self.fields)}", {"type": draw.choice(["string", "number", "date"])})
        if not self.is_plan and "rollups" in self.head:
            kinds = {name: spec["type"] for name, spec in self.fields.items()}
            self.draw = draw
            self.head["rollups"] = self._totals(kinds, [name for name, kind in kinds.items() if kind in ("date", "datetime")])

    def create(self, replies: Replies) -> dict[str, Any]:
        above = replies[0]["path"].partition("Insights/")[0].removesuffix("Notes/")
        self.path = f"{above}{'Planning' if self.is_plan else 'Records'}/{self.title}/_collection.md"
        return {"operation": f"{self._family}.create", "arguments": {
            "manifest_path": self.path, "manifest_text": self.manifest(), "why": WHY}}

    # --- the other writer

    def other(self) -> Act:
        return Act(self.draw.choice([self._other_row, self._other_row, self._other_edit, self._other_page, self._other_page, self._other_fields, self._other_rules]))

    def _of(self, writer: Any) -> list[str]:
        return [key for (key,) in writer.connection.execute(
            "SELECT item_key FROM items WHERE collection_id=? ORDER BY item_key", (self.identity,)).fetchall()]

    def _other_row(self, writer: Any) -> None:
        item = {**self.some(1, 4), self.key[-1]: f"Foreign hull {self.later.randrange(1000)}"}
        writer.append_record(self.identity, item=item, why="Another hand.")

    def _other_edit(self, writer: Any) -> None:
        if rows := self._of(writer):
            key = self.later.choice(rows)
            container, version = writer.current_guards(self.identity, key)
            changes = {"priority": self.later.choice(["high", "low"])} if self.is_plan else self.some(1, 3)
            writer.update_record(self.identity, item_key=key, changes=changes, expected_container_hash=container,
                                 expected_item_version=version, why="Another hand.")

    def _other_fields(self, writer: Any) -> None:
        self.change_fields()
        current = writer._collection(self.identity)[1]
        writer.revise_collection(self.identity, manifest_text=self.manifest(), expected_manifest_hash=current.manifest_version.hash,
                                 expected_container_hash=writer.current_guards(self.identity)[0], why="Another hand.")

    def _other_page(self, writer: Any) -> None:
        """A page that rows link to gets another name, a twin of the same name, or is gone and comes back."""
        from write_conformance.cases import Edit

        from evermatter.vault_store import write

        number = self.later.randrange(len(PAGES))
        title, text = list(PAGES.items())[number]
        held = writer.connection.execute(
            "SELECT path, CAST(body AS TEXT) FROM store_pages WHERE CAST(body AS TEXT) LIKE ?", (f"%evermatter_id: {_page_id(number)}%",)).fetchall()
        if not held:
            edit = Edit(f"{title} {self.later.randrange(99)}", None, _page(number))
        else:
            file = Path(held[0][0]).stem
            old = held[0][1].split("title: ", 1)[1].split("\n", 1)[0]
            in_place = [Edit(file, f"title: {old}\n", f"title: {title} {self.later.randrange(3)}\n"), Edit(file, f"title: {old}\n", f"title: {title}\n"),
                        Edit(f"yard {self.later.randrange(99)}", None, _page(16 + self.later.randrange(4000), title))]
            # A page that is gone or that has moved leaves every link by title to Python, so only some collections see one.
            edit = self.later.choice(in_place if self.number % 4 else [Edit(file, text, f"{text} It rains.", f"{title} {self.later.randrange(99)}"), Edit(file, text, f"{text} It rains.", title),
                                      Edit(file), Edit(f"yard {self.later.randrange(99)}/{title}", None, _page(16 + self.later.randrange(4000), title))])
            if edit.to == file:
                edit = edit._replace(to=None)
        write.commit(writer, between._change(writer.connection, [edit]))

    def _other_rules(self, writer: Any) -> None:
        """The vault gives its plans another rule for the parent of a work item."""
        from evermatter.kbdir import managed_join
        from evermatter.vault_store import write

        parents = self.later.choice(["initiative", "outcome", "initiative, outcome"])
        rules = f"schema_version: 1\nentries:\n  kind.work-item:\n    attributes: {{parents: [{parents}]}}\n"
        put = write.PagePut(managed_join("_Schema/planning-values.yaml"), rules.encode())
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "another writer", puts=(put,)))

    def steps(self, count: int) -> list[Step]:
        draw = self.draw
        query = "query_plan_items" if self.is_plan else "query_records"
        adds, edits = ("add_plan_item", "edit_plan_item") if self.is_plan else ("add_record", "edit_record")
        made = [Step("read_page", {"page": TIDE}, READ), Step("manage_memory", self.create, READ), Step(query, self.query, READ)]
        saves = 0
        while saves < count:
            dice = draw.random()
            meanwhile = tuple(self.other() for _ in range(draw.choice([1, 1, 2]))) if draw.random() < 0.18 and saves else ()
            if saves < 3 or dice < 0.36:
                made.append(Step(adds, self.add, SAVED, meanwhile=meanwhile))
            elif dice < 0.84 or self.is_plan and dice < 0.9:
                made.append(Step(edits, self.edit, SAVED, meanwhile=meanwhile))
            elif dice < 0.94 and not self.is_plan:
                made.append(Step("manage_memory", self.retract, SAVED, meanwhile=meanwhile))
            elif dice < 0.965:
                made += [Step("inspect_memory", {"operation": f"{self._family}.inspect", "arguments": {"collection": self.title}}, READ),
                         Step("manage_memory", self.revised, READ), Step(query, self.query, READ)]
                continue
            else:
                made.append(Step(query, self.query if draw.random() < 0.6 else self.filtered, READ))
                continue
            saves += 1
            if meanwhile:
                made.append(Step(query, self.query, READ))
        return [*made, Step(query, self.query, READ), Step(query, self.filtered, READ), Step("recall_context", {"turn": "What is due?"}, READ),
                Step("search_memory", {"query": "quay lamp barge"}, READ)]


def _page_id(number: int) -> str:
    return f"00000000-0000-4000-8000-0000000a{number:04x}"


def _page(number: int, title: str | None = None) -> str:
    name, text = list(PAGES.items())[number % len(PAGES)]
    return (f"---\ntype: insight\ntitle: {title or name}\nevermatter_id: {_page_id(number)}\n---\n\n# {title or name}\n\n{text}\n")


def _others(writer: Any, acts: Any) -> None:
    """Let another writer act. What Python refuses there it refuses in both twins."""
    from evermatter.governance import principal

    for act in acts:
        try:
            with principal.library_scope():
                act.do(writer)
            print("another writer:", act.do.__name__)
        except Exception as error:  # noqa: BLE001
            print("another writer was refused:", act.do.__name__, type(error).__name__, str(error)[:200])


def drawn(seed: int, collections: int, saves: int) -> list[Case]:
    """The cases of a seed. The first gives the vault the pages that rows link to."""
    first = Collection(f"{seed} pages", 0xF00, is_plan=False)

    def pages(writer: Any) -> None:
        from write_conformance.cases import Edit

        from evermatter.vault_store import write

        write.commit(writer, between._change(writer.connection, [Edit(name, None, _page(number)) for number, name in enumerate(PAGES)]))

    steps = first.steps(3)
    at = next(at for at, step in enumerate(steps) if step.tool == "add_record")
    steps[at] = steps[at]._replace(meanwhile=(Act(pages),))
    cases = [Case("add_record/pages", steps)]
    for number in range(collections):
        one = Collection(f"{seed} {number}", 16 * (seed % 4096) + number, is_plan=number % 5 in (1, 3))
        cases.append(Case(f"{'plan' if one.is_plan else 'record'}/{seed}_{number}", one.steps(saves)))
    return cases


# --- the calls of a seed, one by one ---------------------------------------------------------------------------------------


class Door:
    """The public tools of Python. The proof's name of a save by `manage_memory` is the engine's."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def __getattr__(self, name: str) -> Any:
        return getattr(self.client, name)

    async def call_tool(self, tool: str, args: dict[str, Any], **more: Any) -> Any:
        return await self.client.call_tool("manage_memory" if tool == "change_records" else tool, args, **more)


async def served(both: Both, case: Case) -> None:
    """Serve the steps of one case by Python, and keep each save for the engine."""
    replies: list[Any] = []
    for step in case.steps:
        args = step.arguments(replies) if callable(step.arguments) else step.arguments
        if step.meanwhile:  # between two calls: what comes between plan and commit is for the longer run
            await asyncio.to_thread(between.before, both.root, step.meanwhile)
        if step.expect == READ:
            replies.append((await both.server.call_tool(step.tool, args, raise_on_error=False)).structured_content)
            continue
        if "new_fields" in args.get("options", {}):  # Python stores such a save in two turns, and this proof copies one
            args = {name: value for name, value in args.items() if name != "options"}
            args["item"] = {name: value for name, value in args["item"].items() if name != "wood"}
        await both.ask("change_records" if step.tool == "manage_memory" else step.tool, args)
        replies.append(both.calls[-1][3][0])


SEEDS = range(*map(int, os.environ.get("DRAWN_SEEDS", "5:6").split(":")))


@pytest.mark.parametrize("seed", SEEDS)
def test_rows_and_plan_items_of_a_seed_are_stored_as_python_stores_them(both: Both, binary: str, seed: int, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Collections with totals, views, links, classes and keys of several fields, and another writer who changes rows,
    fields, linked pages and the rules for plans between the calls. A row, a total, an agenda or an answer that differs
    from Python's is one that a person reads wrongly after a save that was reported as made."""
    count = int(os.environ.get("DRAWN_CASES", "2"))
    monkeypatch.setattr(between, "_commit", _others)

    async def body(both: Both) -> None:
        both.server = Door(both.server)
        page = f"{both.records.removesuffix('Records')}Notes/Insights/{TIDE}.md"
        await asyncio.to_thread(save, both.root, page, _page(0, TIDE).replace(_page_id(0), _page_id(9)))
        for case in drawn(seed, count, int(os.environ.get("DRAWN_SAVES", "9"))):
            await served(both, case)

    differs = Both._difference  # noqa: SLF001

    def compared_too(self: Both, name: str, python: dict[str, Any], ours: dict[str, Any], is_built: bool) -> str:
        """Neither side has advice beside a row that is taken back, so its answer has no mark for it to take off."""
        if python["leaf_result"]["operation"] == "retract":
            ours = {**ours, "_worker_advice_unavailable": []}
        return differs(self, name, python, ours, is_built)

    monkeypatch.setattr(Both, "_difference", compared_too)
    run(both, body)
    asked = both.answers(binary)
    tally = Counter((each.tool, each.is_saved, each.made.get("refused", "saved")) for each in asked)
    print(json.dumps({" ".join(map(str, name)): number for name, number in sorted(tally.items())}))
    if "DRAWN_SEEDS" in os.environ:  # what the engine leaves to Python though Python saves it
        for each in asked:
            if each.is_saved and "refused" in each.made:
                print("left to Python:", each.tool, each.made["refused"], json.dumps(each.args, ensure_ascii=False))
    assert not told(asked), told(asked)
    compared = Counter(tool for (tool, is_saved, made), number in tally.items() for _ in range(number) if is_saved and made == "saved")
    assert compared["add_record"] and compared["edit_record"] and compared["add_plan_item"] and compared.total() >= 8, tally


# --- single changes of the engine ------------------------------------------------------------------------------------------


def _same(both: Both, binary: str, saved: list[bool]) -> None:  # noqa: F811
    asked = both.answers(binary)
    assert not told(asked), told(asked)
    assert [each.is_saved for each in asked] == saved
    assert ["refused" not in each.made for each in asked] == saved


def test_an_item_that_was_laid_away_comes_back_only_under_the_present_rules(both: Both, binary: str) -> None:  # noqa: F811
    """The vault gives its own kind of item a stricter rule for the parent while an item of that kind is laid away.
    Python refuses to make it active again under the old parent. An engine that looks at the rule only for a new kind or
    parent stores an active item that breaks the vault's rule, and says "saved"."""
    async def body(both: Both) -> None:
        rules = f"{both.plans.removesuffix('Planning')}_Schema/planning-values.yaml"
        await asyncio.to_thread(save, both.root, rules, PHASE.format("outcome, phase"))
        await both.create(UPKEEP, upkeep(), plan=True)
        above = await new_item(both, "Reopen the slipway", kind="outcome", status="active", **AGREED)
        old = await new_item(both, "Clear the silt", kind="phase", parent=ref(above), status="completed", **AGREED)
        await change_item(both, old, changes={"lifecycle": "archived"})
        await asyncio.to_thread(save, both.root, rules, PHASE.format("phase"))
        await change_item(both, old, changes={"priority": "high"})
        await change_item(both, old, changes={"lifecycle": "active"})

    run(both, body)
    _same(both, binary, [True, True, True, True, False])


def test_an_idea_becomes_a_promise_only_under_the_present_rules(both: Both, binary: str) -> None:  # noqa: F811
    """An item is only an idea when the vault gives its kind a stricter rule for the parent. Python refuses to make the
    idea a promise under the old parent. An engine that looks at the rule only for a new kind, a new parent or an item
    that comes back stores a promise that breaks the vault's rule, and says "saved"."""
    async def body(both: Both) -> None:
        rules = f"{both.plans.removesuffix('Planning')}_Schema/planning-values.yaml"
        await asyncio.to_thread(save, both.root, rules, PHASE.format("outcome, phase"))
        await both.create(UPKEEP, upkeep(), plan=True)
        above = await new_item(both, "Reopen the slipway", kind="outcome", status="active", **AGREED)
        idea = await new_item(both, "Clear the silt", kind="phase", parent=ref(above), status="candidate")
        await asyncio.to_thread(save, both.root, rules, PHASE.format("phase"))
        await change_item(both, idea, changes={"priority": "high"})
        await change_item(both, idea, changes={"status": "planned", **AGREED})

    run(both, body)
    _same(both, binary, [True, True, True, False])


def test_a_plan_item_keeps_what_was_stated_as_unknown(both: Both, binary: str) -> None:  # noqa: F811
    """An item is added with a weight and an assignee that are stated as unknown, and then only its priority changes. An
    engine that drops every unknown value, and not only the one that the call takes away, changes fields that nobody
    named, and the item's history shows a change of the assignee that nobody made."""
    async def body(both: Both) -> None:
        await both.create(UPKEEP, upkeep(), plan=True)
        item = await new_item(both, "Tar the bollards", weight=None, assignee=None, due="2026-02-03")
        await change_item(both, item, changes={"priority": "high"})
        await change_item(both, item, changes={"due": None})

    run(both, body)
    _same(both, binary, [True] * 3)


def test_a_corrected_value_does_not_claim_a_date_that_nobody_stated(both: Both, binary: str) -> None:  # noqa: F811
    """A row is added without a date, and later its text is corrected, again without one. The answer says that the date
    is the one of the writing. An engine that calls it "stated" tells the agent that the person named the day."""
    async def body(both: Both) -> None:
        await both.create(LEDGER, manifest(2, LEDGER, LEDGER_FIELDS, key="vessel"))
        row = await new_row(both, "Zebra barge", item={"note": "Afloat.", "crew": 3})
        dated = await new_row(both, "Anchor buoy", item={"note": "Afloat.", "crew": 3}, effective_at="2026-02-03")
        moves = [move for (move,) in both.rows("SELECT transition_id FROM txns WHERE operation='append' ORDER BY txn_id")]
        for key, move in zip((row, dated), moves, strict=True):
            await change_row(both, key, {"note": "Laid up."}, options={"corrects": move})

    run(both, body)
    _same(both, binary, [True] * 4)
    said = [reply["timeline"]["effective_basis"] for _, _, _, (reply, _) in both.calls]
    assert said == ["written", "stated", "written", "stated"]


# --- one process of a run -------------------------------------------------------------------------------------------------


def _child(arguments: list[str]) -> int:
    """`write_conformance child`, with the cases of the seed and with another writer that may be refused."""
    from write_conformance import child, served

    child.BY_ID = {case.id: case for case in drawn(*json.loads(os.environ["DRAWN_RUN"]))}

    def another(vault: Path, acts: Any) -> Callable[[], None]:
        """The engine's caller may be the store thread, or another one, when Python takes the save after all."""
        from evermatter.collection_store import preview

        return bound(vault, acts) if preview.bound_writer(vault) is not None else lambda: between.before(vault, acts)

    bound, between.on_store_thread = between.on_store_thread, another
    between._commit = _others
    call = served.Served.call

    async def calling(self: Any, at: Any, step: Step, arguments: Any) -> Any:
        """A call that the door refuses before it asks the engine leaves the other writer waiting. Its turn is then."""
        door = self.door.call

        async def then(*args: Any, **more: Any) -> Any:
            outcome = await door(*args, **more)
            if self._edits:
                edits, self._edits = self._edits, ()
                print("the other writer came after a refusal:", at)
                await asyncio.to_thread(between.before, self.vault, edits)
            return outcome

        self.door.call = then
        try:
            return await call(self, at, step, arguments)
        finally:
            self.door.call = door

    served.Served.call = calling
    return child.main(arguments)


def _start(arguments: list[str], log: Path, hash_seed: str, seconds: int) -> None:
    source = Path(cli.PACKAGE).parent
    path = os.pathsep.join([str(source), str(source.parent / "src"), *filter(None, [os.environ.get("PYTHONPATH")])])
    with log.open("w", encoding="utf-8") as stream:
        done = subprocess.run([sys.executable, __file__, *arguments], env={**os.environ, "PYTHONPATH": path, "PYTHONHASHSEED": hash_seed},
                              stdout=stream, stderr=subprocess.STDOUT, timeout=seconds, check=False)
    if done.returncode:
        raise cli.RunError(f"{log.stem} exited {done.returncode}; see {log}\n{log.read_text(encoding='utf-8')[-3000:]}")


def judged(cases: list[Case], layout: str, out: Path) -> tuple[Counter[str], list[str]]:
    """Serve the cases by both twins. Gives what became of each save, by command, and every difference."""
    started, cli._child = cli._child, _start
    try:
        run = cli.run_fixture(OPEN, layout, [case.id for case in cases], cli.SERVED, out)
    finally:
        cli._child = started
    fates, faults = Counter(), [line for line in run.broken if ": expected " not in line]
    steps = {case.id: case.steps for case in cases}
    for step in run.steps:
        asked = steps[step.at.case][step.at.step] if step.at.case in steps else None
        is_hurried = bool(asked and asked.meanwhile)
        faults += [f"{step.name} {step.tool}: {diff.cls}: {diff.example}" for diff in step.diffs
                   if LATE not in diff.example and not diff.cls.partition(":")[2].startswith(tuple(f".{name}" for name in WRITTEN_AT)) and not (is_hurried and any(name in f"{diff.cls} {diff.example}" for name in HURRIED))]
        # A step of the result names the command that the route saw, so the tool that was asked comes from the case.
        if asked and (asked.tool.startswith(("add_", "edit_")) or asked.tool == "manage_memory" and step.says != READ):
            fates[f"{step.tool} {'saved' if step.python_made is None else step.python_made}{'' if step.says == SAVED else ', as Python refuses'}"] += 1
    return fates, faults


def main(argv: list[str]) -> int:
    """`hunt <seed> <collections> <saves> <layout> <out>`: one vault with its two twins, for a longer run."""
    if argv[0] != "hunt":
        return _child(argv)
    seed, collections, saves = map(int, argv[1:4])
    os.environ["DRAWN_RUN"] = json.dumps([seed, collections, saves])
    out = Path(argv[5])
    out.mkdir(parents=True)
    fates, faults = judged(drawn(seed, collections, saves), argv[4], out)
    print(json.dumps({"seed": seed, "layout": argv[4], "fates": dict(fates), "faults": faults}, ensure_ascii=False))
    return 1 if faults else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
