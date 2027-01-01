"""Compare the recall of the built read engine with Python's, at one store revision.

Python is the oracle, as in ``test_read_page_parity``.

``PYTHONPATH=tests pytest -p conftest native/test_recall_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import datetime as dt
import functools
import inspect
import json
import logging
import os
import random
import shutil
import sqlite3
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager
from difflib import unified_diff
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

import test_vector_search_parity  # noqa: E402
from _public_call import public_call  # noqa: E402
from test_managed_collections_migration import loopback_coordinator  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    call,
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
    vault_root,  # noqa: F401
)
from test_search_parity import BENCHMARK, proven, serving, settled  # noqa: E402
from test_vector_search_parity import embedded, install_encoder  # noqa: E402
from test_working_set_carry import _ORDINARY_NOTES, seed_ordinary_notes  # noqa: E402
from test_working_set_index import _seed_structure  # noqa: E402

from benchmarks.read_conformance import cases, fixtures  # noqa: E402
from evermatter import (  # noqa: E402
    capabilities,
    cli_ops,
    commands,
    context_catalogue,
    context_task,
    context_views,
    deferred_index,
    due_state,
    embeddings,
    episode_nudge,
    find,
    hook_cadence_carrier,
    ranking_config,
    read_door_recall,
    read_door_search,
    read_door_state,
    read_engine_client,
    read_engine_recall_day,
    read_engine_recall_state,
    read_engine_search_state,
    readiness,
    recall_migration,
    recall_summary,
    records_rows,
    reply_judge,
    row_name_index,
    row_names,
    semantic_contract,
    source_corrections,
    state_migration,
    state_paths,
    vault,
    working_set,
    working_set_index,
    working_set_runtime,
    writer_lease,
)
from evermatter.collection_store import capability, connection, runtime  # noqa: E402
from evermatter.governance.principal import (  # noqa: E402
    effective_principal,
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import importer  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402
from evermatter.vault_store import read as store_read  # noqa: E402

pytestmark = pytest.mark.timeout(550)

NOTES = "Knowledge Base/Notes/Insights"
#: Pages that no anchor stands for, which a turn reaches by a title, by rare words, and by a link.
LOOSE = {
    f"{NOTES}/cargo-sled-winter-hazards.md":
        "---\ntype: insight\nstatus: active\nupdated: 2026-09-05\ntopics: [ops]\nsummary: What ice does to runners.\n"
        "---\n\n# Cargo Sled winter hazards\n\n## Summary\n\nIce on the runners. See [[Cargo Sled]].\n",
    f"{NOTES}/quillon-window.md":
        "---\ntype: insight\nstatus: active\nupdated: 2026-09-06\n---\n\n# Quillon Vantry window\n\n## Summary\n\n"
        "The quillon vantry opens at dusk and the vantry shutters stay down.\n",
    f"{NOTES}/old-window.md":
        "---\ntype: insight\nstatus: superseded\nupdated: 2025-01-06\n---\n\n# Old window rule\n\n## Summary\n\n"
        "The brass hinge rule was dropped.\n",
}
#: A page that shares one word of two with a page of `LOOSE`, and that has another name.
SHUTTERS = {
    f"{NOTES}/shutter-paint.md":
        "---\ntype: insight\nstatus: active\nupdated: 2026-09-07\naliases: [Lamp oil order]\n---\n\n# Shutter paint\n\n"
        "## Summary\n\nThe vantry shutters want green paint.\n",
}
TURNS = (
    "What are the Cargo Sled constraints?",
    "What is a good way to spend a quiet afternoon?",
    "Tell me about the Cargo Sled winter hazards.",
    "Does Marit Solheim's freight coordinator ledger for the northern corridor depot track the cargo sled stock"
    " and the winter schedule owner?",
    "when does the quillon vantry open",
    "marit",
    "depot ledger and cargo sled",
    "brass hinge",
    "ordinary note 00007",
    "northern-corridor status",
    "Thanks!",
    "k",
    "Tell me about the Quillon Vantry window.",
    "The Cargo Sled constraints, and when does the quillon vantry open?",
    "what do the winter hazards do",
    # A property of someone is no page's subject because the page says the same words. Its name or its alias, or words
    # outside that clause, still lead to a page, and what stands on either side of the clause is not one phrase.
    "does Marit's quillon vantry open at dusk",
    "does Marit's Quillon Vantry window close",
    "is Marit's lamp oil order late",
    "vantry shutters, and Marit's quillon vantry",
    "Marit's cargo sled, and when does the quillon vantry open",
)
#: A page that a phrase names alone carries these turns, and the engine refuses them. The first page links an anchor that
#: it names, which Python lists when it serves the unit that says so. The second turn asks after an owner's thing.
CARRIED = ("what do the winter hazards do", "does Marit's quillon vantry open at dusk")


def compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def places(value: object, text: str, at: str = "") -> list[str]:
    """Where a reply holds this text, each place by its keys."""
    if isinstance(value, dict | list | tuple):
        cells = value.items() if isinstance(value, dict) else enumerate(value)
        return [place for key, cell in cells for place in places(cell, text, f"{at}.{key}")]
    return [at] if text in str(value) else []


@functools.cache
def prepared(base: Path) -> Path:
    """A vault at rest with the fixture's pages. Every case starts from a copy, since deriving them takes longer than
    the rest of a case."""
    base.mkdir()
    staging = base / "pages"
    _seed_structure(staging)
    seed_ordinary_notes(staging)
    pages = {
        file.relative_to(staging).as_posix(): file.read_text(encoding="utf-8")
        for file in sorted(staging.rglob("*")) if file.is_file() and "/Records/" not in file.as_posix()
    }
    with (pytest.MonkeyPatch.context() as patch, loopback_coordinator(base) as url,
          store_vault(base, patch, url) as root):
        async def scenario() -> None:
            async with serving() as client:
                await call(client, "create_note", {
                    "title": "Breakwater survey", "type": "insight", "unlinked_reason": "standalone",
                    "content": "The stones were measured twice.\n\n## Observations\n- [finding] The wall holds #stone",
                })
                saved = await asyncio.to_thread(seed, root, pages)
                await settled(root, [*saved, f"{NOTES}/Breakwater survey.md"])
                assert deferred_index.store_path(root).exists(), "no write through the service was recorded"

        readiness.reset()
        asyncio.run(scenario())
        readiness.reset()
    return base


@pytest.fixture
def coordinator_url(tmp_path, tmp_path_factory):
    """The coordinator of a copy of the prepared vault, whose state is bound to the copy's place."""
    base = prepared(tmp_path_factory.getbasetemp() / "recall-base")
    shutil.copytree(base, tmp_path, dirs_exist_ok=True, symlinks=True)
    key = state_paths.vault_state_key(tmp_path / "vault")
    for folder in ("state", "runtime"):
        (tmp_path / folder / state_paths.vault_state_key(base / "vault")).rename(tmp_path / folder / key)
    manifest = tmp_path / "state" / key / state_migration.MANIFEST_NAME
    manifest.write_text(json.dumps(json.loads(manifest.read_text()) | {"vault_identity": key}))
    with loopback_coordinator(tmp_path) as url:
        yield url


