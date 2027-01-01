"""Compare complete recalls of subject ledgers whose schema has no Records display order."""

from __future__ import annotations

import asyncio
import os
import random

import pytest
from test_recall_day_hunt import FIELDS, Hunt, day, harness, ledger, person
from test_read_page_parity import (
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    vault_root,  # noqa: F401
)

from test_recall_parity import packets  # noqa: F401

from evermatter import access, deferred_index

PERSON = "Neris Vellin"
PAGE = f"{day.PEOPLE}/{PERSON}.md"
DECLARATION = (
    "claims: {terms: [gauges]}\n"
    "subject: {field: person, measure: amount, state: phase, order: day, show: [label, changed]}\n"
)


def manifest(shape):
    fields = FIELDS | {"phase": "{type: string}", "changed": "{type: string}"}
    if shape == "child table":
        fields["samples"] = "{type: array, items: {type: object, properties: {target: {type: string}}}}"
        return ledger(day.TIDES, "Glass Gauge Register", DECLARATION +
                      "record_presentation:\n  version: 1\n  tables:\n"
                      "    - field: samples\n      columns: [{field: target, type: link, link_kind: wikilink}]\n", fields)
    header = ledger(day.TIDES, "Glass Gauge Register", DECLARATION, fields).split("item_schema:")[0]
    members = ", ".join(f"{name}: {spec}" for name, spec in fields.items())
    return f"{header}item_schema: {{natural_key: [label], fields: {{{members}}}}}\n---\n"


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("shape", ["flow schema", "child table"])
def test_subject_columns_without_display_order(vault_root, engine, packets, monkeypatch, shape):  # noqa: F811
    seed = int(os.environ.get("EVERMATTER_SUBJECT_SEED", "7304"))
    rounds = int(os.environ.get("EVERMATTER_SUBJECT_ROUNDS", "1"))
    pick = random.Random(seed)
    hunt = Hunt(vault_root, engine[1], packets, monkeypatch)
    rows = [
        {"label": f"Gauge {i}", "person": f"evermatter://memory/{day.MARA}",
         "amount": pick.randint(-200, 200) if i else None, "phase": f"Phase {pick.randrange(3)}",
         "changed": f"Gauge stamp {i}", **({"day": f"2030-02-{pick.randint(1, 21):02d}"} if i % 2 else {})}
        for i in range(7)
    ]
    open_ask = {"turn": f"What gauges name {PERSON}?", "max_chars": 12_000}

    async def scenario():
        await asyncio.to_thread(hunt.ledger, manifest(shape), "Glass Gauge Register", rows, day.TIDES)
        assert (hunt.counts["collections"], hunt.counts["rows"]) == (1, len(rows))
        # The service gives its first public note save a pending-write index. This vault starts with no pending writes.
        deferred_index._connect(vault_root, create=True).close()
        await hunt.settle({PAGE: person(PERSON, day.MARA)})
        for i in range(rounds):
            args = open_ask if not i else {
                "turn": f"What gauges name {PERSON}? Reading {pick.randrange(100_000)}.",
                "max_chars": pick.randrange(9_000, 15_001),
            }
            python, ours = await hunt.ask(args)
            [entry] = python["subject_records"]["entries"]
            assert entry["total"] == {"rows": len(rows), "sum": sum(row["amount"] or 0 for row in rows)}
            assert all("row_changed" in row for row in entry["newest"])
            assert ours is not None, (seed, shape, i, hunt.counts)
            assert not (found := harness.difference(python, ours)), (seed, shape, i, found)
            if (i + 1) % 25 == 0:
                print(f"{seed} {shape}: {i + 1} complete replies compared", flush=True)

        # The paired test uses the same page and rows so an allow result cannot stand in for the denial.
        access.access_config_path(vault_root).write_text(
            f"excluded: [\"{PAGE.removeprefix('Knowledge Base/')}\"]\n", encoding="utf-8"
        )
        python, ours = await hunt.ask(open_ask)
        assert not harness.places(python, PERSON)
        assert "subject_records" not in python
        assert ours is None and hunt.counts["refused:governance"] == 1, hunt.counts

    hunt.run(scenario)
