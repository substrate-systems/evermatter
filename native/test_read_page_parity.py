"""Read pages through Python and through the built read engine at one store revision, and compare the replies.

Python is the oracle: each claimed shape must give the same reply value from both, and each shape the engine
does not claim must be refused with its named reason. The vault is a store-mode vault built through the public
write commands, served by the MCP server in this process.

Run it with the service tests' fixtures, which build that vault:
``PYTHONPATH=tests pytest -p conftest native/test_read_page_parity.py``. It builds the engine with cargo, or
uses the binary that ``EVERMATTER_READ_ENGINE_BINARY`` names.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from _public_call import public_call
from fastmcp import Client
from test_collection_store_migration import OPERATOR, stop_writer
from test_managed_collections_migration import OPERATOR_SECRET, coordinator_url  # noqa: F401
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_vault_store_default_migration import RELEASED, _lease_environment

from evermatter import (
    access,
    call_ledger,
    deferred_index,
    kbdir,
    read_engine_client,
    reserved_paths,
    runtime_state,
    session_emission,
    vault,
    writer_lease,
)
from evermatter import server as server_module
from evermatter.collection_store import capability, connection, custody, views
from evermatter.governance import lifecycle, policy, principal
from evermatter.governance.principal import library_scope
from evermatter.init import init_vault
from evermatter.vault_store import derivation, mode
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(400)

#: The reply fields left out of the comparison, each with its reason. The door adds them after the read on
#: every reply, the engine's included; no read decides them.
NORMALISED = {
    "store": "the door names the store that answered",
    "reporting_detail": "the door adds the command's reporting guidance",
    "service_notice": "the door adds a notice about the service's own state",
}

INSIGHTS = "Knowledge Base/Notes/Insights"

#: Frontmatter that PyYAML types in every way the engine's parser must match: dates and times, base and
#: sexagesimal integers, floats, booleans, nulls, quoting, flow and block collections and block scalars.
ODD = """---
type: insight
title: Odd scalars
status: active
created: 2026-12-21T16:16:46Z
updated: 2026-12-21 16:16:46.5+02:00
day: 2026-01-02
hexed: 0x1F
octal: 0o17
old_octal: 017
under: 1_000
sexa: 1:30
sexf: 1:30.5
sci: 1e3
dot: .5
negf: -2.50
inf: .inf
yes_word: yes
No_word: No
on_word: on
tilde: ~
empty:
quoted: '2026-01-02'
dq: "line\\tTab \\u00e9"
plainstr: hello world # comment
naive: 2026-12-21 10:00:00
micro: 2026-12-21T10:00:00.123456Z
neg_off: 2026-12-21T10:00:00-05:30
short_off: 2026-12-21t10:00:00+3
zero_frac: 2026-12-21T10:00:00.000Z
exp: 1.5e+3
sexneg: -1:30
frac_only: 3.
sq: 'it''s'
keyed: {a: 1, b: [x, y]}
empty_list: []
empty_map: {}
listy: [a, 1, 2.0, true, null]
blocky:
  - x
  - y: 1
    z: [2]
nested:
  inner: value
  deep:
    k: v
lit: |
  first
  second
fold: >-
  one
  two
sources: []
tags: [alpha, beta]
---

# Odd scalars

Plain body.
"""

LINKED = """---
type: insight
title: Linked
---

# Linked

