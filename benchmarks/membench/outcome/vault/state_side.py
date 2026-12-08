"""The product side of a vault-suite working copy: seed its stores, warm its derived state, build a seed.

Runs as the arm's own product code under the working copy's pins (``state.side``), so every location it
writes is the copy's. It prints one JSON line. ``seed`` lays the Records store and the semantic index from
their frozen sources; ``warm`` builds the derived state that a running service would hold, once, so the
arm's server starts from it; ``build-seed`` brings a semantic index up to date with the copy's vault and
writes it out as a seed (``seed.build``).
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

from recall_parity import reach

WARM_SECONDS = 2 * 60 * 60


def lay_records(vault: Path, records: Path) -> dict:
    """Copy and migrate the Records store; refuses one this checkout's schema cannot serve."""
    collections, digest = reach.copy_records_store(records, vault)
    return {
        "collections": len(collections),
        "input_sha256": digest,
        "store_mode_dropped": drop_copied_store_mode(vault),
    }


def drop_copied_store_mode(vault: Path) -> dict | None:
    """Return a Records copy taken from a store-mode service to file mode, so the copy serves the frozen files.

    A live store in store mode holds its own pages, lexical rows and graph rows, which can differ from the
    frozen snapshot that the keys were read from. The owner's migration (``state.prepare``) refuses a store
    that already holds them, so this drops them first with the product rollback's own drop step. The full
    rollback is no use here: it projects the store's pages over the vault's files. Returns the store mode
    revision that was dropped, or None for a copy that was in file mode.
    """
    from exomem.collection_store import connection
    from exomem.vault_store import rollback

    target = connection.store_path(vault)
    with sqlite3.connect(str(target)) as probe:
        has_mode = probe.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'store_mode'"
        ).fetchone()
        row = (
            probe.execute("SELECT mode, revision FROM store_mode").fetchone() if has_mode else None
        )
    probe.close()
    if row is None or row[0] != "store":
        return None
    objects = 0
    # The copy's state root has no other writer, so the writer needs no lease (as ``reach.copy_records_store``).
    with connection.open_writer(target, lease_check=lambda: True) as writer:
        with writer.transaction() as tx:
            objects = tx.execute("SELECT count(*) FROM store_mode_objects").fetchone()[0]
            # A private helper on purpose: it is the one definition of what store mode put in the store.
            rollback._drop_store_mode(
                tx,
                vault,
                revision=row[1] + 1,
                why="serve the outcome suite's copy from its frozen files",
            )
    return {"revision": row[1], "objects": objects}


def enrol_records(vault: Path) -> list[str]:
    """Record in the copy's state manifest that its vault keeps collections in the store, as the store's host does.

    A fresh state root lacks that record, so the service would take the copied store for a stray file and wait
    for a vault replica that the frozen snapshot does not hold. The owner's adopt-local then admits the store at
    the arm's coordinator (``state.prepare``). Returns the store IDs that the manifest records.
    """
    from evermatter import state_migration
    from evermatter.collection_store import ownership

    def alone() -> bool:
        # The copy's state root has no other writer, so the record needs no lease (as ``reach.copy_records_store``).
        return True

    state_migration.record_collection_store_compatibility(vault, authority_check=alone)
    state_migration.record_collection_store_schema(vault, authority_check=alone)
    return sorted(ownership.enrollment(vault)[1])


def lay_index(vault: Path, seed: Path) -> dict:
    from evermatter import embeddings
    from evermatter import find as find_module

    copied = reach.copy_embedding_index(seed, vault)
    find_module.clear_cache()
    embeddings.clear_embedding_indexes()
    return copied


def seed(vault: Path, records: Path, seed_dir: Path) -> dict:
    from evermatter import state_migration

    # Start-up writes the first state manifest only while the state is empty; a copied semantic index
    # would make it refuse as unmigrated state, so the manifest comes first.
    state_migration.bootstrap_fresh_state(vault)
    laid = {
        "records": {**lay_records(vault, records), "enrolled": enrol_records(vault)},
        "index": lay_index(vault, seed_dir),
    }
    reach.check_embedding_seed(vault)
    return laid


