"""Reach: does one recall call serve the pages a question needs, and does one search find them?

Two tools answer the same turn on a frozen vault snapshot, in this process, as the vault owner:
``recall_context`` (one call, ``max_chars`` 8000) and ``search_memory`` (one call, ``limit`` 10). A keyed
case lists the pages or Records rows that the answer needs (``decisive_refs``). The score is the share of
those references that each tool reached, with no model call and no judge.

A decisive reference is a vault-relative page path (or an ``exomem://memory/<uuid>`` reference), or
``records:<collection title>:<natural key>``. For a page, "served" (tier A) means a packet block that
carries page content holds it: a task-context lead, a position or stance item, a turn-slice item, or a
working-set anchor, unit, current-state or recent-context item. "Linked" (tier B) means it is a link
target of a served lead, a pointer or a related page: the packet names it but serves none of its text. For a record key, tier A is any served row of the collection, and tier B is the collection's
manifest page, served as a lead or linked from one. A record key written as ``{"ref": ..., "collection_id": ...,
"item_key": ...}`` names its row: tier A is then that row served, and a served sibling row is tier B, because a
packet that shows a collection's newest rows has not served the row the answer needs. "Found" means search's top 10 holds the page (for a
record key, the manifest page or a row of the collection).

Isolation. The capture sets the vault, state, log and config locations under the private directory
before it imports the product, so a live service's state is never read or written. It copies an optional
Records store into the arm's state with the SQLite backup API from a read-only source. It waits, bounded,
until both tools answer for real, and records that wait; a run that never became ready is invalid and is
never scored. Every artifact goes under one private directory (``private.private_root``), never in a
repository: the turns are real queries.

This module imports nothing from the product at import time, so ``python -m recall_parity reach-capture``
isolates the environment before the product loads.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import math
import os
import shutil
import sqlite3
import statistics
import sys
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

from . import private

RUN_SCHEMA = "recall-parity/reach/1"
SNAPSHOT_DIGEST_VERSION = 2
#: The capture asks for the full reply: the compact one trims each lead's links and drops every block's `missing`
#: entries, and the scorer reads the packet that recall assembled (`recall_packet`), not its compact projection.
RECALL_ARGUMENTS: dict[str, Any] = {"max_chars": 8000, "response_detail": "full"}
#: How long a capture waits for the index to warm, and how often it asks again. Both are options.
DEFAULT_READY_TIMEOUT_S = 1800.0
DEFAULT_POLL_S = 10.0
DEFAULT_RESAMPLES = 10_000
DEFAULT_SEED = 7
#: Packet blocks whose items carry a page's content, so the page counts as served. The packet fixes these names
#: (`working_set.PACKET_BLOCKS`, `context_views`); a list block holds items, a dict block holds `items`.
_CONTENT_BLOCKS = ("positions", "stance", "turn_slice", "anchors", "units", "current_state", "recent_context")
#: Packet blocks that name a page without its content, so the page counts as linked.
_POINTER_BLOCKS = ("pointers", "related")
#: Keys under which a packet item names its page or row.
_REF_KEYS = ("read_ref", "ref", "source_ref")
RECORD_KEY_PREFIX = "records:"
#: Packet `missing` reasons that say a lane ran out of budget or failed, which a slow or starved recall shows as.
#: The packet fixes the names (`working_set`); `lane_truncated` is a cap on a list, not a lane that gave up.
GAP_REASONS = ("budget", "lane_failed")


class ReachError(RuntimeError):
    """A configuration or pre-flight fault; a run that hits one writes nothing it could be scored from."""


def fixed_search_arguments() -> dict[str, Any]:
    """The search arguments every arm gets: the paired instrument's, the top 10 at full detail.

    Only full detail names a page that has no identity by its path.
    """
    from . import capture

    return dict(capture.DEFAULT_ARGUMENTS)


def search_arguments(query: str) -> dict[str, Any]:
    return {**fixed_search_arguments(), "query": query}


def reach_dir(root: Path, run: str, arm: str | None = None) -> Path:
    base = Path(root).resolve() / "reach" / check_name("run", run)
    directory = base if arm is None else base / check_name("arm", arm)
    if directory.resolve() != directory:
        raise ReachError("the reach output path crosses a symlink; choose a different private directory")
    return directory


def check_name(kind: str, value: str) -> str:
    if not private.valid_name(value):
        raise ReachError(f"a {kind} name may hold only letters, digits, '-' and '_'")
    return value


def read_cases(path: Path) -> list[dict[str, Any]]:
    """The cases of a cases file: a list, or an object with a ``cases`` list. Each has ``id`` and ``turn``."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) and "cases" in data else data
    if not isinstance(cases, list) or not cases:
        raise ReachError("the cases file must hold a non-empty list of cases")
    seen: set[str] = set()
    for case in cases:
        if (
            not isinstance(case, dict)
            or not isinstance(case.get("id"), str)
            or not isinstance(case.get("turn"), str)
        ):
            raise ReachError("every case needs a string 'id' and a string 'turn'")
        if case["id"] in seen:
            raise ReachError(f"the case id {case['id']!r} appears twice")
        seen.add(case["id"])
    return cases


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def isolated_environment(
    arm_dir: Path, vault: Path, *, embeddings: bool
) -> Iterator[dict[str, str]]:
    """Point every product location at ``arm_dir`` and the vault at the snapshot, then restore."""
    arm_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    settings = {
        "EVERMATTER_VAULT_PATH": str(vault),
        "EVERMATTER_STATE_ROOT": str(arm_dir / "state"),
        "XDG_STATE_HOME": str(arm_dir / "xdg"),
        "EVERMATTER_LOG_DIR": str(arm_dir / "logs"),
        "EVERMATTER_CONFIG_PATH": str(arm_dir / "config.json"),
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(arm_dir / "leases"),
        "EVERMATTER_WRITER_LEASE_URL": "",
        "EVERMATTER_WRITER_LEASE_TOPOLOGY": "",
        # The lexical profile is the default. A run that asks for embeddings must get them or stop.
        "EVERMATTER_DISABLE_EMBEDDINGS": "" if embeddings else "1",
        # The capture starts the product's own warm-up thread; an inherited switch must not turn it off.
        "EVERMATTER_DISABLE_WARMUP": "",
        # A frozen snapshot has nothing to watch, and the turns are not a query log's business.
        "EVERMATTER_DISABLE_FILE_WATCHER": "1",
        "EVERMATTER_DISABLE_MODE_WATCH": "1",
        "EVERMATTER_DISABLE_QUERY_LOG": "1",
    }
    for name in ("state", "xdg", "logs", "leases"):
        (arm_dir / name).mkdir(exist_ok=True, mode=0o700)
    saved = {name: os.environ.get(name) for name in settings}
    os.environ.update(settings)
    try:
        yield settings
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def copy_records_store(records_db: Path, vault: Path) -> tuple[dict[str, str], str]:
    """Copy a Records store into the arm's state, returning its collections and input digest.

    The source opens read-only and the copy uses the SQLite backup API, so a store a live service holds
    open is read consistently and never written. The copy then opens its writer once, which migrates it to
    this code's schema: a store one schema behind refuses every Records read, and a capture on it would
    measure recall with no Records at all.
    """
    from evermatter import state_paths
    from evermatter.collection_store import connection, schema

    state_paths.ensure_vault_state_dir(vault)
    target = connection.store_path(vault)
    if target.exists():
        raise ReachError("the arm already holds a Records store; artifacts are immutable")
    source = sqlite3.connect(
        f"file:{quote(str(Path(records_db).resolve()))}?mode=ro", uri=True, timeout=30
    )
    copy = sqlite3.connect(str(target))
    try:
        source.backup(copy)
        rows = copy.execute("SELECT collection_id, manifest_path FROM collections").fetchall()
    finally:
        copy.close()
        source.close()
    input_digest = _file_digest(target)
    # The arm owns this copy alone, so its writer needs no lease.
    with connection.open_writer(target, lease_check=lambda: True):
        pass
    version = connection.recorded_schema(target)
    if version != schema.SCHEMA_VERSION:
        raise ReachError(f"the Records store copy is at schema {version}, "
                         f"not {schema.SCHEMA_VERSION}; its reads would all refuse")
    return {str(collection_id): str(path) for collection_id, path in rows}, input_digest


