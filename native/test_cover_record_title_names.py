"""Compare complete title replies at the same store revision, including coverage and refusals."""

import random

import pytest
from test_query_records_parity import CHARTED, CHARTED_AT, CHARTS, SIGNALLED, SIGNALLED_AT, SIGNALS, same_bytes
from test_read_engine import OWNER, PATIENT, built_engine, engine, pinned, release, runtime_dir  # noqa: F401
from test_records_title_lookup import lookup, owner  # noqa: F401

from evermatter import context_refs, read_engine_client, row_name_index, runtime_state, structured_collections
from evermatter.collection_store import connection, ownership, runtime, title_lookup, views
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import lifecycle


@pytest.fixture
def register(tmp_path, monkeypatch, owner, engine):  # noqa: F811
    root = tmp_path / "vault"
    (root / "Knowledge Base").mkdir(parents=True)
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: tmp_path / "runtime")
    monkeypatch.setattr(runtime, "admitted", lambda _: True)
    client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    client.reopen_store(1)
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        store = CollectionWriter(root, handle)
        yield store, client


def compare(register, *, withheld=False, **args):
    store, client = register
    root = store.root
    oracle = lookup(store, **args)
    request = {"action": "find_title", **args}
    state = read_engine_client.records_frame_state(root, request, flat=True, pending_saves=0, unreflected=None)
    # This private writer has no installed service to publish its admission.
    state.update(store_mode=True, admitted=sorted(ownership.resolve(root, conn=store.connection, private=True).admitted))
    files = pinned(store.handle.path, views.store_identity(store.connection))
    if state["titles"]["names"]:
        path = row_name_index.sidecar_path(root)
        files["files"][path.name] = read_engine_client.file_identity(path)
    digests = {"governance": read_engine_client.governance_digest(root),
               "connector_boundary": read_engine_client.boundary_digest(root)}
    served = client.request("records", request, principal=OWNER, store=files, budget_ms=50000, guard_reserve_ms=100,
                            state={"records": state}, digests=digests)
    if withheld:
        assert (served.status, served.reason, served.reply) == ("not_served", "governance", None)
        assert not served.records
        assert oracle["coverage"] == "unavailable" and oracle["matches"] == []
    else:
        same_bytes(oracle, served, args)
        shown = oracle["matches"] + oracle.get("shared", [])
        assert {record["path"] for record in served.records} == {
            f"Knowledge Base/Records/{row['collection']['title']}/_collection.md" for row in shown}
    return oracle


def withheld(register, monkeypatch, args, reference):
    withdrawn = context_refs.stored(reference)
    with monkeypatch.context() as patch:
        patch.setattr(lifecycle, "tombstoned_paths", lambda _root: frozenset({withdrawn}))
        reply = compare(register, withheld=True, **args)
        assert "could be checked in full" in reply["summary"] or "did not fully check" in reply["summary"]


@pytest.mark.parametrize("names", [True, False])
def test_title_in_a_multiline_schema(register, monkeypatch, names):
    rng = random.Random(7349)
    if not names:
        monkeypatch.setenv("EVERMATTER_RECALL_ROW_NAMES", "off")
    manifest = CHARTS.replace("indexes:\n  by_name:\n    keys: [{field: name}]\n", "").replace(
        "name: {type: string, required: true}", "name: {type: string,\n           required: true, sortable: true}")
    store, _ = register
    store.create_collection(CHARTED_AT, manifest, why="Start a register", scaffold=False)
    rows = [{"edition": str(n), "name": f"Vela {rng.randrange(10000)}", "sheet": rng.randrange(100)}
            for n in range(5)]
    for row in rows:
        store.append_record(CHARTED, item=row, why="Register a row")
    if names:
        assert row_name_index.run_pass(store.root)
    for row in rows:
        args = {"title": row["name"], "collection": "  cHaRTs "}
        match, = compare(register, **args)["matches"]
        assert match["details"]["sheet"] == row["sheet"]
        compare(register, title=row["name"].upper())
    withheld(register, monkeypatch, args, match["record_ref"])


@pytest.mark.parametrize("case", ["revision", "reference", "plan", "layout", "row", "shared", "combined"])
def test_one_unchecked_collection(register, monkeypatch, case):
    store, _ = register
    names = case not in ("revision", "reference")
    if not names:
        monkeypatch.setenv("EVERMATTER_RECALL_ROW_NAMES", "off")
    title = "Cairn 91"
    store.create_collection(CHARTED_AT, CHARTS, why="Start a register", scaffold=False)
    store.append_record(CHARTED, item={"name": title, "edition": "A"}, why="Add a chart")
    manifest = SIGNALS
    if case == "reference":
        manifest = manifest.replace("edition: {", f"edition: {{references: {{collection: {CHARTED}}}, ")
    store.create_collection(SIGNALLED_AT, manifest, why="Start another register", scaffold=False)
    if case in ("shared", "combined"):
        for n in range(6):
            width = (205 if case == "shared" else 70) + n
            item = {"edition": str(n), "name": str(n), "remark": title + "!" * width}
            saved = store.append_record(SIGNALLED, item=item, why="Share a remark")
    else:
        item = {"edition": "A" * (2000 if case == "row" else 1), "name": title}
        saved = store.append_record(SIGNALLED, item=item, why="Add a signal")
    if names:
        assert row_name_index.run_pass(store.root)
    if case == "revision":
        store.connection.execute("DELETE FROM query_cursor_state WHERE collection_id=?", (SIGNALLED,))
    elif case == "plan":
        store.connection.execute("UPDATE query_projection_mappings SET plan_hash='' WHERE collection_id=?", (SIGNALLED,))
    elif case == "layout":
        store.connection.execute("UPDATE typed_encoding_mappings SET state='retired' WHERE collection_id=?", (SIGNALLED,))
    elif case in ("row", "shared", "combined"):
        monkeypatch.setattr(title_lookup, "_PAGE_WIRE_BYTES", 1000)
    found = compare(register, title=title)
    assert found["coverage"] == "partial"
    match, = found["matches"]
    assert match["collection"]["title"] == "Charts"
    alone = compare(register, title=title, collection="Signals")
    assert alone["coverage"] == ("complete" if case == "combined" else "unavailable")
    compare(register, title="Cairn 92")
    withheld(register, monkeypatch, {"title": title, "collection": "Charts"}, match["record_ref"])
    reference = structured_collections.record_ref(SIGNALLED, saved["item_key"])
    withheld(register, monkeypatch, {"title": title, "collection": "Signals"}, reference)
