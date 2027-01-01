"""Random chains of the five commands that save notes and recaps, by Python alone and by Python's door with the engine.

Each chain is a case of the write oracle on a small vault of its own (`write_conformance`, candidate `served`): after each
call all rows, all files and the reply of the engine's twin are held against those of Python's. A call is drawn when its
turn comes, from the replies before it, so later calls meet the pages, units, episodes and versions of earlier ones. In
some chains Python and the engine take turns on the engine's store.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest native/test_note_chains.py``. For a longer run, which also says who made the
saves: ``python native/test_note_chains.py --vaults FIRST COUNT CHAINS``. The file is also the child that serves the cases.
"""

from __future__ import annotations

import json
import os
import pickle
import random
import subprocess
import sys
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "benchmarks"), str(HERE)]

SERVES = "EVERMATTER_READ_ENGINE_BINARY"
VAULT, LEAN = "EVERMATTER_CHAINS_VAULT", "EVERMATTER_CHAINS_LEAN"
WHY = "An invented page that stands alone."
TIDE, MEMO, LOFT, PILOT = "Harbor tide log", "Dockside memo", "Sail loft ledger", "Letter from the pilot"
UNITS = "\n\n## Observations\n- [finding] The {} is dry #harbor ^one\n- [finding] The {} is long\n"

#: Entries of a vault's own, by registry. A vault with registries of its own has two or three of them.
OWN = {
    "relation-registry.yaml": (
        "schema_version: 1\nextensions:\n  vault.leans_on:\n    parent: supports\n    description: What a thing leans on\n"
        "    aliases: [depends_on]\n",
        "schema_version: 1\nextensions:\n  vault.moored_to:\n    parent: refines\n    description: What a thing is moored to\n"
        "    aliases: [tied_to]\n"),
    "semantic-language-registry.yaml": (
        "schema_version: 1\ncategories:\n  tide_mark: {description: How high the water stood, aliases: [high water]}\nkinds: {}\n",
        "schema_version: 1\ncategories:\n  finding: {description: An invented second meaning}\nkinds: {}\n",
        "schema_version: 1\ncategories: {}\nkinds:\n  field_log: {description: A log of the field}\n"),
    "note-types.yaml": (
        "schema_version: 1\nentries:\n  tide-table:\n    label: Tide table\n    description: The high and low water of one harbor.\n"
        "    attributes: {role: compiled, folder: Tides, sources: optional}\n",),
    "statuses.yaml": (
        "schema_version: 1\nentries:\n  moored:\n    label: Moored\n    description: Held at the quay\n    attributes: {class: live}\n"
        "  sunk:\n    label: Sunk\n    description: No longer afloat\n    attributes: {class: retired}\n",),
    "sensitivity-classes.yaml": (
        "schema_version: 1\nentries:\n  pilot-papers:\n    label: Pilot papers\n    description: The invented papers of the pilots\n",),
}
ACTIONS = ("replace_text", "replace_section", "replace_body", "set_tags", "set_fields", "fill_row", "edit_observation",
           "remove_observation", "supersede_observation", "assess_observation", "link_observation", "revert")

#: The calls of the chains of the short run, which together make every call, in an order in which the engine saves them.
FIRST_SHORT = 900
SHORT = {
    "chain/58-902": ("edit_observation", "replace_body", "replace_text", "replace"),
    "chain/70-900": ("revert", "set_tags", "fill_row"), "chain/134-905": ("add",),
    "chain/70-901": ("set_fields", "replace_section", "episode", "assess_observation"),
    "chain/72-903": ("remove_observation", "link_observation", "supersede_observation"), "chain/116-904": ("create",),
    # A claim replaced by one with a category is an `add_observation` with `replaces`, which Python saves, as in 72-903.
    # The core makes the one here, which names no category.
    "chain/72-906": ("supersede_observation",),
}

THINGS = ("winch", "buoy", "lantern", "anchor", "ferry", "capstan", "hawser", "rudder")
DEEDS = ("creaks", "holds", "was oiled", "stands by the quay", "is worn", "läuft naß")
TITLES = ("Copper winch notes", "copper WINCH notes", "Köge Boot", unicodedata.normalize("NFD", "Köge Boot"), "Pier: part 1/2?",
          "Old tide chart", "Rope & tar", "A very long title " * 12, "Quay plan.", TIDE, "港口 の 灯台", "Ferry bell", "2026-03-10",
          "Tide (2)", "Winch [north]", "Naïve ½ ﬁne", "Lamp's \"log\"", "- a list", "no", "Straße am Kai")
