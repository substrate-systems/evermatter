"""Compare complete search replies for metadata filters over invented vaults.

Run with `PYTHONPATH=tests uv run python -m pytest -p conftest -n 2 native/test_equal_search_filters.py`.
Omit `-n 2` and add `-s` to print the per-vault counts from a passing run.
`SEARCH_FILTER_SEED` changes the seed and `SEARCH_FILTER_ROUNDS` sets how many
times each single filter and pair is tried per vault.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
from collections import Counter
from datetime import date, timedelta
from difflib import unified_diff
from itertools import combinations

import pytest

from test_search_parity import (
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    engine_search,
    file_page,
    python_search,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    serving,
    settled,
    vault_root,  # noqa: F401
)
from test_recall_parity import seed as save_pages

from evermatter import deferred_index, kbdir, note_types, read_engine_client


def invented(rng: random.Random) -> str:
    return f"vezz{rng.randrange(16 ** 6):06x}"


def draw_pages(rng, managed):
    term = invented(rng)
    tags = [invented(rng) for _ in range(3)]
    types = [kind.key for kind in note_types.shipped(note_types.accepts_unit_writes)]
    start = date(2025, 6, 1)
    days = [(start + timedelta(days=day)).isoformat() for day in range(5)]
    pages = {}
    kinds = {"note"}
    present_types = set()
    for at in range(15):
        title = invented(rng)
        body = f"{term} {invented(rng)}." if rng.randrange(4) else f"{invented(rng)}."
        fields = {"updated": None}
        if at % 4:
            fields["updated"] = rng.choice(days)
        if at % 5:
            fields["tags"] = rng.sample(tags, rng.randrange(1, len(tags) + 1))
        if at % 3:
            path = managed / "Notes" / "Insights" / f"{title}.md"
            fields["type"] = rng.choice(types) if at % 6 != 1 else None
        else:
            extension, kind = (("png", "image") if at % 2 else ("pdf", "document"))
            original = managed / "Evidence" / f"{title}.{extension}"
            path = original.with_suffix(f".{extension}.md")
            fields.update(evidence_file=original.as_posix(), media_type=kind)
            if kind == "image" and at % 4:
                fields["capture_date"] = rng.choice(days)
            kinds.add(kind)
        if page_type := fields.get("type", "source"):
            present_types.add(page_type)
        pages[path.as_posix()] = file_page(at, title, body, **fields)
    return pages, term, {"types": sorted(present_types), "tags": tags, "file_types": sorted(kinds)}, days


def draw_request(rng, axes, term, values, days):
    args = {"query": rng.choice(("", term, term, invented(rng))), "limit": rng.choice((1, 5, 20)),
            "detail": rng.choice(("compact", "full")), "options": {"rerank": False}}
    for axis in axes:
        if axis == "time":
            field = rng.choice(("page.updated", "page.capture_date"))
            day = rng.choice(days)
            test = rng.choice(({"$eq": day}, {"$gte": day}, {"$lte": day}, {"$gte": days[0], "$lte": day}))
            args["filters"] = {field: test}
        else:
            pool = [*values[axis], invented(rng)]
            picked = rng.sample(pool, rng.choice((1, 1, 2)))
            if rng.randrange(3) == 0:
                picked = [value.upper() for value in picked]
            if rng.randrange(4) == 0:
                picked = [f" {value} " for value in picked]
            if axis == "file_types" and rng.randrange(2):
                key = rng.choice(("file_types", "exclude_file_types"))
                args["options"][key] = picked
            else:
                args[axis] = picked
    return args


@pytest.mark.parametrize("store", range(3))
def test_search_filter_singles_and_pairs_agree(vault_root, engine, store):  # noqa: F811
    seed = int(os.environ.get("SEARCH_FILTER_SEED", "684193")) + store
    rounds = int(os.environ.get("SEARCH_FILTER_ROUNDS", "4"))
    assert rounds > 0
    rng = random.Random(seed)
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    managed = kbdir.managed_root(vault_root).relative_to(vault_root)
    pages, term, values, days = draw_pages(rng, managed)
    axes = (*values, "time")
    shapes = [shape for size in (1, 2) for shape in combinations(axes, size)]
    counts = Counter()
    failures = []

    async def compare():
        async with serving() as client:
            await asyncio.to_thread(save_pages, vault_root, pages)
            # Direct writes leave no pending tool writes, but the engine needs the schema that proves this.
            deferred_index._connect(vault_root, create=True).close()
            await settled(vault_root, pages)
            for number, shape in enumerate(shapes * rounds):
                args = draw_request(rng, shape, term, values, days)
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                oracle = await python_search(client, args)
                if served.status == "not_served":
                    assert served.reason and served.reply is None, (args, served)
                    counts[f"handed_back:{served.reason}"] += 1
                    continue
                assert (served.status, served.reason) == ("served", None), (args, served)
                theirs, ours = (json.dumps(reply, indent=1).splitlines() for reply in (oracle, served.reply))
                diff = "\n".join(unified_diff(theirs, ours, "python", "engine", n=1, lineterm=""))
                if diff:
                    counts["different"] += 1
                    failures.append(f"request {number} {args!r}\n{diff}")
                else:
                    counts["equal"] += 1

    asyncio.run(compare())
    summary = f"search filters seed={seed} requests={sum(counts.values())} {dict(sorted(counts.items()))}"
    print(summary)
    assert not failures, "\n".join([summary, *failures])
    assert counts["equal"], summary


def test_ordered_date_filters_compare_the_recorded_day(vault_root, engine):  # noqa: F811
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    managed = kbdir.managed_root(vault_root).relative_to(vault_root)
    originals = [managed / "Evidence" / f"Velzun {at}.png" for at in range(4)]
    dates = [
        ("2025-06-01", "2025-06-03"),
        ("2025-06-02T18:45:00Z", "2025-06-01"),
        ("2025-06-03", "2025-06-02"),
        (None, None),
    ]
    pages = {
        f"{original.as_posix()}.md": file_page(
            at, original.stem, "Norvex.", evidence_file=original.as_posix(),
            media_type="image", updated=updated, capture_date=captured,
        )
        for at, (original, (updated, captured)) in enumerate(zip(originals, dates, strict=True))
    }

    async def compare():
        async with serving() as client:
            await asyncio.to_thread(save_pages, vault_root, pages)
            deferred_index._connect(vault_root, create=True).close()
            await settled(vault_root, pages)
            for args, expected in (
                ({"filters": {"page.updated": {"$gte": "2025-06-02", "$lte": "2025-06-02"}}}, {1}),
                ({"filters": {"page.updated": {"$lt": "2025-06-02"}}}, {0}),
                ({"query": "norvex", "file_types": ["image"], "options": {"rerank": False},
                  "filters": {"page.capture_date": {"$gt": "2025-06-01", "$lte": "2025-06-02"}}}, {2}),
            ):
                oracle = await python_search(client, args)
                assert {hit["title"] for hit in oracle["hits"]} == {originals[at].stem for at in expected}, oracle
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                assert (served.status, served.reason) == ("served", None), (args, served.reason)
                assert json.dumps(served.reply) == json.dumps(oracle), args
            for filter_test in (
                {"$gte": "2025-06-02T12:00:00Z"},
                {"$gte": "2025-02-29"},
                {"$eq": "2025-06-02"},
            ):
                args = {"filters": {"page.updated": filter_test}}
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                assert (served.status, served.reason, served.reply) == ("not_served", "args_unported_filters", None), args

    asyncio.run(compare())
