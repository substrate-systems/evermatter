"""Ask what an episode holds through Python and through the built read engine, and compare the replies.

Python is the oracle: the engine gives the same reply byte for byte, or it refuses by a name and Python answers. Each
test that depends on the managed folder runs on a vault with one and on a vault without.

``PYTHONPATH=tests pytest -p conftest native/test_episode_reads_parity.py``
"""

from __future__ import annotations

import contextvars
import copy
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from anyio.from_thread import start_blocking_portal
from fastmcp import Client
from test_episode_workflow import _note_leaf, _proposal
from test_hunt_Q1 import mounted
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import engine_read, save, store_vault
from test_review_parity import held_at

from evermatter import (
    access,
    commands,
    curation,
    episode_materials,
    episode_workflow,
    init,
    kbdir,
    memory_refs,
    read_engine_client,
    schema,
    writer_lease,
)
from evermatter import episode_model as model
from evermatter import server as server_module
from evermatter.collection_store import connection
from evermatter.governance import policy
from evermatter.read_engine_episode_state import episode_frame_state
from evermatter.vault_store import held, importer
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(500)

KEY = "ep-" + "5e" * 16
READS = ("inspect", "candidates", "coverage")
NOTE = "Warm the vat before the first dip."


def text_of(reply: dict) -> str:
    return json.dumps(reply, ensure_ascii=False)


class Loom:
    """One vault with one episode, asked through both."""

    def __init__(self, root, engine, monkeypatch) -> None:  # noqa: F811
        self.root, self.monkeypatch = root, monkeypatch
        self.process, self.socket = engine
        self.client = read_engine_client.ReadEngineClient(self.socket, **PATIENT)
        self.client.reopen_store(1)
        self.told: Counter[str] = Counter()
        store = curation.CurationStore(root)
        self.runs = store.root
        audience = episode_frame_state(root)["audience"]
        self.path = store.root.parent / "episodes" / model._hash("exomem-episode-owner-directory-v2", audience) / (
            f"{model.episode_id(KEY)}.json")

    # --- Writes, each through Python's own command ---

    def write(self, action: str, **args) -> dict:
        shapes = schema.load_source_schema(self.root)
        return store_media.on_store_thread(
            self.root, lambda: commands.op_episode_memory(self.root, shapes, action, episode=KEY, **args))

    def record(self, **args) -> dict:
        given = {"subject": "Kestrel loom trial", "summary": "Settled the indigo vat.", "decided": ["Source the indigo"]}
        return self.write("record", **(given | args))

    def put(self, path: str, text: str) -> None:
        save(self.root, path, text)

    def settle(self) -> None:
        """Wait for the rows and the files of the pages that were just saved."""
        waiting = "SELECT (SELECT count(*) FROM store_derivation_queue), (SELECT count(*) FROM store_projection_queue)"
        until = time.monotonic() + 120
        while (left := self.sql(waiting)[0]) != (0, 0):
            assert time.monotonic() < until, left
            time.sleep(0.05)

    def sql(self, statement: str, *values) -> list:
        with closing(sqlite3.connect(connection.store_path(self.root), timeout=30)) as store:
            return store.execute(statement, values).fetchall()

    def route(self, key: str, leaves: list[dict], route: str = "focused_note", **options) -> None:
        self.write("prepare", candidate=key, proposal=_proposal(route, leaves, title=key, **options))
        self.write("disposition", candidate=key, disposition="routed", reason="It is useful later")

    def resume(self, **args) -> dict:
        now = self.python("candidates")
        done = self.write("resume", input_revision=now["input_revision"], journal_digest=now["journal_digest"], **args)
        assert "code" not in done, done
        self.settle()
        return done

    def edited(self, key: str, path: str, old: str, new: str, revision: int = 1) -> None:
        """A candidate that replaces a text of a page."""
        held = self.sql("SELECT sha256 FROM store_pages WHERE path = ?", path)[0][0]
        ref = memory_refs.ref_from_markdown((self.root / path).read_text(encoding="utf-8"))
        operation = {"kind": "replace_string", "old_string": old, "new_string": new, "expected_hash": held,
                     "relation_disposition": "reviewed_none", "relation_review_reason": "It names no other page"}
        leaf = {"leaf_key": "edit", "effect_revision": revision, "kind": "edit",
                "args": {"path": path, "operation": operation, "why": "The trial says more"}}
        self.route(key, [leaf], "existing_page", target=ref)

    def note(self, slug: str) -> str:
        """Where the writer of notes puts an insight."""
        return f"Insights/{slug}.md" if kbdir.bound().layout is kbdir.Layout.ROOT else f"{kbdir.kb_prefix()}Notes/Insights/{slug}.md"

    # --- The history as a file ---

    def journal(self) -> dict:
        return json.loads(self.path.read_bytes())

    def forge(self, journal: dict, *, chained: bool = True) -> None:
        """Write a history, with right hashes unless the test spoils them itself."""
        if chained:
            chain(journal)
        self.path.write_bytes(model._json(journal).encode())

    def happened(self, action: str, **args) -> None:
        """One more event at the end of the history."""
        journal = self.journal()
        journal["transitions"].append({"action": action, "args": args, "evidence": {}})
        self.forge(journal)

    def removed(self, path: str) -> None:
        """A person deletes the file of a page, also of one that no command deletes, and then confirms it."""
        (self.root / path).unlink()
        importer.Importer(self.root).import_paths([path])
        (item,) = held.list_held(self.root)
        store_media.on_store_thread(self.root, lambda: held.resolve_held(
            self.root, path, held.KEEP_MINE, why="The page is not wanted", seen=item.item_version))
        self.settle()
        assert not self.sql("SELECT 1 FROM store_pages WHERE path = ?", path)

    # --- Reads ---

    def python(self, action: str) -> dict:
        return commands.op_episode_memory(self.root, None, action, episode=KEY)

    def engine(self, args: dict, **frame) -> read_engine_client.EngineReply:
        changed = frame.pop("episode", dict)

        def state(sent: dict) -> dict:
            return frame.get("state", dict)(sent) | {"episode": changed(episode_frame_state(self.root))}

        until = time.monotonic() + 60
        while True:
            served = engine_read(self.client, self.root, args, op="episode", **(frame | {"state": state}))
            # The service's own work holds the lock of the writers for moments.
            if served.reason != "store_closed" or time.monotonic() > until:
                return served
            time.sleep(0.02)

    def both(self, action: str, **frame) -> tuple[dict | Exception, read_engine_client.EngineReply]:
        try:
            oracle = self.python(action)
        except (ValueError, TypeError) as error:
            # Python fails at some evidence that only this test makes. The engine must not have an answer then.
            oracle = error
        return oracle, self.engine({"action": action, "episode": KEY}, **frame)

    def same(self, *actions: str) -> dict:
        """The engine serves each of these reads, byte for byte. The last reply."""
        for action in actions or READS:
            oracle, served = self.both(action)
            assert not isinstance(oracle, Exception), (action, oracle)
            assert (served.status, served.reason) == ("served", None), (action, oracle)
            assert text_of(served.reply) == text_of(oracle), action
            assert served.intents == []
            self.named = {record["path"] for record in served.records}
            for record in served.records:
                assert self.sql("SELECT revision FROM store_pages WHERE path = ?", record["path"]) == [(record["revision"],)]
            self.told["served"] += 1
        return oracle

    def refused(self, reason: str, *actions: str, error: str | None = None, **frame) -> None:
        for action in actions or READS:
            oracle, served = self.both(action, **frame)
            assert (served.status, served.reason, served.reply) == ("not_served", reason, None), (action, oracle)
            assert (error in str(oracle)) if error else not isinstance(oracle, Exception), (action, oracle)
            self.told[reason] += 1

    def refusal(self, reason: str, actions) -> None:
        """The engine refuses, whatever Python says about the shape on the disk."""
        for action in actions:
            served = self.engine({"action": action, "episode": KEY})
            assert (served.status, served.reason, served.reply) == ("not_served", reason, None), action
            self.told[reason] += 1

    def agree(self, action: str, shape) -> str:
        """The engine gives Python's reply, or refuses. A wrong answer is the one thing it never gives."""
        oracle, served = self.both(action)
        if served.status == "served":
            assert not isinstance(oracle, Exception), (shape, oracle)
            assert text_of(served.reply) == text_of(oracle), shape
            return "served"
        assert served.status == "not_served", (shape, served)
        return "left" if isinstance(oracle, Exception) else f"kept back: {served.reason}"


