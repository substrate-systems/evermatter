"""Remarks, notes and recaps saved at random, each by Python and by the engine, with the same rows, files and answers.

A drawn history cites sources by each spelling and gives notes and recaps names with marks of other alphabets. Between
the engine's plan and its commit another writer renames a cited source, adds a source, writes on the page or changes the
registry of the relations. `write_conformance` serves the calls with both twins (candidate ``served``) and compares them.
A save that the engine hands back is Python's own, and no difference.

The nightly audit of the saves judges each history too, also after the source of a remark has moved.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:benchmarks pytest native/test_recheck_SN2.py``. ``RECHECK_SN2_SEEDS=5,6 RECHECK_SN2_CALLS=80`` draws more.
Run as a program, the file is the child of `write_conformance` that serves the calls.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

from write_conformance import cases, child, cli, served  # noqa: E402
from write_conformance.cases import ANY, READ, SAVED, TIDE, Case, Edit, Step  # noqa: E402

from evermatter import relation_registry  # noqa: E402

pytestmark = pytest.mark.timeout(1700)
SEED, CALLS = "RECHECK_SN2_SEED", "RECHECK_SN2_CALLS"
#: The history of `_moved` in place of a seed.
MOVED = "moved"
COMMANDS = ("add_observation", "create_note", "edit_note", "supersede_note", "save_episode")

SOURCES = ("Pilot letter", "Bell's ledger", "Quay report")
#: The files of the sources, as `Edit.page` names them. A `_` stands for each figure of the day.
FILES = {title: f"____-__-__-{name}" for title, name in zip(SOURCES, ("pilot-letter", "bell-s-ledger", "quay-report"), strict=True)}
NOTES = (TIDE, "Lighthouse keeper roster", "Long fog watch journal")
#: `derived_from` alone is what Python lifts into the page's header, so half of the links say it.
RELATIONS = ("derived_from",) * 6 + ("Derived From", "derived-from", "drawn_from", "harbor.drawn_from", "cites", "evidenced_by",
                                     "supports", "refines", "contradicts", "about_entity")
KINDS = (None,) * 6 + ("observation", "Observation", "hypothesis", "finding")
#: Marks that become an apostrophe, a dash, a comma, a blank, a letter or nothing on the way to a file name.
MARKS = (*"'’‘‛′‚＇，；＆&;#|[]^:/\\.-_ ´`ʼ＂¨¸", "\u00ad", "\u200b", "\u200d", "\u2028", "\u3000", "\ufe0f", "\u0345", "\u20dd",
         "½", "²", "ﬁ", "ß", "ẞ", "Å", "Å", "ı", "İ", "№", "℃", "…", "–", "—", "−", "‐", "€", "£", "×", "°", "🌊", "𝐀", "Ω", "港")
WORDS = ("Winch", "tide", "log", "39", "1", "000", "amp", "quot", "ropes", "Con", "untitled", "aaaaaaaaaaaaaaaaaaaa")
#: A relation of the vault's own below the one that is lifted.
REGISTRY = {"upsert": {"harbor.drawn_from": {
    "parent": "derived_from", "description": "Was drawn from an invented chart.", "aliases": ["drawn_from"],
    "attributes": {"direction": "directed"}}}}


def _registry_hash() -> str:
    return relation_registry.load_registry(Path(os.environ["EVERMATTER_VAULT_PATH"])).extension_hash


def _title(draw: random.Random) -> str:
    parts = [draw.choice(WORDS), *(draw.choice(MARKS if draw.random() < 0.55 else (*WORDS, " ")) for _ in range(draw.randint(2, 9)))]
    return "".join(parts)


class _Drawn:
    """The calls of one seed. Python's answer to a drawn call may be anything, and the engine's twin has to have it too."""

    def __init__(self, seed: int) -> None:
        self.draw = random.Random(seed)
        self.steps: list[Step] = []
        self.pages: list[tuple[str, int | None]] = [(name, None) for name in NOTES]
        self.sources: dict[int, str] = {}
        self.whole = [*SOURCES]  # the sources whose files nobody has renamed
        self.said = self.moved = 0
        self.recaps: list[tuple[int, str]] = []
        self.odds = {name: weight for name, weight in (
            ("observe", 9), ("claim", 3), ("recap", 5), ("note", 6), ("instead", 6), ("edit", 2), ("overtaken", 3))}
        for title in SOURCES:
            self.sources[len(self.steps)] = title
            self._add("save_source", {"title": title, "source_kind": "letter", "content": f"The {title} tells of invented ice.\n"}, SAVED)
        if seed % 3 == 0:
            self._add("manage_memory", lambda _replies: {"operation": "schema.save_relations", "arguments": {
                "subject": "relations", "proposal": REGISTRY, "expected_hash": _registry_hash(),
                "why": "An invented word."}}, READ)
        self.has_registry = seed % 3 == 0

    def _add(self, tool: str, arguments: Any, expect: str = ANY, meanwhile: tuple[Edit, ...] = ()) -> int:
        self.steps.append(Step(tool, arguments, expect, meanwhile=meanwhile))
        return len(self.steps) - 1

    def _sentence(self) -> str:
        self.said += 1
        return f"The invented gauge {self.said} stood {self.draw.choice(('low', 'high', 'still'))}"

    def _place(self) -> Callable[[list[Any]], str]:
        """A page or a source by its title, its path, its id or a link, sometimes with a part."""
        draw, title = self.draw, None
        if draw.random() < 0.7:
            step, title = draw.choice([*self.sources.items()])
        else:
            title, step = draw.choice(self.pages)
        form, part = draw.choice(("title", "title", "link", "path", "stem", "lower", "id")), draw.choice(("",) * 7 + ("#^no", "#Text"))

        def named(replies: list[Any]) -> str:
            reply = replies[step] if step is not None and isinstance(replies[step], dict) else {}
            path = str(reply.get("path") or title)
            name = {"title": title, "link": f"[[{title}]]", "path": path, "stem": path.removesuffix(".md"),
                    "lower": title.lower(), "id": str(reply.get("id") or title)}[form]
            return f"{name[:-2]}{part}]]" if form == "link" else name + part

        return named

    def _page(self) -> tuple[str, Callable[[list[Any]], str]]:
        """A page to write on, by the path that Python gave it."""
        title, step = self.draw.choice(self.pages)
        return title, lambda replies: replies[step].get("path", title) if step is not None else title

    def _links(self, most: int = 3) -> list[tuple[str, Callable[[list[Any]], str]]]:
        relation = self.draw.choice(RELATIONS)
        same = self.draw.random() < 0.6
        return [(relation if same else self.draw.choice(RELATIONS), self._place()) for _ in range(self.draw.randint(1, most))]

    def _meanwhile(self, page: str, source: str) -> Edit:
        """What another writer does between the plan and the commit of a remark on ``page`` that rests on ``source``."""
        kinds = ["line", "source", *(["rename"] if source in self.whole else []), *(["registry"] * 2 if self.has_registry else [])]
        kind = self.draw.choice(kinds)
        self.moved += 1
        if kind == "line":
            return cases._line(page)
        if kind == "source":
            return cases._letter(f"Ice note {self.moved}", 0xA00 + self.moved)
        if kind == "rename":
            self.whole.remove(source)
            return cases._renamed(FILES[source], f"moved-letter-{self.moved}")
        self.has_registry = False  # the relation then stands below another one, which no line lifts
        return Edit("_Schema/relation-registry.yaml", "parent: derived_from", "parent: supports")

    def overtaken(self) -> None:
        """A remark that is sure to come to the engine, and that another writer overtakes there."""
        page, (step, source) = self.draw.choice(NOTES), self.draw.choice([*self.sources.items()])
        relation = "harbor.drawn_from" if self.has_registry else self.draw.choice(("derived_from", "derived_from", "supports"))
        self._add("add_observation", self._said(
            [(relation, lambda replies: replies[step]["path"])] if source in self.whole else [],
            note=page, category="finding", text=self._sentence(), kind=self.draw.choice((None, "hypothesis")),
            unlinked_reason=None if source in self.whole else "It stands alone."), meanwhile=(self._meanwhile(page, source),))

    def _said(self, links: list[tuple[str, Callable[[list[Any]], str]]], **fixed: Any) -> Callable[[list[Any]], dict[str, Any]]:
        def arguments(replies: list[Any]) -> dict[str, Any]:
            given = {name: value(replies) if callable(value) else value for name, value in fixed.items() if value is not None}
            if links:
                given["links"] = [{"relation": relation, "page": place(replies)} for relation, place in links]
            return given

        return arguments

    def observe(self) -> None:
        draw, (_, page) = self.draw, self._page()
        links = self._links() if draw.random() < 0.85 else []
        self._add("add_observation", self._said(
            links, note=page, category=draw.choice(("finding", "decision", ["finding", "decision"])), text=self._sentence(),
            kind=draw.choice(KINDS), as_of=draw.choice((None,) * 7 + ("2026-02-01",)),
            tags=draw.choice((None, ["harbor"])), context=draw.choice((None, None, "at the pier")),
            unlinked_reason=draw.choice((None, "An invented line stands alone.")),
        ))

    def claim(self) -> None:
        """A line of its own, and a newer one in its place that cites something."""
        draw, (_, page), old = self.draw, self._page(), self._sentence()
        self._add("add_observation", self._said([], note=page, category="finding", text=old, unlinked_reason="It stands alone."))
        links = self._links(2) if draw.random() < 0.8 else []
        self._add("edit_note", self._said(
            links, note=page, action="supersede_observation", span=old, text=self._sentence(), why="An invented correction.",
            kind=draw.choice((None, None, "hypothesis")),
        ))

    def recap(self) -> None:
        draw = self.draw
        given = {"summary": self._sentence(), "worked_on": [self._sentence()],
                 "decided": [self._sentence()] if draw.random() < 0.5 else None}
        if self.recaps and draw.random() < 0.4:
            step, subject = draw.choice(self.recaps)
            subject = subject if draw.random() < 0.5 else _title(draw)

            def arguments(replies: list[Any]) -> dict[str, Any]:
                reply = replies[step] if isinstance(replies[step], dict) else {}
                return {"subject": subject, "episode": reply.get("episode"), **{k: v for k, v in given.items() if v}}

            self._add("save_episode", arguments)
            return
        subject = _title(draw)
        self.recaps.append((self._add("save_episode", {"subject": subject, **{k: v for k, v in given.items() if v}}), subject))

    def _note(self, title: str, cited: list[Callable[[list[Any]], str]]) -> dict[str, Any]:
        content = f"{self._sentence()}.\n\n## Observations\n\n- [finding] {self._sentence()} #harbor\n"
        return {"title": title, "type": "insight", "content": content, "unlinked_reason": "An invented note stands alone.",
                "sources": (lambda replies: [each(replies) for each in cited]) if cited else None}

    def _strange(self) -> dict[str, Any]:
        """A note with any name, which cites pages by any spelling. The engine hands many of these back."""
        draw = self.draw
        return self._note(_title(draw), [self._place() for _ in range(draw.randint(1, 2))] if draw.random() < 0.6 else [])

    def _plain(self) -> dict[str, Any]:
        """A note that is sure to come to the engine: a name of plain words, and at times a source by its path."""
        held = [step for step, title in self.sources.items() if title in self.whole]
        cited = self.draw.sample(held, 1) if held and self.draw.random() < 0.6 else []
        return self._note(f"Bollard log {self.said}", [lambda replies, step=step: replies[step]["path"] for step in cited])

    def note(self) -> None:
        self._make(self._plain() if self.draw.random() < 0.5 else self._strange())

    def _make(self, note: dict[str, Any]) -> tuple[str, int]:
        self.pages.append((note["title"], self._add("create_note", self._said([], **note))))
        return self.pages[-1]

    def instead(self, is_plain: bool = False) -> None:
        """A note in the place of one that this history made. At times another writer adds a source before the commit.
        Half of the calls replace a plain note that nothing names yet, since the engine leaves the others to Python."""
        made = [page for page in self.pages if page[1] is not None]
        is_plain = is_plain or not made or self.draw.random() < 0.5
        older, step = self._make(self._plain()) if is_plain else self.draw.choice(made)
        note = self._plain() if is_plain else self._strange()
        self.pages = [page for page in self.pages if page != (older, step)]
        named, meanwhile = self.draw.choice(("path", "path", "id")), ()
        if self.draw.random() < 0.25:
            self.moved += 1
            meanwhile = (cases._letter(f"Ice note {self.moved}", 0xA00 + self.moved),)
        self.pages.append((note["title"], self._add("supersede_note", self._said(
            [], note=lambda replies: replies[step].get(named, older), why="An invented change.", **note), meanwhile=meanwhile)))

    def edit(self, step: int | None = None) -> None:
        """New tags for the note of ``step``, or for any page."""
        page = self._page()[1] if step is None else lambda replies: replies[step]["path"]
        self._add("edit_note", self._said([], note=page, action="set_tags", tags=["harbor", self.draw.choice(("ice", "bell"))],
                                          why="An invented word."))

    def case(self, calls: int) -> Case:
        # A draw may leave these two out, or bring only calls of them that the engine hands back.
        self.edit(self._make(self._plain())[1])
        self.instead(is_plain=True)
        while len(self.steps) < calls:
            getattr(self, self.draw.choices([*self.odds], [*self.odds.values()])[0])()
        return Case("add_observation/drawn", self.steps)


def _moved() -> Case:
    """A remark that cites a letter, and the move of that letter afterwards by the tool's own operation."""
    alone = {"unlinked_reason": "It stands alone."}
    return Case("add_observation/drawn", (
        Step("save_source", {"title": "Pilot letter", "source_kind": "letter", "content": "It tells of invented ice.\n"}, SAVED),
        Step("create_note", {"title": "Ice pier", "type": "insight", **alone,
                             "content": "Stands alone.\n\n## Observations\n\n- [finding] The pier is old #harbor\n"}, SAVED),
        Step("add_observation", lambda replies: {
            "note": replies[1]["path"], "category": "finding", "text": "The invented ice came late",
            "links": [{"relation": "cites", "page": replies[0]["path"]}]}, SAVED),
        Step("manage_memory", lambda replies: {"operation": "files.move", "arguments": {
            "old_path": replies[0]["path"], "new_path": replies[0]["path"].replace("pilot", "moved")}}, SAVED),
        Step("add_observation", {"note": TIDE, "category": "finding", "text": "The gauge is low", **alone}, SAVED),
    ))