def seed(root: Path, pages: dict[str, str]) -> list[str]:
    """Write these pages with one batch through the store's own write path, and the vault's settings as a person does."""
    filed = [path for path in pages if path.endswith(".yaml")]
    for later in reversed(range(50)):
        try:
            store_media.on_store_thread(root, lambda: vault.batch_atomic_write(
                [vault.PlannedWrite(path=root / path, content=text) for path, text in pages.items() if path not in filed],
                vault_root=root,
            ))
            break
        except cli_ops.OpError as refused:
            # A service that starts right after another one can hand its store over once more. The refusal says that
            # nothing was written, and that the caller may ask again.
            if refused.code != "COLLECTION_STORE_BUSY" or not later:
                raise
            time.sleep(0.2)
    for path in filed:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(pages[path], encoding="utf-8")
    # The watcher of a running service brings a changed file into the store, and a busy vault leaves one for its next look.
    bring, left = importer.Importer(root).import_paths, filed
    for _ in range(300):
        report = bring(left)
        left = [*report.unjudged, *report.deferred]
        if not left:
            assert not report.held, report.held
            return list(pages)
        logging.getLogger(__name__).warning("the store took a file at a later look: %s %s", report.unjudged, report.deferred)
        time.sleep(0.1)
    raise AssertionError(f"the store took no file: {report.unjudged} {report.deferred}")


LEDGER = "Knowledge Base/Records/Beacon ledger"


def ledger(title: str, declares: str, tail: str, **fields: str) -> str:
    """The manifest of a register of nights at a beacon."""
    extra = "".join(f"{name}: {value}\n" for name, value in fields.items())
    return f"""---
type: collection
exomem_id: 5d3c1f0a-7b1e-4c57-9f3b-0000000000{tail}
title: {title}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
{extra}storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [night]
  fields:
    night: {{type: date, required: true}}
    keeper: {{type: string}}
    fuel: {{type: number}}
{declares}---

{title} by night.
"""


@pytest.fixture
def register(monkeypatch):
    """Create collections through the service's own writer once the fixture's pages are saved, each with its rows."""
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    [command] = (one for one in commands.PRODUCT_COMMANDS if one.name == "record_memory")
    asked: list[dict] = []
    pages_only = seed

    def seed_with_collections(root, pages):
        saved = pages_only(root, pages)
        for args in asked:
            with request_scope(owner_principal(surface="mcp")), library_scope():
                reply = writer_lease.invoke_command(command, root, why="An invented night", **args)
            assert not reply.get("error"), reply
        # The watcher of a running service gives a manifest its rows after the store wrote its file.
        published(root)
        importer.Importer(root).import_paths([args["manifest_path"] for args in asked if "manifest_path" in args])
        return saved

    monkeypatch.setattr(sys.modules[__name__], "seed", seed_with_collections)

    def register(path, manifest, rows=()):
        asked.append({"action": "create", "manifest_path": path, "manifest_text": manifest})
        asked.extend({"action": "append", "collection": path, "item": row} for row in rows)

    return register


def published(root: Path) -> None:
    """Wait for the files of every collection, which the store writes after the commit."""
    for _ in range(600):
        with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
            if store.execute("SELECT 1 FROM projection_state WHERE state = 'pending' LIMIT 1").fetchone() is None:
                return
        time.sleep(0.1)
    raise AssertionError("the files of the collections were not written")


#: What the next pass of a service ends: its passes over the store's rows, its index and its catalogue.
FOLLOWED = frozenset({  # nosemgrep: ep-word-set -- the engine's closed set of reasons
    "catalogue_behind", "collection_pending", "derivation_behind", "entries_behind", "entry_missing", "graph_behind",
    "index_behind", "index_missing", "links_behind", "pending_writes", "registry_behind", "skills_behind",
    "vectors_behind",
})


def behind(served: read_engine_client.EngineReply) -> bool:
    """Whether a pass of the service had yet to follow a save. Python then answers from the map that it held before,
    which is not always the one that the engine answers from."""
    return served.reason in FOLLOWED or (
        served.status == "served" and bool(served.reply.get("generation", {}).get("index_stale")))


def names_read(root: Path) -> None:
    """Bring the index of row names to the store's state, as a running service does after each commit of a row. Until
    then the engine leaves every recall to Python."""
    if not (row_names.enabled() and connection.store_path(root).exists() and runtime.admitted(root)):
        return
    for _ in range(100):
        if row_name_index.run_pass(root):
            return
        time.sleep(0.1)
    raise AssertionError("the names of the rows were not read")


def indexed(root: Path) -> None:
    """Fold every page into the two sidecars that index what exists, with the stamp of the store's state, and read the
    names of the rows."""
    names_read(root)
    stamp = working_set_runtime._key_text(find.FreshnessSnapshot(root).projection_key("kb"))
    working_set_index.WorkingSetIndex(root).rebuild(freshness_stamp=stamp)
    context_catalogue._fold_all(root, stamp, "not_built")


def warmed(root: Path) -> None:
    """What a running service keeps built after each save. A recall never waits for it, and says less without it."""
    if find.borrow_query_resolver(root, schedule_rebuild=False) is None:
        find.await_query_resolver_build(root, 60)
    if semantic_contract.borrow_link_snapshot(root)[0] is None:
        semantic_contract.build_corpus_context(root)
    # Whether a method is still in force is read with these maps. While they are missing, Python says that a part of memory
    # could not be read.
    if find.recall_resolver_snapshot_at_checkpoint(root, store_read.recall_checkpoint(root, "vault")) is None:
        find.recall_resolver_snapshot(root)


@pytest.fixture
def packets(monkeypatch) -> list[dict]:
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)  # a page is cited by what the corpus holds
    return recorded(monkeypatch.setattr)


def python_successor_unwritten(patch) -> None:
    """A known fault of Python, which the engine does not copy: a replaced lead names no successor while the store has yet
    to write that page out as a file.

    The spec knows no such exception ("A replaced lead names its successor only to a caller who may see it"), so Python is
    compared as it reads once it is repaired. Once its own code asks the store, this changes nothing and can go.
    """
    asked, step = "(root / written).is_file()", inspect.getsource(context_task._current_successor)
    if asked in step:
        repaired: dict[str, Any] = {}
        exec(step.replace(asked, "_source(root, written, caller) is not None"), vars(context_task), repaired)
        patch(context_task, "_current_successor", repaired["_current_successor"])


def recorded(patch) -> list[dict]:
    """Python's packets as the recalls end: ``packet`` of each, with the ``surface`` and the ``principal`` it was served to."""
    python_successor_unwritten(patch)
    kept: list[dict] = []
    finish = commands._in_emitted_scheme

    def finished(packet):
        kept.append({"packet": finish(packet), "surface": capabilities.current_active_surface(),
                     "principal": effective_principal()})
        return kept[-1]["packet"]

    patch(commands, "_in_emitted_scheme", finished)
    return kept


def committed(root: Path) -> int:
    with closing(sqlite3.connect(connection.store_path(root))) as store:
        return int(store.execute("SELECT value FROM store_meta WHERE key = 'commit_seq'").fetchone()[0])


def recall_frame(root: Path, args: dict) -> dict:
    """What the door will send with a recall."""
    frame = owner_frame(root)
    frame["state"]["read"]["surface"]["kind"] = "rest" if effective_principal().surface == "rest" else "mcp"
    search = read_engine_search_state.search_frame_state(root)
    recall = read_engine_recall_state.recall_frame_state(root, args)
    frame["state"] |= {"search": search, "recall": recall}
    folder = Path(frame["store"]["root"])
    for name in (*recall["files"].values(), search["vectors"] and search["vectors"]["sidecar"]["file"]):
        if name and (folder / name).exists():
            frame["store"]["files"][name] = read_engine_client.file_identity(folder / name)
    return frame


def compiled_at(turn: str, chars: int | None) -> dict[str, Any]:
    """A recall whose packet has no more room than this. The packet of a compact recall is compiled at the ceiling and cut
    later, so no part of it meets a small size."""
    return {"turn": turn, "max_chars": chars, "response_detail": "full"}


