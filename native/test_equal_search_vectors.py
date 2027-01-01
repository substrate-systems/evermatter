"""Draw hybrid page searches over invented stores and compare the public replies.

Run with PYTHONPATH=tests and pytest -p conftest. Set EVERMATTER_VECTOR_PARITY_SEEDS (comma separated)
and EVERMATTER_VECTOR_PARITY_REQUESTS to replay a sweep with other draws.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
from collections import Counter
from difflib import unified_diff

import numpy as np
import pytest
from test_recall_parity import seed as write_pages
from test_vector_search_parity import (
    INSIGHTS,
    WIDTH,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    embedded,
    engine,  # noqa: F401
    engine_search,
    file_page,
    logged_searches,
    owners_searches,  # noqa: F401
    python_search,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    settled,
    vault_root,  # noqa: F401
)

from evermatter import embeddings, read_engine_search_state


def topic(number):
    return f"zel{chr(ord('a') + number)}var"


def draw(seed):
    rng = random.Random(seed)
    dense = np.random.default_rng(seed)
    pages, vectors = {}, {}
    for number in range(rng.randint(9, 15)):
        title = f"Nevran {number:02}"
        path = f"{INSIGHTS}/{title}.md"
        words = [topic(0)] if number < 3 else [topic(rng.randrange(6)) for _ in range(rng.randint(1, 7))]
        body = " ".join(words * rng.randint(1, 4)) + "."
        pages[path] = file_page(number + 100, title, body, type="insight",
                                updated=f"2025-02-{rng.randint(1, 4):02}", tags=[topic(7)] if number != 1 else [])
        if number == 2 or (number > 2 and rng.randrange(4) == 0):
            vectors[path] = None
        elif number < 2:
            vectors[path] = topic(0)
        else:
            row = dense.standard_normal(WIDTH).astype(np.float32)
            vectors[path] = row / np.linalg.norm(row)
    return pages, vectors, rng


def replace_vectors(monkeypatch, vectors, seed):
    prepare = embeddings.parent_rows_from_source

    def prepared(root, index, path, content, **kwargs):
        rows = prepare(root, index, path, content, **kwargs)
        if path not in vectors or rows.replacement is None:
            return rows
        vector = vectors[path]
        if vector is None:
            return rows._replace(replacement=(path, [], np.empty((0, WIDTH), dtype=np.float32), kwargs["mtime"]))
        if isinstance(vector, str):
            vector = embeddings.encode_query(index, vector)
        path, chunks, _, mtime = rows.replacement
        # The tiny encoder can assign a common vector to unseen headings, obscuring the ties we drew.
        dense = np.random.default_rng(random.Random(f"{seed}:{path}").getrandbits(64))
        encoded = dense.standard_normal((len(chunks), WIDTH)).astype(np.float32)
        encoded /= np.linalg.norm(encoded, axis=1, keepdims=True)
        encoded[-1] = vector
        return rows._replace(replacement=(path, chunks, encoded, mtime))

    # Keep the production chunk text, producer identity and coverage stamps behind the invented rows.
    monkeypatch.setattr(embeddings, "parent_rows_from_source", prepared)


async def compare(client, engine_client, root, requests, seed):
    outcomes, differences = Counter(), []
    for number, args in enumerate(requests):
        oracle = await python_search(client, args)
        served = await asyncio.to_thread(engine_search, engine_client, root, args)
        if not served.served:
            assert served.reason, (seed, number, args, served)
            outcomes[served.reason] += 1
            continue
        expected, actual = (json.dumps(reply, indent=1) for reply in (oracle, served.reply))
        if expected == actual:
            outcomes["equal"] += 1
        else:
            outcomes["different"] += 1
            difference = "\n".join(unified_diff(expected.splitlines(), actual.splitlines(),
                                                "python", "engine", n=1, lineterm=""))
            differences.append(f"seed={seed}, request={number}, {args!r}\n{difference}")
    print(f"hybrid page search seed={seed}, requests={len(requests)}, outcomes={dict(sorted(outcomes.items()))}",
          flush=True)
    assert not differences, "\n\n".join(differences)
    assert outcomes["equal"], outcomes


@pytest.mark.timeout(400)
@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("seed", [int(value) for value in os.getenv("EVERMATTER_VECTOR_PARITY_SEEDS", "218").split(",")])
def test_drawn_hybrid_page_searches_match_python(vault_root, owners_searches, monkeypatch, seed):  # noqa: F811
    count = int(os.environ.get("EVERMATTER_VECTOR_PARITY_REQUESTS", "24"))
    pages, vectors, rng = draw(seed)
    replace_vectors(monkeypatch, vectors, seed)
    monkeypatch.setenv("EVERMATTER_DISABLE_RANKING", "1")
    requests = [{"query": topic(0), "limit": 10}, {"query": topic(0), "limit": 10, "tags": [topic(7)]}]
    for number in range(count - 2):
        words = [topic(rng.randrange(7)) for _ in range(rng.randint(1, 2))]
        args = {"query": " ".join(words), "limit": rng.randint(1, 14),
                "detail": rng.choice(("compact", "full"))}
        if number % 2:
            args["tags"] = [topic(7)]
        requests.append(args)

    async def scenario(client, engine_client, log):
        await asyncio.to_thread(write_pages, vault_root, pages)
        await settled(vault_root, pages)
        await embedded(vault_root)
        state = read_engine_search_state.search_frame_state(vault_root)
        assert state["vectors"] is not None, "the search frame lost its encoder"
        assert not state["vectors"]["unchecked"], "the sidecar has not established coverage"
        for _ in range(100):
            first = await asyncio.to_thread(engine_search, engine_client, vault_root, requests[1])
            if first.reason != "warming":
                break
            await asyncio.sleep(0.05)
        else:
            pytest.fail("the engine did not load the invented vectors")
        await compare(client, engine_client, vault_root, requests, seed)
        signals = [(hit["path"], hit["signals"]) for row in logged_searches(log) for hit in row["top_k"]]
        assert any("bm25_rank" in held and "vector_rank" in held for _, held in signals)
        assert any(path in vectors and vectors[path] is None and "bm25_rank" in held and "vector_rank" not in held
                   for path, held in signals)

    owners_searches(scenario)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_full_search_page_ignores_vector_ties_on_later_pages(vault_root, owners_searches, monkeypatch):  # noqa: F811
    prepare = embeddings.parent_rows_from_source
    wanted, tag = topic(0), topic(7)
    pages = {
        f"{INSIGHTS}/Nevran {number}.md": file_page(
            number + 200, f"Nevran {number}", body, type="insight", tags=[tag],
            status="superseded" if number == 3 else "active",
        )
        for number, body in enumerate((f"{wanted} {wanted}.", f"{wanted}.", f"{topic(1)}.", f"{topic(2)}."))
    }
    strengths = dict(zip(pages, (1.0, 0.7, 0.2, 0.2), strict=True))

    def prepared(root, index, path, content, **kwargs):
        rows = prepare(root, index, path, content, **kwargs)
        if path not in strengths or rows.replacement is None:
            return rows
        anchor = embeddings.encode_query(index, wanted)
        across = np.roll(anchor, 1)
        across -= anchor * np.dot(anchor, across)
        across /= np.linalg.norm(across)
        strength = strengths[path]
        body = strength * anchor + (1 - strength**2)**0.5 * across
        path, chunks, _, mtime = rows.replacement
        encoded = np.repeat(-anchor[None, :], len(chunks), axis=0)
        encoded[-1] = body
        return rows._replace(replacement=(path, chunks, encoded, mtime))

    monkeypatch.setattr(embeddings, "parent_rows_from_source", prepared)
    monkeypatch.setenv("EVERMATTER_DISABLE_RANKING", "1")

    async def scenario(client, engine_client, log):
        await asyncio.to_thread(write_pages, vault_root, pages)
        await settled(vault_root, pages)
        await embedded(vault_root)
        args = {"query": wanted, "limit": 1, "detail": "full", "tags": [tag]}
        first = await python_search(client, args)
        assert [hit["title"] for hit in first["hits"]] == ["Nevran 0"]
        for _ in range(100):
            served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
            if served.reason != "warming":
                break
            await asyncio.sleep(0.05)
        assert served.served, served
        assert json.dumps(served.reply) == json.dumps(first)
        later = {**args, "more": first["continuation"]}
        oracle = await python_search(client, later)
        assert [hit["title"] for hit in oracle["hits"]] == ["Nevran 1"]
        served = await asyncio.to_thread(engine_search, engine_client, vault_root, later)
        assert served.served, served
        assert json.dumps(served.reply) == json.dumps(oracle)
        assert served.intents == [{"kind": "query_log", **logged_searches(log)[-1]}]
        tied = {**args, "more": oracle["continuation"]}
        served = await asyncio.to_thread(engine_search, engine_client, vault_root, tied)
        assert (served.status, served.reason) == ("not_served", "vector_lane")

    owners_searches(scenario)