def copy_embedding_index(seed_dir: Path, vault: Path) -> dict[str, str]:
    """Copy the snapshot's semantic index into the arm's state, so every arm searches the same vectors.

    The warm-up loads an index and never builds one, so an embeddings arm needs a seed: an arm-shaped
    directory that `exomem index` filled once under `isolated_environment`. Its serving sidecar is the
    one its active pointer names, else the legacy sidecar. The copy uses the SQLite backup API.

    A state directory is named after its vault's path, and each arm runs on its own copy of the snapshot,
    so the seed's one vault state directory is found by what it holds, not by its name.
    """
    from evermatter import index_paths, state_paths

    target_dir = state_paths.ensure_vault_state_dir(vault)
    held = [
        directory
        for directory in sorted((Path(seed_dir) / "state").glob("*"))
        if (directory / index_paths.ACTIVE_SIDECAR_POINTER).is_file()
        or (directory / index_paths.EMBEDDINGS_SIDECAR).is_file()
    ]
    if len(held) != 1:
        raise ReachError(f"the seed must hold the semantic index of exactly one vault; it holds {len(held)}")
    [source_dir] = held
    pointer = source_dir / index_paths.ACTIVE_SIDECAR_POINTER
    name = index_paths.EMBEDDINGS_SIDECAR
    if pointer.is_file():
        name = pointer.read_text(encoding="utf-8").strip()
        if not index_paths.SPACE_SIDECAR_RE.fullmatch(name):
            raise ReachError("the seed's active embeddings pointer names no sidecar")
    source = source_dir / name
    if not source.is_file():
        raise ReachError("the seed holds no semantic index for this snapshot")
    target = target_dir / name
    if target.exists():
        raise ReachError("the arm already holds a semantic index; artifacts are immutable")
    reader = sqlite3.connect(f"file:{quote(str(source.resolve()))}?mode=ro", uri=True, timeout=30)
    copy = sqlite3.connect(str(target))
    try:
        reader.backup(copy)
    finally:
        copy.close()
        reader.close()
    if pointer.is_file():
        shutil.copyfile(pointer, target_dir / index_paths.ACTIVE_SIDECAR_POINTER)
    return {"seed": str(Path(seed_dir).resolve()), "sidecar": name, "sha256": _file_digest(target)}


