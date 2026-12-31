"""Compare read_page with links on generated stores, and on links that spell a page's path in another letter case.

EVERMATTER_EQUAL_PAGE_LINKS takes a seed and a request count per store.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
from collections import Counter
from difflib import unified_diff

import pytest
from fastmcp import Client
from test_page_links_parity import (  # noqa: F401
    INSIGHTS,
    PATIENT,
    built_engine,
    coordinator_url,
    derived,
    engine,
    engine_read,
    left,
    page,
    python_read,
    release,
    runtime_dir,
    vault_root,
)

from evermatter import header_links, read_engine_client, vault
from evermatter import server as server_module
from evermatter.vault_store import media as store_media


def store(rng: random.Random) -> dict[str, str]:
    count = rng.randint(18, 30)
    names = [f"Bay-{i % 3}/folio-{i}" for i in range(count)]
    names.extend((f"Bay-0/folio-{count}", f"Bay-1/folio-{count}"))
    pages = {}
    for i, name in enumerate(names):
        links = []
        for j in range((0, 1, 4, 36)[i % 4]):
            k = 0 if j == 0 else rng.randrange(len(names))
            target = names[k]
            stem = target.rsplit("/", 1)[-1]
            form = rng.choice((
                target, stem, f"Notes/Insights/{target}".upper(), f"Notes/Insights/{target}.md",
                f"{INSIGHTS}/{target}", f"Folio {k}", f"former-{k // 5 * 5}", f"lost-{k}",
            ))
            link = f"[[{form}{rng.choice(('', '#Detail', '|see here'))}]]"
            links.append(rng.choice((link, link, f"`{link}`", f"{link} {link}")))
        front = {"title": f"Folio {i}"}
        if i % 5 == 0:
            front["moved_from"] = left(f"former-{i}")
        body = "# Detail\n\n" + "\n".join(f"- {link}" for link in links) if links else "A quiet page."
        pages[name] = page(body, **front)
    pages["isolated"] = page("A separate page.")
    return pages


def requests(rng: random.Random, pages: dict[str, str], count: int):
    names = list(pages)
    rng.shuffle(names)
    for i in range(count):
        name = names[i % len(names)]
        path = f"{INSIGHTS}/{name}.md"
        args = {"page": rng.choice((path, path, path.removesuffix(".md"), name)), "options": {"links": True}}
        shape = rng.randrange(5)
        if shape == 0:
            args["part"] = "units"
        elif shape == 1:
            args["options"]["include_raw"] = True
        elif shape == 2:
            args["options"]["offset"] = rng.randrange(160)
        yield args


async def save_store(root, pages: dict[str, str]) -> None:
    writes = [
        vault.PlannedWrite(path=root / INSIGHTS / f"{name}.md", content=body)
        for name, body in pages.items()
    ]
    await asyncio.to_thread(
        store_media.on_store_thread, root, lambda: vault.batch_atomic_write(writes, vault_root=root)
    )
    for name in pages:
        await derived(root, f"{INSIGHTS}/{name}.md")


@pytest.mark.parametrize("store_number", range(2))
def test_generated_page_links_equal_python(vault_root, engine, store_number):  # noqa: F811
    seed, count = map(int, os.environ.get("EVERMATTER_EQUAL_PAGE_LINKS", "197 36").split())
    seed += store_number
    rng = random.Random(seed)
    pages = store(rng)
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    served = 0
    handed_back = Counter()
    differences = []

    async def compare() -> None:
        nonlocal served
        async with Client(server_module.build_server(require_auth=False)) as client:
            await save_store(vault_root, pages)
            for args in requests(rng, pages, count):
                expected = await python_read(client, args, current=vault_root)
                actual = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                if actual.status == "not_served":
                    assert actual.reason and actual.reply is None, (args, actual)
                    handed_back[actual.reason] += 1
                    continue
                assert (actual.status, actual.reason) == ("served", None), (args, actual)
                served += 1
                wanted, given = (
                    json.dumps(reply, indent=1, ensure_ascii=False).splitlines()
                    for reply in (expected, actual.reply)
                )
                if wanted != given:
                    diff = "\n".join(unified_diff(wanted, given, "python", "engine", lineterm=""))
                    differences.append((args, diff))

    asyncio.run(compare())
    print(f"seed {seed}: {count} reads, {served} served, {len(differences)} different, handbacks {dict(handed_back)}")
    assert served, handed_back
    assert not differences, f"seed {seed}, {len(differences)} differences, first: {differences[0][0]}\n{differences[0][1]}"


def test_inbound_link_spelt_in_another_case_is_counted(vault_root, engine):  # noqa: F811
    """Python counts a link that spells the path in another letter case and leads to the page. The engine leaves such a
    page to Python, and shows no page without the link."""
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    linked = {
        "a": "Notes/Insights/A",
        "Quay/mole": f"{INSIGHTS}/quay/MOLE",
        "H\u00f6he/kai": "Notes/Insights/H\u00d6HE/kai#Detail",
        "Kiosk/spit": "Notes/Insights/\u212aiosk/\u017fpit",
    }
    # Each is linked in its own case alone, or in another case by its bare name, which is no path.
    plain = {"b": "Notes/Insights/b", "Quay/moles": "Notes/Insights/Quay/moles", "Quay/mol": "MOL"}

    async def compare() -> None:
        async with Client(server_module.build_server(require_auth=False)) as client:
            await save_store(vault_root, {
                **{name: page("Plain.") for name in (*linked, *plain)},
                "links": page("\n".join(f"- [[{target}]]" for target in (*linked.values(), *plain.values()))),
            })
            for name, target in (*linked.items(), *plain.items()):
                args = {"page": f"{INSIGHTS}/{name}.md", "options": {"links": True}}
                expected = await python_read(client, args, current=vault_root)
                counted = [link["raw_target"] for link in expected["links"]["inbound"]]
                assert counted == ([] if target == "MOL" else [target])
                actual = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                if name in linked:
                    assert (actual.status, actual.reason, actual.reply) == ("not_served", "link_case", None), (
                        name, actual.reply and actual.reply["links"])
                else:
                    assert actual.status == "served", (name, actual.reason)
                    assert json.dumps(actual.reply) == json.dumps(expected)

    asyncio.run(compare())


def test_a_link_that_an_earlier_release_kept_escaped_is_counted(vault_root, engine, monkeypatch):  # noqa: F811
    """A row that an earlier release derived keeps the escaped text of a quoted header link. Python counts it, and the
    engine leaves the page to Python. A page with such a name and no such row stays with the engine."""
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    linked = "Quay/Anna's mole"
    plain = "Quay/Bob's mole"

    async def compare() -> None:
        async with Client(server_module.build_server(require_auth=False)) as client:
            await save_store(vault_root, {linked: page("Plain."), plain: page("Plain.")})
            with monkeypatch.context() as earlier:
                earlier.setattr(header_links.LinkQuoting, "read", lambda _self, _at, raw: raw)
                await save_store(vault_root, {
                    "header": page("Plain.", related="'[[Notes/Insights/Quay/Anna''s mole]]'"),
                })
            for name, reason in ((linked, "link_escaped"), (plain, None)):
                args = {"page": f"{INSIGHTS}/{name}.md", "options": {"links": True}}
                expected = await python_read(client, args, current=vault_root)
                assert len(expected["links"]["inbound"]) == (name == linked)
                actual = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                if reason:
                    assert (actual.status, actual.reason, actual.reply) == ("not_served", reason, None)
                else:
                    assert actual.status == "served", actual.reason
                    assert json.dumps(actual.reply) == json.dumps(expected)

    asyncio.run(compare())
