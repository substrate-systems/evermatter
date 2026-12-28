"""The engine's transaction commits a planned save exactly once, or leaves the store as it was.

A process of the settling tests plans a save with Python's own command and becomes the engine at its commit
(`tests/second_writer_process.py`). The engine then commits the plan beside the running service, or is killed at a
step of its transaction, and the client sends the same call again. That the committed rows equal Python's is
`write_conformance --candidate planned`.

Run it with the service tests' fixtures: ``PYTHONPATH=tests pytest -p conftest native/test_save_commit.py``. It builds
the engine's test binary with cargo, or uses the one that ``EVERMATTER_SAVE_TEST_BINARY`` names.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "benchmarks"))

from hard_kill import KILLED  # noqa: E402
from test_derive_rows import compared  # noqa: E402
from test_derive_rows import engine as read_engine  # noqa: E402, F401
from test_managed_collections_migration import coordinator_url  # noqa: E402, F401
from test_store_save_settling import (  # noqa: E402, F401
    NOTE,
    PAGE,
    RECORD,
    Process,
    copies,
    landed_once,
    outcome,
    service,
    template,
)
from test_store_second_writer import _note, arranged, refusal, serve  # noqa: E402
from write_conformance import planned  # noqa: E402

from evermatter import save_protocol, save_settle, semantic_units, state_paths  # noqa: E402
from evermatter.collection_store import authority, connection  # noqa: E402

pytestmark = pytest.mark.timeout(600)

ROSTER = "Insights/Harbor tide log.md"
OBSERVE = ("add_observation", {
    "note": "Harbor tide log", "category": "finding", "text": "Kelp was counted along the breakwater.",
    "links": [{"relation": "supports", "page": "Lighthouse keeper roster"}],
}, "kelp-finding")
CALLS = pytest.mark.parametrize("call", [NOTE, OBSERVE], ids=["page", "unit"])
#: The steps of `save/txn.rs` before COMMIT.
STEPS = ("journal", "boundary", "before", "after", "pages", "whole")


@pytest.fixture(scope="session")
def save_binary(tmp_path_factory) -> str:
    if named := os.environ.get(planned.BINARY):
        return named
    target = os.environ.get("CARGO_TARGET_DIR") or str(tmp_path_factory.mktemp("cargo-target"))
    built = subprocess.run(
        ["cargo", "test", "--no-run", "--locked", "--message-format=json", "--manifest-path",
         str(ROOT / "native/read-engine/Cargo.toml")],
        check=True, stdout=subprocess.PIPE, text=True, env={**os.environ, "CARGO_TARGET_DIR": target},
    )
    made = [json.loads(line) for line in built.stdout.splitlines()]
    return next(each["executable"] for each in made if each.get("executable") and each["profile"]["test"])


@pytest.fixture(autouse=True)
def engine(save_binary, monkeypatch) -> None:
    """The service's save core is the engine."""
    monkeypatch.setenv(planned.BINARY, save_binary)


def held(running: Process) -> dict[str, Any]:
    """Every row that a save writes."""
    return {table: running.ask("rows", f"SELECT * FROM {table} ORDER BY 1, 2") for table in (  # noqa: S608
        "store_mode", "store_pages", "store_audit", "store_canonicity", "store_path_keys", "store_meta",
        "store_projection_queue", "store_derivation_queue",
        "store_unit_ids", "store_unit_aliases", "store_relationships", "store_relationship_history",
        "pages", "semantic_units", "unit_revisions", "graph_nodes", "graph_edges", "graph_meta",
        "sensitivity_items", "sensitivity_claims", "page_scope_set",
    )}


@CALLS
def test_a_save_that_ends_before_its_commit_leaves_nothing_and_lands_on_the_retry(service, call):  # noqa: F811
    """Catches a half save, a token that a dead core used up, and a lock that outlives it. The last steps are saves that
    the transaction itself refuses: one without the place of a page, which it could only guess, one whose worker does
    not say that it still has its coordinator's lease, and one whose plan does
    not keep the text that it replaces."""
    running, _restarted = service
    tool, arguments, _key = call
    assert running.ask("settle")
    before = held(running)
    observed = [("unconfirmed", {"refused": "deadline"}), ("unkept", {"refused": "bytes_unkept"})] if call is OBSERVE else []
    refused = [("unplaced", {"refused": "unplaced"}), *observed]
    for step, said in [*((step, {"died": KILLED}) for step in STEPS), *refused]:
        token = save_protocol.new_token()
        asked = (tool, arguments, f"key-{step}")
        assert running.ask("core", step, token, None, *asked) == said, step
        assert outcome(running, token) == [], step
        assert held(running) == before, step
    landed_once(running, token, call=asked, reply=running.ask("call", *asked))


