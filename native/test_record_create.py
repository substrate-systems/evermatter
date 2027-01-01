"""The engine makes a collection with its first row as Python does: the same rows, the same tables, the same answer.

Each call goes to the public tool of a Python server on a store-mode vault. The store and the vault are copied as the
create finds them, and the store again as its commit leaves it, before Python publishes the new marker. The engine then
saves the same call on the first copy with the clock and the ids that Python's rows show (`src/record/create.rs`). The
last tests run the shipped service, where the engine commits and Python finishes the collection.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_create.py``. It needs what
`native/test_record_saves.py` needs.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
import time
import unicodedata
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastmcp import Client
from read_door_service import Service
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import PUBLIC, WORKS, collection
from test_read_door_service import store_mode_service
from test_read_engine import built_engine  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_record_saves import RECORDS, VESSELS, Case, add, difference, pages  # noqa: F401
from test_record_shape_history import SHAPES
from test_save_route import ON, _switch, _switched_back

from evermatter import (
    __version__,
    capabilities,
    save_route,
    save_state_create,
    save_state_records,
    vault,
    writer_lease,
)
from evermatter import server as server_module
from evermatter.collection_store import admission, authority, chain, connection, history

pytestmark = pytest.mark.timeout(900)

DRIVER, TITLES_DRIVER = "record::create::proof::save_the_captures", "record::create::proof::spell_the_titles"


def new(name: str, title: str, key: Any, item: dict[str, Any], reason: str | None = None, /, **args: Any) -> Case:
    return add(name, reason, collection=title, new_collection={"natural_key": key}, item=item, **args)


#: The service lets an agent start ten collections in a day, so the equal cases that make one are at most ten.
CASES = [
    new("every_type", "Buoy checks", ["buoy", "date"],
        {"lit": True, "depth": 2.5, "buoy": "north", "date": "2026-03-06", "count": 3, "anchor": "", "seen": "2026-3-6"}),
    new("one_field", "Étude 港口", ["name"], {"name": "Heron"}, body="Seen from the pier.\r\n\n`<b>`\n"),
    new("quoted_title", "Piers: north 'a'", ["zone", "area"], {"note": "Dry", "area": "a", "zone": "z"},
        effective_at="2026-01-02"),
    new("a_number_for_a_title", "2026", ["day"], {"tons": -4, "day": "2024-02-29", "afloat": False}),
    new("spaces_around", "  Tide marks ", ["mark"], {"mark": "low", "2nd": 1, "yes": "no", "in use": True}),
    new("number_key", "Berth sizes", ["berth"], {"width": 0.5, "berth": 12}),
    new("boolean_key", "Lamp states", ["lit"], {"lit": True, "colour": "red"}),
    new("most_fields", "Wide table", ["f23"], {f"f{at}": at for at in reversed(range(24))}),
    # The title of a collection that is there makes the call an ordinary row.
    new("a_stored_title", "buoy CHECKS", ["lit"], {"lit": False, "buoy": "south", "date": "2026-03-07"}),
    add("a_second_row", collection="Buoy checks", item={"buoy": "west", "date": "2026-03-08", "depth": 1}),
    new("too_many_fields", "Wider table", ["f1"], {f"f{at}": at for at in range(25)}, "args_unported"),
    new("no_key_value", "Rope lengths", ["rope", "coil"], {"rope": "a"}, "args_unported"),
    new("null_value", "Rope lengths", ["rope"], {"rope": "a", "coil": None}, "args_unported"),
    new("list_value", "Rope lengths", ["rope"], {"rope": "a", "coils": [1]}, "args_unported"),
    new("a_quantity", "Rope lengths", ["rope"], {"rope": "a", "long": {"value": 1, "unit": "m"}}, "args_unported"),
    new("empty_key", "Rope lengths", [], {"rope": "a"}, "args_unported"),
    new("key_twice", "Rope lengths", ["rope", "rope"], {"rope": "a"}, "args_unported"),
    new("a_word_of_the_page", "Rope lengths", ["title"], {"title": "a", "tags": "b"}, "args_unported"),
    add("references", "args_unported", collection="Rope lengths", item={"rope": "a", "of": "b"},
        new_collection={"natural_key": ["rope"], "references": {"of": "Harbor works"}}),
    new("another_spelling", "e\u0301tude 港口:", ["name"], {"name": "a"}, "case_twin"),
    new("same_folder", "Buoy checks?", ["name"], {"name": "a"}, "path_held"),
    new("a_folder_in_the_way", "Old charts", ["name"], {"name": "a"}, "path_held"),
    new("a_device", "Aux", ["name"], {"name": "a"}, "args_unported"),
    new("hidden", "_Drafts", ["name"], {"name": "a"}, "args_unported"),
    new("a_path", "Records/Ropes", ["name"], {"name": "a"}, "name_unresolved"),
    new("a_late_time", "Rope lengths", ["rope"], {"rope": "a"}, "args_unported", effective_at="2999-01-01"),
    # The first row declares the list of its own classes, also with one class as a text.
    new("a_class", "Rope ends", ["rope"], {"rope": "a", "sensitivity": "health"}, "args_unported"),
]
#: What another writer changes between the decision and the turn.
OVERTAKEN = {
    "a_pending_create": "INSERT INTO store_meta(key,value) VALUES('pending_collection_create','{}')",
    "a_shipped_type": "UPDATE collection_types SET builtin=0",
    "the_same_title": "DROP TRIGGER collection_manifests_append_only_update; UPDATE collection_manifests SET manifest_text=replace(manifest_text,'title: Harbor works','title: buoy checks')",
    # A page that was in the folder, and whose removal the store thread has not read yet.
    "a_known_page": f"INSERT INTO sensitivity_items(key,content) VALUES('{RECORDS}/Buoy checks/Notes.md','x')",
    # The service had room for one more collection in this day, and another call has just started one.
    "a_full_day": "DROP TRIGGER txns_append_only_update; UPDATE txns SET committed_at='2999-01-01T00:00:00Z',"
                  "receipt_json=json_set(receipt_json,'$.automatic',json('true')) WHERE txn_id=(SELECT min(created_txn) FROM collections)",
    "another_head": "UPDATE store_meta SET value='0' WHERE key='store_head_hash'",
    # The new collection would have no entry in the history of shapes.
    "a_history_of_shapes": SHAPES,
}
#: One stored value of the new collection that is not what its transaction says, before the transaction of its row. The
#: row is right, so only a check of the first transaction finds it.
MARRED = {
    f"a_wrong_{name}": f"DROP TRIGGER IF EXISTS {table}_append_only_update; "
    "CREATE TRIGGER fault AFTER INSERT ON store_meta WHEN NEW.key='store_head_hash' "
    f"BEGIN UPDATE {table} SET {change} WHERE {number}=(SELECT max(txn_id) FROM txns WHERE operation='create' "
    "AND txn_id=(SELECT max(txn_id) FROM txns)); END"
    for name, table, change, number in (
        ("reason", "txns", "why='Another reason.'", "txn_id"),
        ("manifest", "collection_manifests", "manifest_text=manifest_text||' '", "txn_id"))
}


@pytest.fixture
def served(vault_root, tmp_path, monkeypatch):  # noqa: F811
    """What Python did for each case, in the folder that it gives the engine."""
    held = tmp_path / "saves"
    held.mkdir()
    now: dict[str, Any] = {}
    store = connection.store_path(vault_root)
    preparing, finishing = admission._prepare_new, admission._finish_routine  # noqa: SLF001
    terminal = writer_lease.committed_terminal

    def copied(name: str) -> None:
        with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
            with closing(sqlite3.connect(held / name)) as copy:
                conn.backup(copy)

    def before() -> None:
        copied(f"{now['name']}.sqlite")
        shutil.rmtree(held / f"{now['name']}.files", ignore_errors=True)
        for folder in (RECORDS, authority.marker_path(vault_root).parent.relative_to(vault_root)):
            shutil.copytree(vault_root / folder, held / f"{now['name']}.files" / folder,
                            ignore=shutil.ignore_patterns(".exomem-collection-stage-*"))  # an installation takes these away

    def prepare(*args: Any, **named: Any) -> Any:
        if "name" in now:
            before()
            time.sleep(1 - time.time() % 1)  # the engine has one clock for both transactions, so they need one second
        return preparing(*args, **named)

    def finish(*args: Any, **named: Any) -> Any:
        if "name" in now:
            copied(f"{now['name']}.after")
        return finishing(*args, **named)

    def answering(*args: Any, **named: Any) -> Any:
        made = terminal(*args, **named)
        if "name" in now:
            now["terminal"] = json.loads(json.dumps(made))
        return made

    monkeypatch.setattr(admission, "_prepare_new", prepare)
    monkeypatch.setattr(admission, "_finish_routine", finish)
    monkeypatch.setattr(writer_lease, "committed_terminal", answering)
    (vault_root / RECORDS / "Old charts").mkdir(parents=True)

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, WORKS, VESSELS, [{"vessel": "Heron", "crew": 1}])
            for case in CASES:
                with capabilities.active_surface(PUBLIC):
                    state = await asyncio.to_thread(
                        save_state_records.state, vault_root, plans=False, call=case.args)
                now.update(name=case.name)
                before()
                result = await server.call_tool(case.tool, case.args, raise_on_error=False)
                assert case.reason is not None or "terminal" in now, (case.name, result.structured_content)
                state["record"]["vault"] = str(held / f"{case.name}.files")
                if (after := held / f"{case.name}.after").exists():
                    # The marker that Python wrote is the one that the intent names, which the engine composes.
                    with closing(sqlite3.connect(after)) as conn:
                        (intent,) = conn.execute(
                            "SELECT value FROM store_meta WHERE key='pending_collection_create'").fetchone()
                    assert authority.marker_path(vault_root).read_text(encoding="utf-8") == json.loads(intent)["target_marker"]
                kept = {**now, "args": case.args, "state": state, "reply": result.structured_content}
                now.clear()
                kept["given"] = _given(held / f"{case.name}.after", kept.get("terminal"))
                (held / f"{case.name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")

    asyncio.run(run())
    return held


def _given(after: Path, terminal: dict[str, Any] | None) -> dict[str, Any]:
    """The clock and the ids of the create and of its row, in the order in which Python draws those that stay. The token
    of the manifest's page comes last, because it goes when the page is written."""
    given = {"release": __version__, "audience": "owner", "surface": "mcp", "receipt_id": None, "idempotency_key": None,
             "request_id": "00000000-0000-4000-8000-0000000000aa", "ids": [f"{number:032x}" for number in range(1, 9)],
             "at_ns": 1_800_000_000 * 10**9, "day": "2027-01-15"}
    if terminal is None or not after.exists():
        return given
    with closing(sqlite3.connect(after)) as conn:
        made, row = conn.execute(
            "SELECT transition_id,collection_id,committed_at FROM txns ORDER BY commit_seq DESC LIMIT 2").fetchall()[::-1]
        (basis,) = conn.execute("SELECT basis_id FROM query_cursor_state WHERE collection_id=?", (made[1],)).fetchone()
        (install,) = conn.execute(
            "SELECT install_json FROM projection_state WHERE collection_id=? AND kind='manifest'", (made[1],)).fetchone()
    assert made[2] == row[2], "the two transactions fell into two seconds"
    at = dt.datetime.fromisoformat(row[2])
    return {**given, "request_id": terminal["request_id"], "receipt_id": terminal["receipt_id"],
            "at_ns": int(at.timestamp()) * 10**9, "day": at.date().isoformat(),
            "ids": [made[1].replace("-", ""), f"{made[0]}{0:08x}", basis.replace("-", ""), f"{row[0]}{0:08x}",
                    json.loads(install)["token"]]}


