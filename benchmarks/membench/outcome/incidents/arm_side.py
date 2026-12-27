"""The half of an incident session that runs as the arm's own product code.

The runner starts this file with the arm's ``PYTHONPATH``, so the arm's own writer, guidance text,
frontmatter parser and status registry seed the vault and read the seeded note back. The runner
never parses a note itself.

    python arm_side.py seed VAULT WORK [--no-instruction] [--level LEVEL]  # note JSON, list of notes or null on stdin; places WORK/CLAUDE.md for LEVEL unless told not to; prints the probe of each
    python arm_side.py seed_sources VAULT WORK  # list of Sources on stdin; captures each; prints the receipts
    python arm_side.py seed_collections VAULT   # list of collections on stdin; creates each; prints the pages written
    python arm_side.py seed_plans VAULT         # list of plans on stdin; creates each Planning collection and its items; prints them
    python arm_side.py break_plan_values VAULT  # makes the vault's Planning status registry unreadable
    python arm_side.py prominence LEVEL         # sets the capture prominence; prints the level the arm then resolves
    python arm_side.py domain_capture VAULT     # {domain: value} on stdin; sets each domain's saving value as the owner would; prints what the arm then resolves
    python arm_side.py records VAULT PATH...    # prints the rows of each Records collection, by knowledge-base path
    python arm_side.py history VAULT PATH KEY... # prints each row's kept history in the collection at PATH, by row key
    python arm_side.py collections VAULT        # prints every collection of the vault with its schema, rows (a plan's with classes) and automatic flag
    python arm_side.py shape VAULT PATH...      # prints the identity, shape, shape history and rows of each collection, by knowledge-base path
    python arm_side.py instructions             # prints the text the arm's server hands every client
    python arm_side.py write_tools              # prints the names of the tools the arm's surface classes as writes
    python arm_side.py tool_classes             # prints each served tool's readOnlyHint and each door's operation kinds
    python arm_side.py surfaced_refs VAULT      # prints the page ids, page paths and row ids a read result could name
    python arm_side.py read VAULT TOOL          # calls TOOL on this vault; prints its result text (arguments JSON on stdin)
    python arm_side.py seed_dir VAULT DIR...    # lays each seed directory's pages into the vault, in argument order
    python arm_side.py build_embeddings VAULT   # builds the arm's embedding index; prints the vectors built
    python arm_side.py prepare_intake VAULT     # prepares an empty intake for unknown-save cases
    python arm_side.py withhold                 # prints what the transport needs to withhold one write's acknowledgement
    python arm_side.py probe VAULT PATH         # prints the note at the vault-relative PATH
    python arm_side.py sources VAULT            # prints every Source page and every page citing Sources
    python arm_side.py skills VAULT             # prints every skill the arm recognises, and every page's memory id
    python arm_side.py pages VAULT              # prints every knowledge-base page's frontmatter, text and lifecycle class
    python arm_side.py mint                     # session JSON on stdin; prints a sign-in token for a loopback server
    python arm_side.py vault_id VAULT           # makes the vault's collection store if it has none; prints its `store.vault_id`
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import mimetypes
import os
import re
import shutil
import sys
import time
from collections.abc import Callable, Collection
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

#: Seconds a process that serves the unit's collection store waits for the store to be admitted.
STORE_ADMISSION_SECONDS = 120
#: The product's status for a refusal that its caller should retry (``OpError.details``): a row written while the
#: create before it still publishes, say.
RETRYABLE = "retryable"
#: Seconds a seed retries such a write, and the store's mutation wait while the seed hands the store back.
STORE_SEED_SECONDS = 120


def probe(vault: Path, relative: str) -> dict:
    """The note's body and lifecycle class, as the arm's product code reads them.

    ``lifecycle_class`` is None when the arm's status registry cannot classify the label.
    """
    from evermatter import lifecycle_statuses, memory_refs
    from evermatter.vault import parse_frontmatter

    page = vault / relative
    if not page.exists():
        return {"path": relative, "exists": False, "body": None, "lifecycle_class": None, "memory_id": None}
    frontmatter, body, _ = parse_frontmatter(page.read_text(encoding="utf-8"))
    classification = lifecycle_statuses.Basis(vault).classify(
        frontmatter.get("status"), path=relative, frontmatter=frontmatter
    )
    try:
        lifecycle = classification.require()
    except lifecycle_statuses.ClassificationUnavailable:
        lifecycle = None
    return {
        "path": relative,
        "exists": True,
        "body": body,
        "lifecycle_class": lifecycle,
        "memory_id": memory_refs.read_identity(frontmatter).id,
    }


def seed(
    vault: Path, work: Path, notes: dict | list[dict] | None, instruction: bool = True, level: str | None = None
) -> dict | list[dict] | None:
    """Write the arm's learning instruction into ``work/CLAUDE.md`` and the case's notes, if any, into the vault.

    With ``instruction`` false no ``CLAUDE.md`` is written: the session reads only what the server sends.
    ``level`` is the case's capture prominence: setup writes the instruction for the person's level, so a case at
    light or off gets that level's text, not the coding default's.

    One note object gives its probe; a list gives the probe of each note, written in order. A note may carry
    ``relation_disposition`` and ``relation_review_reason``, which go to the writer as given: the reviewed
    outcome for a page that has no truthful relation to the others.
    """
    from evermatter import commands, prominence
    from evermatter.client_config import place_learning_instruction
    from evermatter.governance.principal import owner_principal, request_scope

    if instruction:
        # What setup places at the case's level, else the coding default; an arm older than user_instruction places
        # its learning instruction.
        place = getattr(prominence, "user_instruction", None)
        placed_level = level or prominence.default_for_context(prominence.CODING_CONTEXT)
        text = place(placed_level) if place else prominence.LEARNING_INSTRUCTION
        place_learning_instruction(work / "CLAUDE.md", text)
    if notes is None:
        return None
    paths = []
    with request_scope(owner_principal(surface="mcp")):
        for note in notes if isinstance(notes, list) else [notes]:
            review = {
                key: note[key]
                for key in ("relation_disposition", "relation_review_reason")
                if key in note
            }
            written = commands.op_note(
                vault,
                title=note["title"],
                note_type=note["note_type"],
                content=note["content"],
                **review,
            )
            paths.append(written["path"])
    probes = [probe(vault, path) for path in paths]
    return probes if isinstance(notes, list) else probes[0]


def seed_sources(vault: Path, work: Path, sources: list[dict]) -> list[dict]:
    """Capture each source as the arm's own capture command does: a file of ``work`` or authored text.

    A file goes through a held upload, so the Source holds its original as an attachment does. A failed
    capture raises: a case whose seed is missing would measure nothing.
    """
    from evermatter import commands, held_uploads, upload_sessions
    from evermatter.governance.principal import (
        ClientBinding,
        OriginSessionBinding,
        owner_principal,
        request_scope,
    )
    from evermatter.schema import load_source_schema

    owner = owner_principal(surface="mcp")
    # A hold belongs to a verified client session. Seeding is the owner acting on its own disposable
    # vault, so it binds one.
    session = replace(
        owner,
        client_binding=ClientBinding("incident-seed", "incident-seed"),
        origin_session=OriginSessionBinding("incident-seed", "1", owner.audience_id),
    )
    schema, receipts = load_source_schema(vault), []
    with request_scope(session):
        for source in sources:
            files = []
            if "file" in source:
                path = work / source["file"]
                held = held_uploads.hold(
                    vault,
                    io.BytesIO(path.read_bytes()),
                    lane="source",
                    filename=path.name,
                    content_type=mimetypes.guess_type(path.name)[0],
                    max_bytes=upload_sessions.max_bytes_from_env(),
                )
                files = [held["file"]]
            result = commands.op_capture_source(
                vault,
                schema,
                title=source["title"],
                source_kind=source["source_kind"],
                url=source.get("url"),
                content=source.get("content"),
                files=files,
                domain=source.get("domain"),
            )
            if result.get("error") or result.get("summary", {}).get("failed"):
                raise RuntimeError(
                    f"seeding {source['title']!r} failed: {json.dumps(result)[:300]}"
                )
            # A file's page is the companion of the stored original; authored text has the page itself.
            page = result["files"][0]["page"] if files else result["source"]["path"]
            receipts.append({"title": source["title"], "path": result.get("path"), "page": page})
    return receipts


def method_link(vault: Path, path: str, title: str, form: str) -> str:
    """How a manifest's ``capture.method`` names the page just written: its memory ref (the form the
    guidance recommends, which needs no resolver), its ``[[title]]`` or its vault-relative path."""
    from evermatter import memory_refs
    from evermatter.vault import parse_frontmatter

    if form == "title":
        return f"[[{title}]]"
    if form == "path":
        return path
    frontmatter, _, _ = parse_frontmatter((vault / path).read_text(encoding="utf-8"))
    return memory_refs.memory_ref(memory_refs.read_identity(frontmatter).id)


def parses_capture() -> bool:
    """Whether the arm's own manifest carries a declared capture method.

    An arm from before the declaration shipped stores a `capture` block inertly and never reads it, so
    seeding one would measure an arm that cannot see the method, and reading it back would fail.
    """
    from evermatter import structured_collections

    return hasattr(structured_collections.CollectionManifest, "capture_method")


def manifest_method(vault: Path, path: str) -> str | None:
    """The ``capture.method`` that the arm's own manifest parser reads from the collection at ``path``."""
    from evermatter import structured_collections

    return structured_collections.load_manifest(vault, vault / path).capture_method


