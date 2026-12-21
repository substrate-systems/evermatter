"""The arm's own half of the continuity cases: what an earlier conversation wrote, planted through product commands.

The runner starts this file the way it starts ``arm_side.py`` (the arm's ``PYTHONPATH`` and pins), so every page it
plants goes through the arm's own writers, never through a hand-built page. A page has the frontmatter, identity and
indexes the product gives it.

    python continuity_arm.py steps VAULT WORK    # a list of steps on stdin; prints the page each one planted
    python continuity_arm.py rows VAULT          # a list of {collection, where} on stdin; prints each row's id
    python continuity_arm.py facts VAULT         # {gold, served} on stdin; prints what the product's own stores hold of each page

A step is one of five ops, a closed set this file implements: ``note``, ``source``, ``episode``, ``supersede`` and
``collection`` (a Records collection with its rows).
``age_hours`` on a step sets the page file's modification time that many hours before the run, so the vault's recency
order is the case's story whatever day the case runs on.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _planted(vault: Path, step: dict, path: str) -> dict:
    """What a step wrote: its id, op, path (relative to the vault) and the page's memory ref."""
    from evermatter import memory_refs
    from evermatter.vault import parse_frontmatter

    frontmatter, _, _ = parse_frontmatter((vault / path).read_text(encoding="utf-8"))
    identity = memory_refs.read_identity(frontmatter).id
    if "age_hours" in step:
        aged = time.time() - float(step["age_hours"]) * 3600
        os.utime(vault / path, (aged, aged))
    return {
        "id": step["id"],
        "op": step["op"],
        "path": path,
        "ref": memory_refs.memory_ref(identity),
    }


def _note(vault: Path, step: dict) -> str:
    from evermatter import commands

    written = commands.op_note(
        vault,
        title=step["title"],
        note_type=step["note_type"],
        content=step["content"],
        domain=step.get("domain"),
    )
    return _vault_relative(vault, written["path"])


def _source(vault: Path, work: Path, step: dict) -> str:
    """Capture a Source through the arm's own seeding (``arm_side.seed_sources``); its page's path."""
    sys.path.insert(0, str(HERE))
    from arm_side import seed_sources

    return _vault_relative(vault, seed_sources(vault, work, [step])[0]["page"])


def _vault_relative(vault: Path, path: str) -> str:
    """The product names a page from the vault root (``Knowledge Base/...``) in some results and from the knowledge base in others."""
    from evermatter.kbdir import kb_dirname

    return (
        path
        if (vault / path).is_file()
        else (vault / kb_dirname() / path).relative_to(vault).as_posix()
    )


def _episode(vault: Path, step: dict) -> str:
    from evermatter import commands
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.schema import load_source_schema

    fields = {
        key: step[key]
        for key in ("subject", "summary", "worked_on", "decided", "open", "said")
        if key in step
    }
    with request_scope(owner_principal(surface="mcp")):
        recorded = commands.op_episode_memory(
            vault, load_source_schema(vault), action="record", **fields
        )
    if recorded.get("error"):
        raise RuntimeError(
            f"recording the episode {step['id']!r} failed: {json.dumps(recorded)[:300]}"
        )
    return _vault_relative(vault, recorded["source"]["path"])


def _supersede(vault: Path, step: dict, planted: dict[str, dict]) -> str:
    """Replace a page with a new version of it, as the product's supersede does: its preview, then its commit."""
    from evermatter import commands

    request = {
        "old_path": planted[step["replaces"]]["path"]
        if step["replaces"] in planted
        else step["replaces"],
        "content": step["content"],
        "note_type": step["note_type"],
        "title": step["title"],
        "reason": step["reason"],
    }
    preview = commands.op_replace(vault, validate_only=True, **request)
    committed = commands.op_replace(
        vault,
        draft_id=preview.get("draft_id"),
        draft_hash=preview.get("draft_hash"),
        draft_token=preview.get("draft_token"),
        relation_disposition="reviewed_none",
        relation_review_hash=preview.get("relation_review_hash"),
        relation_review_reason="The harness plants the correction without a relation.",
        **request,
    )
    return _vault_relative(vault, committed["new_path"])


def _collection(vault: Path, step: dict) -> str:
    """A Records collection with its rows, created as the runner's own ``seed_collections`` creates one; its manifest's path."""
    sys.path.insert(0, str(HERE))
    from arm_side import seed_collections

    (written,) = seed_collections(
        vault,
        [{key: step[key] for key in ("manifest_path", "manifest", "body", "rows") if key in step}],
    )
    return written["path"]


def run_steps(vault: Path, work: Path, steps: list[dict]) -> list[dict]:
    """Plant each step in order as the owner of this vault; a refused write raises, since a missing plant measures nothing."""
    from evermatter.governance.principal import owner_principal, request_scope

    planted: dict[str, dict] = {}
    for step in steps:
        op, started = step["op"], time.perf_counter()
        with request_scope(owner_principal(surface="mcp")):
            if op == "note":
                path = _note(vault, step)
            elif op == "source":
                path = _source(vault, work, step)
            elif op == "episode":
                path = _episode(vault, step)
            elif op == "supersede":
                path = _supersede(vault, step, planted)
            elif op == "collection":
                path = _collection(vault, step)
            else:
                raise RuntimeError(f"unknown continuity step op {op!r}")
        # A collection's manifest carries a collection id, not a page identity: its rows are the gold, found by ``rows``.
        page = (
            {"id": step["id"], "op": op, "path": path, "ref": None}
            if op == "collection"
            else _planted(vault, step, path)
        )
        planted[step["id"]] = {**page, "seconds": round(time.perf_counter() - started, 2)}
    return list(planted.values())