TAGS = ("harbor", "ropes", "Harbor Watch", "tide_log", "naïve", "harbors", "hub", "2026", "no", "winter")
VALUES = ("no", "1e3", "2026-01-01", "007", "", "a: b", "yes", "~", "null", "0x1F", "12:30", "ü — ½", "it's \"so\"", " a ", "# x",
          "[x]", "1_000", ".5", "true", "- a", "{a: 1}", "'q'", "=", "<<", "!x", "&y", "*z", "%p", "@h", "`c`", "a #b", "a\tb",
          7, -3, 0, True, False, ["one entry"], ["no", "7"], [], ["a, b", "c: d"], 1.5, "\u2028x")
FIELDS = ("severity", "status", "depth", "crew", "Depth", "opened", "note", "tags", "summary", "said", "project", "no")
STATUSES = ("archived", "draft", "active", "superseded", "moored", "sunk", "Archived", "dropped")
RELATIONS = ("supports", "refines", "depends_on", "supports", "refines", "depends_on", "supports", "refines", "contradicts", "derived_from", "cites", "moored_to", "vault.moored_to", "tied_to",
             "mentions", "supersedes", "Depends on", "evidenced_by")
KINDS = ("hypothesis", "claim", "decision", "hypothesis", "claim", "decision", "prediction", "observation", "open question", "field_log")
CATEGORIES = ("finding", "decision", "finding", "decision", "constraint", "finding", "decision", "tide_mark", "high water", "barnacle", "constraint", ["finding", "decision"], "fact")
VERDICTS = ("confirmed", "refuted", "confirmed", "refuted", "mixed", "Confirmed", "open", "mixed")
DAYS = ("2026-02-01", "2026-03-10", "2024-02-29", "2027-01-01")


def small_vault(seed: int) -> list[tuple[str, Any]]:
    """The calls that build the vault of this seed, and the registries that another hand then puts into it."""
    draw = random.Random(f"vault {seed}")  # noqa: S311
    pages: list[tuple[str, Any]] = [
        ("create_note", {"type": "insight", "title": title, "unlinked_reason": WHY, "tags": ["harbor"],
                         "content": f"Words of the {title}.{UNITS.format(thing, thing)}", **more})
        for title, thing, more in ((TIDE, "quay", {"project": "harbor"}), (MEMO, "bell", {}), (LOFT, "sail", {}),
                                   ("Old tide chart", "chart", {}))]
    pages += [
        ("save_source", {"title": PILOT, "source_kind": "letter", "content": "The lamp is lit.\n"}),
        ("save_source", {"title": "Letter from the keeper", "source_kind": "letter", "content": "The bell rang.\n"}),
        ("manage_memory", {"operation": "connections.create_entity", "arguments": {
            "entity_type": "organization", "name": "Marlowe Tide Cooperative", "summary": "An invented cooperative.",
            "aliases": ["Marlowe Co-op"]}}),
        ("manage_memory", lambda replies: {"operation": "files.delete", "arguments": {"path": replies[3]["path"], "confirm": True}}),
        # The first save after an Entity or a removed page brings the index pages in step, and is Python's.
        ("create_note", {"type": "insight", "title": "Early watch", "content": "Quiet." + UNITS.format("pier", "pier"),
                         "unlinked_reason": WHY}),
    ]
    chosen = {}
    if seed % 2:
        names = draw.sample(sorted(OWN), draw.randint(2, 3))
        chosen = {name: draw.choice(OWN[name]) for name in names}
    return [*pages, ("read_page", _putting({f"_Schema/{name}": text for name, text in chosen.items()}))]


def _putting(files: dict[str, str]) -> Any:
    def put(_replies: list[Any]) -> dict[str, Any]:
        from write_conformance import between

        from evermatter.kbdir import managed_join
        from evermatter.vault_store.write import Origin, PagePut, StoreChange, commit

        if files:
            puts = tuple(PagePut(managed_join(name), text.encode()) for name, text in files.items())
            change = StoreChange(Origin.GOVERNED, "another hand", puts=puts)
            between.with_writer(Path(os.environ["EVERMATTER_VAULT_PATH"]), lambda writer: commit(writer, change))
        return {"page": TIDE}

    return put