@contextmanager
def seed_clock(instant: str | None):
    """Run the block with this process's clocks at ``instant`` and moving on from it; with no instant, the real clock.

    time-machine moves ``time.time`` and ``datetime.now`` for every thread of this process, so each stamp a write
    takes (a commit time, a history version) is the instant or later, in write order, and every clock the arm reads
    agrees. It leaves ``time.monotonic`` alone, so deadlines and waits keep their real length. It is no project
    dependency: the runner refuses a case that declares an instant before any unit when it is missing
    (``__main__.missing_seed_clock``).
    """
    if instant is None:
        yield
        return
    import time_machine

    # A whole collection under one travel, never one row: the history orders a row's versions by commit time.
    with time_machine.travel(dt.datetime.fromisoformat(instant), tick=True):
        yield


def seed_collections(vault: Path, collections: list[dict]) -> list[dict]:
    """Create each Records collection as the arm's own records command does, with its method page and rows.

    A collection is ``{manifest_path, manifest, body?, rows?, method_page?, seeded_at?, automatic?}``. ``manifest_path`` is relative to
    the knowledge base. ``manifest`` is the manifest's frontmatter (the arm's own serializer writes it) or its
    whole text. A method page is ``{title, note_type, content, revisions?, link?}``: it is written before the
    manifest, which then declares ``capture.method`` as the page's ``link`` form (``ref`` by default), so the
    link resolves by construction. An arm that does not parse ``capture`` (``parses_capture``) gets the same page
    as a note and a manifest without the block, and reports ``capture_supported: false``. Each revision replaces the page's body through the arm's edit command, so
    its current version is the last one. ``seeded_at`` (an ISO instant with its offset) writes the whole collection,
    its method page included, at that earlier instant (``seed_clock``). ``automatic: true`` creates the collection
    as an agent's silent capture does, so the server's bounds for agent-made collections apply to it. A refused write raises: a case whose seed is missing would measure
    nothing. The arm's own due-state heal then runs, as the maintenance job of a vault that has held its
    collections for a while would have run it: the write path routes by that projection.

    A unit with a lease coordinator (``has_store``) writes through the dispatcher that the arm's tools use, while this
    process serves the store: a collection whose manifest declares the store's strategy keeps its rows in the store.
    """
    from evermatter import due_state
    from evermatter.governance.principal import owner_principal, request_scope

    why = "seeded by the incident harness"
    capture_supported, written = parses_capture(), []
    if has_store():
        # The handback publishes every collection the seed made within the product's 5 s mutation wait; a loaded host
        # overruns it, and a handback that runs out fences the unit's next process until the lease's time to live.
        os.environ.setdefault("EVERMATTER_MUTATION_TIMEOUT", str(STORE_SEED_SECONDS))
    with served_store(), request_scope(owner_principal(surface="mcp")):
        for spec in collections:
            with seed_clock(spec.get("seeded_at")):
                written.append(_seed_collection(vault, spec, why, capture_supported))
    due_state.reconcile(vault)
    return written


def _seed_collection(vault: Path, spec: dict, why: str, capture_supported: bool) -> dict:
    """One collection of ``seed_collections``: its method page, its manifest and its rows; what it wrote."""
    from evermatter import commands
    from evermatter.vault import (
        content_hash,
        kb_root,
        render_frontmatter_document,
        serialize_frontmatter,
    )

    page = spec.get("method_page")
    if page:
        note = commands.op_note(
            vault, title=page["title"], note_type=page["note_type"], content=page["content"]
        )
        for body in page.get("revisions", ()):
            # The arm's edit is guarded twice: by the hash of the page as it now stands, and by a
            # reviewed relation outcome that a preview of the same edit issues.
            edit = {
                "why": why,
                "new_body": body,
                "expected_hash": content_hash((vault / note["path"]).read_text(encoding="utf-8")),
            }
            preview = commands.op_edit(vault, note["path"], validate_only=True, **edit)
            commands.op_edit(
                vault,
                note["path"],
                transition_token=preview["semantic"]["transition_token"],
                relation_disposition="reviewed_none",
                relation_review_hash=preview["semantic"]["relation_review_hash"],
                relation_review_reason="The harness revises the method's wording only.",
                **edit,
            )
    manifest = spec["manifest"]
    if page and capture_supported:
        manifest = {
            **manifest,
            "capture": {
                "method": method_link(vault, note["path"], page["title"], page.get("link", "ref"))
            },
        }
    if not isinstance(manifest, str):
        manifest = render_frontmatter_document(
            serialize_frontmatter(manifest), spec.get("body", ""), blank_line=True
        )
    path = (kb_root(vault) / spec["manifest_path"]).relative_to(vault).as_posix()
    retried(lambda: record_memory(vault, action="create", manifest_path=path, manifest_text=manifest, why=why,
                                **({"automatic": True} if spec.get("automatic") else {})))
    for item in spec.get("rows", ()):
        appended = retried(lambda item=item: record_memory(vault, action="append", collection=path, item=item, why=why))
        if appended.get("error") or appended.get("operation") != "append":
            raise RuntimeError(f"seeding a row of {path!r} failed: {json.dumps(appended)[:300]}")
    return {
        "path": path,
        "method_page": note["path"] if page else None,
        "method_declared": manifest_method(vault, path) if page and capture_supported else None,
        "capture_supported": capture_supported,
    }