@CALLS
@pytest.mark.parametrize("step", ["committed", "advanced", "none"])
def test_a_committed_save_is_answered_from_the_store_and_not_made_again(service, step, call):  # noqa: F811
    """Catches a second save after a core that died with its reply unsent, and a stored result that the service cannot
    read. The service has cached the vault, so it catches a commit that its caches did not follow too, and a save that
    search finds only after the service has derived it."""
    running, _restarted = service
    path = PAGE if call is NOTE else ROSTER
    assert "Kelp was counted" not in str(running.ask("call", "read_page", {"page": "Harbor tide log"}))
    old = running.ask("rows", "SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", path)
    token = save_protocol.new_token()
    said = running.ask("core", step, token, {"path": path, "mutated": True}, *call)
    assert "revision" in said if step == "none" else said == {"died": KILLED}
    assert copies(running, call) == 1
    assert running.ask(
        "rows", "SELECT path FROM pages JOIN tri ON tri.rowid = pages.rowid WHERE tri MATCH ?", '"kelp was counted"',
    ) == [[path]]
    assert running.ask("settle")
    (last,) = running.ask("rows", "SELECT revision, (SELECT max(revision) FROM store_audit) FROM store_mode")
    assert last[0] == last[1], "Python derived what the save had derived"
    assert running.ask("rows", "SELECT json_extract(value, '$.revision') FROM store_meta WHERE key = ?",
                       f"core.result.{token}") == [[last[0]]], "a comparison takes another commit for this save"
    landed_once(running, token, call, running.ask("call", *call), by_core=True)
    title = re.sub(r".*/|\.md$", "", path)
    assert "Kelp was counted" in str(running.ask("call", "read_page", {"page": title}))
    for (text,) in old:
        kept = running.ask("rows", "SELECT CAST(body AS TEXT) FROM store_pages WHERE path LIKE '%/history/%'")
        assert text in [json.loads(entry)["prior"]["source"] for (entry,) in kept], "the old text is lost"


def test_a_core_that_comes_after_its_cancel_cannot_commit(service):  # noqa: F811
    """Catches a doubled save from a core that stalled before its transaction and went on after the retry."""
    running, _restarted = service
    token = save_protocol.new_token()
    assert running.ask("core", "late", token, None, *NOTE) == "late"
    reply = running.ask("call", *NOTE)
    # On a busy machine the service may still hold its turn, and the core gives up before it can look at the token.
    assert running.ask("go")["refused"] in ("token_used", "turn_busy")
    landed_once(running, token, NOTE, reply)


def test_an_old_unanswered_core_commit_replays_its_original_result(service):  # noqa: F811
    running, _restarted = service
    fresh = save_protocol.new_token()
    old_ms = int((save_settle.asked_at(fresh) - 6 * 86_400 - 1) * 1000)
    token = f"{old_ms:012x}{fresh[12:]}"
    assert running.ask("core", "committed", token, {"path": ROSTER, "mutated": True}, *OBSERVE) == {"died": KILLED}
    assert outcome(running, token) == ["saved"] and copies(running, OBSERVE) == 1
    landed_once(running, token, OBSERVE, running.ask("call", *OBSERVE), by_core=True)


def test_a_core_that_keeps_the_boundary_and_the_turn_is_killed_and_the_save_lands_here(service):  # noqa: F811
    """Catches locks of the engine that a kill does not free, and a service that waits for ever behind them."""
    running, _restarted = service
    token = save_protocol.new_token()
    assert running.ask("core", "held", token, None, *NOTE) == "held"
    reply = running.ask("call", *NOTE)
    assert running.ask("go") == {"died": KILLED}
    landed_once(running, token, NOTE, reply)


def in_store(root: Path, sql: str, *arguments: Any) -> list[tuple]:
    """What the statement gives or changes in the file of the store, past every writer."""
    file = root / "state" / state_paths.vault_state_key(root / "vault") / connection.STORE_FILENAME
    with closing(sqlite3.connect(file)) as store, store:
        return store.execute(sql, arguments).fetchall()