def engine_recall(engine_client, root: Path, args: dict) -> read_engine_client.EngineReply:
    """Ask the engine what the connector asks it for this call of a client.

    A compact recall is compiled at the ceiling, and the size that the caller named only sizes its general lists
    (`command_surface`). The REST door and a full reply compile at the caller's own size."""
    chars = args.get("max_chars")
    compact = args.get("response_detail", "compact") == "compact" and effective_principal().surface != "rest"
    if not compact or not (chars is None or type(chars) is int):
        return engine_asked(engine_client, root, args)
    with working_set.named_size(None if chars is None else working_set.clamp_budget(chars)):
        return engine_asked(engine_client, root, {**args, "max_chars": working_set.MAX_BUDGET_CHARS})


def engine_asked(engine_client, root: Path, args: dict) -> read_engine_client.EngineReply:
    """Ask the engine as the door will, with these arguments as they are.

    The door hands a reply back when a commit landed before its proof, so the engine is asked again then. A fault while no
    commit landed is the engine's."""
    for attempt in range(4):
        answer, due_rows, before = read_engine_recall_day.answers(root, args.get("purpose")), [], read_door_search.commits(root)

        def told(question: str, about: dict, answer=answer, due_rows=due_rows) -> dict:
            said = answer(question, about)
            due_rows.extend(said["rows"])
            return said

        reply = engine_client.request("recall", args, answer=told, **recall_frame(root, args))
        try:
            return proven(root, reply, due_rows=due_rows)
        except AssertionError:
            now = read_door_search.commits(root)
            if now == before or attempt == 3:
                raise
            logging.getLogger(__name__).warning("a commit landed before the proof: %s, then %s", before, now)
    raise AssertionError("unreachable")


def with_a_method(token: str, ref: str) -> str:
    """This continuity token once a method was served beside what it names."""
    payload = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    payload["method_versions"] = [{"ref": ref, "source_ref": ref, "source_version": "1"}]
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


class Unnamed(dict):
    """A recall over REST that does not name itself as a session fetch. The hook's other mode sends one with the turn."""


async def hook_fetch(client, args: dict) -> None:
    """The session fetch of a coding agent's hook, at the service's REST door."""
    transport = httpx.ASGITransport(app=client.transport.server.http_app())
    headers = {"Authorization": f"Bearer {os.environ['EVERMATTER_REST_API_KEY']}"}
    if not isinstance(args, Unnamed):
        headers[hook_cadence_carrier.HEADER] = "1"
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers=headers) as door:
        reply = await door.post("/api/recall_context", json=args)
    assert reply.status_code == 200, reply.text


def engine_fetch(served: dict, engine_client, root: Path, args: dict) -> read_engine_client.EngineReply:
    """Ask the engine within the scope that the REST door opened for the hook's fetch that Python ``served``."""
    with (capabilities.active_surface(served["surface"]), request_scope(served["principal"]),
          hook_cadence_carrier.session_fetch(not isinstance(args, Unnamed))):
        return engine_recall(engine_client, root, args)


def difference(theirs: dict, ours: dict) -> str:
    lines = (json.dumps(block, indent=1).splitlines() for block in (theirs, ours))
    return "\n".join(unified_diff(*lines, "python", "engine", n=1, lineterm=""))


def days() -> tuple[dt.date, dt.date]:
    """Today where this process runs, and today in UTC. A recall words some of itself by one or the other."""
    return dt.date.today(), dt.datetime.now(dt.UTC).date()


def at_one_time(theirs: Any, ours: Any) -> Any:
    """The engine's packet with Python's `read_at` where the clock turned between the two answers."""
    if isinstance(theirs, dict) and isinstance(ours, dict):
        same = {name: at_one_time(theirs.get(name), value) if name != "read_at" else later(theirs.get(name), value)
                for name, value in ours.items()}
        if same.get("read_at") != ours.get("read_at") and isinstance(same.get("summary"), str):
            # The summary beside it names the minute of that moment.
            was, now = (f"read at {block['read_at'][11:16]} UTC" for block in (ours, same))
            same["summary"] = same["summary"].replace(was, now)
        return same
    if isinstance(theirs, list) and isinstance(ours, list) and len(theirs) == len(ours):
        return [at_one_time(*pair) for pair in zip(theirs, ours, strict=True)]
    return ours


def later(theirs: Any, ours: str) -> str:
    gone = dt.datetime.fromisoformat(ours) - dt.datetime.fromisoformat(theirs) if isinstance(theirs, str) else None
    return theirs if gone is not None and dt.timedelta() <= gone <= dt.timedelta(seconds=30) else ours


def unread(packet: dict) -> set[str]:
    """The reasons in a packet that say that a lane of the recall did not run to its end."""
    blocks = [packet, *(block for block in packet.values() if isinstance(block, dict))]
    gaps = {gap.get("reason") for block in blocks for gap in block.get("missing") or ()}
    rows = {records_rows.TIMED_OUT} if records_rows.TIMED_OUT in json.dumps(packet.get("records", {})) else set()
    lookups = {key for key in ("record_words", "row_names") if packet.get("generation", {}).get(key) == "incomplete"}
    # A busy machine can end the look for replaced lines too, and then a block of standing lines says no more than this.
    blank = {f"{name} unavailable" for name, block in packet.items() if isinstance(block, dict) and block.get("state") == "unavailable"}
    return gaps & {"lane_failed", "task_lookup_budget", "task_lookup_unavailable"} | rows | lookups | blank


def loaded(root: Path) -> None:
    """Load the encoder and the vectors, which a service has in memory. A recall loads neither, and is silent about it."""
    embeddings.embed_texts(["lamp"], is_query=True)
    embeddings.get_embedding_index(root).all_vectors()
    assert embeddings.resident_page_scorer(root), (recall_migration.status(root), embeddings.activation_fingerprint())


@contextmanager
def readings_by_meaning(root: Path) -> Iterator[list[dict]]:
    """What came of each reading that Python makes of a turn's meaning. It reads what lies in memory at that moment, and a
    packet does not say when that was nothing."""
    read, readings = working_set._resident_vector_paths, []

    def watched(*args, **named):
        paths, state = read(*args, **named)
        index = embeddings.peek_embedding_index(root)
        readings.append({
            "state": state, "matrix": index is not None and index.resident_matrix() is not None,
            "encoder": embeddings.activation_fingerprint(),
        })
        return paths, state

    with patch.object(working_set, "_resident_vector_paths", watched):
        yield readings


