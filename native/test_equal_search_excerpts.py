"""Compare complete search replies for generated excerpts on settled stores.

Set EVERMATTER_EXCERPT_SEEDS (comma-separated integers) and
EVERMATTER_EXCERPT_PAGES (pages per store) for a longer run.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import random
from collections import Counter
from difflib import unified_diff
from pathlib import Path

import pytest
from test_search_parity import (
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    engine_search,
    extracted,
    file_page,
    python_search,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    serving,
    settled,
    vault_root,  # noqa: F401
)
from test_recall_parity import seed as write_pages

from evermatter import deferred_index, kbdir, read_engine_client


def padding(length: int) -> str:
    unit = "Névrik was here. "
    return (unit * (length // len(unit) + 1))[:length]


def draw_store(root: Path, seed: int, count: int) -> tuple[dict[str, str], list[dict]]:
    rng = random.Random(seed)
    managed = kbdir.managed_root(root).relative_to(root)
    folder = managed / "Insights"
    target = folder / "Drevvik chart.md"
    pages = {target.as_posix(): file_page(1, "Drevvik chart", "A scale in millimetres.", type="insight")}
    requests = []
    for number in range(count):
        first = f"velsik{number}"
        last = f"tarnuv{number}"
        title_key = f"frelvik{number:03}"
        title = f"{title_key.title()} {first}"
        phrase = f"{first} beam"
        if number % 3 == 1:
            # A long literal match lets the compact pass cut a window the full reply keeps.
            phrase += " " + padding(rng.randint(48, 86)).rstrip()
        wiki = f"[[{target.as_posix()[:-3]}#Scale|{rng.choice((first, last, 'the scale'))}]]"
        markdown = f"[{rng.choice((last, 'the scale'))}](https://drevvik.example/chart_(new))"
        # The same brackets can be literal code at the cut.
        markup = rng.choice((wiki, f"!{wiki}", markdown, f"`{wiki}`", f"\n\n```md\n{wiki}\n```\n\n"))
        gap = padding(rng.randint(65, 110))
        lead = padding(rng.randint(175, 230))
        line = rng.choice((
            f"{markup} {gap} {phrase}.",
            f"{phrase}. {gap} {markup}",
            f"{lead} {markup}\n\n{phrase}.",
            f"{lead} {phrase}.\n\n\t{markup}",
        ))
        body = f"{line}\n\n{padding(rng.randint(45, 170))}\n\n## Lower panel\n\n{last} {first} beam.\n\n{wiki}"
        name = f"Frelvik {number}.md"
        if number % 4:
            pages[(folder / name).as_posix()] = file_page(number + 2, title, body, type="insight")
        else:
            body = f"[0:02] {body}\n\n[0:08] {last} {first} beam."
            pages[(managed / "Sources" / name).as_posix()] = file_page(number + 2, title, extracted(body))
        # Reverse the query order to make the two needles choose different places on one page.
        queries = (first, last, f'{last} {first}', f'"{phrase}"', f'"{last} {first}"', title_key)
        for query, detail in itertools.product(queries, ("compact", "full")):
            options = {"rerank": False}
            if number % 3 == 2 and query == last:
                options["mode"] = "hybrid"
            requests.append({"query": query, "detail": detail, "limit": rng.randint(1, 4), "options": options})
    return pages, requests


async def seed_store(root: Path, pages: dict[str, str]) -> None:
    await asyncio.to_thread(write_pages, root, pages)
    # A store written as a batch still needs the schema that proves no save is waiting.
    deferred_index._connect(root, create=True).close()
    await settled(root, pages)


@pytest.mark.parametrize("seed", [int(seed) for seed in os.getenv("EVERMATTER_EXCERPT_SEEDS", "24319").split(",")])
def test_equal_search_excerpts(vault_root, engine, seed):  # noqa: F811
    pages, requests = draw_store(vault_root, seed, int(os.getenv("EVERMATTER_EXCERPT_PAGES", "6")))
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)

    async def compare():
        handbacks = Counter()
        differences = []
        served_count = with_excerpt = with_passage = 0
        async with serving() as client:
            await seed_store(vault_root, pages)
            for args in requests:
                oracle = await python_search(client, args)
                assert "error" not in oracle, (args, oracle)
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                if served.status == "not_served":
                    assert served.reason and served.reply is None, (args, served)
                    handbacks[served.reason] += 1
                    continue
                assert (served.status, served.reason) == ("served", None), (args, served)
                served_count += 1
                with_excerpt += any(hit.get("excerpt") for hit in oracle["hits"])
                with_passage += any(hit.get("passage") for hit in oracle["hits"])
                expected, actual = (json.dumps(reply, indent=1) for reply in (oracle, served.reply))
                if expected != actual:
                    change = "\n".join(unified_diff(expected.splitlines(), actual.splitlines(),
                                                    "python", "engine", n=1, lineterm=""))
                    differences.append(f"{args}\n{change}")
        print(f"excerpt seed={seed} requests={len(requests)} served={served_count} "
              f"with_excerpt={with_excerpt} with_passage={with_passage} "
              f"handbacks={dict(handbacks)} differences={len(differences)}")
        assert not differences, "\n\n".join(differences)
        assert with_excerpt and with_passage, "the generated requests must exercise served excerpts and passages"

    asyncio.run(compare())


def test_explicit_hybrid_keeps_the_label_of_a_cut_link(vault_root, engine):  # noqa: F811
    folder = kbdir.managed_root(vault_root).relative_to(vault_root) / "Insights"
    path = (folder / "Grevvik plate.md").as_posix()
    filler = "x" * 87
    body = f"zarkel {filler} [rib](https://grevvik.example/plate)"
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)

    async def compare():
        async with serving() as client:
            pages = {path: file_page(1, "Grevvik plate", body, type="insight")}
            await seed_store(vault_root, pages)
            for detail in ("compact", "full"):
                implicit = {"query": "zarkel", "detail": detail, "options": {"rerank": False}}
                explicit = {**implicit, "options": {**implicit["options"], "mode": "hybrid"}}
                oracle = await python_search(client, explicit)
                assert [hit["excerpt"] for hit in oracle["hits"]] == [f"# Grevvik plate zarkel {filler} …rib…"]
                assert json.dumps(oracle) == json.dumps(await python_search(client, implicit))
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, explicit)
                assert (served.status, served.reason) == ("served", None)
                assert json.dumps(served.reply) == json.dumps(oracle)

    asyncio.run(compare())