def _saved_tokens(root: Path, file: Path) -> tuple[set[str], set[str]]:
    """Compare two quiescent test files within retention. No settlement may run on a mismatched copy."""
    assert file.is_relative_to(root)
    with closing(sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True)) as claims:
        completed = {token for token, in claims.execute(
            "SELECT core_token FROM mutations WHERE state = 'completed' AND core_token IS NOT NULL")}
    saved = {token for token, in in_store(root, """
        SELECT substr(o.key, ?) FROM store_meta o JOIN store_meta r ON r.key = ? || substr(o.key, ?)
        WHERE o.key GLOB ? AND o.value = ? AND json_extract(r.value, '$.by') IS NOT 'python'
        """, len(save_settle.OUTCOME) + 1, save_settle.RESULT, len(save_settle.OUTCOME) + 1,
        save_settle.OUTCOME + "*", save_settle.SAVED)}
    return completed, saved


def test_restoring_only_one_file_breaks_the_save_token_pair(template):  # noqa: F811
    """Use the actual claim and the engine's result, then mix the two snapshots in both directions."""
    with arranged(template) as (root, url):
        token = save_protocol.new_token()
        with serve(root, url) as running:
            file = Path(running.ask("claims"))
            before_claims, before_saves = _saved_tokens(root, file)
            said = running.ask("core", "none", token, {"path": ROSTER, "mutated": True}, *OBSERVE)
            assert "revision" in said
            landed_once(running, token, OBSERVE, running.ask("call", *OBSERVE), by_core=True)
        claims, saved = _saved_tokens(root, file)
        assert claims - before_claims == saved - before_saves == {token}
        assert token in saved - before_claims and token in claims - before_saves


def test_a_remark_has_pythons_units_before_any_repair(template):  # noqa: F811
    """Read the core's derived rows immediately. A later Python drain could hide a missing unit."""
    units = "SELECT form, category_raw, category_key, kind, content FROM semantic_units WHERE parent_path = ? ORDER BY 1,2,3,4,5"
    with arranged(template) as (root, url), serve(root, url) as python:
        assert refusal(python.ask("call", *OBSERVE)) is None
        assert python.ask("settle")
        expected = python.ask("rows", units, ROSTER)
        assert OBSERVE[1]["text"] in str(expected)
    with arranged(template) as (root, url), serve(root, url) as engine:
        said = engine.ask("core", "none", save_protocol.new_token(), None, *OBSERVE)
        assert "revision" in said
        assert engine.ask("rows", "SELECT path FROM store_derivation_queue WHERE path = ?", ROSTER) == []
        assert engine.ask("rows", units, ROSTER) == expected


def an_export(root: Path) -> str:
    """The intent of an export that was interrupted, as `collection_store.export` leaves it."""
    file, = (root / "vault").rglob("_Collections/mode.json")  # the service knows the vault's layout, this process does not
    marker = file.read_text(encoding="utf-8")
    parts = ("collection_id", "manifest_path", "source_path")
    return json.dumps({
        "version": 2, "kind": authority.EXPORT, "request_id": "export:interrupted", "plan_id": "unpublished-export",
        "expected_marker": marker, "why": "Return to files.", "exported_at": "20260210T000000Z",
        "collections": [{part: entry[part] for part in parts} for entry in json.loads(marker)["collections"]],
    })


#: The rows of `store_meta` that forbid every save, as `FENCES` of `save/txn.rs` has them: a value that does it, and
#: the code of Python's refusal.
FENCES = {
    "replica_divergence": (lambda _root: '{"reason": "another replica wrote the store"}', "COLLECTION_STORE_DIVERGED"),
    "diverged": (lambda _root: "1", "COLLECTION_STORE_DIVERGED"),
    "records_summary_disabled": (lambda _root: "1", "COLLECTION_STORE_DISABLED"),
    authority.PENDING_CREATE: (an_export, "COLLECTION_STORE_EXPORT_PENDING"),
}
#: The rows that a save of Python asks for and that forbid nothing: what the store is, and how far its commits and its
#: passes have come. The two named "legacy" are the ends of the range that a read of all the other rows leaves out. The
#: last three say which release derived the rows. The thread that saves a row asks for them between two calls, where it
#: looks once a second for derived rows that are behind (`rederive.pending`), so not every run sees them.
ASKED_TOO = {
    "commit_seq", "instance_id", "lease_epoch", "lineage", "schema_version", "store_head_hash", "store_id",
    "core.commits", "core.revisions", "vault_store_overlay_revision", "vault_store_registry_revision",
    "legacy-original:", "legacy-original;",
    "vault_store_owner_schema", "vault_store_parser_version", "vault_store_admission_version",
}


