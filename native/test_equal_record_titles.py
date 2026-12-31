"""Compare complete query_records title replies against Python.

Run with an already built engine for timing. To draw more stores and requests,
set RECORD_TITLE_SEEDS to comma-separated integers and RECORD_TITLE_DRAWS to
the number of requests per seed. Use pytest -s to see counts by refusal reason.
"""

from __future__ import annotations

import asyncio
import os
import random
import string
import unicodedata
from collections import Counter

import pytest
from test_query_records_parity import (  # noqa: F401
    CHARTED_AT,
    CHARTS,
    SIGNALLED_AT,
    SIGNALS,
    ask,
    built_engine,
    collection,
    coordinator_url,
    engine,
    names_at_rest,
    published,
    python_query,
    read_names,
    release,
    runtime_dir,
    same_bytes,
    vault_root,
)


DRAWS = int(os.getenv("RECORD_TITLE_DRAWS", "36"))


def invented(draw: random.Random) -> str:
    return "".join(draw.choices(string.ascii_lowercase, k=draw.randint(5, 9)))


def accent(text: str) -> str:
    return unicodedata.normalize("NFC", text[0] + "\u0301" + text[1:])


def store(draw: random.Random) -> tuple[str, str, str, tuple[str, str], dict[str, list[dict]]]:
    first, second, repeats = (invented(draw) for _ in range(3))
    title = f"{first} {second}"
    short = draw.choice(string.ascii_uppercase + string.digits)
    cherokee = chr(draw.randrange(0x13A0, 0x13F0))
    spellings = [title, accent(title), f"The {title}", title.upper(), short, short + "#", cherokee]
    draw.shuffle(spellings)
    rows = {}
    for path in (CHARTED_AT, SIGNALLED_AT):
        names = spellings[:]
        # A declared title stays a row match even when a value in another field becomes a shared count.
        names.extend([repeats] * draw.randint(3, 7))
        draw.shuffle(names)
        rows[path] = [
            {"edition": str(index), "name": name, "remark": repeats if index % 4 else name}
            for index, name in enumerate(names)
        ]
    return title, first, repeats, (short, cherokee), rows


def requests(draw: random.Random, title: str, partial: str, repeats: str, short: tuple[str, str], count: int):
    for index in range(count):
        spaced = title.replace(" ", draw.choice((" ", "  ", "\t", "\u2002")))
        wanted = (
            title, partial, accent(title), repeats, short[0], short[1].lower(),
            unicodedata.normalize("NFD", accent(spaced)), f"the {spaced}", invented(draw),
        )[index % 9]
        args = {"title": wanted}
        if draw.random() < 0.4:
            args["collection"] = draw.choice((CHARTED_AT, SIGNALLED_AT))
        if draw.random() < 0.35:
            args["limit"] = draw.choice((1, 2, 4, 8))
        yield args


@pytest.mark.timeout(max(50, 2 * DRAWS))
@pytest.mark.parametrize("seed", [int(seed) for seed in os.getenv("RECORD_TITLE_SEEDS", "372619").split(",")])
def test_equal_record_titles(ask, vault_root, names_at_rest, seed):  # noqa: F811
    draw = random.Random(seed)
    title, partial, repeats, short, rows = store(draw)

    async def scenario(client, asker):
        for path, manifest in ((CHARTED_AT, CHARTS), (SIGNALLED_AT, SIGNALS)):
            await collection(client, path, manifest, rows[path])
        await published(vault_root)
        await read_names(vault_root)

        served = matched = 0
        refused = Counter()
        differences = []
        for args in requests(draw, title, partial, repeats, short, DRAWS):
            oracle = await python_query(client, args)
            assert "matches" in oracle, (seed, args, oracle)
            reply = await asyncio.to_thread(asker.query, args)
            if reply.status == "not_served":
                assert reply.reason and reply.reply is None, (seed, args, reply)
                refused[reply.reason] += 1
            else:
                served += 1
                matched += bool(oracle["matches"])
                try:
                    same_bytes(oracle, reply, (seed, args))
                except AssertionError:
                    differences.append((args, oracle, reply.reply))

        print(f"record titles seed={seed} requests={DRAWS} served={served} matched={matched} "
              f"refused={dict(sorted(refused.items()))} differences={len(differences)}")
        assert served and matched, (seed, served, matched, refused)
        assert not differences, (seed, *differences[:3])

    ask(scenario)


def test_one_letter_cherokee_title_matches_its_other_case(ask, vault_root, names_at_rest):  # noqa: F811
    async def scenario(client, asker):
        await collection(client, CHARTED_AT, CHARTS, [{"edition": "1", "name": "\u13a0"}])
        await published(vault_root)
        await read_names(vault_root)

        args = {"title": "\uab70"}
        oracle = await python_query(client, args)
        assert [row["title"] for row in oracle["matches"]] == ["\u13a0"]
        reply = await asyncio.to_thread(asker.query, args)
        assert reply.status == "served", reply.reason
        same_bytes(oracle, reply, args)

    ask(scenario)