class Chain:
    """One chain of a vault: its calls are drawn from a seed and from the replies before them."""

    def __init__(self, vault: int, number: int) -> None:
        self.name = f"chain/{vault}-{number}"
        self.draw = random.Random(self.name)  # noqa: S311
        self.number = number
        #: Whether Python makes some of the saves in the engine's twin too.
        self.takes_turns = self.draw.random() < 0.3 and number < FIRST_SHORT

    def steps(self) -> list[Any]:
        from write_conformance.cases import ANY, READ, Step

        steps: list[Any] = []
        self.kinds: dict[int, str] = {}
        kinds = ["create"] * 4 + ["replace"] * 3 + ["episode"] * 4 + ["add"] * 2 + [*ACTIONS] * 2
        drawn = ["create", *(self.draw.choice(kinds) for _ in range(self.draw.randint(4, 19)))]
        if self.number >= FIRST_SHORT:
            drawn = list(SHORT[self.name])
        for kind in drawn:
            if kind in ACTIONS or kind in ("replace", "add"):
                part = {"revert": "history", "replace_text": None, "fill_row": None, "replace_body": None, "set_tags": None, "set_fields": None}.get(kind, "units")
                steps.append(Step("read_page", self._late(len(steps), self._reads, part), READ))
            tool, call = {"create": ("create_note", self._create), "replace": ("supersede_note", self._replace),
                          "episode": ("save_episode", self._episode), "add": ("add_observation", self._add),
                          }.get(kind, ("edit_note", None))
            self.kinds[len(steps)] = kind
            steps.append(Step(tool, self._late(len(steps), call or self._edit, *(() if call else (kind,))), ANY))
        return steps

    def _late(self, number: int, call: Any, *given: Any) -> Any:
        def arguments(replies: list[Any]) -> dict[str, Any]:
            made = call(random.Random(f"{self.name} {number}"), replies, *given)  # noqa: S311
            return {name: value for name, value in made.items() if value is not None}

        return arguments

    # -- what stands in the vault

    @staticmethod
    def _made(replies: list[Any]) -> list[str]:
        """The notes that this chain saved."""
        found = [path for reply in replies if isinstance(reply, dict) and "error" not in reply and "revision_history" not in reply
                 for path in (reply.get("path"), *(reply.get("paths") or ()))
                 if isinstance(path, str) and path.endswith(".md") and "Sources/" not in path and "index" not in path and "log.md" not in path]
        return list(dict.fromkeys(found))

    def _page(self, draw: random.Random, replies: list[Any]) -> str:
        made = self._made(replies)
        return draw.choice(made[-3:]) if made and draw.random() < 0.85 else draw.choice((TIDE, MEMO, LOFT))

    def _reads(self, draw: random.Random, replies: list[Any], part: str | None) -> dict[str, Any]:
        return {"page": self._page(draw, replies), "part": part}

    def _target(self, draw: random.Random, replies: list[Any]) -> str:
        made = self._made(replies)
        return draw.choice((TIDE, MEMO, LOFT, f"{TIDE}#one", TIDE, MEMO, LOFT, f"{MEMO}#one", TIDE, MEMO, PILOT, "Marlowe Co-op",
                            "No such page" if draw.random() < 0.3 else LOFT, "Old tide chart" if draw.random() < 0.3 else MEMO, TIDE.upper(),
                            *made[-2:], *(f"{path}#one" for path in made[-1:])))

    def _link(self, draw: random.Random, replies: list[Any]) -> str:
        return draw.choice(("[[{}]]", "[[{}|the page]]", "[[{}]]", "`[[{}]]`")).format(
            draw.choice((TIDE, MEMO, LOFT, TIDE.lower(), "No such page", PILOT, f"{TIDE}#^one", "Marlowe Co-op", "Copper winch notes")))

    @staticmethod
    def _sentence(draw: random.Random) -> str:
        return f"The {draw.choice(THINGS)} {draw.choice(DEEDS)} on watch {draw.randint(1, 99)}"

    def _body(self, draw: random.Random, replies: list[Any]) -> str:
        parts = [f"{self._sentence(draw)}."]
        if draw.random() < 0.4:
            parts.append(f"See {self._link(draw, replies)}.")
        if draw.random() < 0.15:
            parts.append("```\n[[No such page]]\n- [finding] no unit\n```")
        if draw.random() < 0.2:
            parts.append("| a | b |\n|---|---|\n| 1 | 2 |")
        if draw.random() < 0.35:
            parts.append(f"- {draw.choice(THINGS).capitalize()} [take: ]\n- Long oar (2019) [take: worn]")
        if draw.random() < 0.15:
            parts.append(f"{parts[0]}")
        lines = [f"- [{draw.choice(('finding', 'decision', 'barnacle', 'tide_mark'))}] {self._sentence(draw)} #harbor{name}"
                 for name in ("", " ^one", " (north quay)")[:draw.randint(1, 3)]]
        if draw.random() < 0.1:
            lines.append(lines[0])
        parts.append("## Observations\n" + "\n".join(lines))
        if draw.random() < 0.3:
            parts.append(f"## {draw.choice(('Hypothesis', 'Decision', 'Prediction', 'Claim'))}\n- id: held\n- category: finding\n"
                         f"- as_of: 2026-01-05\n\n{self._sentence(draw)}")
        if draw.random() < 0.3:
            parts.append(f"## Relations\n- {draw.choice(RELATIONS)} [[{self._target(draw, replies)}]]")
        if draw.random() < 0.2:
            parts.append("## Later\n\nThe end.")
        return "\n\n".join(parts) + draw.choice(("", "\n", "\n\n"))

    # -- the calls

    def _new(self, draw: random.Random, replies: list[Any]) -> dict[str, Any]:
        kind = draw.choice((None, "insight", "insight", "insight", "insight", "failure", "pattern", "research-note", "experiment",
                            "tide-table" if draw.random() < 0.5 else "insight", "profile" if draw.random() < 0.2 else "insight"))
        fields: dict[str, Any] = {}
        if draw.random() < 0.15:
            fields["summary"] = draw.choice(("Oil it twice.", "a: b", "2026-01-01", " "))
        if kind == "failure" and draw.random() < 0.5:
            fields["severity"] = draw.choice(("high", "low", "no"))
        if kind == "experiment":
            fields.update(hypothesis="Oil helps", started="2026-02-01")

        def source() -> str:
            return draw.choice((PILOT, f"[[{PILOT}]]", f"[[{PILOT}|it]]", "Letter from the keeper", PILOT,
                                TIDE if draw.random() < 0.2 else PILOT, "No such page" if draw.random() < 0.2 else PILOT))

        return {
            "title": draw.choice(TITLES), "content": self._body(draw, replies), "type": kind, "fields": fields or None,
            "project": "harbor" if kind in ("failure", "research-note", "experiment") or draw.random() < 0.2 else None,
            "tags": draw.sample(TAGS, draw.randint(1, 3)) if draw.random() < 0.5 else None,
            "sources": [source() for _ in range(draw.randint(1, 3))] if draw.random() < 0.35 else None,
            "unlinked_reason": WHY if draw.random() < 0.9 else None, "detail": draw.choice((None, "full")),
        }

    def _create(self, draw: random.Random, replies: list[Any]) -> dict[str, Any]:
        return {**self._new(draw, replies), "domain": draw.choice(("travel", "food", "own subject")) if draw.random() < 0.12 else None,
                "sensitivity": draw.choice((["personal"], ["pilot-papers"], [], ["No Class"])) if draw.random() < 0.12 else None}

    def _replace(self, draw: random.Random, replies: list[Any]) -> dict[str, Any]:
        new = self._new(draw, replies)
        old = replies[-1] if isinstance(replies[-1], dict) else {}
        if draw.random() < 0.3:
            new["title"] = old.get("title") or new["title"]
        return {**new, "note": old.get("path") or TIDE, "why": "An invented change."}

    def _episode(self, draw: random.Random, replies: list[Any]) -> dict[str, Any]:
        known = [reply["episode"] for reply in replies if isinstance(reply, dict) and reply.get("episode")]
        refs = [reply["ref"] for reply in replies if isinstance(reply, dict) and reply.get("ref")]
        lists = {name: [f"{self._sentence(draw)}" for _ in range(draw.randint(1, 3))]
                 for name in ("worked_on", "decided", "open", "said") if draw.random() < 0.5}
        if draw.random() < 0.95:
            lists.setdefault("worked_on", [self._sentence(draw)])
        return {
            "subject": draw.choice(("Winch round", "Größe der Taue", "Quay: \"plan\"", "no", "2026-01-01", "Winch round")),
            "summary": draw.choice((self._sentence(draw), "a: b", "it's \"so\" #x", "no")), **lists,
            "episode": draw.choice(known) if known and draw.random() < 0.75 else None,
            "about": [draw.choice(refs) for _ in range(draw.randint(1, 2))] if refs and draw.random() < 0.4 else None,
            "client": "an invented client" if draw.random() < 0.2 else None,
            "sensitivity": ["personal"] if draw.random() < 0.08 else None, "detail": draw.choice((None, "full")),
        }

    def _links(self, draw: random.Random, replies: list[Any]) -> list[dict[str, str]]:
        return [{"relation": draw.choice(RELATIONS), "page": self._target(draw, replies)} for _ in range(draw.choice((1, 1, 2)))]

    def _add(self, draw: random.Random, replies: list[Any]) -> dict[str, Any]:
        kind = draw.choice((None, None, *KINDS))
        return {
            "note": replies[-1].get("path") or TIDE, "category": draw.choice(CATEGORIES), "kind": kind,
            "text": draw.choice((self._sentence(draw), f"See {self._link(draw, replies)}", "Ends #tag (here)")),
            "links": self._links(draw, replies) if draw.random() < 0.3 else None,
            "as_of": draw.choice(DAYS) if draw.random() < 0.2 else None,
            "tags": ["harbor"] if draw.random() < 0.3 else None, "unlinked_reason": WHY, "detail": draw.choice((None, "full")),
        }

    def _edit(self, draw: random.Random, replies: list[Any], action: str) -> dict[str, Any]:
        read = replies[-1] if isinstance(replies[-1], dict) else {}
        given = {"note": read.get("path") or TIDE, "action": action, "why": "An invented correction.",
                 "unlinked_reason": WHY if draw.random() < 0.8 else None, "detail": draw.choice((None, "full"))}
        body = read.get("body") or ""
        units = [unit for unit in read.get("units") or () if isinstance(unit, dict)]
        unit = draw.choice(units) if units else {}
        if action == "replace_text":
            given |= self._patches(draw, replies, body)
        elif action == "replace_section":
            given |= {"heading": draw.choice(("Observations", "Observations", "Later", "Relations", "New part", "observations")),
                      "new_text": draw.choice((f"- [finding] {self._sentence(draw)}", self._sentence(draw), self._link(draw, replies), "")),
                      "position": draw.choice((None, "append", "prepend", "replace")), "create_missing": draw.choice((None, True)),
                      "retire_units": ["*"] if draw.random() < 0.4 else None}
        elif action == "replace_body":
            given |= {"note": read.get("id") or TIDE, "retire_units": ["*"] if draw.random() < 0.8 else None,
                      "body": f"# {read.get('title')}\n\n{self._body(draw, replies)}" if draw.random() < 0.6 else body + "\nOne more line.\n",
                      "tags": draw.sample(TAGS, 2) if draw.random() < 0.3 else None}
        elif action == "set_tags":
            given |= {"tags": draw.sample(TAGS, draw.randint(0, 4))}
        elif action == "set_fields":
            name = draw.choice(FIELDS)
            given |= {"fields": {name: draw.choice(STATUSES if name == "status" else VALUES)}}
        elif action == "fill_row":
            rows = [line for line in body.splitlines() if "[take" in line and "|" not in line]
            if not rows:
                return {**given, "action": "replace_text", "old_text": body.rstrip().splitlines()[-1] if body.strip() else "x",
                        "new_text": f"{body.rstrip().splitlines()[-1]}\n- Long oar (2019) [take: ]" if body.strip() else "y"}
            row = draw.choice(rows).removeprefix("- ").split(" [take")[0] if rows else "Long oar"
            given |= {"row": draw.choice((row, row.upper(), row.split(" (")[0])), "overwrite": draw.choice((None, True, True)),
                      "take": draw.choice(("mild", f"as {self._link(draw, replies)}", "naïve ½", "a] b"))}
        elif action in ("edit_observation", "remove_observation"):
            given |= {"observation": unit.get(draw.choice(("unit_ref", "unit_ref", "id"))) or "one"}
            if action == "edit_observation":
                given |= {"text": self._sentence(draw) if draw.random() < 0.7 else None,
                          "tags": draw.choice((None, ["harbor", "ropes"], [])), "context": draw.choice((None, None, "south quay")),
                          "category": draw.choice((None, None, *CATEGORIES)), "kind": draw.choice((None, None, None, *KINDS)),
                          "links": self._links(draw, replies) if draw.random() < 0.15 else None}
        elif action != "revert":
            by_span = draw.random() < 0.4
            if action == "link_observation":
                unit = next((each for each in units if each.get("form") == "compact"), unit)
            given |= {"span": (unit.get("text") or "is dry") if by_span else None,
                      "unit": None if by_span else unit.get(draw.choice(("unit_ref", "unit_ref", "id"))) or "one",
                      "kind": draw.choice((None, "hypothesis", "claim", "decision"))}
            if action == "supersede_observation":
                given |= {"text": self._sentence(draw), "category": draw.choice((None, None, *CATEGORIES)),
                          "as_of": draw.choice((None, *DAYS)), "tags": draw.choice((None, ["ropes"])),
                          "links": self._links(draw, replies) if draw.random() < 0.2 else None}
            elif action == "assess_observation":
                given |= {"verdict": draw.choice((*VERDICTS, None)), "check_by": draw.choice((None, *DAYS))}
                if not given["verdict"] and not given["check_by"]:
                    given["verdict"] = "refuted"
            else:
                given |= {"links": self._links(draw, replies), "kind": given["kind"] or "claim"}
        else:
            versions = (read.get("revision_history") or {}).get("revisions") or []
            if not versions:
                return {**given, "action": "set_tags", "tags": draw.sample(TAGS, 2)}
            given |= {"revision": draw.choice(versions)["version"],
                      "retire_units": ["*"] if draw.random() < 0.6 else None}
        return given

    def _patches(self, draw: random.Random, replies: list[Any], body: str) -> dict[str, Any]:
        lines = [line for line in body.splitlines() if line.strip()] or ["is dry"]

        def old() -> str:
            line = draw.choice(lines)
            words = line.split(" ")
            at = draw.randrange(len(words))
            return draw.choice((line, " ".join(words[at:at + 2]), "\n".join(body.splitlines()[:3]), words[-1])) or "is dry"

        def new(was: str) -> str:
            return draw.choice((self._sentence(draw), "", was + " again", was, self._link(draw, replies), f"{was}\n\nMore words.",
                                f"- [decision] {self._sentence(draw)} ^two"))

        more = {"retire_units": ["*"] if draw.random() < 0.6 else None, "replace_all": draw.choice((None, None, True))}
        if draw.random() < 0.3:
            first, second = old(), old()
            between = new(first)
            return {"edits": [{"old_text": first, "new_text": between},
                              {"old_text": draw.choice((second, between or second)), "new_text": new(second)}],
                    "retire_units": more["retire_units"]}
        text = old()
        return {"old_text": text, "new_text": new(text), **more}


