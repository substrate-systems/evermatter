"""Exercise every wire operation that reads, on independent copies of one invented vault."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path

import pytest
from _public_call import public_call
from test_query_records_parity import PUBLIC, collection, leaf, python_query, same_bytes
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import call, coordinator_url, derived, owner_frame, python_read, vault_root  # noqa: F401
from test_recall_parity import at_one_time, indexed, recall_frame, warmed
from test_search_parity import python_search, serving

from evermatter import (
    approvals_frame,
    capabilities,
    commands,
    due_state,
    episode_nudge,
    kbdir,
    read_door_page_parts,
    read_engine_client,
    read_engine_recall_day,
    read_engine_search_state,
    read_gate,
)
from evermatter.collection_store import capability, connection, schema

pytestmark = [
    pytest.mark.timeout(300),
    pytest.mark.skipif(not Path("/proc").is_dir(), reason="the read engine harness runs on Linux"),
]

BUDGET_MS = 2_000
WAIT_MS = 3_000
COLLECTION = "00000000-0000-4000-8000-000000000057"
MANIFEST_PATH = Path("Records/Kiln register/_collection.md")
MANIFEST = f"""---
type: collection
exomem_id: {COLLECTION}
title: Kiln register
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage: {{strategy: sqlite, source: Items, format_version: 1}}
item_schema:
  natural_key: [batch]
  fields:
    batch: {{type: string, required: true}}