def same_parts(
    vault_root, engine, tmp_path, packets, pages, turns, carried=(), meaning=False, hook=False, steps=(),  # noqa: F811
    files=False, then=None,
) -> list[dict]:
    """The engine's recalls of these turns equal Python's, and it refuses the carried turns, each for the reason given.

    A turn may be a recall's whole arguments. A ``hook`` asks at the REST door. The ``steps`` are tool calls that write to
    the vault before the pages do. With ``files`` the recalls wait until the store has written its pages out. ``then``
    asks both sides more at the end. Returns Python's packets.
    """
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    compared = []

    async def recall(client, args: dict) -> dict:
        for _ in range(10):
            packets.clear()
            await asyncio.to_thread(warmed, vault_root)
            if meaning:
                await asyncio.to_thread(loaded, vault_root)
                read.clear()
            # The advice to save a recap follows from the number of recalls, and the engine leaves it to Python.
            episode_nudge.reset_state()
            if hook:
                await hook_fetch(client, args)
            else:
                reply = await client.call_tool(*public_call("recall_context", args), raise_on_error=False)
                assert not reply.is_error, reply
            [kept] = packets
            # A packet that ran out of time is asked again. One that ran out of characters is compared like any other.
            cold = [reading for reading in read if meaning and reading["state"] != "ready"]
            if "request_budget" not in kept["packet"] and not cold:
                return kept
            await asyncio.sleep(0.2)
        raise AssertionError((kept["packet"].get("request_budget"), cold))

    async def scenario() -> None:
        async with serving() as client:
            for tool, args in steps:
                await call(client, tool, args)
            saved = await asyncio.to_thread(seed, vault_root, pages)
            await settled(vault_root, saved, files=files)
            if meaning:
                await embedded(vault_root)
                for _ in range(300):
                    if recall_migration.status(vault_root)["state"] not in {"starting", "building", "cutting_over"}:
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError(recall_migration.status(vault_root))
                # The vectors that a migration makes carry no stamp until the service's next pass over them.
                await embedded(vault_root)
            await asyncio.to_thread(indexed, vault_root)
            for _ in range(100):
                warm = (await recall(client, {"turn": "warm up"}))["packet"]
                if warm.get("map", {}).get("stale") is False:
                    break
                await asyncio.sleep(0.2)
            else:
                raise AssertionError(warm)
            wrong, refused, reached = [], {}, 0
            for args in ({"turn": turn} if isinstance(turn, str) else turn for turn in turns):
                turn = args["turn"]
                for _ in range(10):
                    asked_on = days()
                    kept = await recall(client, args)
                    packet, ask = kept["packet"], functools.partial(engine_fetch, kept) if hook else engine_recall
                    for _ in range(300):
                        served = await asyncio.to_thread(ask, engine_client, vault_root, args)
                        if served.reason != "warming":
                            break
                        await asyncio.sleep(0.1)
                    if days() != asked_on:
                        # Midnight fell between the two answers, so each holds a day of its own: both are asked again.
                        continue
                    if behind(served):
                        # A pass of the store that ended late leaves the two indexes behind, and only a service folds them
                        # again.
                        await asyncio.sleep(0.5)
                        await asyncio.to_thread(indexed, vault_root)
                        # Python keeps a map of before until a pass of its own, and builds one now if it holds none.
                        with context_views._OWNER_MAPS_LOCK:
                            context_views._OWNER_MAPS.clear()
                    elif served.reason == "due_state_behind":
                        # The harness writes pages beside the service's saves, which bring what is due with them.
                        await asyncio.to_thread(due_state.reconcile, vault_root)
                    elif served.reason == "due_rows_late":
                        # The engine waits a moment only for what the worker says is due. On a busy machine it asks again.
                        await asyncio.sleep(0.2)
                    elif served.status == "served" and unread(packet) - unread(served.reply):
                        # Python's index of names was still cold, or its clock ran out: it says so, and the engine did read.
                        await asyncio.sleep(0.5)
                    else:
                        break
                compared.append(packet)
                if served.status != "served":
                    refused[turn] = served.reason
                    continue
                assert served.records or not turn.strip(), (turn, "the reply names no page that the door could decide")
                # Every name of the packet: one whose page the engine did not record is hidden for all that the door knows.
                lets_go = read_door_recall.let_go(served)
                unplaced = [name for name in reply_judge.only_named(served.reply, {}) if not lets_go(name)]
                assert not unplaced, (turn, unplaced, "beside an earlier map of the worker's, these would count as hidden pages")
                # The number by which a page read and a search name the store's state as well.
                assert served.revision == committed(vault_root)
                reached += len(packet.get("turn_slice", {}).get("items", ()))
                if found := difference(packet, at_one_time(packet, served.reply)):
                    wrong.append(f"{turn!r} {read or ''}\n{found}")
            assert not wrong, "\n".join(wrong)[:9000]
            expected = carried(refused) if callable(carried) else carried
            expected = expected if isinstance(expected, dict) else dict.fromkeys(expected, "not_ported")
            assert refused == expected, [(turn[:40], why) for turn, why in refused.items()]
            assert reached or len(refused) == len(turns), [packet.get("turn_slice") for packet in compared]
            if then is not None:
                await then(client, engine_client)

    readiness.reset()
    try:
        with readings_by_meaning(vault_root) as read:
            asyncio.run(scenario())
    finally:
        readiness.reset()
        # What is due can be read again in the background. After the test, that would write into the state of this machine.
        for thread in threading.enumerate():
            if thread.name == "exomem-due-state-rebuild":
                thread.join(60)
    return compared


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("meaning", ["", "uncalibrated", "ready"], ids=["words", "vectors", "vectors_that_tell_chance"])
def test_the_engine_adds_each_part_of_a_recall_as_python_does(
    vault_root, engine, tmp_path, monkeypatch, packets, meaning,  # noqa: F811
):
    """The few anchors of this vault do not tell chance, and then neither side reads the turn for them."""
    if meaning:
        # The encoder knows the number of each ordinary note. Else all of them had one vector, and Python answered each
        # turn that is near to them.
        plain = test_vector_search_parity.tokenizer_json

        def numbered():
            spec = plain()
            spec["model"]["vocab"] += [(f"\u2581{at:05}", -2.0) for at in range(_ORDINARY_NOTES)]
            return spec

        monkeypatch.setattr(test_vector_search_parity, "tokenizer_json", numbered)
        install_encoder(tmp_path / "model", monkeypatch)
    if meaning == "ready":
        # Python ranks by the vectors that it has while its pass over the pages is not done, as after each start.
        monkeypatch.setattr(recall_migration, "coverage_unchecked", lambda _root: True)
        few = dataclasses.replace(ranking_config.DEFAULT_RANKING, working_set_semantic_min_population=3)
        monkeypatch.setattr(ranking_config, "DEFAULT_RANKING", few)
    served = same_parts(vault_root, engine, tmp_path, packets, {**LOOSE, **SHUTTERS}, TURNS, CARRIED, bool(meaning))
    assert not meaning or f'"semantic_evidence":"{meaning}"' in compact(served), served[0]


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_null_that_python_refuses_is_not_answered_by_the_engine(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Catches a recall whose caller misspelled an argument, or left one empty that may not be, and is not told so."""
    ask, decided = {"turn": "when does the quillon vantry open"}, {}

    async def nulls(client, engine_client):
        for name in (*list(inspect.signature(commands.op_activate_context).parameters)[1:], "nope"):
            episode_nudge.reset_state()
            oracle = await client.call_tool("recall_context", {**ask, name: None}, raise_on_error=False)
            ours = await asyncio.to_thread(engine_recall, engine_client, vault_root, {**ask, name: None})
            told = oracle.structured_content or {}
            refuses = oracle.is_error or "error" in told.get("result", told)
            decided[name] = (refuses, ours.status, ours.reason)

    same_parts(vault_root, engine, tmp_path, packets, LOOSE, [ask["turn"]], then=nulls)
    refused = {name for name, (error, *_) in decided.items() if error}
    assert "nope" in refused and "session" not in refused, decided
    assert {name for name, (_, _, reason) in decided.items() if reason == "args_unported"} == refused, decided
    assert {status for error, status, _ in decided.values() if not error} == {"served"}, decided


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_each_mark_that_ends_a_sentence_parts_two_rare_words(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Two rare words that a turn says together bring the page that holds both, and a sentence that ends between them
    keeps it away. The marks are Python's own, read from its pattern, and the engine holds a list of its own.

    The engine leaves a turn with a character of some scripts to Python, whatever else the turn says. A second turn with
    the mark alone tells for which marks that is so."""
    ends = [mark for mark in map(chr, range(sys.maxunicode + 1)) if working_set_runtime._SENTENCE_BREAK.fullmatch(mark)]
    # A space and a mark of the Khmer script, which end no sentence for Python.
    joins = [" ", "\u17d4"]
    assert len(ends) > 1 and not {*ends} & {*joins}
    page = "---\ntype: insight\nstatus: active\nupdated: 2026-09-08\n---\n\n# Berth rota\n\nThe orrery and the sextant were oiled.\n"
    marks = (*joins, *ends)
    parted = [f"the orrery shelf{mark} the sextant shelf" for mark in marks]
    alone = [f"one shelf{mark} another shelf" for mark in marks]

    def left(refused):
        """The turns that Python answers. It answers both turns of a mark, or none."""
        found = [both for both in zip(alone, parted, strict=True) if refused.get(both[0]) == "not_ported"]
        assert len(found) < len(ends) / 2, "control: the engine decides most of the marks"
        return [turn for both in found for turn in both]

    served = same_parts(vault_root, engine, tmp_path, packets, {f"{NOTES}/berth-rota.md": page}, [*parted, *alone], left)
    brought = ["Berth rota" in compact(packet["turn_slice"]["items"]) for packet in served[:len(marks)]]
    assert brought == [True] * len(joins) + [False] * len(ends), [*zip(marks, brought, strict=True)]


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_collection_in_the_vault_does_not_stop_its_recalls(vault_root, engine, tmp_path, packets, register):  # noqa: F811
    """The map shows a collection like a page, but its properties are in a manifest that no page of the store holds."""
    register(f"{LEDGER}/_collection.md", ledger("Beacon ledger", "", "a1", status="lit every night", updated="2026-09-04"),
             [{"night": "2026-09-01", "keeper": "Marit"}])
    register(f"{LEDGER} spare/_collection.md", ledger("Spare ledger", "", "a2"))
    served = compact(same_parts(vault_root, engine, tmp_path, packets, {}, ("What does the Beacon ledger say?", "Beacon ledger")))
    assert "Spare ledger" in served and "status: lit every night" in served, served


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_caller_with_fewer_rights_gets_no_search_and_no_recall(vault_root, engine):  # noqa: F811
    """The door asks the engine for the owner alone. Catches an engine that would answer anyone else when a door asked it
    in error: it holds every page and judges no scope."""
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)

    async def scenario() -> None:
        async with serving():
            await settled(vault_root, await asyncio.to_thread(seed, vault_root, LOOSE))
            await asyncio.to_thread(indexed, vault_root)
            frame = await asyncio.to_thread(recall_frame, vault_root, {"turn": "lantern"})
            who = frame["principal"]
            callers = {
                "the owner": ({}, None),
                "another person": ({"is_owner": False}, "not_owner"),
                "an owner whose policy is unread": ({"unrestricted": False}, "connector_boundary"),
                "a connector without one scope": (
                    {"ceiling": {**who["ceiling"], "denied_scope_ids": ["harbor"]}}, "connector_boundary"),
                "a connector with a view": (
                    {"ceiling": {**who["ceiling"], "read_view_scope": "harbor"}}, "connector_boundary"),
                "a connector without a ceiling": ({"ceiling": None}, "connector_boundary"),
            }
            for operation, args in (("search", {"query": "lantern"}), ("recall", {"turn": "lantern"})):
                for caller, (rights, reason) in callers.items():
                    reply = await asyncio.to_thread(
                        engine_client.request, operation, args, **{**frame, "principal": {**who, **rights}})
                    if reason is None:
                        assert reply.reason not in {"not_owner", "connector_boundary"}, (operation, reply)
                    else:
                        assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), (operation, caller)

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_collection_that_files_hold_is_left_to_python(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Its rows give a state that the store does not hold. An engine that served the recall would leave it out untold."""
    held = ledger("Mooring log", "", "a3", updated="2026-09-04").replace("strategy: sqlite", "strategy: markdown-items")
    refused = dict.fromkeys(("What does the Mooring log say?", "When is the harbor quiet?"), "collection_shape")
    served = same_parts(vault_root, engine, tmp_path, packets, {f"{LEDGER} loose/_collection.md": held}, tuple(refused),
                        refused)
    assert "Mooring log" in compact(served), served


async def answered(engine_client, root: Path, turn: str, **asked) -> read_engine_client.EngineReply:
    """The engine's word on a turn once it, and Python for its frame, holds what a running service has in memory."""
    for _ in range(300):
        reply = await asyncio.to_thread(engine_recall, engine_client, root, {"turn": turn, **asked})
        if reply.reason == "citations":
            await asyncio.to_thread(warmed, root)
        elif reply.reason == "due_state_behind":
            # The harness writes pages beside the service's saves, which bring what is due with them.
            await asyncio.to_thread(due_state.reconcile, root)
        elif reply.reason not in ("warming", "due_rows_late"):
            break
        await asyncio.sleep(0.1)
    return reply


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_an_index_behind_the_pages_is_left_to_python(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    """A fold can stamp the catalogue with the store's newest state over an index that an older state gave. A recall from
    that index names pages as they were, and Python says so. And a release that changes a shipped rule moves no stamp,
    while the rows keep the kind and the class that the rule of before gave."""
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    index_file = working_set_index.sidecar_path(vault_root)
    catalogue_file = context_catalogue.sidecar_path(vault_root)
    older = {
        "a build of an earlier state": (index_file, "index_meta", "freshness_key", "earlier", "index_behind"),
        "a build with an earlier project registry":
            (index_file, "index_meta", "project_registry_hash", "earlier", "index_behind"),
        "a build that could not read the store's collections": (index_file, "index_meta", "store_unread", "1", "index_behind"),
        "a fold by earlier conventions":
            (catalogue_file, "catalogue_meta", "conventions_hash", "earlier", "registry_behind"),
        "a fold by the statuses of an earlier release":
            (catalogue_file, "catalogue_meta", "status_dependency", '["public", "earlier"]', "registry_behind"),
        "a fold by an earlier status registry of the vault":
            (catalogue_file, "catalogue_meta", "status_dependency",
             '["instances:v1", "[[\\"public\\",null,\\"earlier\\"]]"]', "registry_behind"),
    }
    # A status that only the vault's own registry knows, so that the fold records the state of that registry.
    moored = {
        "Knowledge Base/_Schema/statuses.yaml":
            "schema_version: 1\nentries:\n  moored:\n    label: Moored\n    description: Held at the quay\n"
            "    attributes: {class: live}\n",
        f"{NOTES}/barge-lines.md":
            "---\ntype: insight\nstatus: moored\nupdated: 2026-09-08\n---\n\n# Barge lines\n\n## Summary\n\nTwo lines hold it.\n",
    }

    async def told() -> tuple[str, str | None]:
        reply = await answered(engine_client, vault_root, "When is the harbor quiet?")
        return reply.status, reply.reason

    async def scenario() -> None:
        async with serving():
            saved = await asyncio.to_thread(seed, vault_root, LOOSE | moored)
            await settled(vault_root, saved, files=False)
            # The service would bring the index up again between two recalls.
            monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda *_args, **_named: None)
            for shape, (file, table, key, value, reason) in older.items():
                await asyncio.to_thread(indexed, vault_root)
                assert await told() == ("served", None), shape
                with closing(sqlite3.connect(file)) as sidecar, sidecar:
                    if key == "status_dependency":
                        read = sidecar.execute("SELECT value FROM catalogue_meta WHERE key = ?", (key,)).fetchone()
                        assert "instances:v1" in read[0], read
                    sidecar.execute(f"INSERT OR REPLACE INTO {table} (key, value) VALUES (?, ?)", (key, value))
                assert await told() == ("not_served", reason), shape

    try:
        asyncio.run(scenario())
    finally:
        readiness.reset()


def store_key(root: Path) -> str:
    return working_set_runtime._key_text(find.FreshnessSnapshot(root).projection_key("kb"))


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_collection_that_changed_since_the_index_is_left_to_python(
    vault_root, engine, monkeypatch, packets, register,  # noqa: F811
):
    """The store's key covers no manifest, so an index at that key can still call a collection by the title of before.
    Catches a recall that repeats it, and a map that lists the collection as it was."""
    from test_recall_hunt import compared  # that module imports this one

    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    path, turn = f"{LEDGER}/_collection.md", "What does the Beacon ledger say?"
    builds = working_set_runtime._schedule_build
    register(path, ledger("Beacon ledger", "", "a1"), [{"night": "2026-09-01", "keeper": "Marit"}])
    [command] = (one for one in commands.PRODUCT_COMMANDS if one.name == "record_memory")

    def ask(**args) -> dict:
        with request_scope(owner_principal(surface="mcp")), library_scope():
            reply = writer_lease.invoke_command(command, vault_root, collection=path, **args)
        assert not reply.get("error"), reply
        return reply

    def renamed() -> None:
        guards = ask(action="inspect")["lifecycle_guards"]
        ask(action="revise", manifest_text=ledger("Lantern register", "", "a1"), why="An invented name", **guards)

    def named(reply: dict) -> str:
        """What a reply says without the collection's folder, which keeps the name of before in the path."""
        return compact(reply).replace(LEDGER.removeprefix("Knowledge Base/"), "")

    async def scenario() -> None:
        async with serving() as client:
            await settled(vault_root, await asyncio.to_thread(seed, vault_root, LOOSE))
            # The service would bring the index up again between two recalls.
            monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda *_args, **_named: None)
            await asyncio.to_thread(indexed, vault_root)
            before = await answered(engine_client, vault_root, turn)
            assert before.status == "served" and "Beacon ledger" in named(before.reply), before
            key = await asyncio.to_thread(store_key, vault_root)
            await asyncio.to_thread(renamed)
            assert await asyncio.to_thread(store_key, vault_root) == key, "control: the key does not tell of the new title"
            reply = await answered(engine_client, vault_root, turn)
            assert (reply.status, reply.reason) == ("not_served", "index_behind")

            await asyncio.to_thread(published, vault_root)
            await asyncio.to_thread(importer.Importer(vault_root).import_paths, [path])
            await asyncio.to_thread(indexed, vault_root)
            later = await answered(engine_client, vault_root, turn)
            assert later.status == "served", later
            assert "Lantern register" in named(later.reply) and "Beacon ledger" not in named(later.reply), named(later.reply)
            # The map comes from the catalogue, which a pass of its own brings up. The row of an earlier manifest has the
            # digest of that manifest too. With the digest of now, every pass would take the row for current and leave it.
            with closing(sqlite3.connect(context_catalogue.sidecar_path(vault_root))) as sidecar, sidecar:
                changed = sidecar.execute(
                    "UPDATE entries SET source_signature = 'earlier' || source_signature, entry_digest = 'earlier' "
                    "WHERE path = ?", (path,))
                assert changed.rowcount == 1
            reply = await answered(engine_client, vault_root, turn)
            assert (reply.status, reply.reason) == ("not_served", "catalogue_behind")

            # Once both followed, the engine says what Python says, whichever of its two names the turn has.
            monkeypatch.setattr(working_set_runtime, "_schedule_build", builds)
            await asyncio.to_thread(indexed, vault_root)
            for asked in (turn, "What does the Lantern register say?"):
                for _ in range(100):
                    packet, last, _took = await compared(client, engine_client, vault_root, packets, {"turn": asked})
                    if packet and packet.get("map", {}).get("stale") is False:
                        break
                    await asyncio.sleep(0.2)
                assert last and last.status == "served", (asked, last)
                found = difference(packet, at_one_time(packet, last.reply))
                assert not found, (asked, found[:3000])
                assert path in compact(packet["map"]) and "Beacon ledger" not in named(packet), named(packet)

    try:
        asyncio.run(scenario())
    finally:
        readiness.reset()


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_plan_item_that_changed_since_the_index_is_left_to_python(vault_root, engine, monkeypatch, packets):  # noqa: F811
    """The store's key covers no commit to a plan either. Catches a recall that calls an item by the name of before, or
    lists one that is finished as open."""
    from test_agenda import dated_plan
    from test_collection_store_writer import manifest_path
    from test_recall_hunt import compared  # that module imports this one

    from evermatter import context_views, planning
    from evermatter.collection_store import runtime
    from evermatter.governance.principal import owner_local_producer

    # The largest recall, and most of it for the map: with the usual share the map has no room for the plan's items. The
    # engine is told this share too.
    monkeypatch.setattr(context_views, "TURN_SLICE_SHARE", 0.15)
    room = {"max_chars": 8_000}
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    path, builds = manifest_path("planning"), working_set_runtime._schedule_build
    [command] = (one for one in commands.PRODUCT_COMMANDS if one.name == "plan_memory")

    def ask(action: str, **args) -> dict:
        with request_scope(owner_principal(surface="mcp")), library_scope():
            reply = writer_lease.invoke_command(command, vault_root, action=action, **args)
        assert not reply.get("error"), reply
        return reply

    def add(title: str) -> None:
        ask("add", collection=path, why="An invented plan", item={
            "title": title, "kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "week"})

    def change(title: str, /, **changes: str) -> None:
        [row] = [row for row in ask("query", collection=path)["rows"] if row["title"] == title]
        ask("update", collection=path, item_id=row["id"], why="It changed.", changes=changes)

    def indexed_with(*titles: str) -> None:
        """One pass of the service, which has to give each of these items its row before the engine is asked."""
        indexed(vault_root)
        rows = working_set_index.WorkingSetIndex(vault_root).anchors()
        if (held := {row.title for row in rows if row.kind == "plan"}) != set(titles):
            # A pass that cannot read a plan leaves its items out and only logs why. Read the plan as the pass does, so
            # that the test ends with that error.
            with owner_local_producer(vault_root, "working_set_index"):
                read = runtime.read_served(vault_root, lambda: planning.query(vault_root, path, lifecycle="active"))
            raise AssertionError(f"the index holds {sorted(held)}, the plan {[row['title'] for row in read['rows']]}")

    async def scenario() -> None:
        async with serving() as client:
            await settled(vault_root, await asyncio.to_thread(seed, vault_root, LOOSE))
            await asyncio.to_thread(ask, "create", manifest_path=path, why="An invented plan", manifest_text=dated_plan(
                ).replace("strategy: markdown-items", "strategy: sqlite"))
            for title in ("Sweep the bench", "Oil the runners"):
                await asyncio.to_thread(add, title)
            await asyncio.to_thread(published, vault_root)
            # The watcher of a running service gives a manifest its rows after the store wrote its file.
            await asyncio.to_thread(importer.Importer(vault_root).import_paths, [path])
            # The service would bring the index up again between two recalls.
            monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda *_args, **_named: None)
            await asyncio.to_thread(indexed_with, "Sweep the bench", "Oil the runners")
            before = await answered(engine_client, vault_root, "How far is it: Oil the runners?", **room)
            assert before.status == "served", before
            shown = before.reply["map"]
            assert "Oil the runners" in compact(shown), ([row["title"] for row in shown["items"]], shown.get("overflow"))
            held = ("Sweep the bench", "Wax the runners")
            for step, titles in (
                (functools.partial(change, "Oil the runners", title="Wax the runners"), held),
                (functools.partial(change, "Sweep the bench", status="completed"), held),
                (functools.partial(add, "Mend the harness"), (*held, "Mend the harness")),
            ):
                key = await asyncio.to_thread(store_key, vault_root)
                await asyncio.to_thread(step)
                assert await asyncio.to_thread(store_key, vault_root) == key, "control: the key does not tell of the change"
                reply = await answered(engine_client, vault_root, "How far is it: Oil the runners?", **room)
                assert (reply.status, reply.reason) == ("not_served", "index_behind"), step
                await asyncio.to_thread(published, vault_root)
                await asyncio.to_thread(indexed_with, *titles)
                reply = await answered(engine_client, vault_root, "How far is it: Oil the runners?", **room)
                assert reply.status == "served", (step, reply)

            monkeypatch.setattr(working_set_runtime, "_schedule_build", builds)
            for asked in ("How far is it: Wax the runners?", "How far is it: Sweep the bench?"):
                for _ in range(100):
                    packet, last, _took = await compared(client, engine_client, vault_root, packets,
                                                         {"turn": asked, **room})
                    if packet and packet.get("map", {}).get("stale") is False:
                        break
                    await asyncio.sleep(0.2)
                assert last and last.status == "served", (asked, last)
                found = difference(packet, at_one_time(packet, last.reply))
                assert not found, (asked, found[:3000])
                said = compact(packet["map"])
                assert "Wax the runners" in said and "Mend the harness" in said, said
                assert "Oil the runners" not in said and "Sweep the bench" not in said, said

    try:
        asyncio.run(scenario())
    finally:
        readiness.reset()


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_source_replaced_since_the_index_gives_no_state(vault_root, engine, monkeypatch):  # noqa: F811
    """A receipt alone replaces a Source, and it moves no key. Catches a map whose state still quotes the title of that
    Source, because the index has its link to the page that the state is of."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)  # a page is cited by what the corpus holds
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    identity = "5d3c1f0a-7b1e-4c57-9f3b-0000000000b7"
    linking = "\n\n## Summary\n\nThe [[Lantern glassworks]] cuts the panes.\n"
    pages = LOOSE | {
        # A thing without a status of its own. An entity never takes its state from a note, and a status would be the state.
        "Knowledge Base/Products/Lantern glassworks.md":
            "---\ntype: note\nupdated: 2026-09-01\n---\n\n# Lantern glassworks\n\n## Summary\n\nCuts panes for lanterns.\n",
        f"{NOTES}/pane-order.md":
            f"---\ntype: insight\nstatus: active\nupdated: 2026-09-02\n---\n\n# Pane order for the tower{linking}",
        "Knowledge Base/Sources/Articles/pane-talk.md":
            f"---\nevermatter_id: {identity}\ntype: source\nsource_type: article\nupdated: 2026-09-03\n---\n\n"
            f"# Pane talk by the kiln{linking}",
    }

    async def stated() -> str:
        reply = await answered(engine_client, vault_root, "What does the Lantern glassworks do?")
        assert reply.status == "served", reply
        return compact(reply.reply)

    async def scenario() -> None:
        async with serving():
            await settled(vault_root, await asyncio.to_thread(seed, vault_root, pages))
            monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda *_args, **_named: None)
            await asyncio.to_thread(indexed, vault_root)
            assert "latest active note: Pane talk by the kiln" in await stated(), "control: the newest link is the state"
            receipt = source_corrections.receipt_root(vault_root) / f"{identity}.json"
            receipt.parent.mkdir(parents=True, exist_ok=True)
            receipt.write_text("{}", encoding="utf-8")
            told = await stated()
            assert "latest active note: Pane order for the tower" in told and "Pane talk by the kiln" not in told, told

    try:
        asyncio.run(scenario())
    finally:
        readiness.reset()


#: A page whose name a longer word of its script may hold without a space around it.
GAUGE = {
    "Knowledge Base/Entities/Organizations/Water office.md":
        "---\ntype: entity\nentity_type: organization\nstatus: active\nupdated: 2026-09-08\n---\n\n# \u7ba1\u7406\u5c40\n\n"
        "## Summary\n\nReads the tide gauge \u6f6e\u4f4d at noon.\n",
}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_public_recalls_are_answered(vault_root, engine, tmp_path, monkeypatch, packets):  # noqa: F811
    """The scoreboard's own turns on its own pages, and words of a script that writes no spaces. A name inside a longer
    word of such a script and a change of script must both be served exactly as Python answers."""
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    public = [case.args["turn"] for case in cases.load(BENCHMARK / "public_cases.jsonl")
              if (case.op, case.fixture, set(case.args)) == ("recall", "open", {"turn"})]
    assert len(public) >= 6 and any(not turn.isascii() for turn in public)
    glued = ("\u6e2f\u53e3\u7ba1\u7406\u5c40 hours", "harbor\u306e\u6f6e\u4f4d")
    alone = ("\u7ba1\u7406\u5c40 hours", "\u6f6e\u4f4d", "When does \u6f6e\u4f4d change at the harbor?")
    # One has more words than the lookup of row names reads. Both engines answer it and say that they did not read all.
    assert any(len(turn.split()) > row_names.TURN_WORDS for turn in public)
    same_parts(vault_root, engine, tmp_path, packets, GAUGE, (*public, *alone, *glued), carried=(),
               steps=fixtures.steps("open", fixtures.NESTED))


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_row_names_hand_the_turn_to_python_even_when_only_a_count_is_due(
    vault_root, engine, tmp_path, packets, register,  # noqa: F811
):
    manifest = ledger("Visits", "", "a4").replace("[night]", "[keeper, night]").replace(
        "keeper: {type: string}", "keeper: {type: string, required: true}")
    register(f"{LEDGER}/_collection.md", manifest, [
        {"night": f"2026-09-{day:02d}", "keeper": "North Quay Inn"} for day in range(1, 13)
    ] + [{"night": "2026-10-01", "keeper": "Quillmere"}])
    turns = ["what about North Quay Inn?", "have we watched Quillmere?"]

    async def misses(client, engine_client):
        # The step to check the owner's skills and collections stays, and only the opening sentence points at the title. An
        # everyday word in small letters changes nothing, and neither does a capital that only the start of the sentence
        # gives.
        for turn, likely in (("quillmere?", True), ("what about QUILLMERE?", True),
                             ("have we watched quillmere?", False), ("Quillmere was busy.", False)):
            packets.clear()
            await client.call_tool(*public_call("recall_context", {"turn": turn}))
            weak = await answered(engine_client, vault_root, turn)
            assert weak.status == "served", (turn, weak.reason)
            assert weak.reply["next_action"]["state"] == "skill_check", turn
            assert weak.reply["user_summary"].startswith(recall_summary._SUMMARY_WEAK_NAME) == likely, turn
            expected = packets[-1]["packet"]
            assert [weak.reply.get(name) for name in ("next_action", "user_summary", "limits")] == [
                expected.get(name) for name in ("next_action", "user_summary", "limits")], turn
        ordinary = await answered(engine_client, vault_root, "unrelated")
        assert ordinary.status == "served", ordinary.reason
        assert "title" not in ordinary.reply.get("next_action", {}).get("args", {})

    shared, single = same_parts(vault_root, engine, tmp_path, packets, {}, turns, carried=turns, then=misses)
    entry, = shared["records"]["entries"]
    assert entry["matched"]["rows"] == 12 and not entry.get("rows")
    assert shared["next_action"]["args"]["title"] == "North Quay Inn"
    assert "Quillmere" in single["records"]["entries"][0]["rows"][0]["key"]


#: What a caller may put under `include_timings` and `response_detail`: taken, left out, empty and of the wrong type.
TIMES = (True, True, True, False, None, 0, 1, "", "yes", [])
DETAILS = (None, "compact", "full")
#: The same for `purpose`. A null declares none; every text, an empty one too, is a declared purpose.
PURPOSES = (None, None, None, "planning", "Answering a customer", "audit", "", "é" * 70, 7, ["planning"])
#: The same for `anchor`: a ref that the vault holds (`HELD`), a path, a title, a ref that nothing has, empty, no text.
HELD = "a ref of the vault"
ANCHORS = (
    HELD, f"{NOTES}/quillon-window.md", "Quillon Vantry window",
    "evermatter://memory/00000000-0000-4000-8000-000000000000", "", "  ", None, 7, ["x"],
)
#: What the table of times holds. Its values are measured, so only its shape can be compared.
TIMINGS = {"total_ms", "unattributed_ms", "cache", "profile", "stages"}
ASKED_TURNS = (TURNS[0], TURNS[1], TURNS[2], TURNS[4])


def at_the_door(args: dict, surface: str) -> tuple[str | None, dict]:
    """What the door does with these arguments over ``surface``: why it hands the recall back, and what it would ask the
    engine otherwise."""
    descriptor = capabilities.ActiveSurfaceDescriptor(surface, "full", True, ("activate_context",))
    with capabilities.active_surface(descriptor):
        return read_door_recall.known_refusal(args), read_door_recall.for_engine(args)


def recall_cases(count: int) -> list[tuple[dict, str]]:
    """Fixed calls of each kind, then drawn ones, each with the surface that it arrives at. The draw is the same each run."""
    rng, ask = random.Random("recall arguments"), {"turn": ASKED_TURNS[0]}
    fixed = [({**ask, "include_timings": times, **({"response_detail": detail} if detail else {})}, surface)
             for times in (True, False, None, "yes") for detail in DETAILS for surface in ("mcp", "rest")]
    fixed += [({**ask, "purpose": purpose}, surface) for purpose in PURPOSES[2:] for surface in ("mcp", "rest")]
    fixed += [({**ask, "anchor": anchor}, surface) for anchor in ANCHORS for surface in ("mcp", "rest")]
    drawn = []
    for _ in range(count):
        args: dict = {"turn": rng.choice(ASKED_TURNS)}
        for name, chance, values in (
            ("include_timings", 0.6, TIMES), ("purpose", 0.25, PURPOSES), ("anchor", 0.5, ANCHORS),
        ):
            if rng.random() < chance:
                args[name] = rng.choice(values)
        if (detail := rng.choice(DETAILS)) is not None:
            args["response_detail"] = detail
        drawn.append((args, "mcp" if rng.random() < 0.85 else "rest"))
    return fixed + drawn


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_drawn_recall_is_pythons_reply_or_is_handed_back_by_name(vault_root, engine, tmp_path, packets, monkeypatch):  # noqa: F811
    """Catches a recall that the door takes from the engine and whose reply differs from the one that Python sends its
    caller, one that the door takes and the engine then refuses for its arguments, and one handed back under no reason."""
    monkeypatch.setattr(read_door_state, "current", lambda _link: True)
    handed: Counter[str] = Counter()
    served_cases, wrong, timed, anchored = [], [], [], []

    async def drawn(client, engine_client):
        packets.clear()
        await client.call_tool(*public_call("recall_context", {"turn": ASKED_TURNS[0]}))
        refs = [item["ref"] for block in ("map", "turn_slice")
                for item in (packets[-1]["packet"].get(block) or {}).get("items") or () if item.get("ref")]
        assert refs, "control: the vault names a page that an anchor can name"
        for args, surface in recall_cases(240):
            if args.get("anchor") == HELD:
                args = {**args, "anchor": refs[-1]}
            reason, asked = at_the_door(args, surface)
            if args.get("purpose") is not None:
                assert reason == "args_unported", ("a declared purpose is Python's alone", args)
            if reason is not None:
                handed[reason] += 1
                continue
            assert surface == "mcp" or not args.get("include_timings"), ("times over REST are Python's", args)
            for _ in range(10):
                packets.clear()
                await asyncio.to_thread(warmed, vault_root)
                episode_nudge.reset_state()
                reply = await client.call_tool(*public_call("recall_context", args), raise_on_error=False)
                if reply.is_error or "request_budget" not in packets[-1]["packet"]:
                    break
            served = await asyncio.to_thread(engine_recall, engine_client, vault_root, asked)
            if reply.is_error:
                assert served.status != "served", ("Python refuses this call, and the engine answers it", args)
                handed[served.reason] += 1
                continue
            packet = packets[-1]["packet"]
            if served.status != "served":
                assert served.reason != "args_unported", ("the door takes what the engine refuses", args)
                handed[served.reason] += 1
                continue
            served_cases.append(args)
            if args.get("anchor") is not None:
                anchored.append(args["anchor"])
            # A caller over REST gets the whole packet, whatever detail it names.
            detail = "full" if surface == "rest" else args.get("response_detail") or "compact"
            if args.get("include_timings"):
                assert set(packet["timings"]) == TIMINGS and packet["timings"]["stages"], packet["timings"]
                timed.append(args)
            theirs = recall_summary.project(packet, detail)
            ours = recall_summary.project(at_one_time(packet, served.reply), detail)
            if found := difference(theirs, ours):
                wrong.append(f"{args}\n{found}")

    same_parts(vault_root, engine, tmp_path, packets, LOOSE, [ASKED_TURNS[0]], then=drawn)
    print(f"drawn recalls: {len(served_cases)} served, {len(timed)} of them with times and {len(anchored)} with an "
          f"anchor, handed back {dict(handed)}")
    assert not wrong, "\n".join(wrong)[:9000]
    assert set(handed) == {"args_unported"}, handed
    assert len(served_cases) > 100 and len(timed) > 20, (len(served_cases), len(timed), handed)
    assert len(set(anchored)) == 6 and len(anchored) > 40, (len(anchored), set(anchored))


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_recall_with_a_purpose_is_left_to_python(vault_root, engine, tmp_path, packets, register, monkeypatch):  # noqa: F811
    """Why the door hands every declared purpose back, an empty one too: Python's own reply under one lacks a collection
    that the reply without one shows, and the engine holds no rule of purpose. The door and the engine refuse it alike."""
    monkeypatch.setattr(read_door_state, "current", lambda _link: True)
    register(f"{LEDGER}/_collection.md", ledger("Beacon ledger", "", "a1", status="lit every night", updated="2026-09-04"),
             [{"night": "2026-09-01", "keeper": "Marit"}])
    register(f"{LEDGER} spare/_collection.md", ledger("Spare ledger", "", "a2"))
    turn, said = "What does the Beacon ledger say?", {}

    async def purposes(client, engine_client):
        for purpose in (None, "planning", ""):
            args = {"turn": turn, "purpose": purpose}
            packets.clear()
            episode_nudge.reset_state()
            reply = await client.call_tool(*public_call("recall_context", args), raise_on_error=False)
            assert not reply.is_error, reply
            said[purpose] = compact(packets[-1]["packet"])
            if purpose is not None:
                ours = await asyncio.to_thread(engine_recall, engine_client, vault_root, args)
                assert (at_the_door(args, "mcp")[0], ours.status, ours.reason) == ("args_unported", "not_served", "args_unported")

    same_parts(vault_root, engine, tmp_path, packets, {}, (turn,), then=purposes)
    assert "Spare ledger" in said[None], said[None]
    assert "Spare ledger" not in said["planning"] and "Spare ledger" not in said[""], (said["planning"], said[""])