def named(name: str) -> Any:
    """The case of this name: a chain of the generator, or one of this file's own cases."""
    from write_conformance.cases import Case

    if chain := named_chain(name):
        return Case(name, chain.steps())
    return next(case for case in own_cases() if case.id == name)


DRY = "The winch creaks.\n\n## Observations\n- [finding] It is dry ^one\n- [finding] It is long\n"


def _call(tool: str, meanwhile: Any = (), **given: Any) -> Any:
    """A call whose arguments may be functions of the replies before it."""
    from write_conformance.cases import ANY, Step

    if any(callable(value) for value in given.values()):
        return Step(tool, lambda replies: {name: value(replies) if callable(value) else value for name, value in given.items()},
                    ANY, meanwhile=meanwhile)
    return Step(tool, given, ANY, meanwhile=meanwhile)


def _note(title: str, content: str = DRY, **more: Any) -> Any:
    return _call("create_note", **{"type": "insight", "title": title, "content": content, "unlinked_reason": WHY, **more})


def _change(page: str, action: str, **more: Any) -> Any:
    return _call("edit_note", note=page, action=action, why="An invented correction.", unlinked_reason=WHY, **more)


def _recap(subject: str, summary: str = "The winch was oiled.", **more: Any) -> Any:
    return _call("save_episode", subject=subject, summary=summary, worked_on=["Oil the winch"], **more)