def retried(write: Callable[[], dict]) -> dict:
    """One seed write, made again while the arm refuses it as retryable, as a client that reads the refusal would.

    A store row written right after its collection's create is refused until the create has published; the refusal
    commits nothing, so the same write is safe to repeat.
    """
    deadline = time.monotonic() + STORE_SEED_SECONDS
    while True:
        try:
            return write()
        except Exception as error:  # noqa: BLE001 - the arm's OpError, read by its documented status only
            if (getattr(error, "details", None) or {}).get("status") != RETRYABLE or time.monotonic() > deadline:
                raise
        time.sleep(0.5)


def parses_vault_owner() -> bool:
    """Whether the arm's own ``follow_up`` declaration reads ``vault_owner`` and ``vault_owner_default``.

    An arm from before they shipped refuses the manifest that names them, so a plan is seeded without them and
    the unit records ``vault_owner_supported: false``: the arm then has no agenda part to read them with.
    """
    from evermatter import structured_collections

    return hasattr(structured_collections.FollowUpDeclaration, "vault_owner")


def plan_memory(vault: Path, **arguments) -> dict:
    """The arm's ``plan_memory`` command, through the dispatcher that its tools use (a plan lives in the store)."""
    from evermatter import commands, writer_lease

    command = next(c for c in commands.product_commands_for("mcp") if c.name == "plan_memory")
    return writer_lease.invoke_command(command, vault, **arguments)


def resolve_days(value):
    """``value`` with each ``{"days_from_today": N}`` replaced by the UTC day N days from now, as an ISO date.

    A case cannot hold a calendar date: it would pass the day it was written and rot after. The vault has no time
    zone set, so the arm's agenda reads the day in UTC as well.
    """
    if isinstance(value, dict) and set(value) == {"days_from_today"}:
        return (dt.datetime.now(dt.UTC).date() + dt.timedelta(days=value["days_from_today"])).isoformat()
    if isinstance(value, dict):
        return {key: resolve_days(item) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_days(item) for item in value]
    return value


def seed_plans(vault: Path, plans: list[dict]) -> list[dict]:
    """Create each Planning collection as the arm's own ``plan_memory`` command does, then add its items.

    A plan is ``{title, fields?, dated?, follow_up?, items?}``. The manifest is the arm's own serializer's output:
    ``fields`` are the item fields beyond ``title`` (the arm's scaffold adds the Planning core fields),
    ``dated`` and ``follow_up`` are the manifest's blocks of those names, and ``items`` are item mappings,
    each date a ``{"days_from_today": N}`` value or an ISO date. An arm that does not parse ``vault_owner``
    (``parses_vault_owner``) is seeded without it and without ``vault_owner_default``; a ``follow_up`` left
    with neither ``owner`` nor a default is left out. A refused write raises: a seed that is missing would
    measure nothing. Plans live in the store, so this runs in a unit that has one, after it is enrolled.
    """
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.vault import (
        kb_root,
        render_frontmatter_document,
        serialize_frontmatter,
    )

    if not has_store():
        raise RuntimeError("plans are read from the collection store: seed them in a unit with a store")
    why, supported, written = "seeded by the incident harness", parses_vault_owner(), []
    with served_store(), request_scope(owner_principal(surface="mcp")):
        for spec in plans:
            follow_up = dict(spec.get("follow_up") or {})
            if not supported:
                follow_up.pop("vault_owner", None)
                follow_up.pop("vault_owner_default", None)
                follow_up = follow_up if follow_up.get("owner") else {}
            manifest = {
                "type": "collection",
                "title": spec["title"],
                "semantic_profile": "planning",
                "collection_version": 1,
                "schema_version": 1,
                "lifecycle": "active",
                **({"follow_up": follow_up} if follow_up else {}),
                **({"dated": spec["dated"]} if spec.get("dated") else {}),
                "storage": {"strategy": "sqlite", "source": "Items", "format_version": 1},
                "item_schema": {
                    "natural_key": ["title"],
                    "fields": {"title": {"type": "string", "required": True}, **spec.get("fields", {})},
                },
            }
            path = (kb_root(vault) / "Planning" / spec["title"] / "_collection.md").relative_to(vault).as_posix()
            writes = [
                plan_memory(
                    vault,
                    action="create",
                    manifest_path=path,
                    manifest_text=render_frontmatter_document(serialize_frontmatter(manifest), "", blank_line=True),
                    why=why,
                )
            ]
            for item in spec.get("items", ()):
                writes.append(plan_memory(vault, action="add", collection=path, item=resolve_days(item), why=why))
            # A write's receipt names no outcome that holds across arms, so the plan itself says what it holds.
            held = plan_memory(vault, action="query", collection=path, limit=500)
            titles = sorted(row.get("title") for row in held.get("rows") or ())
            if any(done.get("error") for done in writes) or titles != sorted(item["title"] for item in spec.get("items", ())):
                raise RuntimeError(
                    f"seeding the plan {spec['title']!r} failed: {json.dumps([*writes, held], default=str)[:600]}"
                )
            written.append({"path": path, "vault_owner_supported": supported, "follow_up": follow_up or None})
    return written


def break_plan_values(vault: Path) -> dict:
    """Make the vault's Planning status registry unreadable, so the agenda cannot classify a plan's statuses.

    The vault overlay is where a vault adds its own statuses; written after the seed, because a write checks
    against the registry. The arm's agenda then names each plan as unchecked and counts nothing for it.
    """
    from evermatter import planning_values

    path = planning_values.registry_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"entries: [")
    return {"broken": path.relative_to(vault).as_posix()}


def build_indexes(vault: Path) -> dict:
    """Build the on-disk indexes that a long-lived vault already has, through the arm's own classes.

    The link graph, the working-set index, the context catalogue and the lexical store. The service builds
    them as its watcher sees pages change; a vault seeded a moment ago has none, and a turn on it would
    read ``partial`` for as long as the server runs, because the graph lane has nothing to read.

    On a store unit the build serves the store, as the service does, or the store's collections stay unread.
    """
    import time

    from evermatter import context_catalogue, epistemic_graph, lexstore, working_set_index

    started = time.perf_counter()
    with served_store():
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
        working_set_index.WorkingSetIndex(vault).rebuild()
        context_catalogue.ContextCatalogue(vault).rebuild()
        lexstore.ensure_fresh(vault)
    return {"seconds": round(time.perf_counter() - started, 2)}


def prepare_intake(vault: Path) -> dict:
    """Prepare the arm's empty save inbox before a case exercises a retained outcome."""
    from evermatter import write_intake, write_intake_kept

    # Creating the schema for a fresh fixture can exceed the product's reply budget.
    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS
    with write_intake_kept._transaction(vault, deadline, prepare=True) as conn:
        write_intake._add_titles(conn)
    return {"prepared": True}


def build_embeddings(vault: Path) -> dict:
    """Build the arm's embedding index after the other indexes, for an ``embeddings`` case.

    Returns the vectors built; zero means the seed produced nothing the index holds, which the
    unit records as a seeding fault, never a pass or fail.
    """
    import time

    from evermatter import embeddings

    started = time.perf_counter()
    index = embeddings.get_embedding_index(vault)
    vectors = index.rebuild_all()
    if not isinstance(vectors, int):
        vectors = len(index.all_vectors()[0])
    return {"vectors": vectors, "seconds": round(time.perf_counter() - started, 2)}