def _drawn() -> Case:
    seed = os.environ[SEED]
    return _moved() if seed == MOVED else _Drawn(int(seed)).case(int(os.environ.get(CALLS, "45")))


def _served(seed: int | str, layout: str, out: Path) -> Any:
    """One seed's calls as both twins served them, compared."""
    def run(arguments: list[str], log: Path, hash_seed: str, seconds: int = cli.CHILD_SECONDS) -> None:
        env = {**os.environ, "PYTHONHASHSEED": hash_seed, SEED: str(seed)}
        with log.open("w", encoding="utf-8") as stream:
            subprocess.run([sys.executable, __file__, *arguments], env=env, stdout=stream, stderr=subprocess.STDOUT,
                           timeout=seconds, check=True)

    was, cli._child = cli._child, run
    try:
        return cli.run_fixture(cases.OPEN, layout, ["add_observation/drawn"], cli.SERVED, out)
    finally:
        cli._child = was


def _accused(run: Any) -> dict[str, dict[str, int]]:
    """The classes of difference that the audit counts against each command of the engine."""
    checks = ((command, check) for command, figures in run.audit["commands"].items() for check in figures.values())
    return {command: check["classes"] for command, check in checks if check["different"]}


NEEDS_ENGINE = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")


@NEEDS_ENGINE
@pytest.mark.parametrize("layout", cases.LAYOUTS)
def test_the_audit_does_not_accuse_a_save_whose_source_moved_later(layout: str, tmp_path: Path) -> None:
    """A person cites a letter in a remark and later moves the letter. The remark is stored as Python stores it: its claims
    keep the path that the letter had. Catches an audit that works them out from the new path. The status then says that
    the engine's `add_observation` differs, and the owner switches it off for no reason, or no longer believes the audit
    when it is right."""
    run = _served(MOVED, layout, tmp_path)
    assert not run.broken, run.broken
    assert [step.python_made for step in run.steps if step.tool == "add_observation"] == [None, None]
    assert [diff for step in run.steps for diff in step.diffs] == []
    assert _accused(run) == {}