def _read(page: Any, part: str) -> Any:
    from write_conformance.cases import READ, Step

    return Step("read_page", lambda replies: {"page": page, "part": part}, READ)


def own_cases() -> list[Any]:
    """The cases that this file writes out."""
    from write_conformance.cases import Case

    cases = {
        "fullwidth": [_recap("Winch round"), _recap("Winch\uff07s log")],
        "forgets": [_recap("Winch round", decided=["Oil it"]),
                    _note("Cites a recap", sources=lambda replies: [replies[0]["source"]["path"]]),
                    _recap("Winch round", episode=lambda replies: replies[0]["episode"], decided=["Oil it"], said=["So."]),
                    _recap("Winch round", episode=lambda replies: replies[0]["episode"], decided=["No oil"])],
        "keeps_until": [_note("Dated"), _call("add_observation", note="Dated", category="finding", kind="claim", text="It holds",
                                              as_of="2026-01-01", until="2027-01-01", unlinked_reason=WHY),
                        _read("Dated", "units"),
                        _change("Dated", "edit_observation", text="It holds well",
                                observation=lambda replies: replies[2]["units"][-1]["unit_ref"])],
        "named_and_said": [
            _note("Named and said", "# Named and said\n\n## Observations\n- [finding] The winch is dry ^one\n- one\n"
                  "- [finding] The buoy is long ^two\n- [finding] The rudder holds ^three\n- [finding] three ^four\n"),
            *(_change("Named and said", "supersede_observation", unit=name, text="It creaks") for name in ("one", "three", "two"))],
    }
    return [Case(f"own/{name}", steps) for name, steps in cases.items()]