def warm(vault: Path) -> dict:
    """The derived state a service holds: the product's warm-up, the link graph, the identity inventory,
    the activation index and the context catalogue.

    The product's warm-up only adopts a graph that it inherits, and a copy inherits none; without one,
    every lead would carry no links and no backlinks. The service builds it through its rebuild
    coordinator, so this builds it here, once (as ``reach.capture_arm`` does). The activation index and
    the context catalogue are built as ``incidents.arm_side.build_indexes`` builds them.
    """
    from evermatter import (
        context_catalogue,
        epistemic_graph,
        reserved_paths,
        warmup,
        working_set_index,
    )

    started = time.monotonic()
    stop = threading.Event()
    thread = warmup.start_background(vault, stop)
    thread.join(timeout=WARM_SECONDS)
    if thread.is_alive():
        stop.set()
        raise SystemExit(f"the product warm-up did not finish in {WARM_SECONDS} s")
    graph = None
    if epistemic_graph.graph_enabled():
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
        graph = epistemic_graph.sidecar_path(vault).exists()
    reserved_paths.schedule_identity_catalogue_warm(vault)
    identity = reserved_paths.await_identity_catalogue_warm(vault, WARM_SECONDS)
    if graph is False or not identity:
        raise SystemExit(
            f"the warm-up left no link graph ({graph}) or no identity inventory ({identity})"
        )
    # A running service holds its activation index and context catalogue. A copy without them makes
    # every case's server answer index_warming while it builds them in the background.
    anchors = working_set_index.WorkingSetIndex(vault).update(load_encoder=True)
    context_catalogue.ContextCatalogue(vault).rebuild()
    if not working_set_index.WorkingSetIndex(vault).anchors():
        raise SystemExit("the warm-up left an activation index with no anchors")
    return {
        "seconds": round(time.monotonic() - started, 1),
        "graph": graph,
        "identity_inventory": identity,
        "activation_index": {k: v for k, v in anchors.items() if isinstance(v, (int, bool, str))},
    }


def converge(vault: Path, since: str, *, bound: float = 30 * 60, poll: float = 5.0) -> dict:
    """Wait until the serving store's copied views, derived rows and first whole-vault sweep agree.

    This is a readiness check over the product's own state, never a write: the server running beside it does
    the reconciliation. ``since`` is the UTC second before that server started, in the same ISO form the
    importer records for its sweep, so a sweep record copied with the store cannot pass for this copy's one.
    """
    from exomem.collection_store import connection, edit_back
    from exomem.vault_store import read

    started = time.monotonic()
    target = connection.store_path(vault)
    last = {}
    while True:
        with sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=30) as store:
            sweep = read.unowned_sweep(store)
            counts = {
                name: store.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                for name in ("store_projection_queue", "store_derivation_queue")
            }
            counts["pending_views"] = store.execute(
                "SELECT count(*) FROM projection_state WHERE state='pending'"
            ).fetchone()[0]
            changed = 0
            after = ""
            while True:
                found, after = edit_back.changed_views(store, vault, after=after)
                changed += len(found)
                if after is None:
                    break
            counts["changed_views"] = changed
        waiting = {
            "sweep": sweep.get("at", "") < since,
            **{name: bool(count) for name, count in counts.items()},
        }
        last = {"sweep_at": sweep.get("at"), **counts}
        if not any(waiting.values()):
            return {"seconds": round(time.monotonic() - started, 1), **last}
        if time.monotonic() - started >= bound:
            raise SystemExit(f"the served store did not converge in {bound:g} s: {last}")
        time.sleep(poll)


def write_seed(vault: Path, out: Path) -> dict:
    """Copy the copy's serving semantic index and its active pointer into ``out/state/<dir>/``, as a seed reads it."""
    from evermatter import index_paths, state_paths

    source_dir = state_paths.vault_state_dir(vault)
    pointer = source_dir / index_paths.ACTIVE_SIDECAR_POINTER
    name = (
        pointer.read_text(encoding="utf-8").strip()
        if pointer.is_file()
        else index_paths.EMBEDDINGS_SIDECAR
    )
    target_dir = out / "state" / source_dir.name
    target_dir.mkdir(parents=True)
    reader = sqlite3.connect(f"file:{quote(str(source_dir / name))}?mode=ro", uri=True, timeout=30)
    copy = sqlite3.connect(str(target_dir / name))
    try:
        reader.backup(copy)
    finally:
        copy.close()
        reader.close()
    if pointer.is_file():
        shutil.copyfile(pointer, target_dir / index_paths.ACTIVE_SIDECAR_POINTER)
    return {"sidecar": name, "bytes": (target_dir / name).stat().st_size}


def build_seed(vault: Path, earlier: Path | None, out: Path) -> dict:
    """Bring ``earlier``'s semantic index (or none) up to date with the vault, prove it, and write it to ``out``.

    Stale passages are purged and embedded again, then the indexer embeds every new or changed page and
    prunes the pages that left the vault. The result passes the same check that ``prepare`` runs on a seed.
    """
    from evermatter import embeddings, state_migration

    state_migration.bootstrap_fresh_state(vault)
    laid = lay_index(vault, earlier) if earlier is not None else None
    index = embeddings.get_embedding_index(vault)
    stale = reach.stale_passages(vault, list(index.incremental_file_states())) if earlier else []
    # The indexer compares file times only, so a stale passage under an unchanged time is embedded again
    # only once it leaves the index.
    purged = index.purge_paths_if_present(stale) if stale else 0
    started = time.monotonic()
    indexed = embeddings.index_incremental(vault, log_fn=lambda _: None)
    reach.check_embedding_seed(vault)
    return {
        "earlier": laid,
        "stale_passages": len(stale),
        "purged": purged,
        "indexed": {k: v for k, v in indexed.items() if isinstance(v, (int, float, bool, str))},
        "index_seconds": round(time.monotonic() - started, 1),
        "seed": write_seed(vault, out),
    }