@NEEDS_ENGINE
def test_a_drawn_save_leaves_and_answers_what_python_does(tmp_path: Path) -> None:
    """A person would find a remark whose source is missing or stands in another place, a second page for one recap, or
    an answer that the page contradicts."""
    seeds = [int(seed) for seed in os.environ.get("RECHECK_SN2_SEEDS", "213").split(",")]
    jobs = [(seed, layout) for seed in seeds for layout in cases.LAYOUTS]
    for seed, layout in jobs:
        (tmp_path / f"{seed}-{layout}").mkdir()
    runs = [_served(seed, layout, tmp_path / f"{seed}-{layout}") for seed, layout in jobs]
    wrong, made = [], Counter[str]()
    for (seed, layout), run in zip(jobs, runs, strict=True):
        for step in run.steps:
            wrong += [f"seed {seed} {layout} {step.at}: {diff.cls}: {diff.example}" for diff in step.diffs]
            if step.command != "opening" and step.says != READ:
                made[f"{step.tool} {step.python_made or 'engine'}"] += 1
        wrong += [f"seed {seed} {layout}: {line}" for line in run.broken if "of the run and not of the save" not in line]
        wrong += [f"seed {seed} {layout}: the audit says {command}: {name}"
                  for command, classes in _accused(run).items() for name in classes]
    print(json.dumps(made, indent=1, sort_keys=True))
    assert not wrong, "\n".join(wrong[:40])
    unmade = [command for command in COMMANDS if not made[f"{command} engine"]]
    assert not unmade, f"the engine made none of {unmade}: {made}"


if __name__ == "__main__":
    if SEED in os.environ and "--case" in sys.argv:
        cases.BY_ID["add_observation/drawn"] = _drawn()
    raise SystemExit(child.main(sys.argv[1:]))