def schema(path: Path) -> list[tuple[Any, ...]]:
    """Each statement that the store keeps, in the order in which its object was made."""
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY rowid").fetchall()


def engine_ran(binary: str, driver: str, folder: Path) -> None:  # noqa: F811
    subprocess.run([binary, "--exact", driver, "--ignored", "--nocapture"], check=True,  # noqa: S603
                   env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(folder)})


def compared(kept: dict[str, Any], case: Case, held: Path) -> str:
    """What the engine did otherwise than Python in this case, or nothing."""
    made = json.loads((held / f"{case.name}.made").read_text(encoding="utf-8"))
    if case.reason is not None or "refused" in made:
        return "" if made == {"refused": case.reason} else f"asked for {case.reason}: {json.dumps(made)[:300]}"
    ours, python = made["terminal"], kept["terminal"]
    creates = (held / f"{case.name}.after").exists()
    collection_id = python["leaf_result"]["collection_id"]
    made_by = {"collection_made": collection_id if creates else None} if "new_collection" in kept["args"] else {}
    assert {key: value for key, value in made["intents"][1].items() if key != "row_saved"} == made_by
    if not creates:  # an ordinary row, which `native/test_record_saves.py` compares
        assert python["leaf_result"]["operation"] == ours["leaf_result"]["operation"] == "append"
        return ""
    assert ours.pop("_worker_advice_unavailable") == "advice_skipped"
    # The advice that the engine names as left out.
    leaf = python["leaf_result"]
    left = [each for each in leaf.pop("warnings", []) if not each.startswith("RELATED_PAGES")]
    python["warnings_count"] = len(left)
    if left:
        leaf["warnings"] = left
    ended, own = held / f"{case.name}.after", held / f"{case.name}.sqlite"
    lines = [difference(ended, own)]
    for one, two in ((schema(ended), schema(own)), (json.dumps(python), json.dumps(ours))):
        if one != two:
            lines += [f"python: {one}", f"engine: {two}"]
    with closing(sqlite3.connect(own)) as conn:
        conn.row_factory = sqlite3.Row
        chain.verify_store_chain(conn)
        history.verify(conn, leaf["collection_id"])
    return "\n".join(line for line in lines if line)