def chain(journal: dict) -> dict:
    bare = {key: value for key, value in journal.items() if key not in ("transitions", "root_hash")}
    journal["root_hash"] = digest = model._hash("exomem-episode-journal-v2", bare)
    for at, event in enumerate(journal["transitions"]):
        event |= {"revision": at + 2, "previous_hash": digest}
        event["hash"] = digest = model._hash(
            "exomem-episode-event-v1", {key: value for key, value in event.items() if key != "hash"})
    return journal


@pytest.fixture(params=[kbdir.Layout.NESTED, kbdir.Layout.ROOT], ids=["nested", "root"])
def loom(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", request.param)
    monkeypatch.setenv(episode_workflow.ENABLE_ENV, "1")
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        # Only a running service writes to the store, so one runs beside the test.
        with start_blocking_portal() as portal:
            with portal.wrap_async_context_manager(Client(server_module.build_server(require_auth=False))):
                loom = Loom(root, engine, monkeypatch)
                loom.record()
                loom.settle()
                yield loom


#: What does not depend on the folder is asked in one layout.
nested = pytest.mark.parametrize("loom", [kbdir.Layout.NESTED], indirect=True, ids=["nested"])


# --- What the engine serves ------------------------------------------------------------------


def test_one_recap_several_and_one_that_names_pages(loom):
    first = loom.same()
    assert first["receipts"] == [] and first["input"]["recovery"] == "available" and len(loom.named) == 1
    page = loom.note("vat-ölçü – 桶")
    loom.put(page, f"---\ntype: insight\nevermatter_id: {uuid.uuid4()}\n---\n\n# Vat\n\nWarm.\n")
    loom.settle()
    ref = memory_refs.ref_from_markdown((loom.root / page).read_text(encoding="utf-8"))
    loom.record(summary="Compared the tõrs and the 桶.", about=[ref])
    loom.record(summary="Booked the kiln.")
    loom.settle()
    assert len(loom.same("inspect")["revisions"]) == 3
    assert loom.same()["input_revision"] == 3
    assert loom.journal()["transitions"][0]["args"]["input_evidence"]["about"] == [ref]


@pytest.mark.parametrize("switch", ["1", None, "nonsense"])
@nested
def test_the_switch_of_the_workflow_is_read_for_each_call(loom, switch):
    if switch is None:
        loom.monkeypatch.delenv(episode_workflow.ENABLE_ENV)
    else:
        loom.monkeypatch.setenv(episode_workflow.ENABLE_ENV, switch)
    assert loom.same("inspect", "candidates")["execution"] == ("enabled" if switch == "1" else "disabled")


def test_a_candidate_in_each_disposition_with_and_without_leaves(loom):
    dispositions = sorted(model._DISPOSITIONS - {"routed"})
    for at, disposition in enumerate(dispositions):
        key = f"{'zyxwvu'[at]} candidate"
        leaves = [_note_leaf(f"note-{at}", NOTE + str(at)), _note_leaf(f"other-{at}", f"Other {at}.", key="b")][: 1 + at % 2]
        if at % 3 == 2:
            # A candidate without a proposal, which only a history can bring.
            loom.happened("declare_candidate", key=key)
        else:
            loom.write("prepare", candidate=key, proposal=_proposal("focused_note", leaves, title=key))
        loom.write("disposition", candidate=key, disposition=disposition, reason="So it is")
        loom.same("candidates")
    loom.write("prepare", candidate="only prepared", proposal=_proposal("focused_note", [_note_leaf("later", "Later.")], title="L"))
    assert loom.same("candidates")["coverage"]["next"] == "decide"
    loom.route("a home without a leaf", [], "experiment")
    loom.route("a sealed leaf", [_note_leaf("sealed", "Sealed.")])
    shown = loom.same()
    assert {item["disposition"] for item in shown["candidates"]} == {None, "routed", *dispositions}
    # The leaf changes once more before it runs.
    loom.route("a sealed leaf", [_note_leaf("sealed", "Sealed anew.", revision=2)])
    loom.write("disposition", candidate="only prepared", disposition="deferred", reason="Not now")
    assert loom.same()["coverage"]["next"] == "resume"
    # A new input asks for each decision again.
    loom.record(summary="The vat cracked.")
    loom.settle()
    assert loom.same()["coverage"]["next"] == "decide"


def test_materials_are_named_while_their_pages_are_there(loom):
    now = loom.python("candidates")
    names = {}
    for at, name in enumerate(("weave plan", "aspen chart")):
        data = f"thread,{at}\n".encode()
        original = kbdir.managed_join(f"Evidence/loom/plans/{name}.csv")
        (loom.root / original).parent.mkdir(parents=True, exist_ok=True)
        (loom.root / original).write_bytes(data)
        identity = str(uuid.uuid4())
        loom.put(f"{original}.md", f"---\ntype: evidence\nevermatter_id: {identity}\nevidence_file: {original}\n"
                 f"binary_sha256: {hashlib.sha256(data).hexdigest()}\nbinary_size: {len(data)}\n---\n\n# {name}\n\n## Reading\n\nTwo rows.\n")
        names[name] = (f"{original}.md", memory_refs.memory_ref(identity), data)
    loom.settle()
    plan, chart = names["weave plan"], names["aspen chart"]
    sha = hashlib.sha256(plan[2]).hexdigest()
    items = [
        {"key": "rows", "producer": "Loom reader", "producer_version": "2",
         "original": {"reference": plan[1], "sha256": sha, "size": len(plan[2])},
         "locator": {"kind": "dataset_rows", "record_path": None, "row_indices": [0], "sha256": sha, "size": len(plan[2]),
                     "record_kind": "csv_records"}},
        {"key": "chart", "reading": {"reference": chart[1], "version": "ab" * 32}},
    ]
    envelope = episode_materials.normalize({"version": 1, "items": items}, sealed=True)
    evidence = {key: value for key, value in loom.journal()["input_evidence"].items() if key != "recovery"}
    loom.happened("append_input_revision", input_evidence=evidence | {"materials": envelope})
    assert now["input_revision"] == 1
    shown = loom.same()
    assert [item["material_key"] for item in shown["materials"]] == ["chart", "rows"] and shown["input_revision"] == 2
    assert {plan[0], chart[0]} < loom.named, "the door looks at each page that names a material"
    # A later input inherits them.
    loom.record(summary="Read the chart.")
    loom.settle()
    assert loom.same()["materials"] == shown["materials"]
    # A page that is gone hides its material, and nothing would tell the door of it.
    loom.removed(chart[0])
    assert len(loom.python("inspect")["materials"]) == 1
    loom.refused("name_unresolved")


def committed(loom, *slugs: str) -> None:
    for slug in slugs:
        loom.route(f"{slug} thesis", [_note_leaf(slug, f"The {slug} holds.")])
    loom.resume()


def test_a_committed_leaf_is_read_back_from_its_page(loom):
    committed(loom, "vat-bath", "alder-dye")
    shown = loom.same()
    assert shown["coverage_current"] == "verified" and shown["coverage"]["next"] == "attest"
    paths = [item["path"] for item in shown["receipts"]]
    assert sorted(paths) == [loom.note("alder-dye"), loom.note("vat-bath")] and set(paths) < loom.named
    loom.resume(postcommit=True)
    shown = loom.same()
    assert shown["complete"] and shown["coverage"]["covered_through_input_revision"] == 1
    loom.record(summary="The dye ran.")
    loom.settle()
    shown = loom.same()
    assert shown["coverage"] | {"covered_through_input_revision": None, "historically_covered_through": 1} == shown["coverage"]

    # Two leaves on one page: only the last one answers for the page as it is.
    page = loom.note("vat-bath")
    for key in ("vat-bath thesis", "alder-dye thesis"):
        loom.write("disposition", candidate=key, disposition="routed", reason="Still so")
    loom.edited("second look", page, "The vat-bath holds.", "The vat-bath holds twice.")
    loom.resume()
    shown = loom.same()
    assert [item["readback"] for item in shown["receipts"]] == ["verified"] * 3
    # A person changes the page, and then both leaves on it hold no more.
    loom.put(page, (loom.root / page).read_text(encoding="utf-8").replace("twice", "thrice"))
    loom.settle()
    shown = loom.same()
    assert Counter(item["readback"] for item in shown["receipts"]) == {"changed": 2, "verified": 1}
    assert shown["coverage_current"] == "changed" and page in loom.named


def test_a_page_that_is_gone_or_hidden_stays_with_python(loom):
    committed(loom, "vat-bath")
    page = loom.note("vat-bath")
    rules = access.access_config_path(loom.root)
    rules.write_text(f"excluded:\n  - {loom.note('vat').removeprefix(kbdir.managed_join(''))}\n")
    loom.refused("governance")
    rules.unlink()
    loom.same()
    store_media.on_store_thread(loom.root, lambda: commands.op_delete(loom.root, page, confirm=True))
    loom.settle()
    assert loom.python("coverage")["receipts"][0]["readback"] == "unavailable"
    loom.refused("name_unresolved", "coverage")
    loom.same("inspect", "candidates")
    # The page of the last input is gone too.
    loom.removed(loom.sql("SELECT path FROM store_pages WHERE path LIKE '%Episodes/%'")[0][0])
    assert loom.python("inspect")["revisions"][0]["recovery"] == "unavailable"
    loom.refused("name_unresolved", "inspect", "coverage")
    loom.same("candidates")


def test_a_page_that_gathers_many_candidates_is_named(loom):
    committed(loom, "vat-bath")
    page = loom.note("vat-bath")
    text = "The vat-bath holds"
    for at, key in enumerate(("zinc", "alum", "madder")):
        loom.edited(key, page, text + "." * (at == 0), text + f" {key}" + "." * (at == 0))
        text += f" {key}"
        loom.resume()
        shown = loom.same("coverage")
        # The candidate that made the page counts too.
        assert len(shown["sink"]) == (at + 2 >= episode_workflow.SINK_CLUSTERS)
    assert shown["sink"][0]["candidates"] == ["alum", "madder", "vat-bath thesis", "zinc"] and shown["sink_guidance"]
    whole = (loom.root / page).read_text(encoding="utf-8")
    header = whole.partition("---\n")[2].partition("---\n")[0]
    bare = "".join(line for line in header.splitlines(True) if not line.startswith((" ", "-", "tags:", "type:")))

    def headed(lines: str) -> None:
        loom.put(page, whole.replace(header, bare + lines))
        loom.settle()

    kinds = {
        "type: insight\ntags: [dye, vat]\n": 1, "type: insight\ntags: [dye, hub]\n": 0, "type: insight\ntags: hub\n": 1,
        "type: insight\ntags:\n  - hub\n": 0, "type: insight\ntags: [Hub]\n": 1, "type: 7\n": 1, "": 1,
        "type: entity\n": 0, "type: ' Entity '\n": 0, "type: production-log\n": 0, "type: weaving\n": 1,
    }
    for lines, sinks in kinds.items():
        headed(lines)
        assert len(loom.same("coverage")["sink"]) == sinks, lines
    # A header that two readers can read in two ways goes back.
    odd = ("type: &kind insight\ntags: [*kind]\n", "type: insight\ntype: entity\n", "type: insight\ntags:\n  - vat\n\n  - hub\n",
           "type: insight\ntags: [[hub]]\n", "type: insight\ntags: [hub\n")
    for lines in odd:
        headed(lines)
        loom.told[loom.agree("coverage", lines)] += 1
    assert loom.told["kept back: page_unported"] >= 2, loom.told


def test_a_leaf_that_wrote_a_row_of_a_collection_stays_with_python(loom, monkeypatch):
    """The live row of a collection is checked in the tables of the collection, which this read does not hold."""
    committed(loom, "vat-bath")

    def rows(state: dict) -> dict:
        state["rules"]["steps"]["create-note"]["collection"] = True
        return state

    loom.refused("collection_shape", "coverage", episode=rows)
    loom.same("coverage")


# --- Histories that Python rejects -----------------------------------------------------------


def rich(loom) -> dict:
    """A history with each event that Python writes: bound, started, committed and attested leaves, one failed attempt."""
    loom.route("vat thesis", [_note_leaf("vat-bath", NOTE), _note_leaf("vat-rest", "Let it rest.", key="rest")])
    loom.write("prepare", candidate="zinc", proposal=_proposal("focused_note", [_note_leaf("zinc", "Zinc.")], title="Zinc"))
    loom.write("disposition", candidate="zinc", disposition="deferred", reason="Not now")
    loom.resume()
    loom.resume(postcommit=True)
    loom.record(summary="The vat cracked.")
    loom.settle()
    return loom.journal()


@nested
def test_a_damaged_history_is_an_error_that_python_words(loom):
    journal = rich(loom)
    loom.same()
    whole = loom.path.read_bytes()
    actions = [event["action"] for event in journal["transitions"]]
    assert {"declare_candidate", "revise_proposal", "set_disposition", "bind_curation_leaf", "mark_curation_invocation",
            "attest_precommit", "reconcile_curation_leaf", "attest_postcommit", "append_input_revision"} == set(actions)

    places = {
        "the first record": whole.index(b'"reference":"') + 40, "an event": whole.index(b'"slug":"vat') + 9,
        "the first hash": whole.index(b'"root_hash":"') + 14, "a hash": whole.rindex(b'"hash":"') + 9,
        "a link": whole.rindex(b'"previous_hash":"') + 18,
    }
    for name, at in places.items():
        old = whole[at:at + 1]
        loom.path.write_bytes(whole[:at] + (b"a" if old != b"a" else b"b") + whole[at + 1:])
        loom.refused("page_unported", error="EPISODE_JOURNAL_INVALID")
        assert name
    # A right hash and a forbidden event.
    forbidden = {
        "a candidate twice": journal["transitions"][actions.index("declare_candidate")],
        "the same input": journal["transitions"][actions.index("append_input_revision")],
        "a finished leaf": journal["transitions"][actions.index("mark_curation_invocation")],
        "an event of no name": {"action": "forget", "args": {}, "evidence": {}},
        "an event with more": {"action": "declare_candidate", "args": {"key": "new", "more": 1}, "evidence": {}},
        "evidence for nothing": {"action": "declare_candidate", "args": {"key": "new"}, "evidence": {"seen": True}},
    }
    for name, event in forbidden.items():
        forged = copy.deepcopy(journal)
        forged["transitions"].append(copy.deepcopy(event))
        loom.forge(forged)
        loom.refused("page_unported", error="EPISODE_JOURNAL_INVALID")
        assert name
    # Another owner, another episode, another version.
    for field, value in (("owner_audience_id", "someone"), ("episode_key", "ep-" + "6f" * 16), ("version", 1), ("version", 3)):
        loom.forge(journal | {field: value})
        loom.refused("page_unported", error="EPISODE_JOURNAL_INVALID")
    # Texts that Python's reader takes in its own way, and one that is not in its spelling.
    for text in (whole[:-1], whole.replace(b'"version":2', b'"version":2,"version":2', 1), whole.replace(b'"version":2', b'"version":NaN', 1),
                 whole.replace(b'"version":2', b'"version":2.0', 1), whole + b"\n", b"\xff" + whole, b""):
        loom.path.write_bytes(text)
        assert not loom.agree("inspect", text[:40]).startswith("served")
    loom.path.write_bytes(whole)
    loom.same()


def places_of(value, path=()):
    """Every place in a JSON value, the value itself first."""
    yield path
    for key, below in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        yield from places_of(below, (*path, key))


#: What a place may hold instead. `...` takes the place away.
OTHERS = (..., None, True, 0, 1, 2, 1.0, -1, 2**70, "", " ", "routed", "a" * 64, "ä" * 2049, [], {}, [None], {"more": 1})


def spoiled(value, others=OTHERS):
    """Copies of a JSON value that differ in one place."""
    for path in places_of(value):
        if not path:
            continue
        for other in others:
            forged = copy.deepcopy(value)
            holder = forged
            for key in path[:-1]:
                holder = holder[key]
            if other is ...:
                del holder[path[-1]]
            elif holder[path[-1]] == other and type(holder[path[-1]]) is type(other):
                continue
            else:
                holder[path[-1]] = other
            yield (path, other), forged


def judged(loom, shape, journal: dict) -> str:
    """Ask both about a history with right hashes: the three replies rest on the same replay, so one read tells."""
    loom.forge(journal)
    return loom.agree("candidates", shape)


@nested
def test_the_engine_never_takes_an_event_that_python_rejects(loom):
    """Each place of each event is spoiled in turn, and the hashes are made right again."""
    journal = rich(loom)
    told: Counter[str] = Counter()
    events = journal.pop("transitions")
    seen = set()
    for at, event in enumerate(events):
        if event["action"] in seen and event["action"] != "reconcile_curation_leaf":
            continue
        seen.add(event["action"])
        sealed = event["evidence"].pop("sealed_plan", None)
        for shape, forged in spoiled(event):
            if sealed is not None:
                if isinstance(forged.get("evidence"), dict):
                    forged["evidence"]["sealed_plan"] = sealed
            told[judged(loom, (event["action"], shape), {**journal, "transitions": [*events[:at], forged]})] += 1
        if sealed is not None:
            event["evidence"]["sealed_plan"] = sealed
    for shape, forged in spoiled(journal):
        told[judged(loom, shape, {**forged, "transitions": []})] += 1
    assert told["served"] > 20 and told["left"] > 500, told


@nested
def test_each_event_is_taken_only_where_python_takes_it(loom):
    """Every event of a history, and some that revise a proposal, come after each part of that history. An engine that
    let a finished leaf change, or a leaf run without a review, would show a state that Python never had."""
    journal = rich(loom)
    events = journal["transitions"]
    (first,) = [event for event in events if event["action"] == "revise_proposal" and len(event["args"]["proposal"]["leaves"]) == 2]
    others = []
    for change in (
        lambda leaves: leaves.pop(),
        lambda leaves: leaves.reverse(),
        lambda leaves: leaves[0]["args"].update(content="Hotter."),
        lambda leaves: leaves[0]["args"].update(content="Hotter.") or leaves[0].update(effect_revision=2),
        lambda leaves: leaves[0]["args"].update(content="Hotter.") or leaves[0].update(effect_revision=3),
        lambda leaves: leaves[0].update(effect_revision=2),
        lambda leaves: leaves[0].update(leaf_key="another"),
        lambda leaves: leaves[1].update(args=leaves[0]["args"]),
        lambda leaves: leaves[0].update(support={"binding_input_revision": 1, "reviewed_input_revision": 1, "material_key": "a",
                                                 "representation": "reading"}),
    ):
        event = copy.deepcopy(first)
        change(event["args"]["proposal"]["leaves"])
        others.append(event)
    for disposition in sorted(model._DISPOSITIONS):
        others.append({"action": "set_disposition", "evidence": {}, "args": {
            "candidate": first["args"]["candidate"], "disposition": disposition, "reason": "So it is"}})
    leaf = next(event["args"] for event in events if event["action"] == "mark_curation_invocation")
    others.append({"action": "mark_attempt_started", "evidence": {}, "args": leaf})
    others += [{"action": "attest_precommit", "evidence": {}, "args": {"input_revision": at}} for at in (1, 2)]
    others += [{"action": "attest_postcommit", "evidence": {}, "args": {"input_revision": 1, "leaf_ids": []}}]
    told: Counter[str] = Counter()
    for length in range(len(events) + 1):
        for more in [*events, *others]:
            forged = copy.deepcopy([*events[:length], more])
            told[judged(loom, (length, more["action"]), {**journal, "transitions": forged})] += 1
    # A leaf that changed before it ran, one more time and back.
    changed = copy.deepcopy(others[3])
    back = copy.deepcopy(first)
    back["args"]["proposal"]["leaves"][0]["effect_revision"] = 3
    at = events.index(first) + 1
    for sequence in ([changed, back], [changed, changed], [changed, first], [back, changed]):
        for more in [None, *events[at:]]:
            forged = copy.deepcopy([*events[:at], *sequence, *([more] if more else [])])
            told[judged(loom, "changed twice", {**journal, "transitions": forged})] += 1
    assert told["served"] > 60 and told["left"] > 300 and not told["kept back: page_unported"], told


#: Arguments for each kind of step that an episode may seal.
HASH = "ab" * 32
STEPS = {
    "create-note": ("focused_note", {"title": "Vat", "content": "Warm.", "slug": "vat"}),
    "create-entity": ("entity", {"entity_type": "organization", "name": "Marsh Dyeworks", "summary": "Dye."}),
    "accept-relation": ("relation_only", {"ref": "vat", "expected_hash": HASH, "why": "It says so", "expected_fingerprint": "cd" * 12}),
    "supersede": ("existing_page", {"old_path": "Notes/Insights/vat.md", "title": "Vat", "content": "Hot."}),
    "observe-unit": ("semantic_unit", {"path": "Notes/Insights/vat.md", "why": "Seen", "observation": {
        "unit_ref": "u", "expected_fingerprint": "f", "expected_hash": HASH, "category": "finding", "content": "Warm."}}),
    "append-record": ("records", {"collection": "Looms", "item": {"loom": "Kestrel"}, "why": "New", "expected_container_hash": HASH}),
    "update-record": ("records", {"collection": "Looms", "item_key": "a", "changes": {"loom": 1.5}, "why": "New",
                                  "expected_container_hash": HASH, "expected_item_version": HASH}),
    "add-plan": ("planning", {"collection": "Looms", "item": {}, "why": "New", "expected_container_hash": HASH}),
    "update-plan": ("planning", {"collection": "Looms", "plan_id": "a", "changes": {}, "why": "New",
                                 "expected_container_hash": HASH, "expected_item_version": HASH}),
    "triage-plan": ("planning", {"collection": "Looms", "plan_id": "a", "transition": {}, "why": "New",
                                 "expected_container_hash": HASH, "expected_item_version": HASH}),
}
EDITS = [
    {"kind": "replace_string", "old_string": "a", "new_string": "b"},
    {"kind": "patch_frontmatter", "field": "status", "value": {"z": None, "a": [1.5]}},
    {"kind": "edit_section", "heading": "Vat", "new_string": "Hot.", "section_position": "prepend"},
    {"kind": "batch_replace", "edits": [{"old_string": "a", "new_string": "b"}]},
    {"kind": "replace_body", "new_body": "Hot.", "tags": ["vat"]},
    {"kind": "replace_tags", "tags": ["vat"]},
    {"kind": "fill_row", "row_key": "a", "take": "b"},
    {"kind": "revert", "revision": "a"},
]


def proposed(kind: str, route: str, args: dict) -> dict:
    leaf = {"leaf_key": "w", "effect_revision": 1, "kind": kind, "args": args}
    return _proposal(route, [leaf], title="Vat", target="vat")


def one_leaf(journal: dict, kind: str, route: str, args: dict) -> dict:
    """The history of an episode whose only candidate has one leaf with these arguments."""
    candidate = model._hash("exomem-episode-candidate-v1", model.episode_id(KEY), "c")
    events = [
        {"action": "declare_candidate", "args": {"key": "c"}, "evidence": {}},
        {"action": "revise_proposal", "args": {"candidate": candidate, "proposal": proposed(kind, route, args)}, "evidence": {}},
    ]
    return {**journal, "transitions": events}


def test_the_arguments_of_each_step_are_checked_as_python_checks_them(loom):
    journal, told = loom.journal(), Counter()
    steps = [(kind, *step) for kind, step in STEPS.items()]
    steps += [("edit", "existing_page", {"path": "Notes/Insights/vat.md", "why": "So", "operation": edit | {"expected_hash": HASH}})
              for edit in EDITS]
    prefix = kbdir.managed_join("")
    assert {kind for kind, _, _ in steps} == set(episode_frame_state(loom.root)["rules"]["steps"])
    taken = set()
    for kind, route, args in steps:
        for field in ("path", "old_path"):
            if field in args:
                args = args | {field: prefix + args[field]}
        if judged(loom, kind, one_leaf(journal, kind, route, args)) == "served":
            taken.add(args.get("operation", {}).get("kind", kind))
        if kbdir.bound().layout is kbdir.Layout.ROOT:
            continue
        for shape, forged in spoiled(args, (..., None, True, 1, 1.0, " ", "a\nb", "a" * 501, [], {}, [None], {"more": 1})):
            told[judged(loom, (kind, shape), one_leaf(journal, kind, route, forged))] += 1
        told[judged(loom, (kind, "more"), one_leaf(journal, kind, route, {**args, "more": 1}))] += 1
    assert taken == set(STEPS) | {edit["kind"] for edit in EDITS} >= set(episode_frame_state(loom.root)["rules"]["operations"]), taken
    assert not told or told["served"] > 40 and told["left"] > 200, told

    # The pages that a step may not write, in names that only look plain.
    paths = [
        "Notes/vat.md", "Notes/Vat.MD", "Notes/va\u0308t.md", "Notes/v\u00e4t.md", "_Schema/a.md", "_schema/a.md", "_Schema./a.md", "\uff3fSchema/a.md",
        "_Governance/a.md", "_trash/a.md", "_TRASH /a.md", "_Evidence/a.md", "Evidence/a.md", "evidence/a.md", "Sources/a.md", "log.md",
        "_attachments/a.md", "Workflow_Contract/a.md", "Workflow Contract/a.md", "Notes//a.md", "Notes/../a.md", "Notes/./a.md", "/Notes/a.md",
        " Notes/a.md ", "Notes\\a.md", "Notes/a\0.md", ".hidden/a.md", "Notes/.a.md", "Templates/a.md", "README.md", "Notes", "",
        "\u0130stanbul/a.md", "Stra\u00dfe/a.md", "_\u017fchema/a.md", "Notes/\u200b.md",
    ]
    for path in paths:
        for edit in EDITS[:2]:
            for head in {prefix, "", kbdir.kb_prefix(), kbdir.kb_prefix().lower()}:
                args = {"path": head + path, "why": "So", "operation": edit | {"expected_hash": HASH}}
                told[f"path {judged(loom, (head + path, edit), one_leaf(journal, 'edit', 'existing_page', args))}"] += 1
    assert told["path served"] > 20 and told["path left"] > 40, told


@nested
def test_the_limits_of_a_history_are_python_s(loom):
    journal = loom.journal()
    evidence = {key: value for key, value in journal["input_evidence"].items() if key != "recovery"}

    def of(events: list[dict]) -> str:
        return judged(loom, len(events), {**journal, "transitions": [copy.deepcopy(event) for event in events]})

    def declared(at: int, size: int = 3) -> dict:
        return {"action": "declare_candidate", "args": {"key": f"{at:03}".ljust(size, "ö")}, "evidence": {}}

    def revised(at: int, **more) -> dict:
        return {"action": "append_input_revision", "args": {"input_evidence": evidence | {"about": [f"page {at}"]} | more}, "evidence": {}}

    assert of([declared(at, 160) for at in range(64)]) == "served"
    assert of([declared(at) for at in range(65)]) == "left"
    assert of([declared(0, 161)]) == "left"
    assert of([revised(at) for at in range(63)]) == "served"
    assert of([revised(at) for at in range(64)]) == "left"
    assert of([revised(0), revised(0)]) == "left"
    assert of([revised(0, excerpt="ö" * 4096)]) == "served"
    assert of([revised(0, excerpt="ö" * 4096 + "o")]) == "left"
    assert of([revised(0, reference="ö" * 2048)]) == "served"
    assert of([revised(0, reference="ö" * 2049)]) == "left"
    # The state is bounded after each event, by its bytes.
    full = [revised(at, excerpt=str(at).ljust(8000, "o")) for at in range(31)]

    def filled(size: int) -> list[dict]:
        return [*full, revised(99, excerpt="o" * size)]

    def takes(size: int) -> bool:
        loom.forge({**journal, "transitions": copy.deepcopy(filled(size))})
        try:
            return bool(loom.python("candidates"))
        except ValueError:
            return False

    least, most = 1, 8000
    assert takes(least) and not takes(most)
    while most - least > 1:
        middle = (least + most) // 2
        least, most = (middle, most) if takes(middle) else (least, middle)
    assert of(filled(least)) == "served" and of(filled(most)) == "left"
    candidate = model._hash("exomem-episode-candidate-v1", model.episode_id(KEY), "000")
    decided = [{"action": "set_disposition", "args": {"candidate": candidate, "disposition": "deferred", "reason": "ö" * size}, "evidence": {}}
               for size in (1000, 1001, 1)]
    assert of([declared(0), decided[0]]) == "served" and of([declared(0), decided[1]]) == "left"
    assert of([declared(0)] + decided[2:] * 511) == "served"
    assert of([declared(0)] + decided[2:] * 512) == "left"


def test_the_last_input_is_seen_only_through_a_reference_to_its_page(loom):
    journal = loom.journal()
    ref = journal["input_evidence"]["reference"]
    identity = ref.rpartition("/")[2]
    path = loom.sql("SELECT path FROM store_pages WHERE path LIKE '%Episodes/%'")[0][0]
    prefixes = [prefix + identity for prefix in memory_refs.REF_PREFIXES]
    shown = {ref: True} | dict.fromkeys(prefixes, True)
    hidden = [f"{ref}#unit", f"{ref}@{HASH}", path, "harbour", f"other://memory/{identity}", f"x{ref}"]
    left = [f" {ref}", ref.upper(), ref.replace(identity, identity.upper()), ref.replace("memory", "MEMORY"), f"{ref} ",
            ref.replace(identity, str(uuid.uuid4())), ref.replace("-", "")]
    for reference in (*shown, *hidden, *left):
        evidence = {key: value for key, value in journal["input_evidence"].items() if key not in ("recovery", "digest", "version_scheme")}
        loom.forge(journal | {"input_evidence": evidence | {"reference": reference}, "transitions": []})
        for action in READS:
            said = loom.agree(action, reference)
            assert said == "served" or reference in left or "@" in reference, (reference, action, said)
            loom.told[said] += 1
        if reference in shown:
            assert loom.same("inspect")["latest_source_ref"] == reference and loom.named == {path}
    # An input without a page keeps its class: a text can be read again, and a digest cannot.
    for evidence, recovery in (({"excerpt": "Warm."}, "available"), ({"digest": HASH}, "unavailable")):
        loom.forge(journal | {"input_evidence": evidence, "transitions": []})
        assert loom.same("coverage", "inspect")["revisions"] == [{"revision": 1, "recovery": recovery}] and not loom.named
    assert loom.told["served"] > 20 and loom.told["kept back: name_unresolved"] > 5, loom.told


# --- The evidence of a run -------------------------------------------------------------------


def test_evidence_that_was_changed_never_proves_a_leaf(loom):
    committed(loom, "vat-bath")
    whole = loom.same("coverage")
    assert whole["coverage_current"] == "verified"
    run = loom.runs / whole["candidates"][0]["leaves"][0]["run_id"]
    told: Counter[str] = Counter()
    files = sorted(file for file in run.rglob("*") if file.is_file())
    assert {file.name for file in files} >= {"plan.json", "identity.json", "approval.json"} and len(files) >= 5
    for file in files:
        raw = file.read_bytes()
        value = json.loads(raw)
        others = (..., None, True, 2, "x", HASH, {}) if file.name != "plan.json" else (..., "x")
        for shape, forged in spoiled(value, others):
            file.write_bytes(curation.canonical_json_bytes(forged))
            told[loom.agree("coverage", (file.name, shape)) if file.name != "state.json" else "not proof"] += 1
        # Neither side asks the file that only says how far the run came.
        proves = file.name != "state.json"
        for text in (raw + b" ", raw[:-1], b""):
            file.write_bytes(text)
            assert (loom.agree("coverage", (file.name, text[-5:])) != "served") is proves
        file.write_bytes(raw)
        held = file.with_name("held")
        file.rename(held)
        assert (loom.agree("coverage", (file.name, "gone")) != "served") is proves
        held.rename(file)
    assert sum(told.values()) > 200 and told["served"] < 60, told
    loom.same("coverage")


# --- Links, mounts, and what changes while the engine reads ----------------------------------


def test_a_link_or_a_second_name_on_the_way_stays_with_python(loom, tmp_path):
    committed(loom, "vat-bath")
    loom.same()
    whole = loom.path.read_bytes()
    elsewhere = tmp_path / "elsewhere"
    second = tmp_path / "second"
    os.link(loom.path, second)
    loom.refusal("vault_layout", READS)
    second.unlink()
    loom.same()
    elsewhere.write_bytes(whole)
    held = loom.path.with_suffix(".held")
    loom.path.rename(held)
    loom.path.symlink_to(elsewhere)
    loom.refusal("vault_layout", READS)
    loom.path.unlink()
    loom.refusal("entry_missing", READS)
    loom.path.mkdir()
    loom.refusal("vault_layout", READS)
    loom.path.rmdir()
    os.mkfifo(loom.path)
    loom.refusal("vault_layout", READS)
    loom.path.unlink()
    held.rename(loom.path)
    # A folder on the way, of the history and of a run.
    for folder, actions in ((loom.path.parent, READS), (loom.runs, ("coverage",))):
        moved = tmp_path / f"moved {folder.name[:4]}"
        folder.rename(moved)
        folder.symlink_to(moved, target_is_directory=True)
        loom.refusal("vault_layout", actions)
        folder.unlink()
        moved.rename(folder)
    # The page itself.
    page = loom.root / loom.note("vat-bath")
    text = page.read_bytes()
    kept = tmp_path / "kept.md"
    kept.write_bytes(text)
    page.unlink()
    page.symlink_to(kept)
    loom.refusal("vault_layout", ("coverage",))


def test_a_history_on_another_mount_stays_with_python(loom, request, tmp_path):
    if not mounted(request):
        return
    loom.same("inspect")
    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(loom.path.parent, elsewhere)
    subprocess.run(["mount", "--bind", elsewhere, loom.path.parent], check=True)
    try:
        loom.refusal("vault_layout", READS)
    finally:
        subprocess.run(["umount", "-l", loom.path.parent], check=True)
    loom.same("inspect")


@pytest.mark.parametrize("change", ["access", "governance", "history"])
@nested
def test_what_lands_while_the_engine_reads_leaves_the_call_to_python(loom, change):
    """The engine is stopped once it opens the history, which it does after it asked the policy the first time. The
    replay of a long history leaves the time to stop it in."""
    candidate = model._hash("exomem-episode-candidate-v1", model.episode_id(KEY), "c")
    journal = loom.journal()
    decided = {"action": "set_disposition", "args": {"candidate": candidate, "disposition": "deferred", "reason": "Not now"}, "evidence": {}}
    journal["transitions"] = [{"action": "declare_candidate", "args": {"key": "c"}, "evidence": {}}, *(dict(decided) for _ in range(400))]
    loom.forge(journal)
    short = loom.path.read_bytes()
    rules = access.access_config_path(loom.root) if change == "access" else policy.governance_root(loom.root) / "rules/loom.yaml"
    known = [text_of(loom.same("candidates"))]
    grown = copy.deepcopy(journal)
    grown["transitions"].append({"action": "declare_candidate", "args": {"key": "new"}, "evidence": {}})
    if change == "history":
        loom.forge(grown)
        known.append(text_of(loom.same("candidates")))
    longer = loom.path.read_bytes()
    loom.path.write_bytes(short)
    frame = episode_frame_state(loom.root)
    ask = {"action": "candidates", "episode": KEY}

    def asked(landed: threading.Event) -> read_engine_client.EngineReply:
        while True:
            served = engine_read(loom.client, loom.root, ask, op="episode", state=lambda sent: sent | {"episode": frame})
            # The service's own work holds the lock of the writers for moments, and then the engine opens no history.
            if served.reason != "store_closed" or landed.is_set():
                return served

    expected, told = "store_closed" if change == "history" else "governance", Counter()
    with ThreadPoolExecutor(1) as pool:
        while told[expected] < 3:
            assert sum(told.values()) < 60, told
            with held_at(loom.path.parent, loom.process) as reached:
                landed = threading.Event()
                asking = pool.submit(contextvars.copy_context().run, asked, landed)
                reached()
                landed.set()
                if change == "history":
                    loom.path.write_bytes(longer)
                else:
                    rules.parent.mkdir(parents=True, exist_ok=True)
                    rules.write_text("excluded:\n  - Sources/\n")
            served = asking.result()
            told[served.reason] += 1
            # It may be stopped too late, or before it read the history. It never mixes the two.
            assert served.reason == expected or text_of(served.reply) in known, served
            if change == "history":
                loom.path.write_bytes(short)
            else:
                rules.unlink()
                if change == "governance":
                    rules.parent.rmdir()
    loom.same("candidates")


@nested
def test_a_read_whose_time_ends_is_refused_whole(loom):
    rich(loom)
    looks = loom.socket.with_name("looks")
    for action in READS:
        whole, ended = loom.python(action), 0
        while True:
            looks.write_text(str(ended))
            served = loom.engine({"action": action, "episode": KEY})
            if served.status == "served":
                assert text_of(served.reply) == text_of(whole)
                break
            assert (served.status, served.reason, served.reply) == ("not_served", "deadline", None), ended
            ended += 1
        looks.unlink()
        assert ended > len(loom.journal()["transitions"]), "the time is looked at before each event"


# --- What the engine leaves to Python --------------------------------------------------------


@nested
def test_every_other_call_and_caller_stays_with_python(loom):
    loom.same()
    ask = {"action": "inspect", "episode": KEY}
    calls = {
        "not_ported": [ask | {"action": other} for other in ("record", "input", "material", "prepare", "disposition", "resume", None, 1)],
        "args_unported": [
            {"action": "inspect"}, ask | {"episode": None}, ask | {"episode": KEY.upper()}, ask | {"episode": KEY + "\n"},
            ask | {"episode": "ep-1"}, ask | {"episode": f" {KEY}"}, *(ask | {name: value} for name, value in (
                ("candidate", "a"), ("materials", {}), ("open", []), ("postcommit", False), ("input_revision", 1), ("new", "a"))),
        ],
        "entry_missing": [ask | {"episode": "ep-" + "0" * 32}],
    }
    for reason, asked in calls.items():
        for args in asked:
            served = loom.engine(args)
            assert (served.status, served.reason, served.reply) == ("not_served", reason, None), args
    # A null is an argument that is not there.
    nulls = {"candidate": None, "materials": None, "max_leaves": None}
    assert text_of(loom.engine(ask | nulls).reply) == text_of(loom.python("inspect"))

    for change in ({"is_owner": False}, {"unrestricted": False}):
        served = loom.engine(ask, principal=lambda sent, change=change: sent | change)
        assert served.status == "not_served", change
    for change, reason in (
        ({"audience": " "}, "not_owner"), ({"audience": "someone"}, "entry_missing"), ({"lock": "/nowhere/state.lock"}, "store_closed"),
        ({"folder": "elsewhere"}, "vault_layout"), ({"journal_bytes": 100}, "page_unported"), ({"transitions": -1}, "bad_frame"),
        ({"more": 1}, "bad_frame"),
    ):
        served = engine_read(loom.client, loom.root, ask, op="episode",
                             state=lambda sent, change=change: sent | {"episode": episode_frame_state(loom.root) | change})
        assert served.reply is None and served.reason == reason, (change, served)


@nested
def test_a_writer_at_work_is_never_waited_for(loom):
    """Python waits for the writer. The engine would read a history between two of its files, so it goes back at once."""
    loom.same("inspect")
    ask = {"action": "inspect", "episode": KEY}
    frame = episode_frame_state(loom.root)

    def once() -> str | None:
        return engine_read(loom.client, loom.root, ask, op="episode", state=lambda sent: sent | {"episode": frame}).reason

    with writer_lease.active_manager().consistency_guard(loom.root, operation="episode-store", holder_kind="command"):
        assert {once() for _ in range(5)} == {"store_closed"}
    loom.same("inspect")