def serve(vault: int, layout: str, names: list[str], out: Path) -> tuple[Any, dict[str, dict[Any, Any]]]:
    """Both twins of the cases: what the oracle says of them, and the steps of each twin by case and number."""
    from write_conformance import cli
    from write_conformance.cases import BY_ID

    path = os.pathsep.join(str(HERE.parent / name) for name in ("src", "tests", "benchmarks", "native"))

    def run(arguments: list[str], log: Path, hash_seed: str, _seconds: int = 0) -> None:
        environment = {**os.environ, "PYTHONPATH": path, "EVERMATTER_DISABLE_EMBEDDINGS": "1", "PYTHONHASHSEED": hash_seed,
                       VAULT: str(vault)}
        with log.open("w", encoding="utf-8") as stream:
            done = subprocess.run([sys.executable, str(Path(__file__).resolve()), *arguments], check=False, stdout=stream,  # noqa: S603
                                  stderr=stream, timeout=1500, env=environment)
        assert done.returncode == 0, log.read_text(encoding="utf-8")[-4000:]

    cli._child = run  # each caller of this file serves its own cases only
    BY_ID.update({name: named(name) for name in names})
    out.mkdir(parents=True, exist_ok=True)
    found = cli.run_fixture("open", layout, names, cli.SERVED, out)
    twins = {role: {tuple(step["at"]): step for step in pickle.loads((out / f"{role}.pickle").read_bytes())["steps"]}  # noqa: S301
             for role in ("reference", "candidate")}
    return found, twins