def test_no_writer_saves_past_a_row_that_forbids_it(template):  # noqa: F811
    """Catches a save of the core that lengthens one of two copies of the store while the owner has still to choose, and
    one into a store that goes back to files. The row comes when the core has its plan and is about to write."""
    def begin(at: str, value: str) -> None:
        in_store(root, "INSERT INTO store_meta(key, value) VALUES (?, ?)", at, value)

    def end(at: str) -> None:
        in_store(root, "DELETE FROM store_meta WHERE key = ?", at)

    def ended(process: Process) -> None:
        process.child.kill()
        process.child.wait(60)

    tool, arguments, _key = OBSERVE
    with arranged(template) as (root, url):
        running = serve(root, url)
        try:
            assert running.ask("settle")
            before = held(running)
            for fence, (value, code) in FENCES.items():
                token, asked = save_protocol.new_token(), (tool, arguments, f"core-{fence}")
                assert running.ask("core", "late", token, None, *asked) == "late", fence
                begin(fence, value(root))
                assert running.ask("go") == {"refused": "store_diverged"}, fence
                end(fence)
                assert held(running) == before, fence
                if fence == authority.PENDING_CREATE:  # a service asks for it when it takes the store
                    ended(running)
                begin(fence, value(root))
                if fence == authority.PENDING_CREATE:
                    running = serve(root, url)
                assert refusal(running.ask("call", tool, arguments, f"python-{fence}")) == code, fence
                end(fence)
                assert {**held(running), "store_meta": None} == {**before, "store_meta": None}, fence
            ended(running)
            running = serve(root, url)
            assert running.ask("settle")
            landed_once(running, token, call=asked, reply=running.ask("call", *asked))
        finally:
            ended(running)


@pytest.mark.parametrize("call", [OBSERVE, RECORD], ids=["unit", "row"])
def test_python_asks_for_no_row_that_the_core_does_not_know(template, call):  # noqa: F811
    """Catches a new row by which Python refuses a save, which the core would save past. A row that is named here either
    forbids a save, and then belongs into both lists above and into the core's, or forbids nothing."""
    with arranged(template) as (root, url), Process("watched", root, url) as process:
        process.answer()
        said = process.ask("asked", *call)
    assert refusal(said["reply"]) is None, said["reply"]
    asked = set(said["keys"])
    assert asked >= FENCES.keys() - {authority.PENDING_CREATE}, "the watch does not see what a save asks for"
    assert asked - FENCES.keys() <= ASKED_TOO, sorted(asked - FENCES.keys() - ASKED_TOO)


def test_a_save_leaves_what_the_store_says_about_its_names_as_pythons_save_does(template):  # noqa: F811
    """Catches a store that names every item again after each save, and holds back each answer that a class restricts until
    then. Catches one that vouches for names which nobody gave, where a page that cites a private one by part of its path
    opens. A trigger deletes the statement with each save, and the second save here finds what the first one left."""
    stated = {"the pass ended": "[3, 3, null]", "a second save": None, "the pass is at work": "[3, 0, 17]",
              "an earlier rule": "[2, 3, null]", "a newer rule": "[4, 3, null]", "nothing": "", "a trigger is gone": "[3, 3, null]"}
    left: dict[str, dict[str, str | None]] = {"core": {}, "derive": {}}
    by_name = set()
    for writer, said in left.items():
        with arranged(template) as (root, url):
            read = "SELECT value FROM store_meta WHERE key = 'sensitivity_name_rule'"
            assert in_store(root, read) == [("[3, 3, null]",)], "the vault of these tests does not say that its names are whole"
            for number, (case, value) in enumerate(stated.items()):
                if value is not None:
                    in_store(root, "DELETE FROM store_meta WHERE key = 'sensitivity_name_rule'")
                if value:
                    in_store(root, "INSERT INTO store_meta(key, value) VALUES ('sensitivity_name_rule', ?)", value)
                if case == "a trigger is gone":
                    in_store(root, "DROP TRIGGER sensitivity_name_rule_retired")
                call = (*_note(f"Kelp survey {number}", f"Kelp was counted on day {number}.")[1:], f"kelp-{number}")
                asked = ("call", *call) if writer == "derive" else ("core", "none", save_protocol.new_token(), None, *call)
                with Process(writer, root, url) as process:
                    answer = process.ask(*asked)
                saved = in_store(root, "SELECT count(*) FROM store_pages WHERE path = ?", f"Insights/Kelp survey {number}.md")
                if writer == "core" and answer == {"refused": "name_rule"}:
                    assert saved == [(0,)], case
                    by_name.add(case)
                    continue
                assert saved == [(1,)], (writer, case, answer)
                said[case] = next((held for (held,) in in_store(root, read)), None)
    kept = {"the pass ended": "[3, 3, null]", "a second save": "[3, 3, null]", "the pass is at work": "[3, 0, 17]"}
    assert left["core"] == kept
    assert left["derive"] == {**dict.fromkeys(stated), **kept}
    assert by_name == stated.keys() - kept.keys()


