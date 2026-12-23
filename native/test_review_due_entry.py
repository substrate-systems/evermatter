"""The engine's `review::due` decides a stored due entry by its short id as Python does, or refuses by name.

The tests share one vault in store mode. Python makes its due-state projection, then pages change behind it. For each
call Python and the engine start from the same store, projection and review state. A saved decision must give the same
file and the same reply. A refused one must leave the file alone, and Python must have no such item on that page, or the
refusal must be one that hands a servable call to Python.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_due_entry.py``. It builds
the engine's test binary with cargo, or uses the one that ``EVERMATTER_SAVE_TEST_BINARY`` names.
"""

from __future__ import annotations

import collections
import contextlib
import copy
import datetime as dt
import hashlib
import itertools
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import _vault_backend as backend
import pytest
import time_machine
from test_managed_collections_migration import loopback_coordinator
from test_review_state_parity import binary, rules  # noqa: F401
from test_review_state_writers import place
from test_save_protocol import CALLER
from test_vault_store_migration import _lease_environment

from evermatter import (
    access,
    attention,
    audit,
    commands,
    context_refs,
    contradiction_stance,
    due_state,
    find_corpus,
    lifecycle_statuses,
    note_cohesion,
    note_types,
    page_ids,
    relation_registry,
    review_ids,
    review_state,
    save_state_rows,
    semantic_index,
    semantic_kinds,
    semantic_language_registry,
    semantic_units,
    writer_lease,
)
from evermatter.collection_store import connection, preview
from evermatter.governance.principal import library_scope
from evermatter.vault_store import read, write
from evermatter.vocabulary import instances, registry

pytestmark = [pytest.mark.usefixtures("_isolate_state_root"), pytest.mark.timeout(170), pytest.mark.skipif(sys.platform != "linux", reason="Python holds files on Linux only")]

DRIVER = "review::due::tests::decide_the_calls"
CALLS, ANSWERS = "EVERMATTER_REVIEW_CALLS", "EVERMATTER_REVIEW_ANSWERS"
FOLDER = "Knowledge Base/Notes/Insights"
NOW = dt.datetime(2026, 7, 10, 12, tzinfo=dt.UTC)
RANDOM_PAGES, SEED = 80, 20260710
DATED, ASKED, SIZED = "prediction_window", "question_aging", "note_cohesion"
#: The refusals that leave a call which Python can serve from the entry's page.
HANDS_OVER = {"page_identity", "page_unported"}


# --- what Python states with a call -------------------------------------------------------------


def check_functions() -> dict[str, str]:
    """The function of `audit` that `due_state._page_rechecks` calls for each category."""
    called: list[str] = []
    with pytest.MonkeyPatch.context() as patch:
        for name in [name for name in vars(audit) if name.startswith("_check_")]:
            patch.setattr(audit, name, lambda *_, _name=name, **__: called.append(_name) or [])
        found = {}
        for category, check in due_state._page_rechecks().items():
            called.clear()
            check(Path("/nowhere"), [], today=NOW.date(), now=NOW)
            [found[category]] = called
    return found


def checks(root: Path) -> dict[str, dict[str, Any]]:
    """`review::due::Check` of each category, with the words of the vault's registries."""
    language, relations = semantic_language_registry.load_registry(root), relation_registry.load_registry(root)
    known = {*relations.core, *relations.aliases, *relations.extensions}
    for extension in relations.extensions.values():
        known |= set(getattr(extension, "aliases", ()))
    known |= {relation_registry.CORE_PREFIX + key for key in relations.core}
    bears_on = sorted(spelling for spelling in known if relations.has(
        relations.resolve(spelling, origin="semantic_relation").canonical or "", "bears_on"))
    kinds, aliases = language.kinds_with("question"), semantic_kinds.heading_aliases()
    plan = semantic_language_registry.unit_query_plan(
        language, categories=sorted(language.categories_with("question")), kinds=sorted(kinds))
    stated = save_state_rows._headings(semantic_language_registry.core_registry())
    basis = note_types.Basis(root)
    skipped = ["index.md", "log.md"]
    forms: dict[str, dict[str, Any]] = {
        "_check_prediction_window": {"check": "dated_claim", "skipped": skipped, "bears_on": bears_on},
        "_check_question_aging": {
            "check": "aged_question", "skipped": skipped, "bears_on": bears_on, "days": audit.QUESTION_AGING_DAYS,
            "asks": {
                "headings": {
                    "written": [key for key in stated["written"] if aliases.get(key, key) in kinds],
                    "resolved": [key for key in stated["resolved"] if language.resolve_heading(key).resolved in kinds]},
                "categories": sorted(plan.category_labels),
                "labels": sorted(plan.category_labels | plan.category_kind_labels | plan.kind_labels)}},
        "_check_note_cohesion": {
            "check": "size_step", "skipped": sorted(find_corpus.NAVIGATION_BASENAMES), "first": note_cohesion.BASE_STEP_UNITS,
            "factor": note_cohesion.STEP_FACTOR,
            "types": {key: key in basis.keys(note_types.compiled) for key in basis.keys(lambda _type: True)}},
    }
    return {category: forms.get(function, {"check": function}) for category, function in check_functions().items()}


def speaks_shipped_words(root: Path) -> bool:
    core = relation_registry.core_registry()
    own, shipped = (semantic_index._registry_hashes(language, core)[0] for language in (
        semantic_language_registry.load_registry(root), semantic_language_registry.core_registry()))
    return own == shipped and instances.configuration(root) is None


def projection(root: Path) -> dict[str, Any]:
    return {"main": str(due_state.state_path(root)), "side": str(due_state.side_path(root)),
            "version": due_state.SCHEMA_VERSION, "side_family": due_state.SIDE_FAMILY}


# --- the vault ----------------------------------------------------------------------------------


def text(name: str, *sections: str, id: str | None = "", **header: Any) -> str:
    known = {"type": "insight", "exomem_id": str(uuid.uuid5(uuid.NAMESPACE_URL, name)) if id == "" else id,
             "title": name, "created": "2026-01-02", "updated": "2026-01-03", **header}
    lines = [f"{key}: {value}" for key, value in known.items() if value is not None]
    return "\n".join(["---", *lines, "---", "", f"# {name}", "", *(f"{section}\n" for section in sections)])


def claim(words: str, due: str = "2026-07-01", *more: str, title: str = "Prediction") -> str:
    return "\n".join([f"## {title}", f"- check_by: {due}", *more, "", words])


def question(words: str, *more: str, title: str = "Open Question") -> str:
    return "\n".join([f"## {title}", *more, "", words])


def facts(count: int) -> str:
    return "\n".join(["## Observations", *(f"- [finding] Bell {n} rings twice #harbor" for n in range(count))])


def path(name: str) -> str:
    return f"{FOLDER}/{name}.md"


#: Attribution of a page. It is no prose, but the checks of units read the body with it.
SIGNED = '<!-- exomem-origin:v1 {"reason":"Met at the quay."} -->'