def main(given: list[str]) -> int:
    """A twin of the service, in a process of its own."""
    from read_conformance import fixtures
    from write_conformance import child, served
    from write_conformance.cases import BY_ID

    seed = int(os.environ[VAULT])
    fixtures.steps = lambda _name, _layout=None: small_vault(seed)
    if LEAN in os.environ:  # the short run has a minute: its vaults have no collection, and a twin looks more often if it rests
        child.plans = lambda _layout: ("read_page", {"page": TIDE})
        child._LOOK_SECONDS = 0.04
    for at, word in enumerate(given):
        if word == "--case":
            BY_ID[given[at + 1]] = named(given[at + 1])
    call = served.Served.call

    async def in_turns(self: Any, at: Any, step: Any, arguments: Any) -> Any:
        """In some chains every third save is Python's in the engine's twin too, as with the switch turned off."""
        from evermatter import find, save_route

        is_open, chain = save_route._OPEN, named_chain(at.case)
        if chain and chain.takes_turns and random.Random(f"{at.case} turn {at.step}").random() < 0.4:  # noqa: S311
            save_route._OPEN = ()
            assert find.await_query_resolver_build(Path(os.environ["EVERMATTER_VAULT_PATH"]), 60) is not None
        try:
            return await call(self, at, step, arguments)
        finally:
            save_route._OPEN = is_open

    served.Served.call = in_turns
    return child.main(given)


def named_chain(name: str) -> Chain | None:
    if not name.startswith("chain/"):
        return None
    vault, number = map(int, name.removeprefix("chain/").split("-"))
    return Chain(vault, number)


#: What a reply with every detail says of the derived rows, which the engine's commit holds and Python's recap still owes
#: (`write_conformance.declared.SERVED`), and the age of a projection, which is the time of day.
BY_DESIGN = ("derived_sync", "derived_components", "operational.projection")
#: The vaults of the short run: the seed, the layout, and the chains.
SHORT_RUN = ((58, "nested", ("chain/58-902",)), (70, "nested", ("chain/70-900", "chain/134-905")),
             (70, "nested", ("chain/70-901",)), (72, "root", ("chain/72-903", "chain/116-904", "chain/72-906")))
needs_engine = pytest.mark.skipif(SERVES not in os.environ, reason=f"{SERVES} names no engine")


def differences(found: Any) -> list[str]:
    """What the oracle found, but for what is so by design. A call that Python refuses is an answer and no fault.

    An edit that the audit has no rule for is no difference either: its pages and rows are compared here with Python's."""
    from evermatter import save_audit

    told = [f"{' '.join(map(str, step.at))} ({step.python_made or 'by the engine'}): {each.cls} | {each.example}"[:900]
            for step in found.steps for each in step.diffs if not any(word in f"{each.cls} {each.example}" for word in BY_DESIGN)]
    told += [line for line in found.broken if not any(word in line for word in ("python itself", "expected 'read'", "expected 'any'"))]
    if (found.audit or {}).get("state") not in (*save_audit.SOUND, save_audit.NO_SAVES):
        told.append(f"the audit of the saves: {json.dumps(found.audit)[:900]}")
    return told