def prominence(level: str) -> dict:
    """Set the capture prominence through the arm's own preference path, and read back what it resolves.

    The server and the hooks of the unit read the same pinned config file, so the declared-route
    disposition of a write follows this level. ``capture_level`` is what the arm then applies to capture.
    """
    from evermatter import prominence as arm_prominence

    arm_prominence.write_prominence(level)
    return {"level": level, "capture_level": arm_prominence.effective_capture_level()}


def capture_disposition(disposition: str) -> dict:
    """Set the owner's `proactive_capture` through the arm's own envelope setter, and read back what is in force.

    The server of the unit reads the same pinned config file, so an `advisory` case measures the advisory route.
    """
    from evermatter import envelope

    envelope.set_disposition("proactive_capture", disposition)
    return {"set": disposition, "in_force": envelope.active()["proactive_capture"]}


def domain_capture(vault: Path, values: dict[str, str]) -> dict:
    """Set the owner's saving value for each domain through the arm's own `memory_settings`, and read back what is in force.

    The call is the owner's: `{"saving_without_asking": {"value": ..., "domain": ...}}` on the vault. An arm whose
    `memory_settings` takes no `domain` has no per-domain value to set, so it sets nothing and reports
    `supported: false`: the unit then runs on the vault-wide value alone, and its record says so.
    """
    import inspect

    from evermatter import memory_settings
    from evermatter.governance.principal import owner_principal, request_scope

    # The arm's own signature is the one place that says whether it can take a domain's value.
    if "domain" not in inspect.signature(memory_settings.op_memory_settings).parameters:
        return {"supported": False, "requested": values}
    from evermatter import capture_scopes  # an arm with no domain value has no resolver either

    with request_scope(owner_principal(surface="mcp")):
        for domain, value in values.items():
            memory_settings.op_memory_settings(
                vault,
                change={"saving_without_asking": {"value": value, "domain": domain}},
                why="seeded by the incident harness",
            )
        in_force = {domain: capture_scopes.value_for(vault, [domain]) for domain in values}
    return {"supported": True, "requested": values, "in_force": in_force}


def has_store() -> bool:
    """Whether the unit has a lease coordinator, which is what a store vault is served under."""
    return bool(os.environ.get("EVERMATTER_WRITER_LEASE_URL"))


def record_memory(vault: Path, **arguments) -> dict:
    """The arm's ``record_memory`` command. A store collection answers only through the dispatcher that its tools
    use, so a unit with a store reads through that; a file vault calls the command as it always has."""
    from evermatter import commands

    if not has_store():
        return commands.op_record_memory(vault, **arguments)
    from evermatter import writer_lease

    command = next(c for c in commands.product_commands_for("mcp") if c.name == "record_memory")
    return writer_lease.invoke_command(command, vault, **arguments)


@contextmanager
def served_store():
    """Serve the unit's collection store in this process, as the personal service does, when the unit has a lease
    coordinator (``EVERMATTER_WRITER_LEASE_URL``); a plain file vault needs nothing.

    A store collection answers only in a process that serves its store. The lease is handed back when the block
    ends, so the unit's own server takes it at once and not after the lease's time to live.
    """
    if not has_store():
        yield
        return
    from evermatter import writer_lease

    manager = writer_lease.start_server_lifecycle()
    try:
        deadline = time.monotonic() + STORE_ADMISSION_SECONDS
        while manager.status().get("collection_store", {}).get("status") != "admitted":
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"the collection store was not admitted in {STORE_ADMISSION_SECONDS} s: "
                    f"{json.dumps(manager.status().get('collection_store'), default=str)[:200]}"
                )
            time.sleep(0.2)
        yield
    finally:
        writer_lease.stop_server_lifecycle()


def _record_rows(vault: Path, collection: str, manifest=None) -> list | str:
    """A Records collection's rows, or the arm's refusal text.

    A markdown-items collection whose item folder holds no row file has no rows: the seed shows
    it, no query needed, whatever the arm's query contract is (older arms withhold a columns-less
    result). A real query passes the declared fields as ``columns``; an arm without the keyword
    gets the plain call. The parsed ``storage.source`` is vault-relative; an arm that keeps the
    bare folder name resolves it beside the manifest.
    """
    from evermatter import structured_collections

    if manifest is None:
        try:
            manifest = structured_collections.load_manifest(vault, vault / collection)
        except Exception:  # noqa: BLE001 - an unreadable manifest leaves the plain query
            manifest = None
    if manifest is not None and manifest.storage.strategy == "markdown-items":
        items = vault / manifest.storage.source
        if not items.exists():
            items = (vault / collection).parent / manifest.storage.source
        if not (items.is_dir() and any(items.glob("*.md"))):
            return []
    query = {"action": "query", "collection": collection, "limit": 500}
    if manifest is not None:
        query["columns"] = list(manifest.schema.fields)
    try:
        answer = record_memory(vault, **query)
    except TypeError:
        answer = record_memory(vault, action="query", collection=collection, limit=500)
    rows = answer.get("rows")
    return rows if isinstance(rows, list) else json.dumps(answer)[:300]


def _plan_rows(vault: Path, collection: str) -> list | str:
    """A Planning collection's items, archived ones included, each with ``_classes``: the class that the arm's Planning
    registry gives each field's value (a status's ``open``, ``done`` or ``dropped``), or the arm's refusal text.

    A check names the class, never the status: a vault may define its own statuses, and the registry says what each
    one means. An arm without the Planning query, or a value the registry withholds, gives no class.
    """
    try:
        from evermatter import planning_values
        from evermatter.plan_memory import plan_memory
    except ImportError as error:
        return f"the arm has no Planning query: {error}"
    try:
        answer = plan_memory(vault, "query", collection=collection, lifecycle="all", limit=500)
    except Exception as error:  # noqa: BLE001 - an unreadable plan is reported as one, never as an empty plan
        return f"{type(error).__name__}: {str(error)[:280]}"
    rows = answer.get("rows")
    if not isinstance(rows, list):
        return json.dumps(answer, default=str)[:300]
    values = planning_values.PlanningValues(vault)

    def classes(row: dict) -> dict:
        found = {}
        for name in values.fields():
            try:
                entry = values.find(name, row.get(name))
            except planning_values.Unavailable:
                entry = None
            if entry is not None and "class" in entry.attributes:
                found[name] = str(entry.attributes["class"])
        return found

    # `_classes` cannot meet a field: a Planning field name starts with a letter.
    return [{**row, "_classes": classes(row)} for row in rows]


def pages(vault: Path) -> dict:
    """Every page of the knowledge base as the arm's own parser and status registry read it: its knowledge-base path,
    frontmatter, whole text and lifecycle class (None when the registry cannot classify its status)."""
    from evermatter import lifecycle_statuses
    from evermatter.vault import kb_root, parse_frontmatter

    root, basis = kb_root(vault), lifecycle_statuses.Basis(vault)
    found = []
    for page in sorted(root.rglob("*.md")):
        text = page.read_text(encoding="utf-8", errors="replace")
        try:
            frontmatter, _, _ = parse_frontmatter(text)
        except Exception:  # noqa: BLE001 - a page whose frontmatter does not parse is still a page, with none
            frontmatter = {}
        relative = page.relative_to(vault).as_posix()
        try:
            lifecycle = basis.classify(
                frontmatter.get("status"), path=relative, frontmatter=frontmatter
            ).require()
        except lifecycle_statuses.ClassificationUnavailable:
            lifecycle = None
        found.append(
            {
                "path": page.relative_to(root).as_posix(),
                "frontmatter": frontmatter,
                "text": text,
                "lifecycle_class": lifecycle,
            }
        )
    return {"pages": found}


