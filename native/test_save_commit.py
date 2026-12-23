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
from test_managed_collections_migration import coordinator_url  # noqa: E402, F401
from test_store_save_settling import (  # noqa: E402, F401
    NOTE,
    PAGE,
    Process,
    copies,
    landed_once,
    outcome,
    service,
    template,
)
from test_store_second_writer import _note, arranged  # noqa: E402
from write_conformance import planned  # noqa: E402

from evermatter import save_protocol, semantic_units, state_paths  # noqa: E402
from evermatter.collection_store import connection  # noqa: E402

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
    landed_once(running, token, call, running.ask("call", *call))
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
    assert running.ask("go") == {"refused": "token_used"}
    landed_once(running, token, NOTE, reply)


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


def test_a_save_leaves_what_the_store_says_about_its_names_as_pythons_save_does(template):  # noqa: F811
    """Catches a store that names every item again after each save, and one that vouches for names which nobody gave,
    where a page that cites a private one by part of its path opens. A trigger deletes the statement with each save."""
    stated = {"the pass ended": "[2, 3, null]", "the pass is at work": "[2, 0, 17]", "an earlier rule": "[1, 3, null]",
              "nothing": None, "a trigger is gone": "[2, 3, null]"}
    left: dict[str, dict[str, str | None]] = {"core": {}, "derive": {}}
    for writer, said in left.items():
        with arranged(template) as (root, url):
            read = "SELECT value FROM store_meta WHERE key = 'sensitivity_name_rule'"
            assert in_store(root, read) == [("[2, 3, null]",)], "the vault of these tests does not say that its names are whole"
            for number, (case, value) in enumerate(stated.items()):
                in_store(root, "DELETE FROM store_meta WHERE key = 'sensitivity_name_rule'")
                if value is not None:
                    in_store(root, "INSERT INTO store_meta(key, value) VALUES ('sensitivity_name_rule', ?)", value)
                if case == "a trigger is gone":
                    in_store(root, "DROP TRIGGER sensitivity_name_rule_retired")
                call = (*_note(f"Kelp survey {number}", f"Kelp was counted on day {number}.")[1:], f"kelp-{number}")
                asked = ("call", *call) if writer == "derive" else ("core", "none", save_protocol.new_token(), None, *call)
                with Process(writer, root, url) as process:
                    answer = process.ask(*asked)
                saved = in_store(root, "SELECT count(*) FROM store_pages WHERE path = ?", f"Insights/Kelp survey {number}.md")
                assert saved == [(1,)], (writer, case, answer)
                said[case] = next((held for (held,) in in_store(root, read)), None)
    assert left["core"] == left["derive"] == {
        **stated, "an earlier rule": None, "a trigger is gone": None,
    }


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


def test_the_engine_writes_the_schema_that_python_writes():
    """Catches a schema change in Python after which the engine would refuse every save."""
    from evermatter import lexstore
    from evermatter.collection_store import schema

    for name, version in {"txn.rs": schema.SCHEMA_VERSION, "derived.rs": lexstore.SCHEMA_VERSION}.items():
        source = (ROOT / "native/read-engine/src/save" / name).read_text(encoding="utf-8")
        assert re.search(r'_SCHEMA: &str = "(\d+)"', source)[1] == str(version), name
