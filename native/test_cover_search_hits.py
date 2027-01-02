"""Compare complete compact unit replies against a prebuilt engine.

Run with PYTHONPATH=tests and pytest -p conftest. SEARCH_HITS_SEEDS accepts
comma-separated seeds and SEARCH_HITS_REQUESTS sets requests per case and seed.
"""

from __future__ import annotations

import asyncio
import json
import os
import random

from test_read_page_parity import (  # noqa: F401
    built_engine,
    coordinator_url,
    engine,
    owner_frame,
    release,
    runtime_dir,
    save,
    vault_root,
)
from test_read_units_parity import execute
from test_search_hunt import Side
from test_search_paging_parity import current
from test_search_parity import file_page, proven, python_search, serving

from evermatter import (
    passage_evidence,
    read_engine_client,
    read_engine_search_state,
    source_corrections,
    source_coverage,
)


VERDICTS = """schema_version: 1
verdicts:
  charted:
    description: The survey marks the position.
    labels: {el: "Τελικός"}
"""

CASES = (
    ("artifact", {"artifact_path": "Sources/Invented/sluice.txt"}, None, None),
    ("passages", {"declared_passages": 1}, None, None),
    ("translated", {}, "ΤΕΛΙΚΌΣ", "charted"),
    ("unregistered", {}, "ΑΔΟΚΊΜΑΣΤΟ", None),
    ("separator", {"description": "First\u2028Second"}, None, None),
    ("legacy", {}, None, None),
)


def test_compact_unit_hits(vault_root, engine, tmp_path):  # noqa: F811
    seeds = [int(value) for value in os.environ.get("SEARCH_HITS_SEEDS", "684731").split(",")]
    requests = int(os.environ.get("SEARCH_HITS_REQUESTS", "6"))
    rng = random.Random(seeds[0])
    markers = iter(rng.sample(range(10_000, 99_999), len(CASES) * 6))
    native = read_engine_client.ReadEngineClient(engine[1])
    native.reopen_store(1)
    side = Side(vault_root, native, tmp_path / "queries.jsonl", "Knowledge Base/Notes/Insights")
    pages, cases = {}, []

    for at, (name, frontmatter, verdict, expected) in enumerate(CASES):
        numbers = [next(markers) for _ in range(6)]
        category = f"inspection {name}"
        if verdict is None:
            units = [f"- [{category}] Survey marker {number} ^mark-{i}" for i, number in enumerate(numbers)]
        else:
            units = [
                f"## Claim\n\n- id: mark-{i}\n- category: {category}\n- verdict: {verdict}\n\n"
                f"Survey marker {number}.\n"
                for i, number in enumerate(numbers)
            ]
        body = "\n".join(units)
        if "declared_passages" in frontmatter:
            body += ("\n\n" + passage_evidence.render_key_block(["sluice-sheet"])
                     + source_coverage.CAPTURE_HEADING + "\n\nThe gate was measured.")
        number = 161 + 2 * at
        paths = []
        for identity in (number, number + 1):
            title = f"Sluice ledger {identity}"
            path = f"{side.folder}/{title}.md"
            pages[path] = file_page(identity, title, body, **frontmatter).replace(r"\u2028", "\u2028")
            paths.append(path)
        cases.append((name, category, numbers, expected, *paths, number + 1))

    async def scenario():
        async with serving() as client:
            await asyncio.to_thread(save, vault_root, "Knowledge Base/_Schema/semantic-language-registry.yaml", VERDICTS)
            await side.begin(client)
            await side.write(pages)
            legacy = cases[-1]
            # The generation keys already use the stored scheme. Only the parser summary
            # held the spelling emitted when it was written.
            execute(vault_root, (
                "UPDATE pages SET structure_json = json_set(structure_json, '$.parent_ref', "
                "replace(json_extract(structure_json, '$.parent_ref'), 'evermatter://', 'exomem://')) "
                "WHERE path IN (?, ?)", (legacy[4], legacy[5]),
            ))
            await current(vault_root)
            receipts = source_corrections.receipt_root(vault_root)
            receipts.mkdir(parents=True, exist_ok=True)
            for name, category, _, _, visible, withheld, identity in cases:
                before = await python_search(client, {"options": {"categories": [category]}})
                assert {hit["parent_path"] for hit in before["hits"]} == {visible, withheld}, (name, before)
                # The indexed units still match when an unreadable receipt silences their Source.
                (receipts / f"00000000-0000-4000-8000-{identity:012d}.json").write_text("", encoding="utf-8")
                assert source_corrections.silence(vault_root).covers(withheld)
            # None of these requests opens a vector, image or dataset sidecar.
            frame = owner_frame(vault_root)
            frame["state"]["search"] = read_engine_search_state.search_frame_state(vault_root)
            failures = {}
            for seed in seeds:
                chooser = random.Random(seed)
                for name, category, numbers, expected, visible, withheld, _ in cases:
                    for at in range(requests):
                        options = {"result_level": "unit"} if at % 3 == 2 else {"categories": [category]}
                        query = str(chooser.choice(numbers)) if at % 3 else ""
                        args = {"query": query, "options": options, "limit": chooser.randint(1, len(numbers))}
                        oracle, served = await asyncio.gather(
                            python_search(client, args),
                            asyncio.to_thread(native.request, "search", args, **frame),
                        )
                        assert {hit["parent_path"] for hit in oracle["hits"]} == {visible}, (name, args, oracle)
                        assert all(hit.get("verdict") == expected for hit in oracle["hits"]), (name, oracle)
                        if (served.status, served.reason) != ("served", None):
                            failures[name] = (args, served.reason)
                            break
                        proven(vault_root, served, search=True)
                        assert json.dumps(served.reply) == json.dumps(oracle), (name, args, served.reply, oracle)
                        assert {record["path"] for record in served.records} == {visible}, (name, args)
                        assert withheld not in json.dumps(served.reply), (name, args)
            assert not failures, failures

    asyncio.run(scenario())