#: The tree that `_access.yaml` closes for edits.
CLOSED = f"{FOLDER.partition('/')[2]}/Closed"
#: The pages of the named cases as the projection knows them.
PAGES = {
    "Closed/Closed claim": text("Closed claim", claim("The dam holds."), facts(9)),
    "Quay/index": text("Quay index", claim("The quay floods."), question("Who sweeps the quay?"), facts(9)),
    "Quay/log": text("Quay log", claim("The quay log ends."), question("Who keeps the log?"), facts(9)),
    "Dock/Index": text("Dock index", claim("The dock floods."), facts(9)),
    "Signed claim": text("Signed claim", claim(f"{SIGNED}\n\nThe keeper signs."), facts(9)),
    "Wide thread": text("Wide thread", question("Where does the rope end?", title="Open  Threads")),
    "Doubled name": text("Doubled name", claim("The rope parts.", "2026-07-01", "- id: rope-parts")),
    "Harbor claim": text("Harbor claim", claim("The north pier floods.")),
    "Harbor question": text("Harbor question", question("Who lights the lamp?")),
    "Harbor size": text("Harbor size", facts(9)),
    "Three claims": text("Three claims", claim("The first bell cracks."), claim("The second bell cracks."), claim("The third bell cracks.")),
    "Twin claims": text("Twin claims", claim("The same bell cracks."), "## Interlude\n\nA pause.", claim("The same bell cracks.")),
    "Named claims": text("Named claims", claim("The rope holds.", "2026-07-01", "- id: rope-holds"), claim("The rope frays.", "2026-07-02")),
    "Two kinds": text("Two kinds", claim("The mast leans."), question("Why does the mast lean?"), facts(8)),
    "Due today": text("Due today", claim("The lamp fails.", "2026-07-10")),
    "Due tomorrow": text("Due tomorrow", claim("The oil runs out.", "2026-07-11")),
    "Young question": text("Young question", question("Who paints the hull?"), created="2026-06-11"),
    "Crlf claim": text("Crlf claim", claim("The tide turns early.")).replace("\n", "\r\n"),
    "Accented claim": text("Accented claim", claim("Der K\u00f6nig z\u00e4hlt \u20ac 5 \U0001f41f.")),
    "Attributed claim": text("Attributed claim", claim("The buoy drifts."), "<!-- a remark -->\n\n" + facts(3)),
    "Closed later": text("Closed later", claim("The gull returns.")),
    "Answered later": text("Answered later", question("Where is the anchor?")),
    "Reworded claim": text("Reworded claim", claim("The crane jams.")),
    "Postponed claim": text("Postponed claim", claim("The gate rusts.")),
    "Edited beside": text("Edited beside", claim("The winch slips.")),
    "Parked claim": text("Parked claim", claim("The skiff leaks.")),
    "Oddly parked": text("Oddly parked", claim("The dinghy leaks.")),
    "Moved claim": text("Moved claim", claim("The barge lists.")),
    "Deleted claim": text("Deleted claim", claim("The kiosk closes.")),
    "Reborn claim": text("Reborn claim", claim("The ferry sinks.")),
    "Grown note": text("Grown note", facts(9)),
    "Slightly grown": text("Slightly grown", facts(9)),
    "Shrunk note": text("Shrunk note", facts(9)),
    "Broad later": text("Broad later", facts(9)),
    "Retyped note": text("Retyped note", facts(9)),
    "Shared identity": text("Shared identity", claim("The net tears.")),
    "Nameless page": text("Nameless page", claim("The quay cracks."), id=None),
    "Broken later": text("Broken later", claim("The chain snaps.")),
    "Raced claim": text("Raced claim", claim("The mooring breaks.")),
    "Raced closing": text("Raced closing", claim("The cleat bends.")),
    "Raced deletion": text("Raced deletion", claim("The fender bursts.")),
    "Meeting claim": text("Meeting claim", claim("The beacon dims.")),
}


def changed_pages() -> dict[str, str]:
    """What the pages say after the projection was made. The projection does not follow."""
    return {
        "Closed later": PAGES["Closed later"].replace("- check_by: 2026-07-01", "- check_by: 2026-07-01\n- verdict: confirmed"),
        "Answered later": PAGES["Answered later"].replace("## Open Question", "## Open Question\n- relations: resolves: [[Harbor claim]]"),
        "Reworded claim": PAGES["Reworded claim"].replace("jams", "jams badly"),
        "Postponed claim": PAGES["Postponed claim"].replace("2026-07-01", "2026-09-01"),
        "Edited beside": PAGES["Edited beside"].replace("\n## ", "\nA remark.\n\n## Aside\n\nMore words.\n\n## ", 1) + "\n## Aside\n\nMore words.\n",
        "Parked claim": PAGES["Parked claim"].replace("type: insight", "type: insight\nstatus: archived"),
        "Oddly parked": PAGES["Oddly parked"].replace("type: insight", "type: insight\nstatus: half forgotten"),
        "Reborn claim": PAGES["Reborn claim"].replace(str(uuid.uuid5(uuid.NAMESPACE_URL, "Reborn claim")), str(uuid.uuid5(uuid.NAMESPACE_URL, "Another ferry"))),
        "Grown note": text("Grown note", facts(14)),
        "Slightly grown": text("Slightly grown", facts(13)),
        "Shrunk note": text("Shrunk note", facts(8)),
        "Broad later": text("Broad later", facts(9), tags="[harbor, '#Hub']"),
        "Retyped note": text("Retyped note", facts(9), type="harbor-almanac"),
        "Doubled name": PAGES["Doubled name"] + "\n" + claim("The rope parts.", "2026-07-01", "- id: rope-parts") + "\n",
        "Copied identity": text("Shared identity", "A copy."),
        "Broken later": PAGES["Broken later"].replace("title: Broken later", "title: [Broken later"),
    }