def _again(served: Path, name: str, of: str, **said: Any) -> dict[str, Any]:
    kept = {**json.loads((served / f"{of}.json").read_text(encoding="utf-8")), **said}
    kept["state"]["record"]["vault"] = str(served / f"{name}.files")
    shutil.copytree(served / f"{of}.files", served / f"{name}.files")
    shutil.copyfile(served / f"{of}.sqlite", served / f"{name}.sqlite")
    (served / f"{name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
    return kept


def _restated(served: Path, name: str, change: Any) -> None:
    """The first case once more, with another state."""
    kept = _again(served, name, "every_type")
    change(kept["state"])
    (served / f"{name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")


def test_a_create_stores_what_python_stores(served, binary):  # noqa: F811
    """Catches a wrong byte in a row, a table, a trigger, the marker to come or the answer, a call that the engine takes
    although Python refuses it, and a create over a change that came in between, or one that leaves a part of itself.
    Catches a first transaction that Python's verifier refuses for ever."""
    between = {**OVERTAKEN, **MARRED}
    for name, change in between.items():
        kept = _again(served, name, "every_type", between=change)
        if name == "a_full_day":
            kept["state"]["create"]["bounds"]["creates"] = 1
            (served / f"{name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
    folder = served / "a_folder.files" / RECORDS / "Buoy checks"
    _again(served, "a_folder", "every_type", folder_between=str(folder))
    unchanged = {name: (served / f"{name}.sqlite").with_suffix(".was") for name in (*between, "a_folder")}
    for name, copy in unchanged.items():
        shutil.copyfile(served / f"{name}.sqlite", copy)
        if name in between:
            with closing(sqlite3.connect(copy)) as conn:
                conn.executescript(between[name])
    kept = _again(served, "sent_again", "every_type")
    shutil.copyfile(served / "every_type.after", served / "sent_again.sqlite")
    with closing(sqlite3.connect(served / "sent_again.sqlite")) as conn, conn:
        conn.execute("DELETE FROM store_meta WHERE key='pending_collection_create'")
        conn.execute("DROP TRIGGER collection_manifests_append_only_update")
        conn.execute("UPDATE collection_manifests SET manifest_text=replace(manifest_text,'Buoy checks','Another title')")
        assert conn.execute("SELECT count(*) FROM txns WHERE request_id=?", (kept["given"]["request_id"],)).fetchone() == (1,)
    _again(served, "with_a_history", "every_type")
    with closing(sqlite3.connect(served / "with_a_history.sqlite")) as conn:
        conn.executescript(SHAPES)
    refusals = {**dict.fromkeys(unchanged, "conflict"), **dict.fromkeys((*MARRED, "another_head"), "store_error"),
                "sent_again": "args_unported", "with_a_history": "shape_history"}
    facts = lambda state: state["create"]  # noqa: E731
    for name, reason, change in (
        ("no_order", "args_unported", lambda state: state.pop("fields_in_order")),
        ("another_order", "args_unported", lambda state: state["fields_in_order"].append("sails")),
        ("no_facts", "store_closed", lambda state: state.update(create=None)),
        ("not_silent", "args_unported", lambda state: facts(state).update(is_silent=False)),
        ("ten_today", "args_unported", lambda state: facts(state).update(made=["2999-01-01T00:00:00Z"] * 10)),
        ("another_marker", "store_closed", lambda state: facts(state)["marker"].update(text="{}")),
        ("a_file_collection", "path_held", lambda state: facts(state).update(
            files=[[f"{RECORDS}/buoy checks/_collection.md", f"{RECORDS}/buoy checks/Items"]])),
    ):
        _restated(served, name, change)
        refusals[name] = reason

    engine_ran(binary, DRIVER, served)
    calls = {case.name: json.loads((served / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    found = {case.name: compared(calls[case.name], case, served) for case in CASES}
    for name, reason in refusals.items():
        assert json.loads((served / f"{name}.made").read_text(encoding="utf-8")) == {"refused": reason}, name
    for name, copy in unchanged.items():
        assert not difference(copy, served / f"{name}.sqlite"), name
    created = [case.name for case in CASES if case.reason is None and (served / f"{case.name}.after").exists()]
    assert len(created) == 8, created
    assert not any(found.values()), "\n\n".join(f"{name}\n{text}" for name, text in found.items() if text)


def titles() -> list[str]:
    """Titles of every form that YAML or a folder name treats in its own way."""
    words = ["2026", "yes", "No", "null", "~", "1.5", "1e3", "0x1f", "1_000", "012", "12:30:45", "2026-03-06", "=", "<<", ".inf",
             "a: b", "a:b", "a #b", "a#b", "- a", "-a", "-", "? a", "?a", ": a", ":a", "'a'", "it's", '"a"', "%a", "@a", "`a`",
             "&a", "*a", "!a", "|a", ">a", "[a]", "{a}", "a, b", "a,b", ",a", "a:", "a?", "a.", "a. .", "a ", " a", "a  b", "---",
             "--- a", "...", "...a", "a\tb", "a\nb", "a\\b", "Étude", "e\u0301tude", "港口", "Ölzeug", "straße", "Ａ", "ﬁne", "①", "½",
             "a\u00a0b", "a\u200bb", "a\u200db", "\ufeffa", "a\u2028b", "a\x85b", "a\u0001b", "⚓", "a ⚓", "👩‍🚀", "🚢", "a🚢", "a–b", "“a”", "a…",
             "Con", "con.a", "COM1", "lpt9.x", "nul", "nulls", "_a", ".a", "a_", "true", "on", "off", "y", "n", "a|b", "a<b>", "a*b", "ا ب", "אב",
             "नमस्ते", "a\u0301", "\u0301a", "İ", "ß", "ǅ", "¿a?", "§ 4", "a • b", "€5", "+1", "+a", "0", "0o7", "1:2", "a'b: c", "''"]
    long = [("ab " * 40)[:size].strip() for size in range(60, 104)] + ["x" * size for size in range(68, 103)]
    mixed = [f"{one}{gap}{two}" for one in words[:60] for gap in (" ", ": ", "-") for two in ("a", "2026", "'", "é")]
    return [*words, *long, *(f"it's {title}" for title in long[:20]), *mixed]


def test_a_title_is_spelled_as_python_spells_it(tmp_path, binary):  # noqa: F811
    """Catches a folder that Python names otherwise, and a manifest or a page whose title Python writes in another form."""
    asked = titles()
    names = {"reserved": "".join(sorted(vault._RESERVED_FILENAME_CHARS)),  # noqa: SLF001
             "devices": sorted(vault._RESERVED_DEVICE_NAMES), "max_length": vault.SLUG_MAX_LENGTH}  # noqa: SLF001
    (tmp_path / "titles.in").write_text(json.dumps({"titles": asked, "names": names, "unicode": unicodedata.unidata_version}))
    engine_ran(binary, TITLES_DRIVER, tmp_path)
    told = json.loads((tmp_path / "titles.out").read_text(encoding="utf-8"))
    wrong = [(title, forms) for title, forms in zip(asked, told, strict=True) if forms is not None and forms != [
        vault.sanitize_title_filename(title),
        yaml.safe_dump({"title": title}, sort_keys=False, allow_unicode=True).removeprefix("title: ").removesuffix("\n"),
        vault.yaml_scalar(title)]]
    assert not wrong
    spelled = {title for title, forms in zip(asked, told, strict=True) if forms is not None}
    assert {"2026", "yes", "a: b", "it's", "Étude", "港口", "e\u0301tude", "- a", "a#b", "⚓"} <= spelled
    assert len(spelled) > len(asked) / 2


def test_only_a_served_store_states_a_create(vault_root):  # noqa: F811
    """Catches a state that lets the engine make a collection in a store that no service here keeps."""
    assert save_state_create.state(vault_root) is None


#: A worker of this service cannot publish the store for the next create that finds the file ``fault``.
FAULT = """
import os
from pathlib import Path
from evermatter import save_route
from evermatter.collection_store import admission, connection

save_route._OPEN = tuple(save_route.commands())  # the commands that a release still keeps in the service too
save_route.not_ready = dict  # and the operations that the daily audit has no rule for
save_route._ACCEPTED.pop("manage_memory_file", None)  # and the kinds of change to a file that it still leaves to Python
publish = admission._publish_current_epoch

def publishing(session, writer, token, **options):
    fault = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("fault")
    if "deadline" in options and fault.exists():
        fault.unlink()
        raise connection.busy("an invented reason")
    return publish(session, writer, token, **options)

admission._publish_current_epoch = publishing
"""


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine) -> Iterator[Service]:  # noqa: F811
    with store_mode_service(tmp_path_factory.mktemp("create"), built_engine) as found:
        packages = next((found.root / "release").glob("lib/python*/site-packages"))
        (packages / "create_faults.py").write_text(FAULT)
        (packages / "z_create_faults.pth").write_text(  # after the one that finds the package
            "import os, sys; 'EVERMATTER_LOG_DIR' in os.environ and __import__('create_faults')\n")
        found.running(**ON)
        found.owner = found.token()
        yield found


def vault_of(service: Service) -> Path:
    return Path(service.environment["EVERMATTER_VAULT_PATH"])


def _made(service: Service) -> Counter[str]:
    """The rows saved by the core, and by Python under each reason, that the worker counts."""
    return Counter({
        said.get("reason", "core"): entry["value"] for entry in service.get("/metrics.json").json()["counters"]
        if entry["name"] == save_route.SAVES_METRIC and (said := entry["labels"])["command"] == "add_record"})


def _checked(service: Service, title: str, buoy: str, key: str | None = None) -> dict[str, Any]:
    reply = service.mcp("add_record", {
        "collection": title, "why": "An invented round.", "new_collection": {"natural_key": ["buoy", "date"]},
        "item": {"lit": True, "buoy": buoy, "date": "2026-03-06"}}, service.owner, key=key)
    assert "error" not in reply, (reply, service.tail())
    return reply


def _on_core(service: Service) -> None:
    """The first create in a store is Python's: only then has the store a marker that names it."""
    service.until(
        lambda: _checked(service, "First checks", f"b{time.monotonic():.3f}") and _made(service)["core"] > 0, 120)


def test_a_service_goes_on_from_a_collection_that_the_core_made(service: Service) -> None:
    """Catches a create that no marker names afterwards, one that keeps its intent, an answer that is not Python's, and a
    core that is of no use once Python had the store to itself."""
    checked = partial(_checked, service)
    _on_core(service)
    before = _made(service)
    made = checked("Later checks", "north", key="later-north")
    assert _made(service) - before == Counter(core=1)
    assert "created_collection" in made, (made, service.tail())
    created = made["created_collection"]
    assert "status" not in created and "warnings_count" not in made
    assert (created["title"], created["natural_key"], created["fields"]) == (
        "Later checks", ["buoy", "date"], ["lit", "buoy", "date"])
    marker = json.loads(authority.marker_path(vault_of(service)).read_text(encoding="utf-8"))
    entries = [entry for entry in marker["collections"] if entry["collection_id"] == created["collection_id"]]
    assert [entry["manifest_path"] for entry in entries] == [created["manifest_path"]]
    page = vault_of(service) / created["manifest_path"]
    service.until(page.exists, 60)
    assert page.read_text(encoding="utf-8").startswith("---\ntype: collection\n")

    again = checked("Later checks", "north", key="later-north")
    assert again.pop("replayed") and again == made
    before = _made(service)
    checked("Later checks", "south")
    checked("Last checks", "west")
    assert _made(service) - before == Counter(core=2)
    rows = service.mcp("query_records", {"collection": "Later checks"}, service.owner)["rows"]
    assert sorted(row["buoy"] for row in rows) == ["north", "south"]


def test_a_create_that_waits_for_its_marker_says_so_as_python_does(service: Service) -> None:
    """Catches a core's create that says that its collection is served although no marker names it yet, one that says it
    in another way than Python, and one that the store thread does not finish."""
    def waiting(title: str) -> dict[str, Any]:
        (service.root / "fault").write_text("")
        reply = _checked(service, title, "north")
        assert not (service.root / "fault").exists(), "the publication of this create did not fail"
        return reply

    def rows(title: str) -> bool:
        found = service.mcp("query_records", {"collection": title}, service.owner)
        return [row["buoy"] for row in found.get("rows", [])] == ["north"]

    def told(reply: dict[str, Any], title: str) -> tuple[Any, ...]:
        made = {key: value for key, value in reply["created_collection"].items() if key != "collection_id"}
        return ([key for key in reply["created_collection"]], json.dumps(made).replace(title, "T"),
                [each.replace(title, "T").replace(reply["created_collection"]["collection_id"], "ID")
                 for each in reply["warnings"] if not each.startswith("RELATED_PAGES")])

    _on_core(service)
    before = _made(service)
    core = waiting("Slow checks")
    assert _made(service) - before == Counter(core=1)
    assert core["created_collection"]["status"] == "pending"
    service.until(lambda: rows("Slow checks"), 60)
    subprocess.run([service.python, "-m", "evermatter", "save-core", "off"], env=service.environment, check=True)  # noqa: S603
    before = _made(service)
    python = waiting("Lame checks")
    assert _made(service) == before
    assert told(core, "Slow checks") == told(python, "Lame checks")
    service.until(lambda: rows("Lame checks"), 60)


def test_a_first_row_cannot_make_a_collection_in_a_protected_folder(service: Service) -> None:
    from evermatter import access

    _switch(service, "on", "add_record")
    _on_core(service)
    rules = access.access_config_path(vault_of(service))
    rules.write_text("readonly: [Records]\n", encoding="utf-8")
    try:
        args = new("closed", "Closed register", ["buoy"], {"buoy": "east"}).args
        _switch(service, "off", "add_record")
        python = service.mcp("add_record", args, service.owner)
        assert "error" in python, python
        _switched_back(service, "add_record")
        _switch(service, "on", "add_record")
        before = _made(service)
        reply = service.mcp("add_record", args, service.owner)
        assert reply["error"]["code"] == python["error"]["code"], reply
        assert _made(service) - before == Counter(governance=1)
    finally:
        rules.unlink()
        _switch(service, "on", "add_record")