---
"""
RECORDS = {"collection": COLLECTION}
SEARCH = {"query": "kiln"}
RECALL = {"turn": "What did the kiln test find?"}
REVIEWS = {"mode": "procedure_approvals"}


async def seed_store(root, client, snapshot):
    page = await call(client, "create_note", {
        "title": "Kiln test",
        "content": "# Kiln test\n\n## Observations\n\n- [operating constraint] The kiln held its heat during the trial. #kiln\n",
    })
    manifest = (kbdir.managed_root(root) / MANIFEST_PATH).relative_to(root).as_posix()
    await collection(client, manifest, MANIFEST, [{"batch": "Trial 57"}])
    await derived(root, page["path"])
    await asyncio.to_thread(due_state.reconcile, root)
    await asyncio.to_thread(indexed, root)
    await asyncio.to_thread(warmed, root)
    read = {"page": page["path"]}
    main = connection.store_path(root)
    frames = {op: owner_frame(root, read if op == "read" else None) for op in ("read", "records", "search", "reviews")}
    frames["read"]["state"].update(read_door_page_parts.frame(root, read))
    with capabilities.active_surface(PUBLIC):
        frames["records"]["state"] = {"records": read_engine_client.records_frame_state(
            root, leaf(RECORDS), flat=True, pending_saves=0, unreflected=None,
        )}
    frames["records"]["digests"]["governance"] = read_engine_client.governance_digest(root)
    search = read_engine_search_state.search_frame_state(root)
    frames["search"]["state"]["search"] = search
    for lane in (search["values"], search["images"] or {}):
        if (name := lane.get("file")) and (main.parent / name).exists():
            frames["search"]["store"]["files"][name] = read_engine_client.file_identity(main.parent / name)
    frames["recall"] = recall_frame(root, RECALL)
    frames["reviews"]["state"]["approvals"] = approvals_frame.approvals_frame_state(root)

    store = frames["read"]["store"]
    read_gate.publish(root, (store["store_id"], store["instance_id"], 1))
    snapshot.mkdir()
    # Backups include committed WAL pages even if the seed worker has not checkpointed them.
    for name in set().union(*(frame["store"]["files"] for frame in frames.values())):
        with closing(sqlite3.connect(f"{(main.parent / name).as_uri()}?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(snapshot / name)) as target:
                source.backup(target)
    return frames, {"read": read, "records": leaf(RECORDS), "search": SEARCH, "recall": RECALL, "reviews": REVIEWS}


SQL_DAMAGE = {
    "missing_metadata": "DROP TABLE store_meta",
    "missing_pages": "DROP TABLE store_pages",
    "missing_manifest": "DROP TABLE store_manifest",
    "missing_collection_manifests": "DROP TABLE collection_manifests",
    "missing_mode": "DROP TABLE store_mode",
    "missing_collections": "DROP TABLE collections",
    "missing_rows": "DROP TABLE item_rows",
    "missing_relationships": "DROP TABLE store_relationships",
    "missing_derivation_queue": "DROP TABLE store_derivation_queue",
    "missing_projection_queue": "DROP TABLE store_projection_queue",
    "missing_page_index": "DROP INDEX store_pages_meta",
    "missing_row_index": "DROP INDEX item_rows_current",
    "missing_link_index": "DROP INDEX store_relationships_by_source",
    "renamed_body": "ALTER TABLE store_pages RENAME COLUMN body TO payload",
    "wrong_column_type": (
        "ALTER TABLE store_pages RENAME COLUMN size TO old_size;"
        "ALTER TABLE store_pages ADD COLUMN size BLOB;"
        "UPDATE store_pages SET size = x'0102'"
    ),
    "invalid_utf8_text": "UPDATE store_pages SET frontmatter_json = CAST(x'80ff' AS TEXT)",
    "invalid_utf8_body": "UPDATE store_pages SET body = x'80ff', size = 2",
    "broken_frontmatter_json": "UPDATE store_pages SET frontmatter_json = '{'",
    "wrong_frontmatter_shape": "UPDATE store_pages SET frontmatter_json = '[]'",
    "stale_hash": "UPDATE store_pages SET sha256 = ''",
    "negative_page_size": "UPDATE store_pages SET size = -1",
    "extreme_page_size": "UPDATE store_pages SET size = 9223372036854775807",
    "orphaned_page_rows": "DELETE FROM store_pages WHERE path LIKE '%Kiln test.md'",
    "missing_collection": "DELETE FROM collections",
    "missing_commit": "DELETE FROM store_meta WHERE key = 'commit_seq'",
    "non_numeric_commit": "UPDATE store_meta SET value = 'broken' WHERE key = 'commit_seq'",
    "negative_commit": "UPDATE store_meta SET value = '-1' WHERE key = 'commit_seq'",
    "missing_store_id": "DELETE FROM store_meta WHERE key = 'store_id'",
    "wrong_instance": "UPDATE store_meta SET value = 'other' WHERE key = 'instance_id'",
    **{
        f"{age}_schema": (
            f"UPDATE store_meta SET value = '{version}' WHERE key = 'schema_version';"
            f"UPDATE alembic_version SET version_num = '{version}'"
        )
        for age, version in (("newer", max(schema.SCHEMA_VERSION, 26) + 1), ("older", schema.SCHEMA_VERSION - 1))
    },
    "missing_schema": "DELETE FROM store_meta WHERE key = 'schema_version'",
    "non_numeric_schema": "UPDATE store_meta SET value = 'broken' WHERE key = 'schema_version'",
    "conflicting_revision": "UPDATE alembic_version SET version_num = '0'",
    "empty_revision_table": "DELETE FROM alembic_version",
}

CUTS = {"empty_file": 0, "cut_magic": 12, "cut_header": 80, "cut_first_page": 512, "cut_last_page": -1}
OTHER_DAMAGE = ("bad_magic", "bad_encoding_header", "locked", "uncommitted_wal", "unreadable")
CASES = ("healthy", *SQL_DAMAGE, *CUTS, *OTHER_DAMAGE)
STORE_ERRORS = {
    "conflicting_revision",
    "empty_revision_table", "missing_commit", "negative_commit", "non_numeric_commit",
    "missing_mode", "cut_last_page",
}


@contextmanager
def damage(path, case):
    if case in SQL_DAMAGE:
        with closing(sqlite3.connect(path)) as writer:
            writer.executescript(SQL_DAMAGE[case])
    elif case in CUTS:
        end = CUTS[case]
        with path.open("r+b") as file:
            file.truncate(end if end >= 0 else path.stat().st_size + end)
    elif case in ("bad_magic", "bad_encoding_header"):
        with path.open("r+b") as file:
            if case == "bad_magic":
                file.write(b"broken")
            else:
                file.seek(56)
                file.write((255).to_bytes(4, "big"))
    elif case in ("locked", "uncommitted_wal"):
        with closing(sqlite3.connect(path)) as writer:
            if case == "locked":
                assert writer.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
                writer.execute("BEGIN EXCLUSIVE")
            else:
                assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
                writer.execute("PRAGMA cache_size=1")
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE store_pages SET body = zeroblob(65536), size = 65536 WHERE path LIKE '%Kiln test.md'")
                assert Path(f"{path}-wal").stat().st_size > 32
            yield
        return
    elif case == "unreadable":
        path.chmod(0)
        try:
            if os.access(path, os.R_OK):
                pytest.skip("this test needs a process subject to file permissions")
            yield
        finally:
            path.chmod(0o600)
        return
    yield


@pytest.fixture(scope="module")
def wire_contract():
    protocol = (Path(__file__).parent / "read-engine/src/protocol.rs").read_text(encoding="utf-8")
    reason_body = protocol.split("pub fn as_str(self)", 1)[1].split("pub fn status(self)", 1)[0]
    named = protocol.split("const NAMED:", 1)[1].split(");", 1)[0]
    reasons = set(re.findall(r'Reason::\w+ => "([a-z_]+)"', reason_body))
    reasons.update(f"args_unported_{name}" for name in re.findall(r'"([a-z_]+)"', named))
    operations = protocol.split("pub enum Op {", 1)[1].split("}", 1)[0]
    return reasons, set(re.findall(r"(\w+),", re.sub(r"//.*", "", operations).lower()))


async def python_reply(client, root, op, args, packets):
    if op == "read":
        return await python_read(client, args)
    if op == "records":
        return await python_query(client, RECORDS)
    if op == "search":
        return await python_search(client, args)
    if op == "reviews":
        return await asyncio.to_thread(commands.op_review_memory, root, **args)
    episode_nudge.reset_state()
    await client.call_tool(*public_call("recall_context", args), raise_on_error=False)
    [packet] = packets
    return packet


@pytest.mark.parametrize("engine", [1 << 30], indirect=True, ids=["every-operation"])
def test_damaged_store_reads_match_python_or_hand_back(
    vault_root, tmp_path, engine, monkeypatch, wire_contract, subtests, record_property,  # noqa: F811
):
    process, socket = engine
    client = read_engine_client.ReadEngineClient(socket, hard_bound_ms=WAIT_MS, connect_timeout=2)
    client.reopen_store(1)
    reasons, operations = wire_contract
    outcomes = Counter()
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})

    async def check():
        async with serving() as oracle:
            snapshot = tmp_path / "snapshot"
            frames, arguments = await seed_store(vault_root, oracle, snapshot)
            assert arguments.keys() == frames.keys() == operations
            packets = []
            emitted = commands._in_emitted_scheme

            def remember(packet):
                reply = emitted(packet)
                packets.append(reply)
                return reply

            monkeypatch.setattr(commands, "_in_emitted_scheme", remember)
            live = connection.store_path(vault_root)
            compare = ContextVar("compare_damaged_store", default=None)
            connect = sqlite3.connect

            def connect_copy(database, *args, **kwargs):
                # The worker keeps custody of the seed directory. Only the oracle's reader opens this copy.
                if (damaged := compare.get()) is not None:
                    uri, query, options = os.fspath(database).partition("?")
                    if uri == live.as_uri():
                        database = damaged.as_uri() + query + options
                    elif uri == str(live):
                        database = damaged
                return connect(database, *args, **kwargs)

            monkeypatch.setattr(sqlite3, "connect", connect_copy)
            answer = read_engine_recall_day.answers(vault_root, None)
            for case in CASES:
                with subtests.test(case=case):
                    copy = tmp_path / case
                    shutil.copytree(snapshot, copy)
                    damaged = copy / live.name
                    with damage(damaged, case):
                        for op, args in arguments.items():
                            with subtests.test(case=case, op=op):
                                frame = frames[op]
                                store = {**frame["store"], "root": str(copy), "files": {
                                    name: read_engine_client.file_identity(copy / name) for name in frame["store"]["files"]
                                }}
                                reply = await asyncio.to_thread(client.request, op, args, **{
                                    **frame, "store": store, "budget_ms": BUDGET_MS, "wait_ms": WAIT_MS,
                                    "answer": answer if op == "recall" else None,
                                })
                                outcomes[op, reply.status if not reply.served else "compared"] += 1
                                assert process.poll() is None, (case, op, process.returncode)
                                if case == "healthy":
                                    assert reply.revision is not None, (op, reply)
                                if case in ("newer_schema", "older_schema", "missing_schema", "non_numeric_schema"):
                                    assert reply.reason == "store_schema", (op, reply)
                                if case in STORE_ERRORS or (
                                    op == "search" and case in ("missing_collections", "missing_collection_manifests")
                                ):
                                    assert reply.reason == "store_error", (op, reply)
                                if reply.served:
                                    packets.clear()
                                    token = compare.set(damaged)
                                    try:
                                        theirs = await python_reply(oracle, vault_root, op, args, packets)
                                    finally:
                                        compare.reset(token)
                                    if op == "records":
                                        same_bytes(theirs, reply, case)
                                    else:
                                        ours = at_one_time(theirs, reply.reply) if op == "recall" else reply.reply
                                        assert json.dumps(ours) == json.dumps(theirs), (case, op, reply)
                                else:
                                    assert (reply.status in ("error", "not_served") and reply.reason in reasons), (case, op, reply)
                                    assert reply.reply is None and not reply.records and not reply.intents, (case, op, reply)

    asyncio.run(check())
    for (op, outcome), count in sorted(outcomes.items()):
        record_property(f"{op}_{outcome}", count)
