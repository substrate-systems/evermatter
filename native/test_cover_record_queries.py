"""Seeded comparisons of complete query_records pages on invented stores."""

import asyncio
import json
import os
import random
from uuid import UUID

from test_query_records_parity import (  # noqa: F401
    CID, HARBOR, LINKED, LINKS, PILOTS, WORKS, ask, built_engine, collection, coordinator_url, engine, published,
    python_query, release, runtime_dir, same_bytes, vault_root,
)

from evermatter.governance import lifecycle


async def compare(asker, args):
    oracle = await python_query(asker.client, args)
    served = await asyncio.to_thread(asker.query, args)
    same_bytes(oracle, served, (args, served.reason))
    return oracle


async def withheld(asker, monkeypatch, path, args, private):
    with monkeypatch.context() as patch:
        patch.setattr(lifecycle, "tombstoned_paths", lambda root: frozenset({path}))
        oracle = await python_query(asker.client, args)
        served = await asyncio.to_thread(asker.query, args)
        assert oracle == {"error": {"code": "COLLECTION_NOT_FOUND",
                                    "message": "Collection was not found. Nothing was read or changed."}}
        assert private not in json.dumps(oracle)
        assert (served.status, served.reason, served.reply, served.records) == ("not_served", "governance", None, [])
        # The door leaves the entire answer, including its wording, to the worker.
        assert json.dumps(await python_query(asker.client, args)) == json.dumps(oracle)


def test_missing_row_references(ask, vault_root, monkeypatch):  # noqa: F811
    rng = random.Random(int(os.environ.get("RECORD_SEED", "734")))

    async def scenario(client, asker):
        def missing():
            return f"evermatter://record/{LINKED}/{UUID(int=rng.getrandbits(128), version=4)}"

        shared = missing()
        rows = [{"pilot": f"Skiff {n}", "home": shared, "routes": [missing(), shared],
                 "watch": {"berth": missing()}} for n in range(5)]
        rows.append({"pilot": "Beacon", "routes": [missing() for _ in range(26)]})
        # Each long key is distinct even when the displayed prefixes coincide.
        rows.append({"pilot": "Buoy", "routes": [f"evermatter://plan/{LINKED}/{'x' * 125}{n}" for n in range(24)]})
        await collection(client, PILOTS, LINKS, rows)
        await published(vault_root)
        all_rows = {"collection": LINKED}
        await withheld(asker, monkeypatch, PILOTS, all_rows, shared)
        full = await compare(asker, all_rows)
        assert full["links_without_page"]["count"] == 61
        assert len(full["links_without_page"]["values"]) < 20
        short = await compare(asker, dict(all_rows, filters=[{"column": "pilot", "value": "Beacon"}]))
        assert len(short["links_without_page"]["values"]) == 20
        for n in range(int(os.environ.get("RECORD_DRAWS", "10"))):
            args = dict(all_rows, limit=rng.randint(1, 4), sort_by="pilot", descending=bool(n % 2))
            if n % 3:
                args["columns"] = rng.sample(list(rows[0]), rng.randint(1, 4))
            if n % 4:
                args["filters"] = [{"column": "pilot", "op": "contains", "value": str(rng.randrange(5))}]
            page = await compare(asker, args)
            if page["continuation"]:
                await compare(asker, dict(args, more=page["continuation"]))

    ask(scenario)


def test_projected_values(ask, vault_root, monkeypatch):  # noqa: F811
    rng = random.Random(int(os.environ.get("RECORD_SEED", "734")))

    async def scenario(client, asker):
        text = "Réal's \"Quay\"\\\n"
        rows = [{"vessel": f"Hull {n}", "berths": [text, str(rng.randrange(9))],
                 "keeper": {"name": str(n)}, "built": f"2025-03-0{n}"} for n in range(1, 5)]
        rows.extend([{"vessel": "Lime", "berths": []}, {"vessel": "Ash", "crew": 2**63}])
        await collection(client, WORKS, HARBOR, rows)
        await published(vault_root)
        page = {"collection": CID, "columns": ["vessel", "berths"]}
        for args in (
            page, dict(page, options={"date_from": "", "date_to": ""}), dict(page, sort_by="berths"),
            dict(page, filters=[{"column": "berths", "op": "contains", "value": "Quay"}]),
            dict(page, filters=[{"column": "berths", "value": rows[0]["berths"]}]),
            dict(page, filters=[{"column": "berths", "op": "in", "value": [rows[1]["berths"], None]}]),
            dict(page, filters=[{"column": "keeper", "op": "exists"}]),
        ):
            await withheld(asker, monkeypatch, WORKS, args, "Hull")
            await compare(asker, args)
        whole = {"collection": CID}
        assert str(2**63) in json.dumps(await python_query(client, whole))
        assert (await asyncio.to_thread(asker.query, whole)).reason == "page_unported"
        for n in range(int(os.environ.get("RECORD_DRAWS", "10"))):
            args = dict(page, limit=rng.randint(1, 5), descending=bool(n % 2))
            if n % 2:
                args["sort_by"] = "berths"
            if n % 3:
                args["options"] = {"date_column": "built", "date_from": "", "date_to": f"2025-03-0{rng.randint(1, 4)}"}
            op = rng.choice(("contains", "icontains", "startswith", "exists", "missing"))
            field = "keeper" if op in ("exists", "missing") and n % 2 else "berths"
            value = rng.choice((str(rng.randrange(9)), "RÉAL", repr(text), "[", "\\n", ""))
            args["filters"] = [{"column": field, "op": op, "value": value}]
            await compare(asker, args)

    ask(scenario)