def subject_signals(vault: Path) -> dict:
    """The bounded recurrence signals and entity pages a subject-page build may choose from."""
    from evermatter import audit, note_types
    from evermatter.vault import parse_frontmatter

    report = audit.audit(vault, categories=["entity_recurrence"])
    findings = []
    for finding in report.findings[:200]:
        meta = finding.meta or {}
        pages = meta.get("pages") or []
        findings.append(
            {
                "title": meta.get("candidate") or finding.detail,
                "target": finding.path,
                "count": meta.get("page_count") or len(pages),
            }
        )
    basis = note_types.Basis(vault).reading()
    entities = []
    for page in sorted(vault.rglob("*.md")):
        relative = page.relative_to(vault).as_posix()
        try:
            frontmatter, _body, _raw = parse_frontmatter(page.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        note_type = basis.resolve(frontmatter.get("type")).note_type
        if note_type is not None and note_type.role == "entity":
            entities.append({"title": str(frontmatter.get("title") or page.stem), "path": relative})
    return {"entity_recurrence": findings, "entity_registry": entities}


def page_type(vault: Path, key: str) -> dict:
    """The merged registry's closed role for one note-type key."""
    from evermatter import note_types

    note_type = note_types.Basis(vault).reading().resolve(key).note_type
    return {
        "key": key,
        "registered": note_type is not None,
        "role": note_type.role if note_type is not None else None,
    }


def check_pages(frozen_vault: Path, built_vault: Path) -> dict:
    """The subject-page cap check, run with this copy's product code and pins."""
    from membench.outcome.vault.pages import check_pages as measure_pages

    return measure_pages(frozen_vault, built_vault)


def remove_page(vault: Path, path: str) -> dict:
    """Trash one page through the product's governed owner-side delete, in this copy's store mode.

    The harness uses the delete operation itself rather than unlinking the file: in store mode the same
    transaction retires the store's page and projects the Trash entry, so no row is left for the path.
    """
    from evermatter.collection_store import admission
    from evermatter.delete_file import DeleteFileError, delete_file
    from evermatter.vault_store import mode

    def delete_once() -> object:
        try:
            return delete_file(
                vault,
                path=path,
                confirm=True,
                force_orphan=True,
                force_superseded=True,
                allow_curated=True,
            )
        except DeleteFileError as error:
            raise SystemExit(f"delete_file refused {path}: {error.code}: {error.reason}") from error

    if mode.store_mode_active(vault):
        done = {}

        def offline_delete(_session, _token, _writer) -> None:
            # The writer context is the offline owner's admitted store writer, so delete_file's governed
            # store-mode branch commits through it rather than refusing as an off-thread write.
            done["result"] = delete_once()

        admission.store_mode_route(vault, "subject-page-removal", offline_delete)
        result = done["result"]
    else:
        result = delete_once()
    return {
        "method": "delete_file",
        "path": result.path,
        "trash_path": result.trash_path,
        "warnings": result.warnings,
    }


def create_note_rewrite_capability(vault: Path) -> dict:
    """Whether this copy's public create_note schema can replace an existing page path."""
    from membench.outcome.vault.pages import create_note_rewrites

    return {"rewrites": create_note_rewrites(vault)}


def main(argv: list[str]) -> dict:
    command, vault, *rest = argv
    vault_path = Path(vault)
    if command == "seed":
        return seed(vault_path, Path(rest[0]), Path(rest[1]))
    if command == "warm":
        return warm(vault_path)
    if command == "converge":
        return converge(vault_path, rest[0])
    if command == "build-seed":
        earlier, out = rest
        return build_seed(vault_path, Path(earlier) if earlier else None, Path(out))
    if command == "subject-signals":
        return subject_signals(vault_path)
    if command == "page-type":
        return page_type(vault_path, rest[0])
    if command == "check-pages":
        return check_pages(vault_path, Path(rest[0]))
    if command == "remove-page":
        return remove_page(vault_path, rest[0])
    if command == "create-note-rewrite-capability":
        return create_note_rewrite_capability(vault_path)
    raise SystemExit(f"unknown command {command!r}")


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:]), default=str))