def drawn_page(draw: random.Random, number: int) -> str:
    """An invented page: units of many forms, and headers of many kinds."""
    words = [f"The {draw.choice(['north', 'south', 'old'])} {draw.choice(['pier', 'gate', 'lamp'])} {draw.choice(['holds', 'fails'])}." for _ in range(3)]
    parts = []
    for _ in range(draw.randint(1, 5)):
        key = draw.choice(["check_by", "check_by", "check_by", "Check By", "check-by", "CHECK__BY"])
        due = draw.choice(["2026-07-01", "2026-07-09", "2026-07-10", "2026-07-11", "2026-7-1", "2026-02-30", "2026-07-01T10:00", "2020-02-29", "soon", ""])
        more = [line for line in [
            "- verdict: " + draw.choice(["confirmed", "Refuted", "inconclusive", "maybe", ""]),
            "- relations: " + draw.choice(["supports: [[Harbor claim]]", "Evidenced By: [[Harbor claim]]", "core.resolves: [[Harbor size]]",
                                           "relates_to: [[Harbor size]], contradicts: [[Harbor claim]]", "supports", "supports:", "relates_to: [[Harbor claim]]"]),
            "- id: " + draw.choice(["bell-rope", "gate-post", "Not An Id!"]),
            "- category: " + draw.choice(["question", "Question", "finding", "question, finding", "finding, question", "unheard of"]),
            "- tags: harbor, tide", "- confidence: low",
        ] if draw.random() < 0.13]
        title = draw.choice(["Prediction", "Prediction", "prediction", "Hypothesis", "Open Question", "Open Question", "Open Questions", "open-question", "Question",
                             "Questions", "Open Threads", "Decision", "Finding", "Harbor chat", "open  question"])
        is_dated = draw.random() < (0.12 if "uestion" in title else 0.7)
        dated = [f"- {key}: {due}"] if is_dated else []
        lines = [*dated, *more]
        draw.shuffle(lines)
        level = draw.choice(["##", "##", "###", "#"])
        parts.append("\n".join([f"{level} {title}", *lines, *draw.choice([[""], [""], []]), draw.choice(words)]))
    if draw.random() < 0.4:
        parts.append(facts(draw.choice([3, 6, 8, 9, 12, 14, 20, 22])))
    if draw.random() < 0.15:
        parts.insert(draw.randrange(len(parts) + 1), SIGNED)
    if draw.random() < 0.15:
        parts.append("```\n" + claim("A fenced claim.") + "\n```")
    header: dict[str, Any] = {"type": draw.choice(["insight"] * 6 + ["pattern", "failure", "note", "source", "Insight", None])}
    if draw.random() < 0.3:
        header["status"] = draw.choice(["active", "Active", "draft", "superseded", "archived", "''", "done", "1"])
    if draw.random() < 0.3:
        header["tags"] = draw.choice(["[harbor]", "[hub]", "hub", "'#Snapshot'", "[harbor, '##moc']", "[1, 2]"])
    header["created"] = draw.choice(["2026-01-02"] * 5 + ["2026-06-10", "2026-06-11", "2026-06-09T23:30:00-05:00", "yesterday", "", None])
    header["updated"] = draw.choice(["2026-01-03", "2026-01-03", "2026-07-01", None])
    page = text(f"Drawn page {number}", *parts, **header)
    return page.replace("\n", "\r\n") if draw.random() < 0.08 else page


def redrawn_page(draw: random.Random, page: str) -> str:
    """The page after an edit that may or may not touch its findings."""
    edits: list[Callable[[str], str]] = [
        lambda page: page + "\nOne more line.\n",
        lambda page: page + "\n## Prediction\n- check_by: 2026-07-03\n\nThe new crane arrives.\n",
        lambda page: page.replace("2026-07-01", "2026-07-02", 1),
        lambda page: page.replace("holds", "fails", 1),
        lambda page: page.replace("- check_by:", "- verdict: confirmed\n- check_by:", 1),
        lambda page: page.replace("Open Question", "Finding", 1),
        lambda page: page.replace("\n## Observations", "\n## Observations\n- [finding] A late bell #harbor", 1),
        lambda page: re.sub(r"(?m)^type: .*$", "type: insight\nstatus: archived", page, count=1),
        lambda page: page.replace("\n# ", "\n## Prediction\n- check_by: 2026-07-01\n\nThe old pier holds.\n\n# ", 1),
        lambda page: page.replace("created: 2026-01-02", "created: 2026-07-01", 1),
    ]
    return draw.choice(edits)(page)


def colliding() -> dict[str, str]:
    """Two pages whose size entries have ids with one head: the search ends after some hundred thousand names."""
    seen: dict[str, int] = {}
    for number in itertools.count():
        head = page_ids.part_head(f"exomem://review/{size_id(numbered_id(number))}")
        if head in seen:
            return {f"Colliding note {n}": text(f"Colliding note {n}", facts(9), id=numbered_id(at)) for n, at in enumerate((seen[head], number))}
        seen[head] = number


def numbered_id(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012x}"


def size_id(page: str) -> str:
    """`review_state.review_id_for` of a page's size. The two rows would not share a head if this were another id."""
    return hashlib.sha256(f"exomem://memory/{page}:{SIZED}".encode()).hexdigest()[:24]


@dataclass
class World:
    root: Path
    env: dict[str, str]
    folder: Path
    inputs: dict[str, Any] = field(default_factory=dict)
    #: Every stored row with its category.
    rows: list[dict[str, Any]] = field(default_factory=list)

    @property
    def store(self) -> Path:
        return connection.store_path(self.root)

    def row(self, name: str, category: str = DATED, at: int = 0) -> dict[str, Any]:
        return [row for row in self.rows if row["path"] == path(name) and row["category"] == category][at]

    def stated(self) -> dict[str, Any]:
        with contextlib.closing(connection.open_reader(self.store)) as store:
            return save_state_rows.state(self.root, store)

    def edit(self, name: str, page: str) -> None:
        backend.write_page(self.root, path(name), page.encode())


def short(row: dict[str, Any]) -> str:
    return page_ids.part_id(context_refs.stored(row["ref"]), row["fingerprint"])


