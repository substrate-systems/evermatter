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
import random
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from _public_call import public_call
from fastmcp import Client
from test_collection_store_migration import OPERATOR, stop_writer
from test_managed_collections_migration import OPERATOR_SECRET, coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_vault_store_default_migration import _lease_environment

from evermatter import (
    access,
    call_ledger,
    capabilities,
    commands,
    deferred_index,
    find,
    kbdir,
    operation_entries,
    page_ids,
    procedure_approval,
    public_surface,
    read_door_page_parts,
    read_engine_client,
    read_engine_unit_state,
    read_gate,
    reserved_paths,
    runtime_state,
    session_emission,
    source_corrections,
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

#: The option of a read that returns a page's frontmatter alone.
HEADER = {"options": {"frontmatter_only": True}}
#: The page with what links to it and what it links.
WITH_LINKS = {"options": {"links": True}}

#: The surface that the server in this process answers on, with the tools that it lists: a refusal names some of them.
SURFACE = capabilities.ActiveSurfaceDescriptor(
    surface="mcp", profile="product", tier2_enabled=False, tool_shape=operation_entries.DEFAULT_TOOL_SHAPE,
    product_commands=public_surface.public_surface().listed_names(commands.product_commands_for("mcp")),
)

#: Frontmatter that PyYAML types in every way the engine's parser must match: dates and times, base and
#: sexagesimal integers, floats, booleans, nulls, quoting, flow and block collections, block scalars and wrapped
#: scalars.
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
wrapped: a value that
  goes on

  after a blank line
wrapped_dq: "a value \\
  \\ that goes
  on"
wrapped_list:
- an item that
  goes on
sources: []
tags: [alpha, beta]
---

# Odd scalars

Plain body.
"""

#: What an agent on the public tool shape sees differs from these bytes: the title in place of the path.
LINKS = f"""
See [[{INSIGHTS}/Odd scalars]] and [[Odd scalars.md#Odd scalars|the scalars]], not `[[Odd scalars.md]]` or [[no such page]].
<!-- [[Odd scalars.md]] -->
"""


@contextmanager
def store_vault(base, monkeypatch, coordinator_url):  # noqa: F811
    """A store-mode vault in `base` under a real loopback coordinator, as `init_vault` makes one with the default
    capability, or the one that `base` has."""
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(base / "state"))
    monkeypatch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
    monkeypatch.setattr("evermatter.records._capture_sweep_carrier", lambda *a, **kw: None)
    monkeypatch.setattr("evermatter.records._due_state_carrier", lambda *a, **kw: None)
    for name, value in _lease_environment(base, coordinator_url).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
    if capability.vault_store_migration_platform_refusal():
        monkeypatch.setattr(capability, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    # A supervised worker: its custody mark lives in the runtime directory's file, where the engine reads it.
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: base / "runtime")
    (base / "runtime").mkdir(exist_ok=True)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(base / "ledger"))
    monkeypatch.delenv("EVERMATTER_MCP_TOOL_SHAPE", raising=False)
    call_ledger.reset_chain_cache()
    with library_scope():
        root = base / "vault"
        assert root.exists() or init_vault(root)["store_mode"] is True
        assert mode.store_mode_active(root)
        yield root
    stop_writer()
    writer_lease.reset_managers_for_tests()


@pytest.fixture
def vault_root(tmp_path, monkeypatch, coordinator_url):  # noqa: F811
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield root


async def call(client, tool: str, args: dict) -> dict:
    """The reply of one tool. A save that is refused only for now is sent again after the wait that its `retry` names."""
    for _attempt in range(30):
        reply = (await client.call_tool(*public_call(tool, args), raise_on_error=False)).structured_content
        error = reply.get("error") or {}
        wait = (error.get("retry") or {}).get("after_s")
        # The service does not know the title of a new collection until it has set the collection up.
        if wait is None and error.get("code") != "INVALID_COLLECTION_PATH":
            break
        await asyncio.sleep(wait or 1)
    assert not reply.get("error"), json.dumps(reply)[:1500]
    return reply


async def python_read(client, args: dict, *, current: Path | None = None) -> dict:
    """Python's reply. With `current`, the vault whose links resolve first: Python shows a link by its title only
    while a background pass has the pages of the newest save, and the engine always does."""
    for _attempt in range(20):
        if current is not None:
            await asyncio.to_thread(find._get_query_resolver, current)  # noqa: SLF001
        reply = (await client.call_tool(*public_call("read_page", args), raise_on_error=False)).structured_content
        # A commit of the service's own between the two calls makes the names old again, and the reply says so.
        if current is None or "pictures_unchecked" not in reply:
            break
    return {key: value for key, value in reply.items() if key not in NORMALISED}


def owner_frame(root: Path, args: dict | None = None) -> dict:
    """The frame the door will send for the owner, computed with the worker's own functions. ``args`` are a page read's."""
    store = connection.store_path(root)
    index = deferred_index.store_path(root)
    assert index.parent == store.parent, "the frame grants files under one root"
    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as reader:
        identity = views.store_identity(reader)
    files = {store.name: read_engine_client.file_identity(store)}
    if index.exists():
        files[index.name] = read_engine_client.file_identity(index)
    with capabilities.active_surface(SURFACE):
        state = {"read": read_engine_client.read_frame_state(
            root, units=args is not None and read_engine_unit_state.wanted(args), args=args)}
    return {
        "principal": read_engine_client.principal_frame(root, principal.effective_principal()),
        "budget_ms": PATIENT["hard_bound_ms"],
        "guard_reserve_ms": 100,
        "store": {
            "root": str(store.parent), "store_id": identity["store_id"], "instance_id": identity["instance_id"],
            "gate": read_gate.frame_paths(root, runtime_state.worker_directory()), "files": files,
        },
        "digests": {"connector_boundary": read_engine_client.boundary_digest(root)},
        "state": state,
    }


def engine_read(engine_client, root: Path, args: dict, op: str = "read", **frame) -> read_engine_client.EngineReply:
    request = owner_frame(root, args if op == "read" else None)
    request["state"].update(read_door_page_parts.frame(root, args))
    for name, change in frame.items():
        request[name] = change(request[name])
    return engine_client.request(op, args, **request)


def same_reply(oracle: dict, served: read_engine_client.EngineReply, shape: str) -> None:
    assert (served.status, served.reason) == ("served", None), (shape, oracle)
    assert list(served.reply) == list(oracle), (shape, "the fields come in Python's order")
    # Type-strict: 1, 1.0 and true serialise differently, so a coerced scalar fails here.
    assert json.dumps(served.reply, sort_keys=True) == json.dumps(oracle, sort_keys=True), shape


def stored(root: Path, rel: str) -> str:
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
        return store.execute("SELECT body FROM store_pages WHERE path = ?", (rel,)).fetchone()[0].decode()


def underived(root: Path, rel: str) -> bool:
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
        return store.execute("SELECT 1 FROM store_derivation_queue WHERE path = ?", (rel,)).fetchone() is not None


def queued(root: Path, rel: str) -> bool:
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
        return store.execute("SELECT 1 FROM store_projection_queue WHERE path = ?", (rel,)).fetchone() is not None


async def landed(root: Path, rel: str) -> None:
    """Wait for the file of a page that was just saved, which moves the page's `mtime`."""
    async with asyncio.timeout(120):
        while await asyncio.to_thread(queued, root, rel):
            await asyncio.sleep(0.05)


async def derived(root: Path, rel: str) -> None:
    """Wait for the rows and the file of a page that was just saved."""
    async with asyncio.timeout(120):
        while await asyncio.to_thread(underived, root, rel):
            await asyncio.sleep(0.05)
    await landed(root, rel)


async def gone(root: Path, rel: str) -> None:
    """Wait until no file is left where a page was. A move and a deletion queue the page's new place alone."""
    async with asyncio.timeout(120):
        while await asyncio.to_thread((root / rel).exists):
            await asyncio.sleep(0.05)


def save(root: Path, rel: str, text: str) -> None:
    """Write a page's exact bytes through the store's own write path, outside the typed writer's checks."""
    store_media.on_store_thread(
        root, lambda: vault.batch_atomic_write([vault.PlannedWrite(path=root / rel, content=text)], vault_root=root)
    )


def test_the_engine_serves_the_owners_page_reads_exactly_as_python_does(vault_root, engine, monkeypatch):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            created = await call(client, "create_note", {
                "title": "Retry policy",
                "content": "# Retry policy\n\n## Observations\n\n- [operating constraint] Keep retries bounded #reliability\n",
                "type": "insight", "unlinked_reason": "standalone",
            })
            assert "path" in created, created
            path = created["path"]
            # A file outside the store whose header the engine cannot read: it stops no link that it cannot answer.
            unread = "---\nkinds: [a,\n  b]\n---\n\nWrite \\x41 for A.\n"
            (vault_root / "Tide table.md").write_text(unread, encoding="utf-8")
            # A skill takes its title from its name, so one kept in a hidden folder is not the page that a link does not find.
            skill = vault_root / "Knowledge Base" / "Guides" / ".kept" / "tides" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("---\nname: tide-logs\ndescription: Read the tides.\n---\n\n# No such page\n", encoding="utf-8")
            odd = f"{INSIGHTS}/Odd scalars.md"
            await asyncio.to_thread(save, vault_root, odd, ODD + LINKS)
            await asyncio.to_thread(save, vault_root, path, await asyncio.to_thread(stored, vault_root, path) + LINKS)
            marked = f"{INSIGHTS}/L'été — harbour, quay (old) & b; c + d.md"
            await asyncio.to_thread(save, vault_root, marked, "---\ntype: insight\n---\n\nSee [[Odd scalars]].\n")
            bare = f"{INSIGHTS}/bare-page.md"
            await asyncio.to_thread(save, vault_root, bare, "# A page with no header\n\nSee [[Odd scalars]].\n")
            for rel in (path, odd, marked, bare):
                await derived(vault_root, rel)

            read = await python_read(client, {"page": path}, current=vault_root)
            assert "ref" in read and "cited_by" in read, read
            assert "See [[Odd scalars]] and [[Odd scalars#Odd scalars|the scalars]], not `[[Odd scalars.md]]`" in read["body"]
            missing = "evermatter://memory/12345678-90ab-4def-9234-567890abcdef"
            claimed = {
                "path": {"page": path},
                "ref": {"page": read["ref"]},
                "short id": {"page": read["id"]},
                "page without an id, with odd scalars": {"page": odd},
                "short id of a page without an id": {"page": page_ids.page_id(None, odd, "0" * 64)},
                "ref no page holds": {"page": missing},
                "part text, stated": {"page": path, "part": "text"},
                "title": {"page": "Retry policy"},
                "path below the managed root": {"page": path.removeprefix("Knowledge Base/")},
                "path without its extension": {"page": path.removesuffix(".md")},
                "frontmatter": {"page": path, **HEADER},
                "frontmatter by title": {"page": "Retry policy", **HEADER},
                "frontmatter of a page without an id": {"page": odd, **HEADER},
                "frontmatter of a ref no page holds": {"page": missing, **HEADER},
                "path with the marks of a title": {"page": marked},
                "file name with the marks of a title": {"page": marked.rpartition("/")[2].removesuffix(".md")},
                "frontmatter of a path with marks": {"page": marked, **HEADER},
                "page with no header": {"page": bare},
                "frontmatter of a page with no header": {"page": bare, **HEADER},
                "no option": {"page": path, "options": {}},
                "the option, off": {"page": path, "options": {"frontmatter_only": False}},
            }
            for shape, args in claimed.items():
                oracle = await python_read(client, args, current=vault_root)
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                same_reply(oracle, served, shape)

            served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            # The door asks for the release of each page that decided the reply: the one read, and the one linked.
            assert [(record["path"], record["unit"]) for record in served.records] == [(path, read["ref"]), (odd, odd)]
            assert [intent["kind"] for intent in served.intents] == ["query_log", "heat"]
            assert served.revision is not None
            served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path, **HEADER})
            assert [(record["path"], record["unit"]) for record in served.records] == [(path, read["ref"])]
            assert [intent.get("frontmatter_only") for intent in served.intents] == [True, None]

            # An approval decides the one page that it names, from the next read on.
            steps = {name: f"{INSIGHTS}/{name}.md" for name in ("Release steps", "Rollback steps")}
            for number, (name, rel) in enumerate(steps.items()):
                page_id = f"00000000-0000-4000-8000-0000000000b{number}"
                text = (f"---\ntype: insight\nstatus: active\nexomem_id: {page_id}\n---\n\n# {name}\n\n"
                        "- [technique] Start from a clean checkout ^start\n")
                await asyncio.to_thread(save, vault_root, rel, text)
                await derived(vault_root, rel)
                before = await python_read(client, {"page": rel})
                assert "approval" not in before, before
                same_reply(before, await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": rel}), name)
                facts = procedure_approval.page_facts(vault_root, rel, text.encode())
                with reserved_paths._owner_authority_scope("approve_procedure"):  # noqa: SLF001 - dispatcher scope
                    procedure_approval.approve(
                        vault_root, before["ref"], facts, expected_version=facts.version, principal="owner", client="test")
                assert (await python_read(client, {"page": rel}))["approval"] == "approved"
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": rel})
                assert (served.status, served.reason) == ("not_served", "approval"), name
                same_reply(await python_read(client, {"page": rel, **HEADER}),
                           await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": rel, **HEADER}), name)
            same_reply(await python_read(client, {"page": path}, current=vault_root),
                       await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path}), "beside approvals")

            # A page saved a moment ago, before its derivation ran: both read its bytes as stored.
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                fresh = f"{INSIGHTS}/Fresh page.md"
                await asyncio.to_thread(save, vault_root, fresh, (
                    "---\ntype: insight\nexomem_id: 7b1d2f3a-5c6e-4d8f-9a0b-1c2d3e4f5a6b\n---\n\n# Fresh page\n\nJust saved.\n"))
                await landed(vault_root, fresh)
                fresh_read = await python_read(client, {"page": fresh})
                assert underived(vault_root, fresh), "the case reads a page its derivation has not reached"
                for shape in ("path", "ref", "id"):
                    for extra in ({}, HEADER):
                        args = {"page": fresh_read[shape], **extra}
                        oracle = await python_read(client, args)
                        served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                        same_reply(oracle, served, f"fresh page by {shape} {extra}")

            living = "Knowledge Base/Entities/People/Rin Fallow.md"
            await asyncio.to_thread(save, vault_root, living, (
                "---\ntype: entity\nentity_type: person\nexomem_id: 3c9e5a71-2b4d-4f60-8a1c-6d7e8f901234\ntitle: Rin Fallow\n"
                "status: active\nbirth_date: 2011~\n---\n\n# Rin Fallow\n\nA fictional person.\n"))
            await derived(vault_root, living)
            for extra in ({}, HEADER):
                assert (await python_read(client, {"page": living, **extra}))["age"].startswith("about ")

            # A text kept on request is Python's to release: only the owner's whole read shows it.
            kept = "Knowledge Base/Sources/Notes/Harbour locker.md"
            await asyncio.to_thread(save, vault_root, kept, (
                "---\ntype: source\nsource_type: note\nexomem_id: 5d1f0c7e-3a5b-4c6d-8e7f-9a0b1c2d3e4f\ntitle: Harbour locker\n"
                "kept_on_request: true\n---\n\nThe door word is tern-42.\n"))
            await derived(vault_root, kept)
            assert "tern-42" in (await python_read(client, {"page": kept}))["body"]

            refused = {
                "a text kept on request": ({"page": kept}, {}, "page_unported"),
                "a text kept on request in a header read": ({"page": kept, **HEADER}, {}, "page_unported"),
                "life dates": ({"page": living}, {}, "page_unported"),
                "life dates in a header read": ({"page": living, **HEADER}, {}, "page_unported"),
                "malformed ref": ({"page": "evermatter://memory/not-a-uuid"}, {}, "name_unresolved"),
                "continuation": ({"page": path, "more": "5b5d"}, {}, "args_unported_more"),
                "history continuation": ({"page": path, "part": "history", "more": "next"}, {}, "history_unported"),
                "history beside links": ({"page": path, "part": "history", **WITH_LINKS}, {}, "history_unported"),
                "units without their vocabulary": ({"page": path, "part": "units"}, {"state": lambda state: {"read": {
                    **state["read"], "units": None}}}, "registry_skew"),
                "brief": ({"page": path, "part": "brief"}, {}, "args_unported_brief"),
                "links beside the frontmatter": (
                    {"page": path, "options": {"frontmatter_only": True, "links": True}}, {}, "args_unported_links"),
                "links that are no yes or no": ({"page": path, "options": {"links": "yes"}}, {}, "args_unported_links"),
                "options": ({"page": path, "options": {"include_raw": True, "offset": 0}}, {}, "args_unported_options"),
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
            # So may an access file that hides a folder, and one that cannot be used owes the owner a warning. One that
            # only keeps folders from writes decides no read.
            rules = kbdir.managed_root(vault_root) / access.ACCESS_FILENAME
            for text, reason in (("excluded: [Archive]", "governance"), ("readonly: [Notes]", None), (": [", "governance")):
                rules.write_text(f"{text}\n", encoding="utf-8")
                oracle = await python_read(client, {"page": path}, current=vault_root)
                reply = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
                assert reply.reason == reason, text
                if reason is None:
                    same_reply(oracle, reply, text)
            rules.unlink()
            served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert served.served, "with both gone the engine serves again"

            # A worker that saw pending custody marks it, and an empty generation 0 then means custody was lost:
            # the engine reads the mark inside its window and stays out until a new service forgets it.
            session_emission.shared(vault_root).note_custody()
            reply = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert (reply.status, reply.reason) == ("not_served", "custody_unknown")
            unshared = await asyncio.to_thread(
                engine_read, engine_client, vault_root, {"page": path},
                state=lambda state: {"read": {**state["read"], "store": {**state["read"]["store"], "custody_mark": None}}},
            )
            assert (unshared.status, unshared.reason) == ("not_served", "custody_unknown"), "no shared mark: unknown"
            runtime_state.clear_emission(runtime_state.worker_directory())
            served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert served.served, "a new service forgets the mark"

    asyncio.run(scenario())


def test_a_page_that_moved_or_was_deleted_is_read_where_it_is_now(vault_root, engine):  # noqa: F811
    """An engine that keeps what it read before would show a page that is gone, or name it as one that links another, or show
    its links by a name that no page has."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    moved, chart, index = (f"{INSIGHTS}/{name}.md" for name in ("Quay berth plan", "Old tide chart", "Harbour index"))
    now = f"{INSIGHTS}/South berth plan.md"
    texts = {
        rel: f"---\ntype: insight\ntitle: {title}\nexomem_id: {at:08x}-0000-4000-8000-0000000000e0\n---\n\n{body}\n"
        for at, (rel, title, body) in enumerate((
            (moved, "Berth plan of the quay", "Three berths."), (chart, "Tide chart of old", f"High water at four, as [[{index}]] says."),
            (index, "Index of the harbour", f"See [[{moved}]], [[Quay berth plan]], [[{chart}]] and [[Tide chart of old]].")), 1)
    }

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def compared(names: dict[str, str]) -> dict:
                """Each name read by both, whole, its frontmatter alone and with its links: what the engine said to it."""
                said = {}
                for shape, name in names.items():
                    for extra in ({}, HEADER, WITH_LINKS):
                        oracle = await python_read(client, {"page": name, **extra}, current=vault_root)
                        served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": name, **extra})
                        if served.status == "served":
                            same_reply(oracle, served, f"{shape} {extra}")
                        else:
                            assert served.reply is None, shape
                        said.setdefault(shape, []).append(served.reason or served.reply.get("path") or "served")
                return said

            async def linking() -> list[str]:
                """The pages that link the index, as Python names them."""
                reply = await python_read(client, {"page": index, **WITH_LINKS}, current=vault_root)
                return [link["path"] for link in reply["links"]["inbound"]]

            async def changed(operation: str, *paths: str, **leaf) -> None:
                await call(client, "manage_memory_file", {"operation": operation, **leaf})
                # At once, before its rows are derived: the old place is empty.
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": paths[0]})
                assert served.reason in ("derivation_behind", "name_unresolved") or list(served.reply) == ["error"], operation
                for rel in paths:
                    await derived(vault_root, rel)
                await gone(vault_root, paths[0])

            for rel, text in texts.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in texts:
                await derived(vault_root, rel)
            names = {}
            for rel, title in ((moved, "Berth plan of the quay"), (chart, "Tide chart of old")):
                reply = await python_read(client, {"page": rel})
                names[rel] = {"path": rel, "ref": reply["ref"], "id": reply["id"], "title": title}
                assert set(map(tuple, (await compared(names[rel])).values())) == {(rel, "served", rel)}
            before = (await python_read(client, {"page": index}, current=vault_root))["body"]
            assert await compared({"index": index}) == {"index": [index, "served", index]}
            assert await linking() == [chart]

            await changed("move", moved, now, index, old_path=moved, new_path=now)
            after_move = await compared({**names[moved], "new path": now, "new name": "South berth plan", "index": index})
            await changed("delete", chart, index, path=chart, confirm=True, force_orphan=True)
            after_deletion = await compared({**names[chart], "index": index})
            known = ("ref", "id", "title", "new path", "new name")
            assert (after_move, after_deletion) == ({
                "path": ["name_unresolved"] * 3, **{shape: [now, "served", now] for shape in known}, "index": [index, "served", index],
            }, {
                "path": ["served"] * 3, "ref": ["served"] * 3, "id": ["name_unresolved"] * 3,
                "title": ["served"] * 3, "index": [index, "served", index],
            })
            assert (await python_read(client, {"page": index}, current=vault_root))["body"] != before
            assert await linking() == [], "a deleted page links nothing"

    asyncio.run(scenario())


def test_no_reserved_name_pattern_matches_a_page_that_the_engine_serves():
    """The engine reads reserved names from the frame's exact names and trees; it cannot run the patterns.

    Each folder that it serves has no dot in its name, and each page starts with a letter or digit and ends in `.md`.
    So each pattern must need a dot at the start of a name, or a file with another ending, or it must also reach the
    engine.
    """
    for descriptor in reserved_paths.internal_state_registry():
        patterns = (*descriptor.patterns, *descriptor.tree_patterns, *descriptor.leaf_patterns,
                    *descriptor.component_tree_patterns)
        for pattern in patterns:
            source = pattern.pattern.removeprefix("^").removesuffix("$")
            assert source.startswith(r"\.") or re.search(r"\\\.[^/]*[a-ce-z0-9]$", source), (descriptor.id, pattern.pattern)


def correction_fixture(root, serial, *, length=2, fault=None, historical_hash=False, folder="Knowledge Base/Sources"):
    """Write the same immutable receipt format as a Source save, including its legacy reference spelling."""
    def reference(ordinal):
        return f"evermatter://memory/{UUID(int=0xc034 + serial * 16 + ordinal, version=4)}"

    def path(ordinal):
        return f"{folder}/Fenmere {serial} {ordinal}.md"

    receipts = source_corrections.receipt_root(root)
    receipts.mkdir(parents=True, exist_ok=True)
    predecessor = ""
    for ordinal in range(length):
        current = reference(ordinal)
        text = (
            f"---\ntype: source\nsource_type: session\nexomem_id: {current.rsplit('/', 1)[1]}\n"
            f"title: Fenmere {serial} {ordinal}\ncaptured: 2026-01-02\n{predecessor}"
            f"---\n\n# Fenmere {serial} {ordinal}\n\nSurvey marker {ordinal}.\n"
        )
        save(root, path(ordinal), text)
        if ordinal + 1 == length:
            continue
        receipt = {
            "version": True if fault == "version" else 1,
            "old_ref": current,
            "new_ref": reference(ordinal + 1).replace("evermatter:", "exomem:"),
            "new_path": path(ordinal + 1),
            # A correction guards the bytes at capture; later back-references may change the historical page.
            "expected_hash": "0" * 64 if historical_hash else vault.content_hash(text),
            "reason": "The marker moved.",
            "timestamp": "2026-01-02T03:04:05+00:00",
        }
        if fault == "timestamp":
            receipt["timestamp"] = "2026-01-02T26:04:05Z"
        if fault == "cycle":
            receipt.update(new_path=path(ordinal), new_ref=current)
        slot = receipts / (current.rsplit("/", 1)[1] + ".json")
        if fault == "moved":
            receipt["new_path"] = f"{folder}/Fenmere former address.md"
        slot.write_text("{" if fault == "unreadable" else json.dumps(receipt), encoding="utf-8")
        predecessor = "" if fault == "predecessor" else f"supersedes: {current}\n"
    return [(path(i), reference(i)) for i in range(length)]


def test_correction_chains_match_python_or_refuse_the_whole_read(vault_root, engine):  # noqa: F811
    seed = 0xFE21
    print(f"source correction seed {seed}")
    rng = random.Random(seed)
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            cases = []
            for serial, (length, fault) in enumerate((
                (1, None), (2, None), (3, None), (4, None),
                (2, "version"), (2, "predecessor"), (2, "timestamp"), (2, "cycle"),
                (2, "unreadable"), (2, "moved"),
            )):
                chain = await asyncio.to_thread(
                    correction_fixture, vault_root, serial, length=length, fault=fault, historical_hash=serial == 3,
                )
                for path, _ in chain:
                    await derived(vault_root, path)
                cases.append((chain, fault))

            for draw in range(240):
                # Each branch is visited even if the seed changes.
                chain, fault = cases[draw % len(cases)]
                asked = rng.randrange(2)
                options = rng.choice(({}, HEADER, WITH_LINKS, {"options": {"include_raw": True}}, {"options": {"offset": 0}}))
                args = {"page": chain[0][asked], **options}
                oracle = await python_read(client, args)
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                if fault is None and len(chain) > 1 and options.get("options", {}).get("include_raw"):
                    assert (served.status, served.reason) == ("not_served", "replaced"), (draw, served)
                elif fault:
                    if fault == "moved":
                        assert oracle["source_resolution"]["selected_path"] == chain[-1][0]
                    else:
                        assert "error" in oracle, (fault, oracle)
                    assert (served.status, served.reason) == ("not_served", "replaced"), (fault, served)
                else:
                    same_reply(oracle, served, (seed, draw, args))
                    assert json.dumps(served.reply) == json.dumps(oracle)
                    assert [record["path"] for record in served.records] == [chain[-1][0], *[p for p, _ in chain[:-1]]]
                    assert [intent["path"] for intent in served.intents if intent["kind"] == "correction_check"] == [
                        path for path, _ in chain[:-1]
                    ]
                    assert [intent["read_path"] for intent in served.intents if intent["kind"] == "query_log"] == (
                        [chain[0][0], chain[-1][0]] if len(chain) > 1 else [chain[0][0]]
                    )

    asyncio.run(scenario())


def test_page_history_drawn_against_python(vault_root, engine):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    seed = 752019
    print(f"history seed={seed}, 240 requests")
    drawn = random.Random(seed)

    async def scenario():
        paths = [f"{INSIGHTS}/Nacre dial {index}.md" for index in range(8)]
        async with Client(server_module.build_server(require_auth=False)) as client:
            for index, path in enumerate(paths):
                identity = f"exomem_id: 00000000-0000-4000-8000-{index:012d}\n" if index % 2 == 0 else ""
                kind = {0: "evidence", 1: "source"}.get(index, "insight")  # a kept page with an id, and one without
                await asyncio.to_thread(save, vault_root, path,
                                        f"---\ntype: {kind}\n{identity}---\n\n# Nacre dial {index}\n\nDampened.\n")
                await derived(vault_root, path)
            log = "Knowledge Base/log.md"
            for batch in range(3):
                entries = []
                for index in range(24):
                    target = drawn.randrange(7)
                    stamp = drawn.choice(["2026-03-04", "2026-03-04T11:12:13Z", "２０２６-０３-０４", "2026-3-4"])
                    operation = drawn.choice(["edit", "save", "bad op"])
                    title = paths[target].removeprefix("Knowledge Base/").removesuffix(".md")
                    if operation == "bad op" or stamp == "2026-3-4":
                        title = "Loose dial"
                    entries.append(f"## [{stamp}] {operation} | {title}  \n\nRebalanced dial {index}.\n")
                save(vault_root, log, ("\r\n" if batch % 2 else "\n").join("".join(entries).split("\n")))
                await derived(vault_root, log)
                for _ in range(80):
                    path = drawn.choice(paths)
                    args = {"page": path, "part": "history"}
                    oracle = await python_read(client, args)
                    reply = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                    same_reply(oracle, reply, str(args))
                    for key in ("history", "revision_history"):
                        assert json.dumps(reply.reply.get(key)) == json.dumps(oracle.get(key))
                    assert [record["path"] for record in reply.records] == [path, *([log] if oracle["history"] else [])]
                    logged = [intent for intent in reply.intents if intent["kind"] == "query_log"]
                    assert [intent["include_history"] for intent in logged] == [True, False], "Python reads the page twice"
                    assert [intent["kind"] for intent in reply.intents] == ["query_log", "heat"] * 2

    asyncio.run(scenario())


def test_page_history_hands_back_withheld_deleted_and_retained_pages(vault_root, engine):  # noqa: F811
    from evermatter import commands, compiled_history

    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    path = f"{INSIGHTS}/Vitreous gauge.md"
    args = {"page": path, "part": "history"}
    log = "Knowledge Base/log.md"
    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            save(vault_root, path, "---\ntype: insight\nexomem_id: 00000000-0000-4000-8000-000000000022\n---\n\nOnce held.\n")
            save(vault_root, log, "## [2026-03-04] edit | Notes/Insights/Vitreous gauge\n\nRebalanced.\n")
            await derived(vault_root, path)
            await derived(vault_root, log)
            oracle = await python_read(client, args)
            same_reply(oracle, await asyncio.to_thread(engine_read, engine_client, vault_root, args), path)
            assert oracle["history"][0]["summary"] == "Rebalanced."
            assert oracle["revision_history"]["revisions"] == []

            def refused(reason):
                reply = engine_read(engine_client, vault_root, args)
                assert (reply.status, reply.reason, reply.reply, reply.records) == ("not_served", reason, None, [])

            rules = kbdir.managed_root(vault_root) / access.ACCESS_FILENAME
            rules.write_text("excluded: [Notes]\n", encoding="utf-8")
            try:
                refused("governance")
                assert "error" in await python_read(client, args)
            finally:
                rules.unlink()

            history = compiled_history.history_dir(oracle["ref"]) + "/20260304T000000000000Z-000000000000.json"
            save(vault_root, history, "{}\n")
            refused("history_unported")

            with principal.request_scope(principal.owner_principal(surface="mcp")):
                await asyncio.to_thread(
                    store_media.on_store_thread, vault_root,
                    lambda: commands.op_delete(vault_root, path=path, confirm=True, allow_curated=True),
                )
            refused("name_unresolved")
            assert "error" in await python_read(client, args)

    asyncio.run(scenario())