See [[Odd scalars]].
"""


@pytest.fixture
def vault_root(tmp_path, monkeypatch, coordinator_url):  # noqa: F811
    """A store-mode vault under a real loopback coordinator, as `init_vault` makes one with the default capability."""
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
    monkeypatch.setattr("evermatter.records._capture_sweep_carrier", lambda *a, **kw: None)
    monkeypatch.setattr("evermatter.records._due_state_carrier", lambda *a, **kw: None)
    for name, value in _lease_environment(tmp_path, coordinator_url).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
    if capability.vault_store_migration_platform_refusal():
        monkeypatch.setattr(capability, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    # A supervised worker: its custody mark lives in the runtime directory's file, where the engine reads it.
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: tmp_path / "runtime")
    (tmp_path / "runtime").mkdir()
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_MCP_TOOL_SHAPE", raising=False)
    call_ledger.reset_chain_cache()
    with library_scope():
        root = tmp_path / "vault"
        assert init_vault(root)["store_mode"] is True and mode.store_mode_active(root)
        yield root
    stop_writer()
    writer_lease.reset_managers_for_tests()


async def python_read(client, args: dict) -> dict:
    result = await client.call_tool(*public_call("read_page", args), raise_on_error=False)
    return {key: value for key, value in result.structured_content.items() if key not in NORMALISED}


def engine_read(engine_client, root: Path, args: dict, **frame) -> read_engine_client.EngineReply:
    """The frame the door will send, computed with the worker's own functions."""
    store = connection.store_path(root)
    index = deferred_index.store_path(root)
    assert index.parent == store.parent, "the frame grants files under one root"
    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as reader:
        identity = views.store_identity(reader)
    files = {store.name: read_engine_client.file_identity(store)}
    if index.exists():
        files[index.name] = read_engine_client.file_identity(index)
    request = {
        "principal": read_engine_client.principal_frame(root, principal.effective_principal()),
        "budget_ms": 5000,
        "guard_reserve_ms": 100,
        "store": {
            "root": str(store.parent), "store_id": identity["store_id"], "instance_id": identity["instance_id"],
            "epoch": 1, "files": files,
        },
        "digests": {"connector_boundary": read_engine_client.boundary_digest(root)},
        "state": {"read": read_engine_client.read_frame_state(root)},
    }
    for name, change in frame.items():
        request[name] = change(request[name])
    return engine_client.request("read", args, **request)


def same_reply(oracle: dict, served: read_engine_client.EngineReply, shape: str) -> None:
    assert (served.status, served.reason) == ("served", None), (shape, oracle)
    assert list(served.reply) == list(oracle), (shape, "the fields come in Python's order")
    # Type-strict: 1, 1.0 and true serialise differently, so a coerced scalar fails here.
    assert json.dumps(served.reply, sort_keys=True) == json.dumps(oracle, sort_keys=True), shape


def underived(root: Path, rel: str) -> bool:
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
        return store.execute("SELECT 1 FROM store_derivation_queue WHERE path = ?", (rel,)).fetchone() is not None


def save(root: Path, rel: str, text: str) -> None:
    """Write a page's exact bytes through the store's own write path, outside the typed writer's checks."""
    store_media.on_store_thread(
        root, lambda: vault.batch_atomic_write([vault.PlannedWrite(path=root / rel, content=text)], vault_root=root)
    )


