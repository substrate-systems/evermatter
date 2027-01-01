"""Whole-reply parity for the additional page-unit and stored-link cases.

Run with `PYTHONPATH=tests uv run python -m pytest -p conftest native/test_cover_page_units.py`.
`EVERMATTER_PAGE_UNITS_SEED` changes the store and request order.
`EVERMATTER_PAGE_UNITS_REQUESTS` changes how many requests run per case.
"""

from __future__ import annotations

import asyncio
import json
import os
import random

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    INSIGHTS,
    derived,
    engine_read,
    python_read,
    same_reply,
    save,
    vault_root,
)
from test_read_units_parity import execute, header, identity

from evermatter import read_engine_client
from evermatter import server as server_module


@pytest.mark.timeout(400)
def test_cover_page_units(vault_root, engine):  # noqa: F811
    seed = int(os.environ.get("EVERMATTER_PAGE_UNITS_SEED", "21847"))
    requests = int(os.environ.get("EVERMATTER_PAGE_UNITS_REQUESTS", "6"))
    rng = random.Random(seed)
    _, socket_path = engine
    native = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    native.reopen_store(1)

    failures = []

    async def compare(python, case, first):
        pages = []
        unit_links = case in ("missing-link-table", "old-graph-format")
        for number in range(first, first + 3):
            title = f"Vellum {rng.randrange(10**8):08d} {number}"
            path = f"{INSIGHTS}/{title}.md"
            ref = f"evermatter://memory/{identity(number)}"
            prose = f"The gauge reads {rng.randrange(10**6)}."
            if case == "empty-id":
                ordinary = f"## Claim\n\n{prose}\n\n"
                empty_id = f"## Claim\n\n- id: {' ' * rng.randrange(4)}\n\n{prose}\n\n"
                body = ordinary + empty_id * rng.randrange(1, 4) + ordinary
            elif case == "invalid-escape":
                # One malformed sequence and one real local reference give exactly one supersession.
                escape = rng.choice(("%FF", "%E2%82", "%ED%A0%80", "%F4%90%80%80"))
                body = (
                    f"- [fact] {prose} ^before\n\n## Claim\n\n- id: after\n"
                    f"- relations: supersedes: {title}{escape}#before, supersedes: #before\n\n"
                    "The gauge was recalibrated.\n"
                )
            elif case == "cherokee":
                letter = chr(rng.randrange(0xAB70, 0xABC0))
                variant = number - first
                if variant == 0:
                    body = f"## {letter} {letter.upper()}\n\n- [fact] {prose} ^gauge\n"
                elif variant == 1:
                    body = f"## Claim\n\n- category: {letter} {letter.upper()}\n\n{prose}\n"
                else:
                    body = (
                        f"- [fact] {prose} ^before\n\n## Claim\n\n- id: after\n"
                        f"- relations: supersedes: {letter}#before, supersedes: #before\n\n"
                        "The gauge was recalibrated.\n"
                    )
            else:
                body = f"- [fact] {prose} ^gauge\n- [fact] {prose}\n"
            await asyncio.to_thread(save, vault_root, path, header(number, title, "type: insight") + body)
            await derived(vault_root, path)
            pages.append((path, ref))

        shapes = []
        for path, ref in pages:
            if unit_links:
                listed = await python_read(python, {"page": path, "part": "units"})
                shapes.extend(
                    {"page": page, "options": {"unit_ref": unit["unit_ref"]}}
                    for page in (path, ref)
                    for unit in listed["units"]
                    if case == "missing-link-table" or unit["unit_ref"].endswith("#gauge")
                )
            else:
                shapes.extend({"page": page, "part": "units"} for page in (path, ref))

        if case == "old-graph-format":
            for at, (path, ref) in enumerate(pages):
                target, _ = pages[(at + 1) % len(pages)]
                locator = f"gauge-{first + at}"
                execute(
                    vault_root,
                    ("INSERT INTO store_unit_ids VALUES (?, ?, ?, 'gauge')", (locator, path, ref.replace("evermatter:", "exomem:"))),
                    ("INSERT INTO store_relationships VALUES (?, ?, 'supports', NULL, ?, NULL, 1, NULL)",
                     (f"edge-{locator}", locator, target)),
                )
                opened = await python_read(python, {"page": path, "options": {"unit_ref": ref + "#gauge"}})
                assert opened["stored_relationships"]["total"] == 1, opened
            # Leave one source current so its lookup finds the older format at the other end.
            for path, _ in pages[:-1]:
                execute(
                    vault_root,
                    ("UPDATE graph_nodes SET metadata = json_set(metadata, '$.structural.structure.format', 0) WHERE node_key = ?",
                     (f"file:{path}",)),
                )
        elif case == "missing-link-table":
            execute(vault_root, ("ALTER TABLE store_relationships RENAME TO parked_relationships", ()))
        try:
            # Cover every shape even if the seed would otherwise omit one.
            order = shapes + rng.choices(shapes, k=max(0, requests - len(shapes)))
            rng.shuffle(order)
            mismatches = []
            for args in order:
                oracle = await python_read(python, args)
                if case == "empty-id":
                    refs = [unit["unit_ref"] for unit in oracle["units"]]
                    assert len(refs) >= 3 and len(set(refs)) == len(refs), oracle
                elif case == "invalid-escape" or (case == "cherokee" and len(oracle["units"]) == 2):
                    old, new = oracle["units"]
                    assert new["supersedes"] == [old["id"]] and old["superseded_by"] == [new["id"]], oracle
                elif case == "cherokee":
                    unit, = oracle["units"]
                    assert unit["text"].startswith("The gauge reads")
                else:
                    assert oracle["status"] == "found"
                    assert oracle["stored_relationships_unchecked"] == (
                        "stored links could not be checked, so this unit may have links that are not shown"
                    )
                served = await asyncio.to_thread(engine_read, native, vault_root, args)
                try:
                    same_reply(oracle, served, f"{case}, seed {seed}, {args}")
                    assert json.dumps(oracle, ensure_ascii=False) == json.dumps(served.reply, ensure_ascii=False)
                except AssertionError as mismatch:
                    mismatches.append((args, served.reason, str(mismatch)))

            rules = vault_root / "Knowledge Base/_access.yaml"
            rules.write_text("excluded: [Notes]\n", encoding="utf-8")
            try:
                for path, _ in (pages if case == "cherokee" else pages[:1]):
                    args = next(shape for shape in shapes if shape["page"] == path)
                    withheld = await python_read(python, args)
                    plain = await python_read(python, {"page": path})
                    assert withheld == plain and withheld["error"], withheld
                    served = await asyncio.to_thread(engine_read, native, vault_root, args)
                    assert (served.status, served.reason, served.reply, served.records, served.intents) == (
                        "not_served", "governance", None, [], [],
                    )
            finally:
                rules.unlink()
            if mismatches:
                failures.append(f"{case}: {len(mismatches)}/{len(order)} replies differ. First: {mismatches[0]}")
        finally:
            if case == "missing-link-table":
                execute(vault_root, ("ALTER TABLE parked_relationships RENAME TO store_relationships", ()))

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as python:
            await compare(python, "empty-id", 1)
            await compare(python, "invalid-escape", 4)
            await compare(python, "cherokee", 7)
            await compare(python, "missing-link-table", 10)
            await compare(python, "old-graph-format", 13)

    asyncio.run(scenario())
    if failures:
        pytest.fail("\n".join(failures), pytrace=False)