def records(vault: Path, collections: list[str]) -> dict:
    """The rows of each collection, as the arm's own records query returns them, by knowledge-base path.

    A collection the arm cannot read reports ``error`` and no rows: unknown, never an empty collection.
    """
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.vault import kb_root

    listed = {}
    with served_store(), request_scope(owner_principal(surface="mcp")):
        for relative in collections:
            path = (kb_root(vault) / relative).relative_to(vault).as_posix()
            rows = _record_rows(vault, path)
            listed[relative] = (
                {"rows": rows} if isinstance(rows, list) else {"error": rows}
            )
    return listed


def history(vault: Path, collection: str, keys: list[str]) -> dict:
    """Each row's kept corrections, as the arm's own records ``history`` action returns them, by row key.

    A row whose history the arm cannot read (an arm without the action, or a refusal) reports ``error``.
    """
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.vault import kb_root

    path = (kb_root(vault) / collection).relative_to(vault).as_posix()
    kept = {}
    with served_store(), request_scope(owner_principal(surface="mcp")):
        for key in keys:
            try:
                answer = record_memory(vault, action="history", collection=path, item_key=key, limit=50)
            except Exception as error:  # noqa: BLE001 - an unreadable history is unknown, never empty
                answer = {"error": f"{type(error).__name__}: {error}"[:300]}
            revisions = answer.get("revisions")
            kept[key] = {"revisions": revisions} if isinstance(revisions, list) else {"error": json.dumps(answer)[:300]}
    return kept


def collections(vault: Path) -> dict:
    """Every collection the vault holds, as the arm's own discovery reads it, with its rows and whether the arm says it
    was created automatically.

    A collection is ``{path, kb_path, collection_id, title, semantic_profile, natural_key, fields, automatic, rows}``:
    ``path`` is vault-relative, ``kb_path`` is relative to the knowledge base (how a case names a collection), and
    ``automatic`` is the inventory's own flag, ``None`` when the arm's inventory does not report one. ``rows`` is
    ``None`` for a collection that is neither Records nor Planning (a Planning item carries ``_classes``,
    ``_plan_rows``) and ``{"error": ...}`` in its place when the arm could not read it. A vault the arm could not
    list in full reports ``error`` and no collections: unknown, never an empty vault.
    """
    from evermatter import structured_collections
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.vault import kb_root

    with served_store(), request_scope(owner_principal(surface="mcp")):
        found, unreadable = structured_collections.discover_collections_with_errors(vault)
        inventory = record_memory(vault, action="inspect")
        if inventory.get("retired_collections"):
            # A retired store collection keeps its file, and only this inventory names it.
            inventory = record_memory(vault, action="inspect", include_retired=True)
        listed = inventory.get("collections")
        if not isinstance(listed, list):
            return {"error": json.dumps({"inventory": inventory}, default=str)[:300]}
        # The file sweep cannot see a store collection and reports its manifest as unreadable; the arm's own
        # inventory lists it, and its manifest reads in this process because it serves the store.
        stored = [
            entry["manifest_path"]
            for entry in listed
            if entry["manifest_path"] not in {m.path for m in found}
        ]
        unreadable = [item for item in unreadable if item.path not in stored]
        if unreadable or any((inventory.get("truncated") or {}).values()):
            return {
                "error": json.dumps(
                    {"unreadable": len(unreadable), "inventory": inventory}, default=str
                )[:300]
            }
        found = [
            *found,
            *(structured_collections.load_manifest(vault, vault / path) for path in stored),
        ]
        automatic = {entry["manifest_path"]: entry.get("automatic") for entry in listed}
        described = []
        for manifest in found:
            rows = None
            if manifest.semantic_profile == "records":
                rows = _record_rows(vault, manifest.path, manifest=manifest)
            elif manifest.semantic_profile == "planning":
                rows = _plan_rows(vault, manifest.path)
            if rows is not None and not isinstance(rows, list):
                rows = {"error": rows}
            try:
                kb_path = (
                    Path(manifest.path).relative_to(kb_root(vault).relative_to(vault)).as_posix()
                )
            except ValueError:
                kb_path = None
            described.append(
                {
                    "path": manifest.path,
                    "kb_path": kb_path,
                    "collection_id": manifest.collection_id,
                    "title": manifest.title,
                    "semantic_profile": manifest.semantic_profile,
                    "natural_key": list(manifest.schema.natural_key),
                    "fields": list(manifest.schema.fields),
                    # What each field holds, for a judge that grades the schema: an arm whose fields declare no
                    # unit (one built before units) reports none, so the two arms compare on the same keys.
                    "schema": {
                        name: {
                            "type": spec.type,
                            **({"unit": spec.unit} if getattr(spec, "unit", None) else {}),
                            **({"references": spec.references.collection} if spec.references is not None else {}),
                        }
                        for name, spec in manifest.schema.fields.items()
                    },
                    "views": sorted(manifest.views),
                    "automatic": automatic.get(manifest.path),
                    "rows": rows,
                }
            )
    return {"collections": described}


#: The most pages of shape history one collection is read through (each holds up to 100 entries): a longer history
#: reports an error and is never cut short, because a check that read part of it would read it as the whole.
HISTORY_PAGES = 50


def read_shape(vault: Path, path: str) -> dict:
    """One collection as the arm's own code reads it: identity, shape, every shape-history entry and rows.

    ``history`` is the entries newest first, with each entry's undo call, paged through the arm's own inspection;
    it is ``None`` for an arm whose inspection reports no shape history (a release before the restructure). The
    collection is read by its path, so a retired one answers too. A collection the arm cannot read reports ``error``.
    """
    from evermatter import structured_collections

    manifest = structured_collections.load_manifest(vault, vault / path)
    entries, after, supported = [], None, False
    for _ in range(HISTORY_PAGES):
        # The first page is asked for without paging arguments, so an arm that has none is asked what it knows.
        paging = {"continuation": after, "limit": 100} if after else {}
        answer = record_memory(vault, action="inspect", collection=path, **paging)
        page = answer.get("shape_history")
        if answer.get("error") or (page is None and supported):
            return {"error": json.dumps(answer, default=str)[:300]}
        if page is None:
            break
        supported = True
        entries += page["entries"]
        after = page.get("continuation")
        if after is None:
            break
    else:
        return {"error": f"the shape history is longer than {HISTORY_PAGES} pages"}
    answer = record_memory(vault, action="query", collection=path, limit=500)
    rows = answer.get("rows")
    return {
        "path": path,
        "collection_id": manifest.collection_id,
        "title": manifest.title,
        "lifecycle": manifest.lifecycle,
        "natural_key": list(manifest.schema.natural_key),
        "fields": list(manifest.schema.fields),
        "history": entries if supported else None,
        "rows": rows
        if isinstance(rows, list)
        else {"error": json.dumps(answer, default=str)[:300]},
    }