def compared(vault: int, layout: str, names: list[str], out: Path) -> tuple[list[str], dict[tuple[str, int], str | None], Counter]:
    """The differences, who made each step (None is the engine), and the calls by command, action and refusal."""
    found, twins = serve(vault, layout, names, out)
    makers = {at: step["python_made"] for at, step in twins["candidate"].items()}
    calls: Counter = Counter()
    for name in names:
        if chain := named_chain(name):
            chain.steps()
            for number, kind in chain.kinds.items():
                if (name, number) in makers and twins["reference"][name, number]["says"] == "saved":
                    calls[kind, makers[name, number] or "engine"] += 1
    return differences(found), makers, calls


@pytest.fixture(scope="module")
def served(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[list[str], dict[tuple[str, int], str | None]]]:
    """The written-out cases, each group on a vault of its own, at the same time."""
    groups = {"own/fullwidth": (0, "nested"), "own/forgets": (0, "nested"),
              "own/keeps_until": (0, "root"), "own/named_and_said": (0, "root")}
    with ThreadPoolExecutor(len(groups)) as pool:
        runs = {name: pool.submit(compared, seed, layout, [name], tmp_path_factory.mktemp("own") / "run")
                for name, (seed, layout) in groups.items()}
        return {name: run.result()[:2] for name, run in runs.items()}


@needs_engine
@pytest.mark.timeout(600)
def test_a_recap_is_filed_under_the_name_that_python_gives_it(served: Any) -> None:
    """Catches a recap under another name than Python's. Its subject has a fullwidth apostrophe (U+FF07), as an East Asian
    keyboard types it: Python joins the words there, and parts them at a plain one."""
    told, makers = served["own/fullwidth"]
    assert makers["own/fullwidth", 1] is None, "the engine gave the recap back, so nothing was compared"
    assert not told, "\n".join(told[:12])


@needs_engine
@pytest.mark.timeout(600)
@pytest.mark.parametrize(("case", "by_engine"), [
    # Another decision in a recap empties the list of the pages that were written from the earlier one; other words do not.
    ("own/forgets", {2, 3}),
    # A claim that gets other words keeps the day until which it holds.
    ("own/keeps_until", {3}),
])
def test_a_save_that_no_other_case_makes_is_pythons(served: Any, case: str, by_engine: set[int]) -> None:
    """Catches what the comment of each case says. No other case makes such a save."""
    told, makers = served[case]
    assert not told, "\n".join(told[:12])
    assert {number for _, number in makers if makers[_, number] is None} >= by_engine, makers


@needs_engine
@pytest.mark.timeout(600)
def test_a_name_that_is_also_what_a_line_says_is_pythons(served: Any) -> None:
    """Python refuses a word that names one line and is all that another line says. The engine gives such a call back and
    still makes the one whose name no line says."""
    told, makers = served["own/named_and_said"]
    assert not told, "\n".join(told[:12])
    made = {number: maker for (_, number), maker in makers.items()}
    assert made[1] and made[2], made
    assert made[3] is None, made


@needs_engine
@pytest.mark.timeout(600)
def test_random_chains_leave_what_python_leaves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches any difference in a row, a file or a reply, and a command or an action that the engine no longer saves."""
    monkeypatch.setenv(LEAN, "1")
    with ThreadPoolExecutor(len(SHORT_RUN)) as pool:
        runs = [pool.submit(compared, vault, layout, list(names), tmp_path / str(at))
                for at, (vault, layout, names) in enumerate(SHORT_RUN)]
        results = [run.result() for run in runs]
    told = [line for each, _, _ in results for line in each]
    assert not told, "\n".join(told[:12])
    made = {kind for _, _, calls in results for kind, by in calls if by == "engine"}
    assert made >= {"create", "replace", "episode", "add", *ACTIONS}, sorted(made)


def longer(first: str, count: str, chains_of: str) -> int:
    """The same for `count` vaults, half of them nested, with `chains_of` chains each. It prints who made the saves."""
    with TemporaryDirectory() as folder, ThreadPoolExecutor(3) as pool:
        runs = [pool.submit(compared, vault, ("root", "nested")[vault // 2 % 2],
                            [f"chain/{vault}-{number}" for number in range(int(chains_of))], Path(folder) / str(vault))
                for vault in range(int(first), int(first) + int(count))]
        results = [run.result() for run in runs]
    made = sum((calls for *_, calls in results), Counter())
    print("\n".join([line for told, _, _ in results for line in told] or ["no difference"]))
    print(json.dumps({" ".join(key): number for key, number in sorted(made.items())}, indent=1))
    return int(any(told for told, _, _ in results))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--vaults"]:
        raise SystemExit(longer(*sys.argv[2:]))
    raise SystemExit(main(sys.argv[1:]))
