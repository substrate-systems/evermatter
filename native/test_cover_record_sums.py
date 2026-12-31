"""Compare complete record reductions against Python on seeded invented rows."""

import asyncio
import json
import os
import random

from test_query_records_parity import (  # noqa: F401
    CID,
    HARBOR,
    LEGS,
    VOYAGED,
    VOYAGES,
    WORKS,
    ask,
    built_engine,
    collection,
    coordinator_url,
    engine,
    python_query,
    release,
    runtime_dir,
    same_bytes,
    vault_root,
)

from evermatter import query_data
from evermatter.governance import lifecycle

MEASURE = "éclat d'argile"
MANIFEST = HARBOR.replace("    note:", f'    "{MEASURE}": {{type: string}}\n    date: {{type: date}}\n    note:')


def test_reductions(ask, monkeypatch):  # noqa: F811
    rng = random.Random(int(os.environ.get("RECORD_SUMS_SEED", "60367")))
    rounds = int(os.environ.get("RECORD_SUMS_ROUNDS", "1"))
    assert rounds > 0
    monkeypatch.setattr(query_data, "PROFILE_MAX_DISTINCT", 3)
    cases = (
        "group:berths", "distinct:berths", "group:keeper", "distinct:keeper",
        f"sum:{MEASURE}", f"avg:{MEASURE}", f"min:{MEASURE}", f"max:{MEASURE}",
        "min:crew", "sum:crew", "latest:crew",
    )

    async def scenario(client, asker):
        readings = ["١,٢٣٤", "٠,١٢٥", "<५", "1:３0", "²", "٣/٤", "-４.٥", "2,٧"]
        await collection(client, WORKS, MANIFEST, [
            {
                "vessel": f"Hull {n}", "crew": 2**64 + 2_049 if n == 7 else n,
                "berths": [f"{rng.randrange(-5, 6)} m", str(n % 3)] if n % 3 else [],
                **({"keeper": {"name": str(rng.randrange(-4, 5)), "since": "2026-03-01"}} if n % 4 else {}),
                MEASURE: readings[n],
            }
            for n in range(8)
        ])
        handed_back = []
        async def compare(args, *, rest):
            oracle = await python_query(client, args)
            assert "error" not in oracle and not oracle.get("withheld"), (args, oracle)
            served = await asyncio.to_thread(asker.query, args)
            aggregate = args["options"]["aggregate"]
            if served.status == "not_served":
                handed_back.append((aggregate, served.reason))
            else:
                same_bytes(oracle, served, args)
                if rest:
                    await asker.compare_over_rest(args, aggregate)
            return oracle

        async def withheld(path, collection_id, requests):
            with monkeypatch.context() as patch:
                patch.setattr(lifecycle, "tombstoned_paths", lambda _root: frozenset({path}))
                hidden = await python_query(client, {"collection": collection_id, "options": {"aggregate": "count"}})
                assert hidden["error"]["code"] == "COLLECTION_NOT_FOUND", hidden
                for args in requests:
                    denied = await python_query(client, args)
                    assert json.dumps(denied) == json.dumps(hidden)
                    served = await asyncio.to_thread(asker.query, args)
                    assert (served.status, served.reason, served.reply) == ("not_served", "governance", None), denied

        requests = []
        for aggregate in cases:
            for i in range(rounds):
                args = {"collection": CID, "options": {"aggregate": aggregate}}
                filters = []
                if i:
                    filters.append({
                        "column": "vessel", "op": rng.choice(("eq", "ne")), "value": f"Hull {rng.randrange(10)}",
                    })
                # The latest case exercises date inference. The large integer exercises floating coercion.
                if aggregate == "latest:crew":
                    filters.append({"column": "vessel", "op": "ne", "value": "Hull 7"})
                if filters:
                    args["filters"] = filters
                await compare(args, rest=i == 0)
            requests.append(args)
        await withheld(WORKS, CID, requests)

        await collection(client, LEGS, VOYAGES, [
            {"voyage": "Aster", "cargo": [{"goods": "Lime"}]},
            {"voyage": "Yarrow", "stops": [{"port": "Marl", "hours": 1.5, "extra": "Internal memo"}]},
        ])
        args = {"collection": VOYAGED, "options": {"aggregate": "latest:voyage"}}
        reply = await compare(args, rest=True)
        assert reply["aggregate"]["row"]["stops"][0]["port"] == "Marl"
        assert "Internal memo" not in json.dumps(reply)
        await withheld(LEGS, VOYAGED, [args])
        assert not handed_back, (len(handed_back), handed_back)

    ask(scenario)