def shape(vault: Path, collections: list[str]) -> dict:
    """The shape and the rows of each collection, by knowledge-base path, for the checks that follow a restructure.

    A collection that does not read reports ``error`` in its place: unknown, never an unchanged or empty collection.
    """
    from evermatter.cli_ops import OpError
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.structured_collections import CollectionError
    from evermatter.vault import kb_root

    described = {}
    with served_store(), request_scope(owner_principal(surface="mcp")):
        for relative in collections:
            path = (kb_root(vault) / relative).relative_to(vault).as_posix()
            try:
                described[relative] = read_shape(vault, path)
            except (
                OpError,
                CollectionError,
            ) as error:  # the arm's refusal of this collection is its own answer
                described[relative] = {"error": f"{type(error).__name__}: {error}"[:300]}
    return described


#: A run-relative date in a seed page: ``{{run_day}}`` or ``{{run_day-N}}``, N whole days before the run day.
#: The runner writes the ISO date in its place, so an authored ``created``/``updated`` keeps its age on any run day
#: (a fixed date ages out of the product's observation lookback, and an admitted case would change result).
RUN_DAY_TOKEN = re.compile(r"\{\{run_day(?:-(\d{1,4}))?\}\}")
#: Any token that starts like one: a misspelled token would leave the page undated, and the case would seed nothing.
RUN_DAY_OPENING = "{{run_day"


def place_run_days(text: str, run_day: dt.date) -> str:
    """``text`` with each run-day token replaced by its ISO date; a malformed token raises."""

    def day(found: re.Match[str]) -> str:
        return (run_day - dt.timedelta(days=int(found.group(1) or 0))).isoformat()

    placed = RUN_DAY_TOKEN.sub(day, text)
    if RUN_DAY_OPENING in placed:
        near = placed[placed.index(RUN_DAY_OPENING) :][:30]
        raise ValueError(f"a seed page holds a malformed run-day token near {near!r}")
    return placed


def lay_seed_dir(
    seed: Path,
    kb_root: Path,
    skip: Collection[Path] = (),
    run_day: dt.date | None = None,
) -> None:
    """Copy one seed directory's pages into the knowledge base, over what it holds.

    The one copier the session-close seed worker shares: a later directory's file replaces an
    earlier one at the same relative path. A copied manifest's item directory is created too:
    git keeps no empty folder, and an arm that queries the collection needs the directory its
    ``storage.source`` names. ``skip`` names files of ``seed`` to leave out, with the item
    directory of a skipped manifest: the caller creates those through the arm's own commands.
    A Markdown page's run-day tokens (``RUN_DAY_TOKEN``) become dates counted back from ``run_day``,
    today in UTC by default, the clock the arm's own date checks read.
    """
    left_out = set(skip)
    today = run_day or dt.datetime.now(dt.UTC).date()

    def lay(source: str, target: str) -> str:
        if not source.endswith(".md"):
            return shutil.copy2(source, target)
        text = Path(source).read_text(encoding="utf-8")
        if RUN_DAY_OPENING not in text:
            return shutil.copy2(source, target)
        Path(target).write_text(place_run_days(text, today), encoding="utf-8")
        return target

    shutil.copytree(
        seed,
        kb_root,
        dirs_exist_ok=True,
        ignore=lambda folder, names: [name for name in names if Path(folder, name) in left_out],
        copy_function=lay,
    )
    for manifest in seed.rglob("*_collection.md"):
        if manifest in left_out:
            continue
        source = None
        in_storage = False
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if re.match(r"storage:\s*$", line):
                in_storage = True
            elif in_storage and re.match(r"\S", line):
                in_storage = False
            elif in_storage and (found := re.match(r"\s+source:\s*['\"]?([^'\"\s]+)", line)):
                source = found.group(1)
                break
        if source:
            (kb_root / manifest.relative_to(seed)).parent.joinpath(source).mkdir(
                parents=True, exist_ok=True
            )


def seed_dir(vault: Path, dirs: list[str]) -> dict:
    """Lay each seed directory into the vault's knowledge base, in argument order."""
    from evermatter.kbdir import kb_dirname

    root = vault / kb_dirname()
    for directory in dirs:
        lay_seed_dir(Path(directory), root)
    return {"seed_dirs": dirs}


def _build_server():
    """The arm's server built in this process, on the pinned vault, feature-detected for old arms."""
    from evermatter import server as server_module

    try:
        from evermatter import state_migration

        reset = getattr(state_migration, "reset_state_resolution_cache_for_tests", None)
        if reset is not None:
            reset()
    except ImportError:
        pass
    if hasattr(server_module, "load_dotenv"):
        server_module.load_dotenv = lambda *args, **kwargs: None
    try:
        return server_module.build_server(require_auth=False)
    except TypeError:
        return server_module.build_server()


def read(vault: Path, tool: str, arguments: dict) -> dict:
    """One read call's result text on this vault, as the arm's own server serves it.

    The committed checks' proof that real result text names pages the way ``surfaced`` and
    ``no_read`` read them: the test calls the arm's read tools and feeds this text in.
    """
    import asyncio

    from evermatter.governance.principal import owner_principal, request_scope

    del vault  # the pinned environment already names the vault the server reads
    mcp = _build_server()
    with served_store(), request_scope(owner_principal(surface="mcp")):
        done = asyncio.run(mcp.call_tool(tool, arguments))
    content = getattr(done, "content", done)
    texts = [getattr(block, "text", None) or str(block) for block in content]
    return {"text": "\n".join(texts)}


def tool_classes() -> dict:
    """Each served tool's ``readOnlyHint``, each door's effect and each door's operation kinds, from the arm's own server.

    The server is built in this process on the pinned vault, so the classes are what it serves:
    a tool the arm renames or adds is classed without a change here, and a door call's class is
    its door's effect (``public_surface.DOORS`` splits the doors by it). ``operations`` holds the
    ``operation`` enum each door's own schema serves, which ``turn_tools`` matches entries against.
    """
    import asyncio

    mcp = _build_server()
    tools = asyncio.run(mcp.list_tools())

    def read_only(tool) -> bool | None:
        annotations = getattr(tool, "annotations", None)
        if annotations is None and hasattr(tool, "to_mcp_tool"):
            annotations = tool.to_mcp_tool(name=tool.name).annotations
        return getattr(annotations, "read_only_hint", getattr(annotations, "readOnlyHint", None))

    served = {tool.name: {"read_only": read_only(tool)} for tool in tools}
    # A door call's class is its door's effect; DOORS splits the doors by it. An arm without
    # the split reports an empty doors map.
    doors = {}
    try:
        from evermatter import public_surface

        doors = {door: effect for effect, door in public_surface.DOORS.items()}
    except (ImportError, AttributeError):
        pass
    operations = {}
    for tool in tools:
        parameters = getattr(tool, "parameters", None) or {}
        enum = (parameters.get("properties", {}).get("operation") or {}).get("enum")
        if isinstance(enum, list):
            operations[tool.name] = sorted(enum)
    return {
        "tools": served,
        "doors": doors,
        "operations": operations,
        "delivers_originals": delivers_originals(set(served)),
    }


