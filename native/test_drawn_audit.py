"""Prove the drawers of the audit's groups: the requests that they give, and that both sides answer them alike.

Each group is asked on an invented vault in both layouts, first as a store stands before its catalogue is built, then
whole. A reply must be Python's as JSON text. What the engine leaves to Python is counted by the name of its refusal.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import itertools
import json
import random
import sys
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, suppress
from pathlib import Path
from typing import Any

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests", REPOSITORY / "benchmarks"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from read_conformance import drawn_audit  # noqa: E402
from read_conformance.drawn_reviews import KINDS, Kind  # noqa: E402
from test_audit_contradictions_parity import against, near, plant  # noqa: E402
from test_audit_dates_parity import (  # noqa: E402
    ago,
    dated,
    decided,
    recap,
    recap_path,
    trial,
    unit,
)
from test_audit_links_parity import LAYOUTS, Side, entity, page, slip  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_recall_parity import indexed  # noqa: E402
from test_search_parity import serving  # noqa: E402
from test_vector_search_parity import embedded  # noqa: E402

from evermatter import (  # noqa: E402
    audit,
    commands,
    init,
    original_fixity,
    read_engine_audit_contradictions_state,
    read_engine_audit_dates_state,
    read_engine_audit_fields_state,
    read_engine_audit_indexes_state,
    read_engine_audit_links_state,
    read_engine_client,
    readiness,
)
from evermatter.collection_store import connection  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# `native/` has no conftest, as `test_review_parity` says.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

GROUPS = {
    "audit_links": read_engine_audit_links_state.CATEGORIES,
    "audit_dates": read_engine_audit_dates_state.CATEGORIES,
    "audit_indexes": read_engine_audit_indexes_state.CATEGORIES,
    "audit_fields": read_engine_audit_fields_state.CATEGORIES,
    "audit_contradictions": read_engine_audit_contradictions_state.CATEGORIES,
}
COMPARED = 30
#: Refusals that end by themselves while the service runs. Any other one is counted at once.
PASSING = {"warming", "busy", "store_closed", "identity_mismatch", "deadline"}
#: Without the catalogue of the pages and the table of originals, the calls that name one of these checks go back.
UNBUILT = {
    "audit_links": {"owner_identity"}, "audit_dates": set(), "audit_indexes": {"skill_findings", "original_fixity"},
    "audit_fields": {audit.OWNER_RELATION_MISSING}, "audit_contradictions": set(),
}
OLD = f"type: insight\ncreated: {ago(40)}"


def shown(title: str, at: int) -> str:
    """One of the Sources that name the same address with another text."""
    return slip(title, f"# {title}\n\n## Capture\n\nThe tide is {title}.\n", captured="2026-01-02", url="https://harbour.example/tide",
                evermatter_id=f"0f8fad5b-d9cb-469f-a165-70867728950{at}")


def pages(side: Side) -> dict[str, str]:
    """Pages about tools, books, plants and places, with something for each group to find."""
    claims = {f"Claims/{name}.md": near(name, vector) for name, vector in (("Plane", "v0x4096"), ("Chisel", "v0x3300"), ("Rasp", "v0x2600"))}
    return claims | {
        "index.md": "- Sources: 99\n- Notes: 5\n",
        "Entities/Tools/Awl.md": entity("Awl"), "Entities/Organizations/Quay mill.md": entity("Quay mill", entity_type="organization", self=True),
        "Entities/Organizations/Elm press.md": entity("Elm press", entity_type="organization", self=True),
        "Shelf/Oak.md": page("Oak", "See [[No such plant]] and [[Awl.pdf]].", tags=["Hand Saw", "hand_saw"], project="no-such-project"),
        "Shelf/Ash.md": page("Ash", against("Oak"), tags=["hand-saw"], sources=["[[Lost book]]"]),
        "Shelf/Elm.md": page("Elm", "Old.", status="superseded", superseded_by="[[No heir]]"),
        "Shelf/Fern.md": page("Fern", "A fern.", type="gadget", status="whirling"),
        "Shelf/Moss.md": page("Moss", "Damp.", type="pattern", project="work"),
        "Sources/Notes/Low.md": shown("low", 1), "Sources/Notes/High.md": shown("high", 2),
        "Sources/Notes/Card.md": slip("Card", evidence_file=side.path("Sources/Notes/gone.pdf")),
        "Notes/Glue.md": trial(ago(50), "3"), "Notes/Varnish.md": dated(unit("Prediction", f"check_by: {ago(5)}")),
        "Notes/Wax.md": dated(unit("Open question", text="Does the wax hold?"), front=OLD), recap_path(1, 1): recap(body=decided("Oak")),
        "Skills/saw/SKILL.md": "---\nname: saw\n---\n\nCut.\n",
    }


#: What the pages above make each group find. The others of a group find nothing there, which both sides must say too.
FOUND = {
    "audit_links": {"broken_wikilink", "forward_reference", "orphan_entity", "unresolved_source_citation", "owner_identity",
                    "source_pointer_drift", "supersession_integrity"},
    "audit_dates": {"uncompiled_episode", "unfinished_experiments", "prediction_window", "question_aging"},
    "audit_indexes": {"index_drift", "duplicate_source_url", "skill_findings", "original_fixity"},
    "audit_fields": {"tag_inconsistency", "frontmatter_compliance", "unregistered_project_key"},
    "audit_contradictions": {"corpus_contradictions"},
}


def texts(part: Any) -> Iterator[str]:
    if isinstance(part, str):
        yield part
    elif isinstance(part, (dict, list)):
        for value in part.values() if isinstance(part, dict) else part:
            yield from texts(value)


def drawn(kind: Kind, side: Side | None, seed: int, count: int) -> list[dict]:
    root = side.root if side else Path("/nowhere")
    store = connection.store_path(root) if side else root / "none.sqlite"
    return list(itertools.islice(kind.draw(random.Random(seed), root, store), count))


class Asked:
    """One vault and the two answers to a request of one kind, each worded from the table alone."""

    def __init__(self, side: Side, kind: Kind) -> None:
        self.side, self.kind = side, kind

    def python(self, args: dict) -> str:
        return json.dumps(getattr(commands, self.kind.function)(self.side.root, **args), ensure_ascii=False)

    def engine(self, args: dict) -> read_engine_client.EngineReply:
        root = self.side.root
        frame = owner_frame(root)
        for part, (module, function) in self.kind.state.items():
            frame["state"][part] = getattr(importlib.import_module(module), function)(root)
        # The derived files that the state names are granted with the store's own.
        folder = Path(frame["store"]["root"])
        beside = {path.relative_to(folder).as_posix(): path for path in folder.rglob("*") if path.is_file()}
        for name in beside.keys() & set(texts(frame["state"])):
            # The log of a database goes when its last writer closes it, also after it was listed.
            with suppress(FileNotFoundError):
                frame["store"]["files"][name] = read_engine_client.file_identity(beside[name])
        return self.side.engine.request(self.kind.operation, args, **frame)

    async def compare(self, args: dict) -> tuple[str | None, str]:
        """Why the engine leaves the call to Python, or None where both replies are the same text, and Python's reply."""
        for attempt in range(40):
            oracle = await asyncio.to_thread(self.python, args)
            served = await asyncio.to_thread(self.engine, args)
            if served.status == "served" and json.dumps(served.reply, ensure_ascii=False) == oracle:
                return None, oracle
            if served.status != "served" and served.reason not in PASSING:
                return served.reason, oracle
            # The service can work on the vault between the two calls. A difference that stays is one of the replies.
            if served.status == "served" and attempt >= 3:
                break
            await asyncio.sleep(0.2)
        assert served.status == "served", (args, served.reason)
        assert json.dumps(served.reply, ensure_ascii=False, indent=1) == json.dumps(json.loads(oracle), ensure_ascii=False, indent=1), args
        raise AssertionError(args)


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """A vault whose pages have vectors, some of them the ones that they name."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_CONTRADICTION_FLOOR", "0.5")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        plant(tmp_path / "model", monkeypatch)
        readiness.reset()
        try:
            yield Side(root, engine_client, LAYOUTS[request.param])
        finally:
            readiness.reset()


def test_the_table_has_each_group_of_the_audit():
    assert set(GROUPS) <= set(KINDS)
    for name in GROUPS:
        kind = KINDS[name]
        assert (kind.operation, kind.function) == ("audit", "op_audit") and kind.follow({}, {}) == []
        assert all(callable(getattr(importlib.import_module(module), function)) for module, function in kind.state.values())


@pytest.mark.parametrize("name", list(GROUPS))
def test_a_seed_gives_the_same_requests_again_and_each_choice(name):
    kind = KINDS[name]
    asked = drawn(kind, None, 7, 6000)
    assert asked == drawn(kind, None, 7, 6000) != drawn(kind, None, 8, 6000)
    assert {category for args in asked for category in args["categories"]} == GROUPS[name]
    assert {args.get("detail") for args in asked} == {None, *drawn_audit.DETAILS}
    assert {args.get("legacy_sample_limit") for args in asked} == {None, *range(audit.MAX_LEGACY_SAMPLE_LIMIT + 1)}
    # Two calls are different ones only when the engine is asked for something else: the order of the names is nothing.
    different = {json.dumps({**args, "categories": sorted(args["categories"])}, sort_keys=True) for args in asked}
    # A set has another order in each process, which must not reach the requests.
    orders = (sorted(GROUPS[name]), sorted(GROUPS[name], reverse=True))
    one, other = (list(itertools.islice(drawn_audit.requests(random.Random(7), order), 50)) for order in orders)
    assert one == other
    if name == "audit_contradictions":
        # One category alone, so the drawer gives each form once and ends.
        assert len(different) == len(asked) < 1000
    else:
        assert len(different) >= 1000


def originals(root: Path) -> None:
    """The table of stored originals as a pass and a walk leave it that ended now, with one that is gone."""
    with closing(original_fixity._connect(root)) as table, table:
        now = time.time()
        original_fixity._set_meta(table, pass_at=now, walk_at=now)
        table.execute("INSERT INTO originals(path, sha256, kind, binding, stored, state, cause, route) VALUES (?,?,?,?,0,?,?,?)",
                      ("Shelf/plan.pdf", hashlib.sha256(b"plan").hexdigest(), "file", "Shelf/plan.pdf.md", "missing", "unknown", "[]"))


def kept(folder: Path) -> dict[str, str]:
    """The digest of each file, without the two that SQLite keeps beside a database for its readers."""
    files = (path for path in folder.rglob("*") if path.is_file() and not path.name.endswith(("-wal", "-shm")))
    return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


async def unwritten(asked: Asked, args: dict, folder: Path) -> None:
    """Neither side writes a file. The service works on its own files at times, so one quiet round is the proof."""
    for _ in range(40):
        before = kept(folder)
        await asked.compare(args)
        after = kept(folder)
        if before == after:
            return
        await asyncio.sleep(0.5)
    raise AssertionError({name for name in before.keys() | after.keys() if before.get(name) != after.get(name)})


# The engine holds the vectors in the memory that it is granted.
@pytest.mark.parametrize("engine", [256 << 20], indirect=True, ids=["256MiB"])
@pytest.mark.parametrize("name", list(GROUPS))
def test_the_engine_answers_what_is_drawn_exactly_as_python_does(side, name, monkeypatch, tmp_path):
    kind = KINDS[name]
    asked = Asked(side, kind)
    unbuilt, whole, found = Counter(), Counter(), set()

    async def compared(told: Counter, seed: int) -> None:
        for args in drawn(kind, side, seed, COMPARED):
            reason, oracle = await asked.compare(args)
            told[reason or "served"] += 1
            found.update(finding["category"] for finding in json.loads(oracle)["findings"])
            if told is unbuilt:
                assert (reason == "index_missing") == bool(UNBUILT[name] & set(args["categories"])), (args, reason)

    async def scenario():
        async with serving():
            await side.write(pages(side))
            await embedded(side.root)
            await compared(unbuilt, 1)
            monkeypatch.delenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", raising=False)
            await asyncio.to_thread(indexed, side.root)
            await asyncio.to_thread(originals, side.root)
            [args] = drawn(kind, side, 3, 1)
            assert await asyncio.to_thread(asked.python, args) == await asyncio.to_thread(asked.python, args)
            await compared(whole, 2)
            await unwritten(asked, {"categories": sorted(GROUPS[name])}, tmp_path)

    asyncio.run(scenario())
    print(f"{name}: before the catalogue {dict(unbuilt)}, after it {dict(whole)}, found {sorted(found)}")
    assert whole == {"served": COMPARED}
    assert set(unbuilt) <= {"served", "index_missing"} and unbuilt.total() == COMPARED and unbuilt["served"] > 0
    assert bool(unbuilt["index_missing"]) == bool(UNBUILT[name])
    assert found >= FOUND[name], FOUND[name] - found