class ToolCaller:
    """Calls the product's tools in process, as the vault owner, the way the membench adapter does."""

    def __init__(self, mcp: Any) -> None:
        self._mcp = mcp

    def __call__(self, tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """One timed call. A failure is a recorded outcome with its error kind; nothing is retried."""
        from evermatter.command_surface import mcp_request_context
        from evermatter.governance import principal as principal_module

        started = time.perf_counter()
        error: dict[str, str] | None = None
        result: Any = None
        try:
            # The MCP middleware binds the request's deadline; a call that skips it runs on the shorter REST
            # door budget, which drops recall's later stages (links among them) on a busy host.
            with (
                principal_module.request_scope(principal_module.owner_principal(surface="mcp")),
                mcp_request_context(uuid.uuid4().hex, tool=tool, arguments=arguments),
            ):
                call = asyncio.run(self._mcp.call_tool(tool, dict(arguments), run_middleware=False))
            result = _structured(call)
        except Exception as exc:  # noqa: BLE001 - one failed call is data, never a crash
            error = {"kind": "exception", "detail": f"{type(exc).__name__}: {str(exc)[:300]}"}
        return {
            "ok": error is None,
            "ms": round((time.perf_counter() - started) * 1000, 3),
            "result": result,
            "error": error,
        }


def _structured(call: Any) -> Any:
    structured = getattr(call, "structured_content", None)
    if isinstance(structured, dict):
        return structured
    for content in getattr(call, "content", None) or ():
        text = getattr(content, "text", None)
        if text:
            try:
                return json.loads(text)
            except ValueError:
                return {"text": text}
    return {}


def search_outcome(call_row: Mapping[str, Any]) -> tuple[list[str] | None, str | None]:
    """The ranked references of a search call (a path or a memory ref each), else why it was not a result.

    The envelope is read by the existing capture decoder: warming, degraded and incomplete answers carry
    their own marker, and each is "not a result". A hit names its page by `path`, or by `ref` when the
    page has an identity; a repeat of an earlier reference is not ranked again.
    """
    from . import capture

    if not call_row["ok"]:
        return None, call_row["error"]["kind"]
    adapted = SimpleNamespace(is_error=False, structured_content=call_row["result"], content=())
    hits, kind, detail = capture.decode_hits(adapted)
    if kind is not None:
        return None, f"{kind}:{detail}" if detail else kind
    refs: dict[str, None] = {}
    for hit in hits or ():
        ref = (
            next((hit[key] for key in ("path", "ref") if isinstance(hit.get(key), str)), None)
            if isinstance(hit, dict)
            else None
        )
        if ref:
            refs.setdefault(ref.strip())
    return list(refs), None


def recall_state(call_row: Mapping[str, Any]) -> str | None:
    """Why a recall call is not a real answer yet, else None.

    A recall that abstains because the index is warming or unavailable, or because its budget ran out,
    has not answered; one that abstains because the turn resolved nothing has.
    """
    from evermatter import activation_result

    if not call_row["ok"]:
        return call_row["error"]["kind"]
    packet = call_row["result"]
    if not isinstance(packet, dict):
        return "malformed"
    if packet.get("abstained"):
        abstention = packet.get("abstention")
        reason = abstention.get("reason") if isinstance(abstention, dict) else None
        if reason in (activation_result.INDEX_WARMING, activation_result.UNAVAILABLE):
            return f"abstained:{reason}"
        if "request_budget" in packet:
            return "abstained:request_budget"
    return None


def wait_until_ready(
    call: Callable[[str, Mapping[str, Any]], dict[str, Any]],
    probe_turn: str,
    *,
    timeout_s: float,
    poll_s: float,
) -> dict[str, Any]:
    """Probe both tools until each answers for real, or until the bound; record every probe's state.

    Both probes run on every round, so one tool answering early never ends the wait. The search
    probe asks for timings, which keep the reply's raw `warming` block, so a run that never became
    ready names the components that were still warming.
    """
    started = time.monotonic()
    probes = 0
    search_state: str | None = "not_probed"
    recall_state_: str | None = "not_probed"
    while True:
        probes += 1
        search_row = call("search_memory", {**search_arguments(probe_turn), "include_timings": True})
        _refs, search_state = search_outcome(search_row)
        recall_state_ = recall_state(
            call("recall_context", {"turn": probe_turn, **RECALL_ARGUMENTS})
        )
        waited = time.monotonic() - started
        if search_state is None and recall_state_ is None:
            return _readiness(True, waited, probes, search_state, recall_state_, timeout_s, poll_s)
        if waited + poll_s > timeout_s:
            readiness = _readiness(False, waited, probes, search_state, recall_state_, timeout_s, poll_s)
            readiness["search_warming"] = _warming_components(search_row)
            return readiness
        time.sleep(poll_s)


def _warming_components(call_row: Mapping[str, Any]) -> list[str] | None:
    """The components a search reply names as still warming, or None when it names none."""
    data = call_row.get("result") if call_row.get("ok") else None
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    warming = data.get("warming") if isinstance(data, dict) else None
    components = warming.get("components") if isinstance(warming, dict) else None
    return [str(name) for name in components] if components else None


def _readiness(
    ready: bool,
    waited: float,
    probes: int,
    search: str | None,
    recall: str | None,
    timeout_s: float,
    poll_s: float,
) -> dict[str, Any]:
    return {
        "ready": ready,
        "waited_s": round(waited, 3),
        "probes": probes,
        "timeout_s": timeout_s,
        "poll_s": poll_s,
        "final": {"search_memory": search or "ready", "recall_context": recall or "ready"},
    }


def _capture_cases(call: ToolCaller, cases: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for case in cases:
        recall = call("recall_context", {"turn": case["turn"], **RECALL_ARGUMENTS})
        search = call("search_memory", search_arguments(case["turn"]))
        refs, kind = search_outcome(search)
        rows.append(
            {
                "case_id": case["id"],
                "recall": recall,
                "search": {**search, "refs": refs, "not_a_result": kind},
            }
        )
    return rows


def _embeddings_profile(requested: bool) -> dict[str, Any]:
    """Whether embeddings ran. A lexical run is never labelled as embeddings, and a refused load stops the run."""
    if not requested:
        return {"profile": "lexical", "embeddings": "off"}
    from evermatter import embeddings as embeddings_module

    try:
        embeddings_module.get_model()
    except Exception as exc:  # noqa: BLE001 - any load fault invalidates the run
        raise ReachError(
            f"embeddings were requested but the model could not load ({type(exc).__name__}); "
            "a lexical run must never be labelled as embeddings"
        ) from exc
    return {"profile": "embeddings", "embeddings": "on"}


def check_embedding_seed(vault: Path) -> None:
    """Use the indexer's own freshness check against the arm's snapshot."""
    from evermatter import embeddings

    index = embeddings.get_embedding_index(vault)
    paths = list(index.incremental_file_states())
    if not paths:
        raise ReachError("the embedding seed holds no vectors; index the frozen vault before capture")
    drift = embeddings.index_incremental(vault, dry_run=True, log_fn=lambda _: None)
    if drift["files_to_embed"] or drift["unit_parents_to_embed"] or drift["files_pruned"]:
        raise ReachError("the embedding seed does not match the frozen vault; index that snapshot again")
    # A same-mtime update can refresh parent coverage while leaving passage chunks stale.
    # The dry run established the path set. Compare the actual passages in bounded batches.
    if stale_passages(vault, paths):
        raise ReachError("the embedding seed holds stale passage text; index the frozen vault in a fresh directory")


def stale_passages(vault: Path, paths: list[str], batch_size: int = 128) -> list[str]:
    """The indexed ``paths`` whose stored passages differ from what this checkout's chunker makes of the page now.

    A page that cannot be read or makes no passage counts as stale: its stored passages match nothing.
    """
    from evermatter import embeddings
    from evermatter import find as find_module

    index = embeddings.get_embedding_index(vault)
    stale: list[str] = []
    for start in range(0, len(paths), batch_size):
        expected: dict[str, list[str]] = {}
        for path in paths[start : start + batch_size]:
            page = find_module._CACHE.get(vault / path, vault)
            chunks = embeddings._chunks_for_page(vault, page) if page is not None else None
            if not chunks:
                stale.append(path)
                continue
            expected[path] = chunks
        current = index.verify_transcript_layout(expected, remember=False)
        stale += [path for path in expected if path not in current]
    return stale


def check_embedding_search(vault: Path, turn: str) -> None:
    from evermatter import embeddings

    index = embeddings.get_embedding_index(vault)
    query = embeddings.encode_query(index, turn)
    if not index.search(query, k=1, encoded_for=index.identity):
        raise ReachError("the seed could not serve a semantic hit; index the frozen vault before capture")


def snapshot_digest(vault: Path, *, skip: tuple[str, ...] = ()) -> str:
    """One digest of every file's path and bytes, so arms can show they read the same snapshot wherever it lies."""
    vault = Path(vault)
    if vault.is_symlink() or not vault.is_dir():
        raise ReachError("the snapshot root must be a real directory")
    digest = hashlib.sha256()
    for path in sorted(vault.rglob("*")):
        if path.is_symlink():
            raise ReachError(
                "the vault snapshot contains a symlink; supply a self-contained snapshot"
            )
        relative_path = path.relative_to(vault)
        if relative_path.parts[0] in skip:
            continue
        if path.is_file():
            relative = relative_path.as_posix().encode()
            digest.update(len(relative).to_bytes(8, "big"))
            digest.update(relative)
            digest.update(bytes.fromhex(_file_digest(path)))
    return digest.hexdigest()


def capture_arm(
    root: Path,
    *,
    run: str,
    arm: str,
    vault: Path,
    cases_path: Path,
    records_db: Path | None = None,
    embeddings: bool = False,
    embedding_seed: Path | None = None,
    ready_timeout_s: float = DEFAULT_READY_TIMEOUT_S,
    poll_s: float = DEFAULT_POLL_S,
) -> dict[str, Any]:
    """Capture one arm's recall and search answers for every case, and write its manifest last."""
    source_vault = Path(vault).resolve()
    if not source_vault.is_dir():
        raise ReachError("the snapshot directory does not exist")
    cases_bytes = Path(cases_path).read_bytes()
    cases = read_cases(cases_path)
    arm_dir = private.private_root(reach_dir(root, run, arm))
    if arm_dir.is_relative_to(source_vault):
        raise ReachError("put the private output directory outside the vault snapshot")
    if embeddings != (embedding_seed is not None):
        raise ReachError("an embeddings run requires a seed, and a lexical run cannot use one")
    try:
        arm_dir.mkdir(parents=True, mode=0o700)
    except FileExistsError as error:
        raise ReachError("this run and arm already exist; artifacts are immutable") from error

    created = dt.datetime.now(dt.UTC)
    try:
        # The product writes into the vault it serves (governance receipts, for one), so each arm runs
        # on its own copy and the snapshot that every arm shares stays as it was taken.
        vault = arm_dir / "vault"
        shutil.copytree(source_vault, vault, symlinks=True)
        snapshot_sha256 = snapshot_digest(vault)
        with isolated_environment(arm_dir, vault, embeddings=embeddings) as settings:
            from evermatter import embeddings as embeddings_module
            from evermatter import find as find_module
            from evermatter import state_migration

            # Start-up writes the first state manifest only while the arm's state is empty; a copied
            # semantic index would make it refuse as unmigrated state, so the manifest comes first.
            state_migration.bootstrap_fresh_state(vault)
            collections, records_input_sha256 = (
                copy_records_store(records_db, vault) if records_db is not None else (None, None)
            )
            resolver = build_resolver(vault, collections)
            seeded = (
                copy_embedding_index(embedding_seed, vault) if embedding_seed is not None else None
            )
            find_module.clear_cache()
            embeddings_module.clear_embedding_indexes()
            if seeded is not None:
                check_embedding_seed(vault)
            profile = _embeddings_profile(embeddings)
            from evermatter.server import build_server

            call = ToolCaller(build_server(require_auth=False))
            # In process there is no service start-up: the catalogue and the recall caches warm only
            # when the product's own warm-up runs, so the capture starts it and then waits on it.
            from evermatter import warmup

            stop = threading.Event()
            warm = warmup.start_background(vault, stop)
            try:
                # The tools answer while warm-up still builds its caches, and a lane that reads them
                # would then report itself failed. So the capture first waits for the whole warm-up,
                # inside the same bound, and only then probes both tools.
                started = time.monotonic()
                warm.join(timeout=ready_timeout_s)
                # The service builds the graph sidecar through its rebuild coordinator; the product
                # warm-up only adopts a graph snapshot it inherits, and an arm inherits none. Without
                # a graph, recall serves every lead with no links and no backlinks, so the capture
                # builds it before anything reads it.
                from evermatter import epistemic_graph

                graph_ready: bool | None = None
                if epistemic_graph.graph_enabled() and not warm.is_alive():
                    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
                    graph_ready = epistemic_graph.sidecar_path(vault).exists()
                # The service schedules the private-identity inventory on its first recall turn, only
                # in a managed runtime (`working_set_runtime.ensure_index`). This in-process runtime
                # is unmanaged, so the capture warms it; without it, search's dataset-value lane
                # reports warming for as long as the run lasts.
                from evermatter import reserved_paths

                reserved_paths.schedule_identity_catalogue_warm(vault)
                identity_ready = reserved_paths.await_identity_catalogue_warm(
                    vault, max(0.0, ready_timeout_s - (time.monotonic() - started))
                )
                warm_s = time.monotonic() - started
                readiness = wait_until_ready(
                    call, cases[0]["turn"], timeout_s=max(0.0, ready_timeout_s - warm_s), poll_s=poll_s
                )
                readiness["warmup"] = {
                    "finished": not warm.is_alive(),
                    "graph": graph_ready,
                    "identity_inventory": identity_ready,
                    "waited_s": round(warm_s, 3),
                }
                if warm.is_alive() or graph_ready is False or not identity_ready:
                    readiness["ready"] = False
                if readiness["ready"] and seeded is not None:
                    check_embedding_search(vault, cases[0]["turn"])
                rows = _capture_cases(call, cases) if readiness["ready"] else []
            finally:
                stop.set()
                warm.join(timeout=60)
    except BaseException:
        # This call created the directory and wrote no result into it yet, so a rerun may reuse the name.
        shutil.rmtree(arm_dir, ignore_errors=True)
        raise
    with private.open_new(arm_dir / "captures.jsonl") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    manifest = {
        "schema": RUN_SCHEMA,
        "run": run,
        "arm": arm,
        "valid": bool(readiness["ready"]),
        "invalid_reason": None
        if readiness["ready"]
        else "the warm-up or the probes did not finish within the bound; nothing is scored",
        "created_utc": created.isoformat(timespec="seconds"),
        "finished_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "vault": str(source_vault),
        "snapshot_sha256": snapshot_sha256,
        "snapshot_digest_version": SNAPSHOT_DIGEST_VERSION,
        "reference_map": asdict(resolver),
        "cases_sha256": hashlib.sha256(cases_bytes).hexdigest(),
        "case_ids": [case["id"] for case in cases],
        "recall_arguments": RECALL_ARGUMENTS,
        "search_arguments": fixed_search_arguments(),
        **profile,
        "readiness": readiness,
        "records_store_copied": records_db is not None,
        "records_collections": collections,
        "records_input_sha256": records_input_sha256,
        "embedding_seed": seeded,
        "environment": sorted(settings),
        "calls": {"recall_context": len(rows), "search_memory": len(rows)},
    }
    private.write_json(arm_dir / "manifest.json", manifest)
    return manifest


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def paired_resolver(
    root: Path, run: str, arms: Mapping[str, Arm], *, records_variant: bool, cases_sha256: str | None = None
) -> Resolver:
    """Verify paired inputs and resolve references against the captured view."""
    base, cand = [arm.manifest for arm in arms.values()]
    expected_cases = cases_sha256 if cases_sha256 is not None else base["cases_sha256"]
    for name, arm in arms.items():
        if arm.manifest["cases_sha256"] != expected_cases:
            raise ReachError(f"arm {name} was captured against a different cases file")
    if base.get("records_collections") != cand.get("records_collections"):
        raise ReachError("the two arms were captured with different Records collection coverage")
    base_records, cand_records = base.get("records_input_sha256"), cand.get("records_input_sha256")
    if bool(base_records) != bool(cand_records):
        raise ReachError("both arms must record the Records input digest when either arm does")
    if base_records and cand_records and base_records != cand_records and not records_variant:
        raise ReachError("the Records snapshots differ; use --records-variant to compare that change")
    seed_digests = {
        (arm.manifest.get("embedding_seed") or {}).get("sha256")
        for arm in arms.values()
        if arm.manifest["profile"] == "embeddings"
    }
    if None in seed_digests or len(seed_digests) > 1:
        raise ReachError("embeddings arms must name the same index seed digest")
    digests = {arm.manifest.get("snapshot_sha256") for arm in arms.values()}
    versions = {arm.manifest.get("snapshot_digest_version", 1) for arm in arms.values()}
    if len(versions) != 1:
        raise ReachError("the two arms used different snapshot digest versions")
    if len(digests) != 1:
        raise ReachError("the two arms were captured against different snapshots")
    [digest] = digests
    if digest is None or versions != {SNAPSHOT_DIGEST_VERSION}:
        raise ReachError("these arms lack a current vault fingerprint; recapture both arms")
    base_map, cand_map = base.get("reference_map"), cand.get("reference_map")
    if base_map != cand_map:
        raise ReachError("the two arms recorded different reference maps")
    if base_map is not None:
        return Resolver(
            base_map["ids"], base_map["manifests"],
            {title: tuple(ids) for title, ids in base_map["titles"].items()},
        )
    candidates = [Path(arm.manifest["vault"]) for arm in arms.values()]
    candidates += [reach_dir(root, run, name) / "vault" for name in arms]
    for candidate in dict.fromkeys(candidates):
        if candidate.is_dir() and snapshot_digest(candidate) == digest:
            return build_resolver(candidate, base.get("records_collections"))
    raise ReachError("the vault snapshot that resolves these legacy references changed or is unavailable")


@dataclass(frozen=True, slots=True)
class Arm:
    manifest: dict[str, Any]
    rows: dict[str, dict[str, Any]]


def load_arm(root: Path, run: str, arm: str) -> Arm:
    directory = reach_dir(root, run, arm)
    manifest = private.read_json(directory / "manifest.json")
    if not manifest.get("valid"):
        raise ReachError(
            f"arm {arm} is invalid ({manifest.get('invalid_reason')}); it is never scored"
        )
    rows = {row["case_id"]: row for row in private.read_jsonl(directory / "captures.jsonl")}
    return Arm(manifest, rows)


def page_ids(vault: Path) -> dict[str, str]:
    """The vault-relative path of every page that carries an identity, by that identity."""
    from evermatter import memory_refs
    from evermatter import vault as vault_module

    found: dict[str, str] = {}
    for path in vault_module.walk_vault_md(vault):
        with path.open("rb") as stream:
            header = vault_module.read_frontmatter_header(stream, 65536)
        frontmatter, _body, _ = vault_module.parse_frontmatter(header.decode("utf-8", "replace"))
        identity = memory_refs.read_identity(frontmatter).id
        if identity is not None:
            found[identity] = path.relative_to(vault).as_posix()
    return found


def page_key(path: str) -> str:
    """A page path as the references compare it: no managed root, no anchor, no ``.md``."""
    from evermatter.kbdir import managed_relative

    return managed_relative(path.strip().split("#", 1)[0]).removesuffix(".md")


@dataclass(slots=True)
class Resolver:
    """Turns the references a packet or a case holds into page keys and collection ids."""

    ids: Mapping[str, str]
    #: Collection id -> manifest page key.
    manifests: Mapping[str, str]
    #: Collection title key -> collection ids.
    titles: Mapping[str, tuple[str, ...]]

    def page(self, ref: str) -> str | None:
        from evermatter import memory_refs

        identity = memory_refs.parse_memory_ref(ref)
        if identity is not None:
            path = self.ids.get(identity)
            return page_key(path) if path is not None else None
        return page_key(ref) if ref.strip() else None

    def row(self, ref: str) -> str | None:
        """The collection id of a canonical Records or Planning row reference, else None."""
        from evermatter import structured_collections

        parsed = structured_collections.parse_row_ref(ref)
        return parsed[1] if parsed is not None else None


def build_resolver(vault: Path, collections: Mapping[str, str] | None) -> Resolver:
    from evermatter import vault as vault_module

    vault = vault.resolve()
    manifests: dict[str, str] = {}
    titles: dict[str, list[str]] = {}
    for cid, path in (collections or {}).items():
        relative = Path(path)
        file = vault / relative
        if relative.is_absolute() or ".." in relative.parts or not file.resolve().is_relative_to(vault):
            raise ReachError("a Records manifest path escapes the frozen vault")
        manifests[cid] = page_key(path)
        if file.is_file():
            data, _guard = vault_module.read_guarded_bytes(vault, file)
            title = vault_module.display_title_from_bytes(data, path)
            if title:
                titles.setdefault(vault_module.title_key(title), []).append(cid)
    return Resolver(page_ids(vault), manifests, {key: tuple(ids) for key, ids in titles.items()})


@dataclass(slots=True)
class Served:
    """What one recall packet served, in page keys and collection ids."""

    leads: list[str] = field(default_factory=list)  # task-context leads, in served order
    stances: set[str] = field(default_factory=set)  # items of the other content blocks
    linked: set[str] = field(default_factory=set)  # link targets of served leads, pointers, related pages
    rows: set[str] = field(default_factory=set)  # collections with a served row, in any block
    row_keys: set[tuple[str, str]] = field(default_factory=set)  # (collection id, item key) of each served row
    unverified_rows: set[str] = field(default_factory=set)  # collections with rows that omit a stable identity
    linked_rows: set[str] = field(default_factory=set)

    @property
    def served(self) -> set[str]:
        return set(self.leads) | self.stances


def _first_page(item: Mapping[str, Any], resolver: Resolver) -> str | None:
    for key in _REF_KEYS:
        value = item.get(key)
        if isinstance(value, str) and resolver.row(value) is None:
            page = resolver.page(value)
            if page is not None:
                return page
    return None


def _record_row_ref(value: Any, served: Served) -> bool:
    """Record a row's identity after the caller identifies the packet field that carries it."""
    from evermatter import structured_collections

    parsed = structured_collections.parse_row_ref(value) if isinstance(value, str) else None
    if parsed is None:
        return False
    served.rows.add(parsed[1])
    served.row_keys.add((parsed[1], parsed[2]))
    return True


def _record_content_ref(item: Mapping[str, Any], served: Served) -> None:
    for key in _REF_KEYS:
        if _record_row_ref(item.get(key), served):
            return


def _record_block_rows(packet: Mapping[str, Any], served: Served, resolver: Resolver) -> None:
    from evermatter import memory_refs

    collections_by_path = {path: cid for cid, path in resolver.manifests.items()}
    # The recall packet fixes these two block and row-list names.
    for name, row_list in (("records", "rows"), ("subject_records", "newest")):
        block = packet.get(name)
        entries = _block_items(block.get("entries")) if isinstance(block, dict) else ()
        for entry in entries:
            collection = entry.get("collection")
            ref = collection.get("ref") if isinstance(collection, dict) else None
            identity = None
            if isinstance(ref, str):
                identity = memory_refs.parse_memory_ref(ref) or collections_by_path.get(page_key(ref))
            for row in _block_items(entry.get(row_list)):
                if not _record_row_ref(row.get("ref"), served) and identity is not None:
                    # The rendered natural key can be truncated or join several fields. It proves
                    # collection reach, but cannot identify an exact stored item.
                    served.rows.add(identity)
                    served.unverified_rows.add(identity)


def _block_items(block: Any) -> list[Mapping[str, Any]]:
    """A packet block's items: a list block is its items; a dict block keeps them under `items`."""
    items = block.get("items") if isinstance(block, dict) else block
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def served_by(packet: Any, resolver: Resolver) -> Served:
    served = Served()
    if not isinstance(packet, dict):
        return served
    task = packet.get("task_context")
    for lead in (task.get("candidates") if isinstance(task, dict) else None) or ():
        if not isinstance(lead, dict):
            continue
        page = _first_page(lead, resolver)
        if page is not None:
            served.leads.append(page)
        _record_content_ref(lead, served)
        for link in lead.get("links") or ():
            target = link.get("target_ref") if isinstance(link, dict) else None
            if not isinstance(target, str):
                continue
            collection = resolver.row(target)
            if collection is not None:
                served.linked_rows.add(collection)
            elif (linked := resolver.page(target)) is not None:
                served.linked.add(linked)
    for name in _CONTENT_BLOCKS:
        for item in _block_items(packet.get(name)):
            if (page := _first_page(item, resolver)) is not None:
                served.stances.add(page)
            _record_content_ref(item, served)
    for name in _POINTER_BLOCKS:
        for item in _block_items(packet.get(name)):
            if (page := _first_page(item, resolver)) is not None:
                served.linked.add(page)
    _record_block_rows(packet, served, resolver)
    return served


@dataclass(frozen=True, slots=True)
class Reference:
    """One decisive reference, resolved: a page key, or the collections a record key names."""

    text: str
    page: str | None = None
    collections: tuple[str, ...] = ()
    unmapped: bool = False
    record_key: bool = False
    item_key: str | None = None  # the decisive row, when the case names it


def decisive(case: Mapping[str, Any], resolver: Resolver) -> list[Reference]:
    from evermatter import structured_collections
    from evermatter import vault as vault_module

    out: list[Reference] = []
    for raw in case.get("decisive_refs") or ():
        text = raw if isinstance(raw, str) else str(raw.get("ref") or raw.get("source") or "")
        if text.startswith(RECORD_KEY_PREFIX):
            # `records:<collection title>:<natural key>`; the title must not hold a colon.
            title = text.split(":", 2)[1]
            ids = resolver.titles.get(
                vault_module.title_key(unicodedata.normalize("NFC", title)), ()
            )
            row = None
            if isinstance(raw, Mapping) and ("item_key" in raw or "collection_id" in raw):
                row, collection = raw.get("item_key"), raw.get("collection_id")
                message = "an exact Records reference needs a valid collection_id and item_key"
                if not isinstance(collection, str) or not isinstance(row, str):
                    raise ReachError(message)
                try:
                    ref = structured_collections.record_ref(collection, row)
                except ValueError as error:
                    raise ReachError(message) from error
                identity = structured_collections.parse_record_ref(ref)
                assert identity is not None, "the Records writer emits a parseable reference"
                collection, row = identity
                ids = (collection,)
            out.append(Reference(text, collections=ids, unmapped=not ids, record_key=True,
                                 item_key=row))
        else:
            page = resolver.page(text)
            out.append(Reference(text, page=page, unmapped=page is None))
    return out


def tiers(reference: Reference, served: Served, resolver: Resolver) -> tuple[bool, bool]:
    """Whether the reference is served (A) and whether it is served or linked (A or B)."""
    if reference.page is not None:
        a = reference.page in served.served
        return a, a or reference.page in served.linked
    sibling = any(cid in served.rows for cid in reference.collections)
    if reference.item_key is None:
        a, sibling = sibling, False
    else:
        a = any((cid, reference.item_key) in served.row_keys for cid in reference.collections)
    manifests = {
        resolver.manifests[cid] for cid in reference.collections if cid in resolver.manifests
    }
    b = sibling or bool(manifests & (served.linked | set(served.leads)))
    return a, a or b


def found(reference: Reference, search_refs: Sequence[str], resolver: Resolver) -> bool:
    """Whether search's top results hold the page, or for a record key the manifest or a row of the collection."""
    pages = {
        key
        for ref in search_refs
        if resolver.row(ref) is None and (key := resolver.page(ref)) is not None
    }
    if reference.page is not None:
        return reference.page in pages
    manifests = {
        resolver.manifests[cid] for cid in reference.collections if cid in resolver.manifests
    }
    rows = {collection for ref in search_refs if (collection := resolver.row(ref)) is not None}
    return bool(manifests & pages) or bool(set(reference.collections) & rows)


def recall_packet(call_row: Mapping[str, Any]) -> Any:
    """The packet a captured recall call assembled, or None when the call failed.

    A full reply carries what its compact projection leaves out (a lead's link fields, a block's `missing`) under
    `diagnostics`; the product's own `expand` puts it back.
    """
    if not call_row["ok"]:
        return None
    from evermatter import recall_summary

    result = call_row["result"]
    return recall_summary.expand(result) if isinstance(result, dict) else result


def missing_entries(packet: Any) -> list[tuple[str, str]]:
    """The `(role, reason)` of each `missing` entry of a packet, its own and each block's, as the reply summary
    reads them; a failed call or a malformed entry has none."""
    if not isinstance(packet, dict):
        return []
    lists = [packet.get("missing")]
    lists += [block.get("missing") for block in packet.values() if isinstance(block, dict)]
    return [
        (str(entry.get("role")), str(entry.get("reason")))
        for entries in lists
        for entry in (entries if isinstance(entries, list) else ())
        if isinstance(entry, dict)
    ]


def arm_health(arm: Arm, case_ids: Sequence[str]) -> dict[str, Any]:
    """What a no-regression gate reads about one arm's recall calls: latency and the packets that ran out of budget.

    Latency is client-side wall clock over the arm's successful calls (the shared `latency_summary`), with the
    slowest call beside it; failed calls are counted by kind and have no latency. A gap packet has a `missing`
    entry whose reason is in `GAP_REASONS`.
    """
    from .scoring import latency_summary

    calls = [arm.rows[case_id]["recall"] for case_id in case_ids]
    latency = latency_summary(
        [{"ok": call["ok"], "latency_ms": call["ms"], "error": call["error"]} for call in calls]
    )
    ok_ms = [call["ms"] for call in calls if call["ok"]]
    latency["max_ms"] = round(max(ok_ms), 3) if ok_ms else None
    gap_cases = [
        case_id
        for case_id in case_ids
        if any(
            reason in GAP_REASONS
            for _role, reason in missing_entries(recall_packet(arm.rows[case_id]["recall"]))
        )
    ]
    return {
        "recall_scope": "every recall call of the cases file, scored or not",
        "recall_latency": latency,
        "recall_gaps": {
            "reasons": list(GAP_REASONS),
            "packets": len(gap_cases),
            "case_ids": gap_cases,
        },
    }


def _share(hits: int, total: int) -> float:
    return hits / total


def _arm_row(
    arm: Arm, case: Mapping[str, Any], refs: list[Reference], resolver: Resolver
) -> dict[str, Any]:
    captured = arm.rows[case["id"]]
    packet = recall_packet(captured["recall"])
    served = served_by(packet, resolver)
    outcomes = [tiers(ref, served, resolver) for ref in refs]
    record_outcomes = [
        outcome for ref, outcome in zip(refs, outcomes, strict=True) if ref.record_key
    ]
    search_refs = captured["search"].get("refs") or []
    n = len(refs)
    return {
        "recall_a": _share(sum(a for a, _ in outcomes), n),
        "recall_ab": _share(sum(ab for _, ab in outcomes), n),
        "search_found": _share(sum(found(ref, search_refs, resolver) for ref in refs), n),
        # Tier B read alone for record keys: the collection's manifest is named and no row is served.
        "record_keys": len(record_outcomes),
        "record_keys_served": sum(a for a, _ in record_outcomes),
        "record_keys_linked_only": sum(ab and not a for a, ab in record_outcomes),
        "record_keys_identity_unverified": sum(
            ref.item_key is not None and not a and bool(served.unverified_rows.intersection(ref.collections))
            for ref, (a, _) in zip(refs, outcomes, strict=True)
        ),
        "recall_error": None if captured["recall"]["ok"] else captured["recall"]["error"]["kind"],
        "recall_abstained": bool(isinstance(packet, dict) and packet.get("abstained")),
        "search_not_a_result": captured["search"].get("not_a_result"),
    }


def _stat(values: list[float], seed: int, resamples: int) -> dict[str, Any]:
    from .scoring import percentile_bootstrap_ci

    if not values:
        return {"cases": 0, "mean": None, "ci95": None}
    low, high = percentile_bootstrap_ci(values, seed=seed, resamples=resamples)
    return {"cases": len(values), "mean": statistics.fmean(values), "ci95": [low, high]}


def _latency_ratio(rows: list[dict[str, Any]], base: str, cand: str) -> dict[str, Any]:
    """Recall latency, changed against base, per query: the geometric mean of the ratios with its 95% interval.

    A ratio is taken per query so that each query's own cost cancels; the arms run one after the other, so host
    load that drifts between the runs stays in every ratio, and the gate repeats both arms in the opposite order
    when the interval is not decisive. The mean is over log ratios, so one slow query cannot dominate. A query
    that failed in either arm has no ratio.
    """
    from .scoring import percentile_bootstrap_ci

    logs = [
        math.log(row["recall_ms"][cand] / row["recall_ms"][base])
        for row in rows
        if all(row["recall_ok"].values()) and row["recall_ms"].get(base) and row["recall_ms"].get(cand)
    ]
    if not logs:
        return {"queries": 0, "geometric_mean": None, "ci95": None}
    low, high = percentile_bootstrap_ci(logs, seed=0)
    return {
        "queries": len(logs),
        "geometric_mean": math.exp(statistics.fmean(logs)),
        "ci95": [math.exp(low), math.exp(high)],
    }


def score_reach(
    root: Path,
    run: str,
    cases_path: Path,
    *,
    base: str,
    cand: str,
    seed: int = DEFAULT_SEED,
    resamples: int = DEFAULT_RESAMPLES,
    records_variant: bool = False,
) -> dict[str, Any]:
    """Per-case and per-arm reach shares, and the paired differences ``cand`` minus ``base``."""
    if base == cand:
        raise ReachError("--base and --cand must name two different arms")
    arms = {name: load_arm(root, run, name) for name in (base, cand)}
    cases = read_cases(cases_path)
    sha = hashlib.sha256(Path(cases_path).read_bytes()).hexdigest()
    resolver = paired_resolver(root, run, arms, cases_sha256=sha, records_variant=records_variant)

    scored: list[dict[str, Any]] = []
    undecided = no_refs = 0
    unmapped: list[str] = []
    for case in cases:
        if case.get("ambiguous"):
            undecided += 1
            continue
        refs = decisive(case, resolver)
        if not refs:
            no_refs += 1
            continue
        unmapped.extend(f"{case['id']}" for ref in refs if ref.unmapped)
        scored.append(
            {
                "case_id": case["id"],
                "decisive_refs": len(refs),
                **{name: _arm_row(arm, case, refs, resolver) for name, arm in arms.items()},
            }
        )

    def column(arm: str, metric: str) -> list[float]:
        return [row[arm][metric] for row in scored]

    def paired(metric: str) -> dict[str, Any]:
        return _stat(
            [c - b for c, b in zip(column(cand, metric), column(base, metric), strict=True)],
            seed,
            resamples,
        )

    base_vs_search = {
        "recall_a_minus_search_found": _stat(
            [
                a - s
                for a, s in zip(column(base, "recall_a"), column(base, "search_found"), strict=True)
            ],
            seed,
            resamples,
        ),
        "recall_ab_minus_search_found": _stat(
            [
                a - s
                for a, s in zip(
                    column(base, "recall_ab"), column(base, "search_found"), strict=True
                )
            ],
            seed,
            resamples,
        ),
    }
    return {
        "schema": RUN_SCHEMA + "/score",
        "run": run,
        "difference": f"{cand} minus {base}",
        "records_comparison": _records_comparison(arms, records_variant),
        "bootstrap": {
            "method": "percentile, cases resampled with replacement",
            "resamples": resamples,
            "seed": seed,
            "confidence": 0.95,
        },
        "coverage": {
            "cases": len(cases),
            "scored": len(scored),
            "undecided_ambiguous": undecided,
            "no_decisive_refs": no_refs,
            "references_unmapped": len(unmapped),
            "cases_with_unmapped_references": len(set(unmapped)),
            "note": "an unmapped reference (a record key whose collection is not in the Records copy, or a "
            "memory ref with no page) counts as not reached",
            "recall_errors": {
                name: sum(bool(row[name]["recall_error"]) for row in scored) for name in arms
            },
            "recall_abstained": {
                name: sum(row[name]["recall_abstained"] for row in scored) for name in arms
            },
            "search_not_a_result": {
                name: sum(bool(row[name]["search_not_a_result"]) for row in scored) for name in arms
            },
        },
        "arms": {
            name: {
                "profile": arm.manifest["profile"],
                **{
                    metric: _stat(column(name, metric), seed, resamples)["mean"]
                    for metric in ("recall_a", "recall_ab", "search_found")
                },
                "record_keys": {
                    "scope": "decisive record keys of the scored cases; exact credit requires stable row identity",
                    **{
                        metric: sum(row[name][f"record_keys{suffix}"] for row in scored)
                        for metric, suffix in (
                            ("total", ""),
                            ("served", "_served"),
                            ("linked_only", "_linked_only"),
                            ("identity_unverified", "_identity_unverified"),
                        )
                    },
                },
                **arm_health(arm, [case["id"] for case in cases]),
            }
            for name, arm in arms.items()
        },
        "paired": {metric: paired(metric) for metric in ("recall_a", "recall_ab", "search_found")},
        "base_recall_vs_base_search": base_vs_search,
        "per_case": scored,
    }


def _records_comparison(arms: Mapping[str, Arm], variant: bool) -> dict[str, Any]:
    return {
        "variant_declared": variant,
        "inputs": {
            name: {
                "store_copied": arm.manifest.get("records_store_copied"),
                "input_sha256": arm.manifest.get("records_input_sha256"),
            }
            for name, arm in arms.items()
        },
    }


def stability(
    root: Path, run: str, cases_path: Path, *, base: str, cand: str, records_variant: bool = False
) -> dict[str, Any]:
    """For a control set without keys: how many of the base arm's served leads the candidate still serves."""
    if base == cand:
        raise ReachError("--base and --cand must name two different arms")
    arms = {name: load_arm(root, run, name) for name in (base, cand)}
    cases = read_cases(cases_path)
    resolver = paired_resolver(root, run, arms, records_variant=records_variant)
    case_ids = [case["id"] for case in cases]
    for name, arm in arms.items():
        if missing := set(case_ids).difference(arm.rows):
            raise ReachError(f"arm {name} did not capture control case {min(missing)!r}")

    rows: list[dict[str, Any]] = []
    for case in cases:
        packets = {name: arm.rows[case["id"]]["recall"] for name, arm in arms.items()}
        leads = {
            name: dict.fromkeys(served_by(recall_packet(row), resolver).leads)
            for name, row in packets.items()
        }
        dropped = [lead for lead in leads[base] if lead not in leads[cand]]
        rows.append(
            {
                "case_id": case["id"],
                "base_leads": len(leads[base]),
                "retained": None if not leads[base] else 1 - len(dropped) / len(leads[base]),
                "dropped_leads": dropped,
                "packet_bytes": {
                    name: len(json.dumps(row["result"], sort_keys=True).encode("utf-8"))
                    for name, row in packets.items()
                },
                "recall_ms": {name: row["ms"] for name, row in packets.items()},
                "recall_ok": {name: bool(row["ok"]) for name, row in packets.items()},
                "missing": {
                    name: [f"{role}:{reason}" for role, reason in missing_entries(recall_packet(row))]
                    for name, row in packets.items()
                },
            }
        )
    measured = [row["retained"] for row in rows if row["retained"] is not None]
    return {
        "schema": RUN_SCHEMA + "/stability",
        "run": run,
        "difference": f"{cand} against {base}",
        "records_comparison": _records_comparison(arms, records_variant),
        "coverage": {
            "cases": len(rows),
            "with_base_leads": len(measured),
            "without_base_leads": len(rows) - len(measured),
        },
        "retained_share": {
            "mean": statistics.fmean(measured) if measured else None,
            "median": statistics.median(measured) if measured else None,
            "minimum": min(measured) if measured else None,
        },
        "latency_ratio": _latency_ratio(rows, base, cand),
        "dropped_leads_total": sum(len(row["dropped_leads"]) for row in rows),
        "packet_bytes_mean": {
            name: statistics.fmean(row["packet_bytes"][name] for row in rows)
            for name in (base, cand)
        },
        "arms": {
            name: arm_health(arm, case_ids) for name, arm in arms.items()
        },
        "per_case": rows,
    }


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _capture_command(args: argparse.Namespace) -> int:
    root = private.private_root(args.private_dir)
    manifest = capture_arm(
        root,
        run=args.run,
        arm=args.arm,
        vault=Path(args.vault),
        cases_path=Path(args.cases),
        records_db=Path(args.records_db) if args.records_db else None,
        embeddings=args.embeddings,
        embedding_seed=Path(args.embedding_seed) if args.embedding_seed else None,
        ready_timeout_s=args.ready_timeout,
        poll_s=args.poll,
    )
    print(
        json.dumps(
            {
                "valid": manifest["valid"],
                "profile": manifest["profile"],
                "readiness": manifest["readiness"],
                "calls": manifest["calls"],
            },
            indent=2,
        )
    )
    return 0 if manifest["valid"] else 3


def _write_report(root: Path, run: str, name: str, report: dict[str, Any]) -> Path:
    path = private.private_root(reach_dir(root, run)) / name
    if path.is_symlink():
        raise ReachError("the report path is a symlink; choose a different private directory")
    private.write_json(path, report, overwrite=True)
    return path


def _score_command(args: argparse.Namespace) -> int:
    root = private.private_root(args.private_dir)
    report = score_reach(
        root,
        args.run,
        Path(args.cases),
        base=args.base,
        cand=args.cand,
        seed=args.seed,
        resamples=args.resamples,
        records_variant=args.records_variant,
    )
    path = _write_report(root, args.run, f"score-{args.base}-vs-{args.cand}.json", report)
    print(
        json.dumps(
            {
                key: report[key]
                for key in (
                    "difference",
                    "records_comparison",
                    "coverage",
                    "arms",
                    "paired",
                    "base_recall_vs_base_search",
                )
            },
            indent=2,
        )
    )
    print(f"report: {path}")
    return 0


def _stability_command(args: argparse.Namespace) -> int:
    root = private.private_root(args.private_dir)
    report = stability(
        root, args.run, Path(args.cases), base=args.base, cand=args.cand, records_variant=args.records_variant
    )
    path = _write_report(root, args.run, f"stability-{args.base}-vs-{args.cand}.json", report)
    print(
        json.dumps(
            {
                key: report[key]
                for key in (
                    "difference",
                    "records_comparison",
                    "coverage",
                    "retained_share",
                    "dropped_leads_total",
                    "packet_bytes_mean",
                )
            },
            indent=2,
        )
    )
    print(f"report (it lists every dropped lead): {path}")
    return 0


def add_commands(commands: Any) -> None:
    """Register the reach subcommands on an argparse subparsers object."""

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument("--private-dir", required=True, help="directory for every artifact")
        command.add_argument(
            "--run", required=True, help="run name: both arms of one comparison share it"
        )
        command.add_argument(
            "--cases", required=True, help="CASES.json; keys stay with the evaluator"
        )

    def pair(command: argparse.ArgumentParser) -> None:
        command.add_argument("--base", required=True, help="the baseline arm name")
        command.add_argument("--cand", required=True, help="the candidate arm name")
        command.add_argument("--records-variant", action="store_true", help="compare a deliberate change to the Records snapshot")

    capture_cmd = commands.add_parser(
        "reach-capture", help="capture recall and search for every case, in process"
    )
    common(capture_cmd)
    capture_cmd.add_argument("--arm", required=True)
    capture_cmd.add_argument("--vault", required=True, help="frozen vault snapshot; never written")
    capture_cmd.add_argument(
        "--records-db", default=None, help="a Records SQLite store to copy into the arm"
    )
    capture_cmd.add_argument(
        "--embeddings",
        action="store_true",
        help="run the semantic lane; refuses if the model cannot load",
    )
    capture_cmd.add_argument(
        "--embedding-seed",
        default=None,
        help="with --embeddings, an arm-shaped directory that `exomem index` filled once; its index is copied",
    )
    capture_cmd.add_argument(
        "--ready-timeout",
        type=float,
        default=DEFAULT_READY_TIMEOUT_S,
        help="seconds to wait for the index",
    )
    capture_cmd.add_argument(
        "--poll", type=float, default=DEFAULT_POLL_S, help="seconds between readiness probes"
    )
    capture_cmd.set_defaults(handler=_capture_command)

    score_cmd = commands.add_parser(
        "reach-score", help="score two arms' reach against the case keys"
    )
    common(score_cmd)
    pair(score_cmd)
    score_cmd.add_argument("--seed", type=int, default=DEFAULT_SEED)
    score_cmd.add_argument("--resamples", type=int, default=DEFAULT_RESAMPLES)
    score_cmd.set_defaults(handler=_score_command)

    stability_cmd = commands.add_parser(
        "reach-stability", help="how many base leads the candidate still serves"
    )
    common(stability_cmd)
    pair(stability_cmd)
    stability_cmd.set_defaults(handler=_stability_command)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="recall_parity", description=__doc__)
    add_commands(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (ReachError, private.PrivateDirError, ValueError, OSError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2
