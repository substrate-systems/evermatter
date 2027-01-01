"""Compare complete recalls that reach a collection's capture method through subject records."""

import asyncio
import json
import os
import random
import uuid
from contextlib import closing

import pytest
import test_recall_day_parity as day
import test_recall_parity as harness
from test_governance_egress import write_rule, write_scope
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_recall_day_hunt import Hunt, hunt, ledger, person  # noqa: F401
from test_recall_parity import (  # noqa: F401
    built_engine,
    engine,
    packets,
    release,
    runtime_dir,
    vault_root,
)

from evermatter import deferred_index
from evermatter.collection_store import runtime
from evermatter.governance import egress
from evermatter.vault_store import read


pytestmark = [
    pytest.mark.timeout(int(os.environ.get("EVERMATTER_METHOD_TIMEOUT", "50"))),
    pytest.mark.parametrize("engine", [1 << 30], indirect=True),
]


@pytest.mark.parametrize("seed", [int(seed) for seed in os.environ.get("EVERMATTER_METHOD_SEEDS", "70519").split(",")])
@pytest.mark.parametrize("case", ("missing-ref", "archived-skill", "invocation-disabled-skill"))
def test_subject_capture_method(hunt: Hunt, case: str, seed: int, monkeypatch):  # noqa: F811
    # A collection's first publication must finish before the reader can reach its rows.
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(runtime, "PUBLISH_SETTLE_SECONDS", 0.1)
    pick = random.Random(seed)
    count = int(os.environ.get("EVERMATTER_METHOD_REQUESTS", "1"))
    method_id = str(uuid.UUID(int=pick.getrandbits(128), version=4))
    amount = pick.randrange(1, 100)
    name = "Tavin Rell"
    title = f"Folding guide {pick.randrange(100_000):05d}"
    path = f"Knowledge Base/Notes/Insights/{title}/SKILL.md"
    ref = f"evermatter://memory/{method_id}" if case == "missing-ref" else path
    declared = ("claims: {terms: [owes]}\nsubject: {field: person, measure: amount, recent: 0}\n"
                f"capture: {{method: {json.dumps(ref)}}}\n")
    args = [
        {"turn": pick.choice((f"What does {name} owe me?", f"How much does {name} owe?", f"Tell me what {name} owes me.")),
         "max_chars": pick.randrange(9_000, 16_000)}
        for _ in range(count)
    ]
    switch = ("disable-model-invocation: true\nuser-invocable: false" if case == "invocation-disabled-skill"
              else "status: archived")
    method = (
        f"---\nevermatter_id: {method_id}\nname: folding-guide\ndescription: Fold a paper guide.\n"
        f"{switch}\n---\n\n"
        f"# {title}\n\nFold the guide twice.\n"
    )

    # This fixture has no deferred saves, but the engine still requires the worker's empty index.
    with closing(deferred_index._connect(hunt.root, create=True)):
        pass

    async def scenario() -> None:
        await asyncio.to_thread(hunt.ledger, ledger(day.TIDES, "Balance Book", declared), "Balance Book",
                                [{"label": "Balance", "person": f"evermatter://memory/{day.MARA}", "amount": amount}],
                                day.TIDES)
        assert hunt.counts["collections"] == hunt.counts["rows"] == 1
        pages = {f"{day.PEOPLE}/{name}.md": person(name, day.MARA)}
        if case != "missing-ref":
            pages[path] = method
        await hunt.settle(pages)
        for request in args:
            python, native = await hunt.ask(request)
            entries = python["subject_records"]["entries"]
            assert len(entries) == 1 and entries[0]["total"]["sum"] == amount, entries
            assert "method" not in entries[0], entries
            assert native is not None, hunt.counts
            assert not (diff := harness.difference(python, native)), diff

        # A previously absent id can acquire an owner without making the owner readable.
        if case == "missing-ref":
            await hunt.settle({path: method.replace(switch, "status: active")})
        assert read.holds_file(hunt.root, path)
        write_scope(hunt.root, paths=path.removeprefix("Knowledge Base/"))
        write_rule(hunt.root, ceiling=egress.LEVEL_NONE, audience="owner")
        assert not egress.quick_page_visible(hunt.root, path)
        python, native = await hunt.ask(args[0])
        entries = python["subject_records"]["entries"]
        assert len(entries) == 1 and "method" not in entries[0], entries
        assert all(value not in json.dumps(python) for value in (title, method_id, "folding-guide"))
        assert native is None and hunt.counts["refused:governance"] == 1, hunt.counts

    hunt.run(scenario)
