"""Compare the page reads of generated vaults with Python's.

Python is the oracle, as in ``test_read_page_parity``. The vaults come from the generator of ``test_search_hunt``; the
reads name their pages in every way that an agent does, with every part and option, also two at once. The next part of a
page is asked with the token that Python gave. A read that the engine hands back is counted by its reason and is no
difference. ``EVERMATTER_PAGE_HUNT`` holds "seed seconds" for a longer run.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from difflib import unified_diff

import pytest
import test_search_hunt
from test_read_page_parity import engine_read, python_read
from test_search_hunt import Tally, generate, serving, settled, side  # noqa: F401

from evermatter import find_corpus

pytestmark = pytest.mark.timeout(7200)

# The shared fixtures that isolate a test, as that module holds them, and those that `side` asks for.
for _name, _held in vars(test_search_hunt).items():
    if isinstance(_held, type(side)):
        globals().setdefault(_name, _held)

OPTIONS = {
    "frontmatter_only": (True, True, False), "include_raw": (True, False), "links": (True, True, False), "for_edit": (True, False),
    "follow_corrections": (True, False), "offset": (0, 1, 40, 5000, 10 ** 7, -1, "4"), "max_body_chars": (1, 80, 400, 10 ** 6, 0),
    "unit_ref": ("b1", "", "no-such-unit"), "purpose": ("answer", ""), "no_such_option": (True,),
}
PARTS = ("text", "units", "history", "brief", "brief", "history", "nonsense", "")


class Reads:
    """Draws the reads, and keeps the names and tokens that Python's replies gave, which a later read then uses."""

    def __init__(self) -> None:
        self.names: list[str] = []
        self.next: list[dict] = []

    def learn(self, args: dict, reply: dict) -> None:
        self.names += [value for key in ("ref", "id") if isinstance(value := reply.get(key), str)]
        if isinstance(token := reply.get("more"), str):
            self.next.append({**args, "more": token})

    def request(self, rng: random.Random, pages: dict[str, str], _flavour) -> dict:
        if self.next and rng.random() < 0.15:
            args = rng.choice(self.next)
            # A token belongs to one read; another page, a changed page or a broken token has to end as it does in Python.
            return args if rng.random() < 0.7 else {**args, "more": args["more"][:-1]} if rng.random() < 0.5 else {
                **args, "page": rng.choice([*pages] or ["Nowhere"])}
        path, title = rng.choice([*pages.items()] or [("Nowhere.md", "Nowhere")])
        stem = path.removesuffix(".md")
        name = rng.choice((
            path, path, path, stem, title, title, title.lower(), stem.rpartition("/")[2], path.removeprefix("Knowledge Base/"),
            path.upper(), f" {title} ", f"[[{title}]]", f"{title}#Part", f"{path}/", "No such page", "", "../outside.md",
            "evermatter://memory/not-a-uuid", "evermatter://memory/12345678-90ab-4def-9234-567890abcdef",
        ))
        if self.names and rng.random() < 0.25:
            name = rng.choice(self.names)
        args: dict = {"page": name}
        if rng.random() < 0.45:
            args["part"] = rng.choice(PARTS)
        if rng.random() < 0.5:
            chosen = rng.sample([*OPTIONS], rng.choice((1, 1, 2, 2, 3)))
            args["options"] = {option: rng.choice(OPTIONS[option]) for option in chosen}
        return args

    async def compared(self, side, client, args: dict) -> tuple[str, str]:  # noqa: F811
        """`served` or the reason of the refusal, and the difference if there is one twice."""
        for attempt in range(2):
            served = await asyncio.to_thread(engine_read, side.engine, side.root, args)
            oracle = await python_read(client, args, current=side.root)
            self.learn(args, oracle)
            if served.status != "served":
                assert served.reply is None, args
                return f"{served.status}:{served.reason}", ""
            # In Python's order of fields and strict about types: 1, 1.0 and true are three values.
            wanted, given = (json.dumps(reply, indent=1, ensure_ascii=False).splitlines() for reply in (oracle, served.reply))
            found = "\n".join(unified_diff(wanted, given, "python", "engine", n=2, lineterm=""))
            if not found:
                break
            await asyncio.sleep(0.3 * (1 - attempt))
            # Python takes the kind of a linked page from memory, which holds a page as it was before an outside edit.
            find_corpus.CACHE.release()
            await settled(side.root, [])
        return "served", found


def test_generated_vaults_and_page_reads_agree(side):  # noqa: F811
    """A short run of the generator from a fixed seed. Each difference prints its read and its vault."""
    seed, seconds = map(int, os.environ.get("EVERMATTER_PAGE_HUNT", "20270104 35").split())
    tally, reads = Tally(), Reads()

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await generate(side, client, random.Random(seed), tally, time.monotonic() + seconds,
                           request=reads.request, compared=reads.compared)

    asyncio.run(run())
    print(f"seed {seed}: {tally.requests} reads of {tally.vaults} vaults, {dict(tally.outcomes)}")
    found = min(tally.found, key=lambda one: sum(map(len, one["texts"].values())), default=None)
    assert found is None, f"{len(tally.found)} differ; the smallest vault: {json.dumps(found, indent=1, ensure_ascii=False)}"
    assert tally.outcomes["served"], tally.outcomes