def rows(vault: Path, wanted: list[dict]) -> list[dict]:
    """The record id of each row a case planted, found by the exact field values it planted, never by title words."""
    from evermatter import commands
    from evermatter.governance.principal import owner_principal, request_scope

    found = []
    with request_scope(owner_principal(surface="mcp")):
        for want in wanted:
            listed = commands.op_record_memory(
                vault, action="query", collection=_vault_relative(vault, want["collection"])
            )
            matches = [
                row
                for row in listed.get("rows", listed.get("items", ()))
                if all(_field(row, key) == value for key, value in want["where"].items())
            ]
            found.append(
                {"name": want["name"], "record_ids": [row.get("record_id") for row in matches]}
            )
    return found


def _field(row: dict, key: str):
    return (row.get("fields") or row.get("item") or row).get(key)


def _names(value, identifiers: set[str]) -> bool:
    """Whether a served-context value holds one of the identifiers, as a whole string or as a ref before its ``#`` fragment."""
    if isinstance(value, str):
        return value in identifiers or value.partition("#")[0] in identifiers
    if isinstance(value, dict):
        return any(_names(item, identifiers) for item in value.values())
    if isinstance(value, list):
        return any(_names(item, identifiers) for item in value)
    return False


def _blocks(vault: Path, served_id: str, identifiers: set[str]) -> list[str] | None:
    """The top-level blocks of one served-context record that name any identifier, read through the product's own reader.

    None when the record cannot be read: what it served is unknown, not empty.
    """
    from evermatter import served_context

    result = served_context.read(vault, served_context_id=served_id)
    if result.get("state") != "ready":
        return None
    return sorted(key for key, value in result["record"].items() if _names(value, identifiers))


def _media_job(vault: Path, sidecar: str) -> dict | None:
    """The media job state of a captured file's companion page, from the job store; None when no job names it."""
    import sqlite3

    from evermatter import media_jobs

    path = media_jobs.job_store_path(vault)
    if not path.is_file():
        return None
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as connection:
        row = connection.execute(
            "SELECT state, attempts FROM jobs WHERE sidecar_rel = ?", (sidecar,)
        ).fetchone()
    return None if row is None else {"state": row[0], "attempts": row[1]}


def facts(vault: Path, spec: dict) -> dict:
    """What the product's own stores hold of each gold page, and which served-context records named it.

    ``spec`` is ``{gold: [{name, kind, path, ref, record_id?}], served: [served-context id]}``. A store that cannot be
    read gives None for its stage, never False.
    """
    from evermatter import context_catalogue, lexstore
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.kbdir import kb_dirname

    knowledge_base = kb_dirname()
    catalogue_live = lexstore.page_catalogue_kept() and lexstore.lexical_path(vault).exists()
    catalogue = context_catalogue.ContextCatalogue(vault)
    # A disabled or broken catalogue reads as empty, and reading a missing one creates an empty one: both are unknown.
    catalogue_readable = catalogue.path.exists() and catalogue.readable()
    entries = catalogue.task_entries() if catalogue_readable else ()
    pending = catalogue.pending() if catalogue_readable else {}
    catalogue.close()
    catalogued = {entry.path for entry in entries} | {entry.ref for entry in entries if entry.ref}
    found = {}
    with request_scope(owner_principal(surface="mcp")):
        for page in spec["gold"]:
            path = page["path"]
            # A client names a page by its ref, by its path from the vault root or by its path from the knowledge base.
            identifiers = {
                value
                for value in (
                    page.get("ref"),
                    path,
                    path and path.removeprefix(knowledge_base + "/"),
                    page.get("record_id"),
                )
                if value
            }
            blocks = {
                served_id: _blocks(vault, served_id, identifiers) for served_id in spec["served"]
            }
            if page["kind"] == "row":
                found[page["name"]] = {
                    "captured": page.get("record_id") is not None,
                    "indexed": "not_applicable",
                    "eligible": "not_applicable",
                    "blocks": blocks,
                    "identifiers": sorted(identifiers),
                }
                continue
            # Both stores name a page from the vault root, as the plant does (the lexical store answers None for any other form).
            # An absent or disabled catalogue answers None for every page, which says nothing of this one: unknown.
            row = lexstore.page_content_hashes(vault, [path]).get(path) if catalogue_live else None
            found[page["name"]] = {
                "captured": (vault / path).is_file(),
                "indexed": row is not None if catalogue_live else None,
                "eligible": (path in catalogued or page["ref"] in catalogued)
                if catalogue_readable
                else None,
                # Why the catalogue holds the page back, when it does: a reason the stage report can show.
                "pending": pending.get(path),
                "blocks": blocks,
                "identifiers": sorted(identifiers),
                "media_job": _media_job(vault, path),
            }
    return found


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    stdin = json.load(sys.stdin)
    if command == "steps":
        result = run_steps(Path(args[0]), Path(args[1]), stdin)
    elif command == "facts":
        result = facts(Path(args[0]), stdin)
    else:
        result = rows(Path(args[0]), stdin)
    print(json.dumps(result, default=str))