def delivers_originals(served: set[str]) -> list[str] | None:
    """The served tools that hand a stored original back: each typed tool that claims the original-delivery route.

    The route is the arm's own command and operation (``transfer_artifact`` with ``download``), a protocol pair that
    its surface fixes. None when the arm has no typed tools to read, so a hand-back check is unknown, never failed.
    """
    try:
        from evermatter import public_tools
    except ImportError:
        return None
    tools = getattr(public_tools, "TOOLS", None)
    if not isinstance(tools, dict):
        return None
    return sorted(
        name
        for name, tool in tools.items()
        if name in served and ("transfer_artifact", "download") in getattr(tool, "claims", ())
    )


def surfaced_refs(vault: Path) -> dict:
    """What of the vault a read result could name, at session start: every page's memory id and
    knowledge-base-relative path, and every Records row's id, all as the arm's own code reads them."""
    from evermatter import memory_refs
    from evermatter.vault import kb_root, parse_frontmatter, walk_vault_md

    root = kb_root(vault)
    pages = []
    for page in walk_vault_md(vault):
        if not page.is_relative_to(root):
            continue
        frontmatter, _, _ = parse_frontmatter(page.read_text(encoding="utf-8"))
        pages.append(
            {
                "path": page.relative_to(root).as_posix(),
                "memory_id": memory_refs.read_identity(frontmatter).id,
            }
        )
    listed = collections(vault)
    rows = [
        row["record_id"]
        for collection in listed.get("collections", ())
        for row in (collection["rows"] if isinstance(collection["rows"], list) else ())
        if isinstance(row, dict) and isinstance(row.get("record_id"), str)
    ]
    return {"pages": pages, "rows": rows}


def skills(vault: Path) -> dict:
    """The vault's skills as the arm recognises them, and every content page's memory id, read from the files alone.

    ``skills`` holds one entry per page that ``vault_skills.recognise`` accepts: the skill's name and description, its
    knowledge-base-relative path, the SHA-256 of the page's bytes, whether its status class switches it off, and its
    invocation mode as the product's own ``skill_block.classify`` reads it (None on an arm that has no modes).
    ``pages`` is what a read could name (path and memory id), as ``surfaced_refs`` gives it, without the Records
    query: the journey reads it while the unit's server is live, and that query would open the collection store.
    The product's own top-level ``_`` folders are left out, as the runner's ``page_digests`` leaves them out.
    """
    from evermatter import lifecycle_statuses, memory_refs, vault_skills
    from evermatter.vault import kb_root, parse_frontmatter

    try:
        from evermatter.skill_block import classify as classify_mode
    except ImportError:  # an arm older than invocation modes reports no mode, so a mode check on it is unknown
        classify_mode = None

    root = kb_root(vault)
    basis = lifecycle_statuses.Basis(vault)
    found, pages = [], []
    for page in sorted(root.rglob("*.md")) if root.is_dir() else ():
        rel = page.relative_to(root)
        if rel.parts[0].startswith("_"):
            continue
        raw = page.read_bytes()
        frontmatter, _, _ = parse_frontmatter(raw.decode("utf-8", errors="replace"))
        pages.append({"path": rel.as_posix(), "memory_id": memory_refs.read_identity(frontmatter).id})
        skill = vault_skills.recognise(rel.as_posix(), frontmatter)
        if skill is None:
            continue
        try:
            lifecycle = basis.classify(
                frontmatter.get("status"), path=page.relative_to(vault).as_posix(), frontmatter=frontmatter
            ).require()
        except lifecycle_statuses.ClassificationUnavailable:
            lifecycle = None
        found.append(
            {
                "name": skill.name,
                "description": skill.description,
                "path": rel.as_posix(),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "lifecycle_class": lifecycle,
                "switched_off": vault_skills.switched_off(lifecycle),
                "mode": classify_mode(vault, page.relative_to(vault).as_posix(), frontmatter, basis=basis)[1]
                if classify_mode is not None
                else None,
            }
        )
    return {"skills": found, "pages": pages}


def write_tools() -> dict:
    """The tools the arm's own surface classes as writes: each typed tool whose effect is ``write``, and the write door.

    A check that says "no write" reads this list from the arm, so a tool that the arm adds later is counted
    without a change here.
    """
    from evermatter import public_surface, public_tools

    typed = [name for name, tool in public_tools.TOOLS.items() if tool.effect == "write"]
    return {"tools": sorted([*typed, public_surface.DOORS["write"]])}


def save_tools() -> dict:
    """The write tools whose call can land the person's content, as the arm marks them (``captures``), and the
    write door.

    A connector check counts saves. A write tool without the mark, such as the settings tool, also answers a
    call with nothing to change by showing state, so counting it as a save failed sessions that only looked.
    """
    from evermatter import public_surface, public_tools

    typed = [name for name, tool in public_tools.TOOLS.items() if tool.effect == "write" and tool.captures]
    if not typed:
        raise SystemExit("the arm marks no write tool as one that saves content; the connector checks cannot count saves")
    return {"tools": sorted([*typed, public_surface.DOORS["write"]])}


def withhold() -> dict:
    """What a transport needs to answer a write that committed as the arm answers one whose acknowledgement is uncertain.

    ``result`` is the MCP result of the arm's ``MUTATION_ACKNOWLEDGEMENT_PENDING``, built as the arm builds it: its own
    error constructor, called with the arguments of the arm's own raise (read from the source of the store runtime
    that raises it, so no copy of its wording or details can drift), then its own public refusal, its own agent-facing
    reply and the MCP tool conversion that its server applies. ``writers`` is the arm's own list of write tools, and
    ``idempotency_key`` the metadata key that carries a call's replay identity.
    """
    import ast
    import inspect

    from fastmcp.tools import FunctionTool
    from mcp.types import CallToolResult

    from evermatter import cli_ops, command_surface
    from evermatter.collection_store import runtime

    code = "MUTATION_ACKNOWLEDGEMENT_PENDING"
    raised = next(
        (
            node
            for node in ast.walk(ast.parse(inspect.getsource(runtime)))
            if isinstance(node, ast.Call)
            and getattr(node.func, "id", None) == "OpError"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == code
        ),
        None,
    )
    if raised is None:
        raise RuntimeError(
            f"the arm's store runtime raises no literal {code}; the unit cannot withhold one"
        )
    error = cli_ops.OpError(
        *(ast.literal_eval(argument) for argument in raised.args),
        **{keyword.arg: ast.literal_eval(keyword.value) for keyword in raised.keywords},
    )
    writers = write_tools()["tools"]
    body = command_surface.agent_refusal_result(
        cli_ops.public_refusal(error), error, writers[0], {}, (), write=True
    )
    content, structured = (
        FunctionTool.from_function(lambda: None, name=writers[0])
        .convert_result(body)
        .to_mcp_result()
    )
    result = CallToolResult(content=content, structuredContent=structured, isError=False)
    return {
        "writers": writers,
        "result": result.model_dump(mode="json", by_alias=True, exclude_none=True),
        "idempotency_key": command_surface.MCP_IDEMPOTENCY_META_KEY,
    }


def instructions() -> dict:
    """The text the arm's own server hands every client when it connects, and its learning instruction.

    The learning instruction is what a user's custom instructions hold in a client that has no ``CLAUDE.md``:
    the text setup would place at the hosted default level, or the bare learning instruction on an arm older
    than ``user_instruction``.
    """
    from evermatter import prominence
    from evermatter.server import SERVER_INSTRUCTIONS

    place = getattr(prominence, "user_instruction", None)
    text = place(prominence.default_for_surface("chatgpt")) if place else prominence.LEARNING_INSTRUCTION
    return {"server": SERVER_INSTRUCTIONS, "learning_instruction": text}