def rows_of(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [{**row, "category": category} for category, pages in payload["categories"].items()
            for bucket in pages.values() for kind in ("open", "pending") for row in bucket[kind]]


@pytest.fixture(scope="module")
def made(tmp_path_factory) -> Iterator[World]:
    """The vault, made once. Each test gets it through `world`, which names its folders again."""
    folder = tmp_path_factory.mktemp("due")
    draw = random.Random(SEED)  # noqa: S311 -- invented pages, no secret
    drawn = {f"Drawn page {number}": drawn_page(draw, number) for number in range(RANDOM_PAGES)}
    with pytest.MonkeyPatch.context() as patch, loopback_coordinator(folder) as url:
        env = {**_lease_environment(folder, url), "EVERMATTER_STATE_ROOT": str(folder / "state")}
        for name, value in env.items():
            patch.setenv(name, value)
        writer_lease.reset_managers_for_tests()
        token = backend._BACKEND.set("store")
        root = folder / "vault"
        backend.initialize_backend(root)
        (root / FOLDER).mkdir(parents=True)
        access.access_config_path(root).write_text(f"readonly:\n  - {CLOSED}\n", encoding="utf-8")
        for name, page in {**PAGES, **colliding(), **drawn}.items():
            (root / path(name)).parent.mkdir(exist_ok=True)
            (root / path(name)).write_bytes(page.encode())
        backend.prepare_vault(root)
        world = World(root, env, folder)
        with library_scope():
            with read.snapshot(root), pytest.MonkeyPatch.context() as quick:
                # The other audits take most of a minute, and no test here needs what they find.
                needed = {function for category, function in check_functions().items() if category in {DATED, ASKED, SIZED}}
                for name, check in list(vars(audit).items()):
                    if name.startswith("_check_") and name not in needed and check.__annotations__.get("return") == "list[AuditFinding]":
                        quick.setattr(audit, name, lambda *_, **__: [])
                due_state.reconcile(root, today=NOW.date(), now=NOW)
            world.rows = rows_of(due_state.load(root) or {})
            edits = {**changed_pages(), "Moved claim elsewhere": PAGES["Moved claim"]}
            edits |= {name: redrawn_page(draw, drawn[name]) for name in draw.sample(sorted(drawn), RANDOM_PAGES // 2)}
            with backend.backend_writer(root):
                write.commit(preview.bound_writer(root), write.StoreChange(write.Origin.GOVERNED, "later edits", puts=tuple(
                    write.PagePut(path(name), page.encode()) for name, page in edits.items())))
            backend.delete_page(root, path("Moved claim"))
            backend.delete_page(root, path("Deleted claim"))
            world.inputs = world.stated()
        yield world
        backend._BACKEND.reset(token)
        writer_lease.reset_managers_for_tests()


@pytest.fixture
def world(made, monkeypatch) -> Iterator[World]:
    for name, value in made.env.items():
        monkeypatch.setenv(name, value)
    writer_lease.reset_managers_for_tests()
    token = backend._BACKEND.set("store")
    review_state.state_path(made.root).unlink(missing_ok=True)
    with library_scope():
        yield made
    backend._BACKEND.reset(token)


# --- one call by both ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    name: str
    item: str
    #: The stored row that the case is about, if Python has to be asked.
    row: dict[str, Any] | None = None
    action: str = "dismiss"
    until: str | None = None
    why: str | None = "handled: the pier was seen to"
    now: dt.datetime = NOW
    #: The decisions that Python saved before: action, until, item.
    before: tuple[tuple[str, str | None, str], ...] = ()
    #: `saved`, or the name of the refusal. None takes either.
    wanted: str | None = "saved"
    #: What differs in the call that the engine gets.
    given: dict[str, Any] = field(default_factory=dict)


def about(name: str, row: dict[str, Any], **more: Any) -> Case:
    return Case(name, short(row), row, **more)


def state_for(world: World, before: bytes | None) -> review_state.ReviewStateStore:
    """A review state of one case alone, under locks of its own."""
    folder = world.folder / "states" / uuid.uuid4().hex
    folder.mkdir(parents=True, mode=0o700)
    store = review_state.ReviewStateStore(world.root)
    store.path = folder / store.path.name
    if before is not None:
        store.path.write_bytes(before)
        store.path.chmod(0o600)
    return store


def triage(world: World, item: str, action: str, until: str | None, why: str | None, now: dt.datetime) -> dict[str, Any]:
    with time_machine.travel(now, tick=False):
        return commands.op_triage_memory(world.root, item_id=item, action=action, until=until, why=why)


def python(world: World, case: Case) -> tuple[bytes | None, bytes | None, str]:
    """The state before and after the call, and the reply, or the code that Python raises."""
    live = review_state.state_path(world.root)
    live.unlink(missing_ok=True)
    for number, (action, until, item) in enumerate(case.before):
        triage(world, item, action, until, None, case.now - dt.timedelta(minutes=9 - number))
    before = live.read_bytes() if live.exists() else None
    if case.wanted not in {"saved", None}:
        return before, None, ""
    try:
        reply = json.dumps(triage(world, case.item, case.action, case.until, case.why, case.now), ensure_ascii=False)
    except ValueError as error:
        return before, None, str(error).partition(":")[0]
    return before, live.read_bytes(), reply


def given(world: World) -> dict[str, Any]:
    """What is the same in every call of this vault."""
    statuses = registry.load(lifecycle_statuses.SPEC, None).entries
    return {"principal": CALLER, "projection": projection(world.root), "stance": contradiction_stance.STANCE_ACTION,
            "speaks_shipped_words": speaks_shipped_words(world.root), "checks": checks(world.root),
            "statuses": {key: str(entry.attributes["class"]) for key, entry in statuses.items()}}


def call(common: dict[str, Any], case: Case) -> dict[str, Any]:
    return {**common, "item_id": case.item, "action": case.action, "until": case.until, "why": case.why, "now": case.now.isoformat(), **case.given}


class Engine:
    """The engine's test binary with some calls."""

    def __init__(self, program: str, world: World, calls: list[tuple[str, dict[str, Any], dict[str, Any]]], *,
                 store: Path | None = None, inputs: dict[str, Any] | None = None, stop: str | None = None) -> None:
        stem = world.folder / uuid.uuid4().hex
        stated, asked = stem.with_suffix(".inputs"), stem.with_suffix(".calls")
        stated.write_text(json.dumps(inputs or world.inputs), encoding="utf-8")
        asked.write_text(json.dumps({"store": str(store or world.store), "inputs": str(stated), "rules": rules(), "calls": calls, "stop": stop}), encoding="utf-8")
        reader, writer = os.pipe()
        self.process = subprocess.Popen(  # noqa: S603
            [program, "--exact", DRIVER, "--ignored", "--nocapture"], pass_fds=(writer,), stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, env={**os.environ, CALLS: str(asked), ANSWERS: str(writer)})
        os.close(writer)
        self.answers = os.fdopen(reader)

    def stopped(self) -> Engine:
        assert json.loads(self.answers.readline()) == "stopped"
        return self

    def go_on(self) -> Engine:
        assert self.process.stdin
        self.process.stdin.write(b"\n")
        self.process.stdin.flush()
        return self

    def ended(self) -> list[dict[str, Any]]:
        with self.answers:
            lines = [json.loads(line) for line in self.answers]
        assert self.process.stdin
        self.process.stdin.close()
        assert self.process.wait(60) == 0
        return lines


def compare(program: str, world: World, cases: list[Case], **more: Any) -> collections.Counter[str]:
    """Hold each call against Python, and say how each one ended."""
    assert len({case.name for case in cases}) == len(cases)
    common, theirs, stores = given(world), {}, {}
    for case in cases:
        theirs[case.name] = python(world, case)
        stores[case.name] = state_for(world, theirs[case.name][0])
    calls = [(case.name, place(stores[case.name]), call(common, case)) for case in cases]
    lanes = [calls[n::4] for n in range(4) if calls[n::4]]
    answers = {answer["name"]: answer for engine in [Engine(program, world, lane, **more) for lane in lanes] for answer in engine.ended()}
    assert set(answers) == set(theirs)
    ended: collections.Counter[str] = collections.Counter()
    wrong = []
    for case in cases:
        answer, (before, after, reply), file = answers[case.name], theirs[case.name], stores[case.name].path
        held = file.read_bytes() if file.exists() else None
        how = answer.get("refused", "saved")
        ended[how] += 1
        if case.wanted not in {how, None}:
            wrong.append(f"{case.name}: {how}, wanted {case.wanted}; {answer.get('unplaced')}")
        elif how == "saved" and (held, answer["reply"]) != (after, reply):
            wrong.append(f"{case.name}: the engine {answer['reply']}\n{held!r}\nPython {reply}\n{after!r}")
        elif how != "saved" and held != before:
            wrong.append(f"{case.name}: {how}, and the file changed")
    assert not wrong, f"{len(wrong)} of {len(cases)} differ:\n" + "\n".join(wrong[:12])
    return ended


def item_of_python(world: World, row: dict[str, Any], now: dt.datetime = NOW) -> bool:
    """Whether Python finds the row's item on its page without its queues."""
    with time_machine.travel(now, tick=False):
        return attention._item_from_projection(world.root, row["item_id"], row["fingerprint"]) is not None


# --- the cases ----------------------------------------------------------------------------------


def named(world: World) -> list[Case]:
    claimed, asked, sized = world.row("Harbor claim"), world.row("Harbor question", ASKED), world.row("Harbor size", SIZED)
    today, tomorrow = world.row("Due today"), world.row("Due tomorrow")
    one, two, three = (world.row("Three claims", at=at) for at in range(3))
    item, west, east = short(claimed), dt.timezone(dt.timedelta(hours=-2)), dt.timezone(dt.timedelta(hours=9))
    midnight = dt.datetime(2026, 7, 11, tzinfo=dt.UTC)
    cases = [
        about("a claim", claimed), about("a question", asked), about("a size", sized),
        about("a claim put off", claimed, action="snooze", until="2026-09-01"),
        about("a question put off", asked, action=" Snooze ", until="2026-09-01", why=None),
        about("a size reopened", sized, action="reopen", why=None),
        about("without a reason", claimed, why=None), about("a reason in other letters", claimed, why="deferred: \u00fcber \u20ac \U0001f41f"),
        about("decided before", claimed, before=(("dismiss", None, item),)),
        about("put off before", claimed, before=(("snooze", "2026-08-01", item),)),
        about("a put-off that has ended", claimed, before=(("snooze", "2026-07-08", item),)),
        about("reopened before", claimed, before=(("dismiss", None, item), ("reopen", None, item))),
        about("reopened after a decision", claimed, action="reopen", before=(("dismiss", None, item),)),
        about("beside another decision", claimed, before=(("dismiss", None, short(asked)), ("snooze", "2026-08-01", short(sized)))),
        about("the first of three", one), about("the second of three", two, before=(("dismiss", None, short(one)),)),
        about("the third of three", three, before=(("dismiss", None, short(one)), ("snooze", "2026-08-01", short(two)))),
        about("a named claim", world.row("Named claims", at=0)), about("beside a named claim", world.row("Named claims", at=1)),
        about("a twin", world.row("Twin claims", at=0)), about("the other twin", world.row("Twin claims", at=1)),
        about("a claim of two kinds", world.row("Two kinds")), about("a question of two kinds", world.row("Two kinds", ASKED)),
        about("other line ends", world.row("Crlf claim")), about("other letters", world.row("Accented claim")),
        about("beside a remark", world.row("Attributed claim")), about("with an attribution inside", world.row("Signed claim")),
        about("a wide heading", world.row("Wide thread", ASKED)), about("an index in other letters", world.row("Dock/Index")),
        about("a page edited beside it", world.row("Edited beside")), about("grown within the step", world.row("Slightly grown", SIZED)),
        about("one of two ids with one head", world.row("Colliding note 0", SIZED)),
        about("the other id with this head", world.row("Colliding note 1", SIZED)),
        # The day is the day in UTC, whatever the zone of the clock.
        about("due since midnight", today, now=midnight - dt.timedelta(days=1)),
        about("due in a zone ahead", today, now=midnight.astimezone(east)),
        about("due tomorrow, at the last moment", tomorrow, now=midnight - dt.timedelta(microseconds=1), wanted="entry_not_standing"),
        about("due tomorrow, now", tomorrow, now=midnight), about("due tomorrow, and it is late in the west", tomorrow, now=(midnight + dt.timedelta(minutes=90)).astimezone(west)),
        about("due tomorrow, already so in the east", tomorrow, now=(midnight - dt.timedelta(hours=3)).astimezone(east), wanted="entry_not_standing"),
        about("due before midnight in UTC", today, now=(midnight - dt.timedelta(hours=26)).astimezone(east), wanted="entry_not_standing"),
        about("not old enough", world.row("Harbor question", ASKED), now=dt.datetime(2026, 1, 31, 23, 59, tzinfo=dt.UTC), wanted="entry_not_standing"),
        about("just old enough", world.row("Harbor question", ASKED), now=dt.datetime(2026, 2, 1, tzinfo=dt.UTC)),
        # The page has changed.
        about("a verdict", world.row("Closed later"), wanted="entry_not_standing"),
        about("an answer", world.row("Answered later", ASKED), wanted="entry_not_standing"),
        about("other words", world.row("Reworded claim"), wanted="entry_not_standing"),
        about("a later date", world.row("Postponed claim"), wanted="entry_not_standing"),
        about("archived", world.row("Parked claim"), wanted="entry_not_standing"),
        about("a status of no registry", world.row("Oddly parked"), wanted="page_unported"),
        about("moved", world.row("Moved claim"), wanted="page_missing"), about("deleted", world.row("Deleted claim"), wanted="page_missing"),
        about("another page in its place", world.row("Reborn claim"), wanted="entry_not_standing"),
        about("the next step", world.row("Grown note", SIZED), wanted="signal_changed"),
        about("below the step", world.row("Shrunk note", SIZED), wanted="entry_not_standing"),
        about("broad on purpose", world.row("Broad later", SIZED), wanted="entry_not_standing"),
        about("a type of no registry", world.row("Retyped note", SIZED), wanted="page_unported"),
        about("a second unit with its name", world.row("Doubled name"), wanted="entry_not_standing"),
        about("an identity of two pages", world.row("Shared identity"), wanted="page_identity"),
        about("a page without an identity", world.row("Nameless page"), wanted="page_identity"),
        about("a header that does not parse", world.row("Broken later"), wanted="page_unported"),
        # The id is compared as it is.
        Case("capital letters", item.upper(), wanted="entry_not_stored"), Case("a space before", f" {item}", wanted="entry_not_stored"),
        Case("a space after", f"{item} ", wanted="entry_not_stored"), Case("the head alone", item.partition(".")[0], wanted="entry_not_stored"),
        Case("another version", item[:-1] + ("a" if item[-1] != "a" else "b"), wanted="entry_not_stored"), Case("nothing", "", wanted="entry_not_stored"),
        Case("a reference", claimed["ref"], wanted="other_reference"), Case("a stored reference", context_refs.stored(claimed["ref"]), wanted="other_reference"),
        # The call itself.
        about("no such action", claimed, action="forget", wanted="action"), about("a stance", claimed, action="Competing", wanted="stance"),
        about("a put-off without a day", claimed, action="snooze", wanted="snooze_date"), about("a put-off to the past", claimed, action="snooze", until="2026-07-09"),
    ]
    restricted = {"unrestricted": {**CALLER, "unrestricted": False}, "not an owner": {**CALLER, "is_owner": False},
                  "under a ceiling": {**CALLER, "ceiling": {**CALLER["ceiling"], "restricts": True}},
                  "without a word of a ceiling": {**CALLER, "ceiling": None}}
    for name, principal in restricted.items():
        # Before anything is read: there is no such projection.
        nowhere = {**projection(world.root), "main": str(world.folder / "nowhere")}
        cases.append(about(f"a caller: {name}", claimed, wanted="restricted_caller", given={"principal": principal, "projection": nowhere}))
    cases.append(about("words of the vault's own", claimed, wanted="vocabulary_extended", given={"speaks_shipped_words": False}))
    return cases


def of_projections(world: World) -> list[Case]:
    """Projections that Python did not write as they are, or that are no longer whole."""
    whole = json.loads(due_state.state_path(world.root).read_text(encoding="utf-8"))
    side = json.loads(due_state.side_path(world.root).read_text(encoding="utf-8"))
    claimed, sized = world.row("Harbor claim"), [world.row(f"Colliding note {n}", SIZED) for n in range(2)]
    cases = []

    def with_files(name: str, wanted: str, main: Any = whole, beside: Any = side, row: dict[str, Any] = claimed) -> None:
        folder = world.folder / f"projection {name}"
        folder.mkdir()
        for file, content in (("main", main), ("side", beside)):
            if content is not None:
                (folder / file).write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
        files = {**projection(world.root), "main": str(folder / "main"), "side": str(folder / "side")}
        cases.append(about(f"projection: {name}", row, wanted=wanted, given={"projection": files}))

    def edited(edit: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
        other = copy.deepcopy(whole)
        edit(other["categories"])
        return other

    def added(category: str, row: dict[str, Any], where: str = "Another page.md") -> dict[str, Any]:
        kept = {key: value for key, value in row.items() if key != "category"}
        return edited(lambda categories: categories.setdefault(category, {}).update({where: {"open": [kept], "pending": []}}))

    own = path("Harbor claim")
    with_files("as it is", "saved")
    with_files("missing", "projection_missing", main=None)
    with_files("cut", "projection_unreadable", main=json.dumps(whole).encode()[:-40])
    with_files("empty", "projection_unreadable", main=b"")
    with_files("of another release", "projection_unreadable", main={**whole, "version": whole["version"] + 1})
    with_files("a list", "projection_unreadable", main=[])
    with_files("without its second file", "projection_unreadable", beside=None)
    with_files("a second file cut", "projection_unreadable", beside=json.dumps(side).encode()[:-3])
    with_files("a second file of another release", "projection_unreadable", beside={**side, "version": side["version"] - 1})
    with_files("a second file that the first one does not name", "saved", main={key: value for key, value in whole.items() if key != "side_files"}, beside=None)
    # A pair of two times: the second file already has what the first one still has too.
    kept = {key: value for key, value in claimed.items() if key != "category"}
    with_files("a mixed pair", "reference_ambiguous", beside={**side, "entries": {own: {"open": [kept], "pending": []}}})
    with_files("the entry gone", "entry_not_stored", main=edited(lambda categories: categories[DATED].pop(own)))
    with_files("a pending entry", "saved", main=edited(lambda categories: categories[DATED].update({own: {"open": [], "pending": [kept]}})))
    with_files("without the row's own path", "saved", main=edited(lambda categories: categories[DATED][own]["open"][0].pop("path")))
    with_files("the stored spelling", "saved", main=edited(lambda categories: categories[DATED][own]["open"][0].update(ref=context_refs.stored(claimed["ref"]))))
    with_files("two fingerprints", "reference_ambiguous", main=added(DATED, {**claimed, "fingerprint": "0" * 24}))
    with_files("two categories", "reference_ambiguous", main=added(SIZED, claimed))
    with_files("the same row twice", "reference_ambiguous", main=added(DATED, claimed))
    with_files("one id for two", "entry_ambiguous", row=sized[0], main=added(SIZED, {**sized[1], "fingerprint": sized[0]["fingerprint"]}, "Other.md"))
    with_files("another page's path", "entry_not_standing", main=edited(lambda categories: categories[DATED][own]["open"][0].update(path=path("Harbor question"))))
    ported = {category for category, check in checks(world.root).items() if check["check"] in {"dated_claim", "aged_question", "size_step"}}
    for category in sorted({*due_state.PROJECTION_CATEGORIES, *due_state._page_rechecks()} - ported):
        beside = {**side, "entries": {own: {"open": [kept], "pending": []}}}
        moved = edited(lambda categories: categories[DATED].pop(own))
        if category != due_state.SIDE_FAMILY:
            moved["categories"][category], beside = {own: {"open": [kept], "pending": []}}, side
        with_files(category, "category_not_ported", main=moved, beside=beside)
    return cases


def test_each_category_has_the_check_that_python_uses(world):
    """Catches a category that Python gives another check, and one that the engine takes without being told."""
    stated = checks(world.root)
    assert set(stated) == set(due_state._page_rechecks())
    assert {category: stated[category]["check"] for category in (DATED, ASKED, SIZED)} == {
        DATED: "dated_claim", ASKED: "aged_question", SIZED: "size_step"}
    assert len(stated) > 3, "no category is left that the engine must refuse"


def test_a_named_call_ends_as_in_python(binary, world):  # noqa: F811
    """Catches a decision on another item, in another form, or on an item that no longer stands."""
    cases = named(world)
    ended = compare(binary, world, cases)
    print(f"{len(cases)} calls: {dict(ended.most_common())}")
    # Where the engine says that the item is gone, Python does not find it on its page either.
    gone = [case for case in cases if case.row and case.wanted in {"entry_not_standing", "signal_changed", "page_missing"}]
    assert not [case.name for case in gone if item_of_python(world, case.row or {}, case.now)]
    assert ended["saved"] >= 30 and len(gone) >= 14
    assert short(world.row("Colliding note 0", SIZED))[:7] == short(world.row("Colliding note 1", SIZED))[:7]


def test_a_projection_that_is_not_whole_is_refused(binary, world):  # noqa: F811
    cases = of_projections(world)
    ended = compare(binary, world, cases)
    print(f"{len(cases)} projections: {dict(ended.most_common())}")
    assert ended["category_not_ported"] >= 10


def test_an_id_binds_as_in_python(binary, world):  # noqa: F811
    """Catches an id that the engine binds to another entry than `stored_by_head` and `bind_decision` do."""
    def queues(**_: Any) -> Any:
        raise LookupError("Python builds its queues")

    draw, cases, bound = random.Random(SEED), [], {}  # noqa: S311
    named_by = collections.Counter(context_refs.stored(row["ref"]) for row in world.rows)
    ids = [short(row) for row in world.rows if row.get("fingerprint")]
    strange = [draw.choice(ids)[:7] + draw.choice(ids)[7:] for _ in range(40)]
    for number, item in enumerate(dict.fromkeys([*ids, *strange, *(item.upper() for item in ids[:5])])):
        try:
            found = review_ids.bind_decision(queues, item=item, stored=due_state.stored_by_head(world.root, item.partition(".")[0]))
        except LookupError:
            found = None
        bound[str(number)] = found
        # An action that Python knows and the engine leaves to it only after it has bound the id.
        cases.append(Case(str(number), item, wanted=None, given={"checks": {}}))
    common = given(world)
    empty = place(state_for(world, None))
    answers = Engine(binary, world, [(case.name, empty, call(common, case)) for case in cases]).ended()

    # A dated question is an item of two categories, which Python drops and leaves to its queues. Two units with one name
    # of their own give two equal rows, of which Python takes the first and then does not find the item on the page.
    doubled = {short(row) for row in world.rows if named_by[context_refs.stored(row["ref"])] > 1}
    wrong = []
    for answer in answers:
        item, found = cases[int(answer["name"])].item, bound[answer["name"]]
        wanted = "reference_ambiguous" if item in doubled else "category_not_ported" if found else "entry_not_stored"
        if answer["refused"] != wanted:
            wrong.append((item, answer, found))
    assert not wrong, wrong[:5]
    found = sum(value is not None for value in bound.values())
    print(f"{found} ids bound, {len(bound) - found} not, {len(doubled)} of a doubled reference")
    assert doubled and found >= 100 and len(bound) - found >= 40


def test_drawn_pages_end_as_in_python(binary, world):  # noqa: F811
    """Catches a finding that the engine sees and Python does not, or the other way round, on pages that nobody wrote for it."""
    draw = random.Random(SEED + 1)  # noqa: S311
    rows = [row for row in world.rows if row["category"] in {DATED, ASKED, SIZED} and "Drawn page" in row["path"]]
    cases, standing = [], {}
    for number, row in enumerate(rows):
        now = draw.choice([NOW, NOW, NOW, NOW + dt.timedelta(days=1), dt.datetime(2026, 7, 9, 23, 59, 59, 999999, tzinfo=dt.UTC)])
        name = f"{number} {row['category']} {row['path'].rpartition('/')[2]}"
        standing[name] = item_of_python(world, row, now)
        action = draw.choice(["dismiss", "dismiss", "snooze", "reopen"])
        before = ((draw.choice(["dismiss", "reopen"]), None, short(row)),) if standing[name] and draw.random() < 0.2 and item_of_python(world, row) else ()
        # A row that Python does not find sends it to its queues, which take seconds: only the engine is asked.
        cases.append(about(name, row, now=now, action=action, until="2026-08-15" if action == "snooze" else None, before=before,
                           wanted="saved" if standing[name] else "gone"))
    common = given(world)
    # What is gone may have more than one name, so it is counted here and not by `compare`.
    empty = place(state_for(world, None))
    gone = Engine(binary, world, [(case.name, empty, call(common, case)) for case in cases if case.wanted == "gone"])
    ended = compare(binary, world, [replace(case, wanted=None) for case in cases if case.wanted == "saved"])
    refused = collections.Counter(answer.get("refused", "saved") for answer in gone.ended())
    print(f"{len(cases)} entries. Python finds {sum(standing.values())}: {dict(ended.most_common())}. It does not find the rest: {dict(refused.most_common())}")
    assert "saved" not in refused, "the engine decided an item that Python does not find"
    assert not set(ended) - {"saved"} - HANDS_OVER, ended
    by_category = collections.Counter(row["category"] for row in rows)
    assert min(by_category[category] for category in (DATED, ASKED, SIZED)) >= 12, by_category
    assert ended["saved"] >= 35 and refused.total() >= 12


def each_unit(world: World) -> dict[str, Any]:
    """A projection that has every unit of every page as due in one of two categories, and every page at some step.

    Python would store few of these rows, so nothing but the look at the page can refuse the others.
    """
    draw, pages = random.Random(SEED + 2), {}  # noqa: S311
    language, relations = semantic_language_registry.load_registry(world.root), relation_registry.load_registry(world.root)
    with contextlib.closing(connection.open_reader(world.store)) as store:
        for rel, body in store.execute("SELECT path, body FROM store_pages WHERE path LIKE ? ORDER BY path", (f"{FOLDER}/%",)):
            page = find_corpus.CACHE.get(world.root / rel, world.root)
            assert bytes(body)
            if page is not None:
                pages[rel] = page
    refs = review_state.refs_for_paths(world.root, list(pages))
    categories: dict[str, dict[str, Any]] = {DATED: {}, ASKED: {}, SIZED: {}}

    def add(category: str, rel: str, version: str, partition: str) -> None:
        item = review_state.item_id(refs[rel], partition=partition)
        reasons = [{"category": category, "meta": {"signal_version": version}, "related_paths": []}]
        signal = review_state.fingerprint(target_ref=refs[rel], categories=[category], reasons=reasons, related_refs=[])
        row = {"due_since": "2026-07-01", "fingerprint": signal, "item_id": item, "path": rel, "ref": review_state.review_ref(item)}
        categories[category].setdefault(rel, {"open": [], "pending": []})["open"].append(row)

    for rel, page in pages.items():
        document = semantic_units.parse_semantic_units(
            page.body, path=rel, validate=False, language_registry=language, relation_registry=relations, page_type=page.page_type)
        for unit in dict.fromkeys(unit.fingerprint for unit in document.rich_units):
            [asks] = {language.unit_has(each, "question") for each in document.rich_units if each.fingerprint == unit}
            add(ASKED if asks != (draw.random() < 0.1) else DATED, rel, unit, unit)
        size = note_cohesion.step_for(len(document.units))
        add(SIZED, rel, str(size[0] if size else note_cohesion.BASE_STEP_UNITS), SIZED)
    return {"version": due_state.SCHEMA_VERSION, "categories": categories}


def test_each_unit_of_each_page_stands_as_in_python(binary, world):  # noqa: F811
    """Catches a verdict, a relation, a date, a status, a type, a name or a tree that one side alone goes by."""
    held = due_state.state_path(world.root)
    kept = held.read_bytes()
    try:
        held.write_text(json.dumps(each_unit(world)), encoding="utf-8")
        rows = rows_of(due_state.load(world.root) or {})
        with read.snapshot(world.root):
            found = [item_of_python(world, row) for row in rows]
        common, files = given(world), []
        for number, row in enumerate(rows):
            files.append((str(number), place(state_for(world, None)), call(common, about(str(number), row))))
        lanes = [Engine(binary, world, files[lane::4]) for lane in range(4)]
        answers = {answer["name"]: answer.get("refused", "saved") for lane in lanes for answer in lane.ended()}
    finally:
        held.write_bytes(kept)
    ends = collections.Counter((is_found, answers[str(number)]) for number, is_found in enumerate(found))
    print(f"{len(rows)} units and pages: {dict(ends.most_common())}")
    wrong = [(row["category"], row["path"], is_found, answers[str(number)]) for number, (row, is_found) in enumerate(zip(rows, found, strict=True))
             if (is_found and answers[str(number)] not in {"saved", *HANDS_OVER}) or (not is_found and answers[str(number)] == "saved")]
    assert not wrong, wrong[:8]
    for category in (DATED, ASKED, SIZED):
        here = [is_found for row, is_found in zip(rows, found, strict=True) if row["category"] == category]
        assert sum(here) >= 20 and len(here) - sum(here) >= 20, (category, here)


# --- the store and other writers ----------------------------------------------------------------


@contextlib.contextmanager
def store_with(world: World, *statements: tuple[str, tuple[Any, ...]]) -> Iterator[Path]:
    """A copy of the store, changed by hand."""
    copied = world.folder / f"{uuid.uuid4().hex}.sqlite"
    with contextlib.closing(sqlite3.connect(world.store)) as source, contextlib.closing(sqlite3.connect(copied)) as target:
        source.backup(target)
        for statement, values in statements:
            target.execute(statement, values)
        target.commit()
    yield copied


def test_a_page_whose_rows_are_behind_is_refused(binary, world):  # noqa: F811
    """Catches a reference that is taken from the rows while a page with this identity waits for its own."""
    case = about("behind", world.row("Harbor claim"))
    identity = str(uuid.uuid5(uuid.NAMESPACE_URL, "Harbor claim"))
    with contextlib.closing(sqlite3.connect(world.store)) as store:
        columns = {name: (kind, needed, default) for _, name, kind, needed, default, _ in store.execute("PRAGMA table_info(store_derivation_queue)")}
    for at, claimed, wanted in [(path("Harbor claim"), identity, "derivation_behind"), ("Other.md", identity, "derivation_behind"),
                                ("Other.md", None, "derivation_behind"), ("Other.md", "another", "saved")]:
        row = {"path": at, "operation": "derive", "claim": claimed}
        row |= {name: 1 if "INT" in kind.upper() else "x" for name, (kind, needed, default) in columns.items() if needed and default is None and name not in row}
        insert = f"INSERT INTO store_derivation_queue ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})"  # noqa: S608
        with store_with(world, (insert, tuple(row.values()))) as copied:
            compare(binary, world, [replace(case, wanted=wanted)], store=copied)
    with contextlib.closing(sqlite3.connect(world.store)) as store:
        names = [name for _, name, *_ in store.execute("PRAGMA table_info(store_audit)")]
        kept = ", ".join("max(seq) + 1" if name == "seq" else "?" if name == "path" else name for name in names)
        audited = f"INSERT INTO store_audit SELECT {kept} FROM store_audit"  # noqa: S608
    with store_with(world, (audited, (access.access_config_path(world.root).relative_to(world.root).as_posix(),))) as copied:
        compare(binary, world, [replace(case, wanted="state_behind")], store=copied)


def test_the_place_that_python_states_decides(binary, world):  # noqa: F811
    """Catches a page of a collection, or one outside recall, that the engine takes for an ordinary note."""
    def with_place(name: str, **changed: Any) -> dict[str, Any]:
        inputs = copy.deepcopy(world.inputs)
        places = inputs["places"]
        places["kinds"].append({**places["kinds"][places["paths"][path(name)]], **changed})
        places["paths"][path(name)] = len(places["kinds"]) - 1
        return inputs

    claimed, sized = about("claim", world.row("Harbor claim")), about("size", world.row("Harbor size", SIZED))
    compare(binary, world, [claimed], inputs=with_place("Harbor claim"))
    compare(binary, world, [replace(claimed, wanted="page_unported")], inputs=with_place("Harbor claim", structured=True))
    compare(binary, world, [replace(sized, wanted="entry_not_standing")], inputs=with_place("Harbor size", admitted=False))
    unplaced = copy.deepcopy(world.inputs)
    unplaced["places"]["paths"].pop(path("Harbor claim"))
    compare(binary, world, [replace(claimed, wanted="unplaced")], inputs=unplaced)


def test_a_projection_replaced_between_its_files_is_refused(binary, world):  # noqa: F811
    main = world.folder / "replaced"
    main.write_bytes(due_state.state_path(world.root).read_bytes())
    case = about("replaced", world.row("Harbor claim"), given={"projection": {**projection(world.root), "main": str(main)}})
    store = state_for(world, None)
    engine = Engine(binary, world, [("replaced", place(store), call(given(world), case))], stop="projection").stopped()
    main.with_suffix(".new").write_bytes(main.read_bytes())
    main.with_suffix(".new").replace(main)
    assert engine.go_on().ended() == [{"name": "replaced", "refused": "projection_changed", "unplaced": []}]
    assert not store.path.exists()


@pytest.mark.parametrize(("name", "edit", "wanted"), [
    ("Raced claim", lambda page: page.replace("\n## ", "\nA line of its own.\n\n## ", 1), "page_changed"),
    ("Raced closing", lambda page: page.replace("- check_by:", "- verdict: confirmed\n- check_by:"), "entry_not_standing"),
    ("Raced deletion", None, "page_missing"),
])
def test_a_save_between_the_check_and_the_decision_refuses_it(binary, world, name, edit, wanted):  # noqa: F811
    """Catches a decision on a page that another writer changed after it was checked."""
    case = about(name, world.row(name))
    store = state_for(world, None)
    engine = Engine(binary, world, [(name, place(store), call(given(world), case))], stop="checked").stopped()
    if edit is None:
        backend.delete_page(world.root, path(name))
    else:
        world.edit(name, edit(PAGES[name]))
    assert engine.go_on().ended() == [{"name": name, "refused": wanted, "unplaced": []}]
    assert not store.path.exists()


def test_a_page_is_read_at_one_state_of_the_store(binary, world):  # noqa: F811
    """A save after the second look is a save after the decision: Python has the same order."""
    case = about("meeting", world.row("Meeting claim"))
    _, after, reply = python(world, case)
    store = state_for(world, None)
    engine = Engine(binary, world, [("meeting", place(store), call(given(world), case))], stop="confirmed").stopped()
    world.edit("Meeting claim", PAGES["Meeting claim"] + "\nA late line.\n")
    assert [answer["reply"] for answer in engine.go_on().ended()] == [reply]
    assert store.path.read_bytes() == after


def test_two_decisions_on_one_item_come_one_after_the_other(binary, world):  # noqa: F811
    """Catches a decision that is lost, or that is made on a file that another writer replaced."""
    row = world.row("Harbor claim")
    first, second = about("first", row, why="handled: first"), about("second", row, action="snooze", until="2026-09-01", why="deferred: second", now=NOW + dt.timedelta(seconds=1))
    live = review_state.state_path(world.root)
    orders = {}
    for one, two in [(first, second), (second, first)]:
        live.unlink(missing_ok=True)
        replies = {case.name: json.dumps(triage(world, case.item, case.action, case.until, case.why, case.now), ensure_ascii=False) for case in (one, two)}
        orders[one.name] = (live.read_bytes(), replies)
    common, store = given(world), state_for(world, None)
    held = Engine(binary, world, [("first", place(store), call(common, first))], stop="confirmed").stopped()
    waiting = Engine(binary, world, [("second", place(store), call(common, second))])
    time.sleep(0.5)
    assert not store.path.exists(), "the second one did not wait"
    answers = {answer["name"]: answer["reply"] for engine in (held.go_on(), waiting) for answer in engine.ended()}
    assert (store.path.read_bytes(), answers) == orders["first"]
    for _ in range(6):  # nobody is held, so either order is right
        store = state_for(world, None)
        engines = [Engine(binary, world, [(case.name, place(store), call(common, case))]) for case in (first, second)]
        answers = {answer["name"]: answer["reply"] for engine in engines for answer in engine.ended()}
        assert (store.path.read_bytes(), answers) in orders.values()


def test_a_decision_leaves_the_store_and_the_projection_alone(binary, world):  # noqa: F811
    files = [due_state.state_path(world.root), due_state.side_path(world.root)]
    before = [file.read_bytes() for file in files]
    with contextlib.closing(sqlite3.connect(world.store)) as store:
        def dumped() -> list[Any]:
            return [store.execute("PRAGMA data_version").fetchone(), store.execute("SELECT count(*), max(revision) FROM store_pages").fetchone()]
        held = dumped()
        assert compare(binary, world, [about("one", world.row("Harbor size", SIZED))])["saved"] == 1
        assert dumped() == held
    assert [file.read_bytes() for file in files] == before