def test_the_engine_serves_the_owners_page_reads_exactly_as_python_does(vault_root, engine, monkeypatch):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path)
    engine_client.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            created = (await client.call_tool(*public_call("create_note", {
                "title": "Retry policy",
                "content": "# Retry policy\n\n## Observations\n\n- [operating constraint] Keep retries bounded #reliability\n",
                "type": "insight", "unlinked_reason": "standalone",
            }), raise_on_error=False)).structured_content
            path = created["path"]
            await asyncio.to_thread(save, vault_root, f"{INSIGHTS}/Odd scalars.md", ODD)
            await asyncio.to_thread(save, vault_root, f"{INSIGHTS}/Linked.md", LINKED)

            read = await python_read(client, {"page": path})
            assert "ref" in read and "cited_by" in read, read
            missing = "evermatter://memory/12345678-90ab-4def-9234-567890abcdef"
            claimed = {
                "path": {"page": path},
                "ref": {"page": read["ref"]},
                "short id": {"page": read["id"]},
                "page without an id, with odd scalars": {"page": f"{INSIGHTS}/Odd scalars.md"},
                "ref no page holds": {"page": missing},
                "part text, stated": {"page": path, "part": "text"},
            }
            for shape, args in claimed.items():
                oracle = await python_read(client, args)
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                same_reply(oracle, served, shape)

            served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert served.records == [
                {"path": path, "unit": read["ref"], "revision": served.records[0]["revision"], "fragment": ""}
            ]
            assert [intent["kind"] for intent in served.intents] == ["query_log", "heat"]
            assert served.revision is not None

            # A page saved a moment ago, before its derivation ran: both read its bytes as stored.
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                fresh = (await client.call_tool(*public_call("create_note", {
                    "title": "Fresh page", "content": "# Fresh page\n\n## Observations\n\n- [operating constraint] Just saved\n",
                    "type": "insight", "unlinked_reason": "standalone",
                }), raise_on_error=False)).structured_content
                fresh_read = await python_read(client, {"page": fresh["path"]})
                assert underived(vault_root, fresh["path"]), "the case reads a page its derivation has not reached"
                for shape in ("path", "ref", "id"):
                    args = {"page": fresh_read[shape]}
                    oracle = await python_read(client, args)
                    served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                    same_reply(oracle, served, f"fresh page by {shape}")

            refused = {
                "title": ({"page": "Retry policy"}, {}, "name_unresolved"),
                "path below the managed root": ({"page": path.removeprefix("Knowledge Base/")}, {}, "name_unresolved"),
                "path without its extension": ({"page": path.removesuffix(".md")}, {}, "name_unresolved"),
                "missing path": ({"page": f"{INSIGHTS}/No such page.md"}, {}, "name_unresolved"),
                "malformed ref": ({"page": "evermatter://memory/not-a-uuid"}, {}, "name_unresolved"),
                "continuation": ({"page": path, "more": "next"}, {}, "args_unported"),
                "history": ({"page": path, "part": "history"}, {}, "args_unported"),
                "units": ({"page": path, "part": "units"}, {}, "args_unported"),
                "brief": ({"page": path, "part": "brief"}, {}, "args_unported"),
                "options": ({"page": path, "options": {"links": True}}, {}, "args_unported"),
                "wikilink": ({"page": f"{INSIGHTS}/Linked.md"}, {}, "page_unported"),
                "not the owner": ({"page": path}, {"principal": lambda who: {**who, "is_owner": False}}, "not_owner"),
                "a ceiling": (
                    {"page": path},
                    {"principal": lambda who: {**who, "ceiling": {**who["ceiling"], "denied_scope_ids": ["s"]}}},
                    "connector_boundary",
                ),
                "REST": ({"page": path}, {"state": lambda state: {"read": {
                    **state["read"], "surface": {**state["read"]["surface"], "kind": "rest"}}}}, "surface"),
                "no held filesystem": ({"page": path}, {"state": lambda state: {"read": {
                    **state["read"], "vault": {**state["read"]["vault"], "held_fs": False}}}}, "held_fs"),
            }
            for shape, (args, frame, reason) in refused.items():
                reply = await asyncio.to_thread(engine_read, engine_client, vault_root, args, **frame)
                assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), shape

            # Deletion tombstones, like any governance folder that holds more than plain notes, may withhold a
            # page: the engine stays out.
            tombstones = policy.governance_root(vault_root) / lifecycle.TOMBSTONE_DIR
            tombstones.mkdir(parents=True)
            reply = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert (reply.status, reply.reason) == ("not_served", "governance")
            tombstones.rmdir()
            # So may an access file, whatever it says.
            rules = kbdir.managed_root(vault_root) / access.ACCESS_FILENAME
            rules.write_text("{}\n", encoding="utf-8")
            reply = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert (reply.status, reply.reason) == ("not_served", "governance")
            rules.unlink()
            served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert served.served, "with both gone the engine serves again"

            # A worker that saw pending custody marks it, and an empty generation 0 then means custody was lost:
            # the engine reads the mark inside its window and stays out until a new service forgets it.
            session_emission.shared(vault_root).note_custody()
            reply = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert (reply.status, reply.reason) == ("not_served", "derivation_behind")
            unshared = await asyncio.to_thread(
                engine_read, engine_client, vault_root, {"page": path},
                state=lambda state: {"read": {**state["read"], "store": {**state["read"]["store"], "custody_mark": None}}},
            )
            assert (unshared.status, unshared.reason) == ("not_served", "derivation_behind"), "no shared mark: unknown"
            runtime_state.clear_emission(runtime_state.worker_directory())
            served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert served.served, "a new service forgets the mark"

    asyncio.run(scenario())


def test_every_reserved_name_pattern_needs_a_dot_which_no_name_the_engine_serves_has():
    """The engine reads reserved names from the frame's exact names and trees; it cannot run the patterns.

    Each pattern matches only names with a dot outside the page's `.md` extension, which the engine's path
    rule refuses, so a pattern added without one must also reach the engine.
    """
    for descriptor in reserved_paths.internal_state_registry():
        patterns = (*descriptor.patterns, *descriptor.tree_patterns, *descriptor.leaf_patterns,
                    *descriptor.component_tree_patterns)
        for pattern in patterns:
            assert r"\." in pattern.pattern, (descriptor.id, pattern.pattern)