def test_a_store_whose_rows_follow_another_category_limit_is_pythons_to_save(template):  # noqa: F811
    """Catches a save that leaves a page without the row of a line that is a unit by today's limit on the categories, and
    was none for the pass that derived the page. No later pass looks at the page again."""
    limit, cursor = "vault_store_category_limit", "vault_store_category_limit_pass"
    today = str(semantic_units.MAX_CATEGORIES)
    stated = [({}, True), ({limit: today}, True), ({limit: "7"}, False), ({limit: today, cursor: "Insights/Kelp.md"}, False)]
    with arranged(template) as (root, url):
        for number, (marks, is_saved) in enumerate(stated):
            in_store(root, "DELETE FROM store_meta WHERE key IN (?, ?)", limit, cursor)
            for mark in marks.items():
                in_store(root, "INSERT INTO store_meta(key, value) VALUES (?, ?)", *mark)
            call = (*_note(f"Kelp survey {number}", f"Kelp was counted on day {number}.")[1:], f"kelp-{number}")
            with Process("core", root, url) as process:
                said = process.ask("core", "none", save_protocol.new_token(), None, *call)
            assert "revision" in said if is_saved else said == {"refused": "store_schema"}, (marks, said)


def test_the_edges_of_stored_relationships_are_those_that_python_writes(template, read_engine, tmp_path):  # noqa: F811
    """Catches a save that leaves a page without the edge of a relationship that the store holds beside its text, or with
    another one, and a comparison of rows that does not look at these edges."""
    of_stored = "FROM graph_edges WHERE edge_key LIKE 'stored:%'"
    with arranged(template) as (root, url):
        with serve(root, url) as service:
            for number, relation in enumerate(("supports", "contradicts")):
                call = {**OBSERVE[1], "text": f"Kelp was counted on day {number}.",
                        "links": [{"relation": relation, "page": "Lighthouse keeper roster"}]}
                assert refusal(service.ask("call", OBSERVE[0], call, f"kelp-{number}")) is None
            assert service.ask("settle")
        store = root / "state" / state_paths.vault_state_key(root / "vault") / connection.STORE_FILENAME
        copy, inputs = tmp_path / "store.sqlite", tmp_path / "inputs.json"
        with closing(sqlite3.connect(store)) as held, closing(sqlite3.connect(copy)) as copied:
            held.backup(copied)
        subprocess.run([sys.executable, ROOT / "native/read-engine/tools/derive_inputs.py", "--vault", root / "vault",
                        "--store", copy, "--out", inputs], check=True,
                       env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "EVERMATTER_STATE_ROOT": str(root / "state")})
        with closing(sqlite3.connect(copy)) as copied:
            (edges,), = copied.execute(f"SELECT count(*) {of_stored}").fetchall()
        assert edges == 2

        equal = compared(read_engine, copy, inputs)
        print(equal.stdout)
        assert equal.returncode == 0, equal.stdout + equal.stderr
        with closing(sqlite3.connect(copy)) as copied, copied:
            copied.execute(f"DELETE FROM graph_edges WHERE edge_key = (SELECT min(edge_key) {of_stored})")
        lost = compared(read_engine, copy, inputs)
        assert lost.returncode == 1, lost.stdout + lost.stderr
        assert re.search(r"^graph_edges .* unequal +1 +extra 1$", lost.stdout, re.MULTILINE), lost.stdout


def test_the_engine_writes_the_schema_that_python_writes():
    """Catches a schema change in Python after which the engine would refuse every read and every save."""
    from evermatter import lexstore
    from evermatter.collection_store import schema

    for name, version in {"store.rs": schema.SCHEMA_VERSION, "save/derived.rs": lexstore.SCHEMA_VERSION}.items():
        source = (ROOT / "native/read-engine/src" / name).read_text(encoding="utf-8")
        stated = re.search(r"_SCHEMAS?: (?:&str|\[&str; \d+\]) = (.+);", source)[1]
        assert str(version) in re.findall(r'"(\d+)"', stated), name