def sources(vault: Path) -> dict:
    """Every Source page, every Evidence page, and every other page that cites Sources, as the arm's
    own code reads them.

    A Source row carries its frontmatter, the SHA-256 of the original it stores (None when it stores no
    original), whether a correction receipt exists for it (None when the arm cannot say), and its
    ``ingested_into`` as page keys. A citing page carries its ``sources`` as page keys and whether its
    status is live (None when the arm's status registry cannot classify it). Page keys are the arm's own
    link resolution: a wikilink and the page it names have the same key. An Evidence row carries its
    frontmatter and the SHA-256 of the original beside it (None when there is none).
    """
    from evermatter import lifecycle_statuses, media_store, reserved_paths, source_corrections
    from evermatter.vault import (
        kb_root,
        parse_frontmatter,
        split_wikilink_target,
        walk_vault_md,
        wikilink_page_key,
    )

    def keys(links: object) -> list[str]:
        return [
            wikilink_page_key(split_wikilink_target(link)[0])
            for link in links or ()
            if isinstance(link, str)
        ]

    def original_digest(relative: str | None) -> str | None:
        """The stored original's SHA-256, or None when it stores no readable original.

        Shared original storage keeps the bytes in the content-addressed pool and no file at the
        logical path, so the hash goes through the storage-aware opener; a missing or unreadable
        original is a check failure the row reports, not a crash.
        """
        if not relative:
            return None
        try:
            with media_store.open_original(vault, relative) as original:
                return hashlib.sha256(original.stream.read()).hexdigest()
        except (OSError, reserved_paths.ReservedPathLeafError, media_store.MediaStoreError):
            return None

    basis, sources_dir = lifecycle_statuses.Basis(vault), kb_root(vault) / "Sources"
    evidence_dir = kb_root(vault) / "Evidence"
    source_rows, citing_rows, evidence_rows = [], [], []
    for page in walk_vault_md(vault):
        relative = page.relative_to(vault).as_posix()
        frontmatter, _, _ = parse_frontmatter(page.read_text(encoding="utf-8"))
        if evidence_dir in page.parents and page.name != "index.md":
            # An Evidence page describes the original beside it: the page's own companion names it (a Markdown
            # original keeps its `.md`), else it is the page's name without the `.md`.
            companion = frontmatter.get("governance_companion")
            named = companion.get("artifact_path") if isinstance(companion, dict) else None
            evidence_rows.append(
                {
                    "path": relative,
                    "frontmatter": frontmatter,
                    "original_sha256": original_digest(named or relative.removesuffix(".md")),
                }
            )
        if sources_dir in page.parents:
            if page.name == "index.md":
                continue
            original = frontmatter.get("evidence_file")
            try:
                corrected = source_corrections.has_correction(vault, frontmatter)
            except source_corrections.SourceCorrectionUnavailable:
                corrected = None
            source_rows.append(
                {
                    "path": relative,
                    "key": wikilink_page_key(relative),
                    "frontmatter": frontmatter,
                    "original_sha256": original_digest(original),
                    "corrected": corrected,
                    "ingested_into": keys(frontmatter.get("ingested_into")),
                }
            )
        elif frontmatter.get("sources"):
            try:
                live = (
                    basis.classify(
                        frontmatter.get("status"), path=relative, frontmatter=frontmatter
                    ).require()
                    == "live"
                )
            except lifecycle_statuses.ClassificationUnavailable:
                live = None
            citing_rows.append(
                {
                    "key": wikilink_page_key(relative),
                    "live": live,
                    "sources": keys(frontmatter["sources"]),
                }
            )
    return {"sources": source_rows, "citing": citing_rows, "evidence": evidence_rows}


def mint(session: dict) -> dict:
    """A sign-in token for the loopback server that the session's signing key and storage name.

    The server runs its own sign-in verifier on a disposable key; the token is the owner's session on
    it, issued by the arm's own session authority, as a browser sign-in would leave it.
    """
    import asyncio

    from evermatter.auth_sessions import SessionAuthority, SessionIdentity

    authority = SessionAuthority.local(
        directory=Path(session["home"]) / "oauth-sessions",
        signing_root=session["signing_root"],
        issuer=session["base_url"],
        audience=session["base_url"] + "/mcp",
    )
    identity = SessionIdentity(github_user_id=session["user_id"], github_login=session["login"])
    token, _ = asyncio.run(
        authority.issue(
            client_id="incident", scopes=["exomem:read", "exomem:write"], identity=identity
        )
    )
    return {"token": token}


def vault_id(vault: Path) -> dict:
    """The id that the arm's `store` block shows for ``vault``, its collection store made first if missing.

    A read-only vault's primary is named by this id, so it must exist before either server starts.
    """
    from evermatter import serving_vault
    from evermatter.collection_store import connection

    path = connection.store_path(vault)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with connection.open_writer(path, lease_check=lambda: True):
            pass  # the store's first writer gives it its id; no server serves this vault yet
    return {"vault_id": serving_vault.vault_id(vault)}


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    if command == "seed":
        level = args[args.index("--level") + 1] if "--level" in args else None
        result = seed(
            Path(args[0]), Path(args[1]), json.load(sys.stdin), instruction="--no-instruction" not in args, level=level
        )
    elif command == "seed_sources":
        result = seed_sources(Path(args[0]), Path(args[1]), json.load(sys.stdin))
    elif command == "seed_collections":
        result = seed_collections(Path(args[0]), json.load(sys.stdin))
    elif command == "seed_plans":
        result = seed_plans(Path(args[0]), json.load(sys.stdin))
    elif command == "break_plan_values":
        result = break_plan_values(Path(args[0]))
    elif command == "build_indexes":
        result = build_indexes(Path(args[0]))
    elif command == "prepare_intake":
        result = prepare_intake(Path(args[0]))
    elif command == "build_embeddings":
        result = build_embeddings(Path(args[0]))
    elif command == "prominence":
        result = prominence(args[0])
    elif command == "capture_disposition":
        result = capture_disposition(args[0])
    elif command == "domain_capture":
        result = domain_capture(Path(args[0]), json.load(sys.stdin))
    elif command == "records":
        result = records(Path(args[0]), args[1:])
    elif command == "history":
        result = history(Path(args[0]), args[1], args[2:])
    elif command == "collections":
        result = collections(Path(args[0]))
    elif command == "shape":
        result = shape(Path(args[0]), args[1:])
    elif command == "instructions":
        result = instructions()
    elif command == "write_tools":
        result = write_tools()
    elif command == "save_tools":
        result = save_tools()
    elif command == "tool_classes":
        result = tool_classes()
    elif command == "surfaced_refs":
        result = surfaced_refs(Path(args[0]))
    elif command == "read":
        result = read(Path(args[0]), args[1], json.load(sys.stdin))
    elif command == "seed_dir":
        result = seed_dir(Path(args[0]), args[1:])
    elif command == "withhold":
        result = withhold()
    elif command == "sources":
        result = sources(Path(args[0]))
    elif command == "skills":
        result = skills(Path(args[0]))
    elif command == "pages":
        result = pages(Path(args[0]))
    elif command == "mint":
        result = mint(json.load(sys.stdin))
    elif command == "vault_id":
        result = vault_id(Path(args[0]))
    else:
        result = probe(Path(args[0]), args[1])
    print(json.dumps(result, default=str))
