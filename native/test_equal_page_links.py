"""Compare read_page with links on generated stores, and on links that spell a page's path in another letter case.

The stored links of a page and of one unit are compared too, where they are more than a read shows.

EVERMATTER_EQUAL_PAGE_LINKS takes a seed and a request count per store.
"""

from __future__ import annotations

import ast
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
from test_read_units_parity import (  # noqa: F401
    BARE,
    BERTH,
    ENDS,
    LINKED,
    PIER,
    Links,
    linked_pages,
    names,
    save,
)

from evermatter import header_links, read_engine_client, relation_registry, vault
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


#: The lines of `PIER` that hold a link today, and one that ended.
LINES, ENDED = ["closes", "lamp", *(name for name in ENDS if name in {"day-open", "month-open", "from-only"})], "day-past"
#: A relation of the vault's own that replaces. Its name comes after the other ones of these tests.
RETIRES = "x.retires"
KINDS = ["cites", "derived_from", "mentions"]


def named_call(rest: str) -> tuple[str, dict]:
    """The call that the sentence of a reply names, as a client would send it."""
    written = rest[rest.index(" relation and id: ") + len(" relation and id: "):].partition(" To go on, ")[0].removesuffix(".")
    call = ast.parse(written, mode="eval").body
    return call.func.id, {argument.arg: ast.literal_eval(argument.value) for argument in call.keywords}


async def follow(client, rest: str, listed) -> list[dict]:
    """Every link that the named call lists, over all of its pages. `listed` finds the direction in a reply."""
    tool, args = named_call(rest)
    found, cursor = [], None
    for _page in range(20):
        sent = json.loads(json.dumps(args))
        if cursor is not None:
            field = rest.rsplit(" as `", 1)[1].removesuffix("`.")
            (sent.get("options") or sent["arguments"])[field] = cursor
        reply = (await client.call_tool(tool, sent)).structured_content
        assert not reply.get("error"), (sent, reply)
        part = listed(reply.get("result", reply))
        assert part["status"] == "available", reply
        found += part["items"]
        cursor = part["next_after"]
        if cursor is None:
            return found
    raise AssertionError("the cursor does not end")


def fill(links, count: int) -> list[str]:
    """So many links from one page to another, of relations that do not decide whether either may be relied on."""
    links.clear()
    ends = [(line, kind, target) for kind in KINDS for line in LINES for target in ((BERTH, "neap"), BERTH, (BERTH, "spring"))]
    assert count <= len(ends)
    for at, (line, kind, target) in enumerate(ends[:count]):
        links.add(f"plain-{at:02}", (PIER, line), kind, target)
    return [f"plain-{at:02}" for at in range(count)]


@pytest.mark.parametrize("end", ["incoming", "outgoing"])
def test_the_links_that_matter_most_come_first_and_the_reply_names_the_way_to_the_rest(linked_pages, end):  # noqa: F811
    page = BERTH if end == "incoming" else PIER

    def listed(reply: dict) -> dict:
        return {"next_after": None, **reply["stored_links"]["incoming"]} if end == "incoming" else reply["stored_relationships"]

    async def scenario(client, links, shown, refused):
        # Ten links: all of them show, and the reply says nothing of a rest.
        plain = fill(links, 10)
        found = (await shown(page))["stored_links"][end]
        assert list(found) == ["status", "total", "items"] and {item["id"] for item in found["items"]} == set(plain)

        plain = fill(links, 13)
        links.add("zz-replaces", (PIER, "lamp"), RETIRES, BERTH)
        field = (await shown(page))["stored_links"]
        found = field[end]
        assert list(found) == ["status", "total", "rest", "items"]
        assert (found["total"], len(found["items"]), names({"stored_links": field}, end)[0]) == (14, 10, "zz-replaces")
        assert "These 10 links matter most. Not shown here: 4 of 14." in found["rest"]
        everything = await follow(client, found["rest"], listed)
        assert sorted(item["id"] for item in everything) == sorted([*plain, "zz-replaces"])

        # A client that shows no structured reply shows its text, which holds the same words.
        reply = await client.call_tool("read_page", {"page": page})
        assert json.loads("".join(block.text for block in reply.content))["stored_links"][end]["rest"] == found["rest"]

        # Contradiction stands before what states no more than a connection, and after what replaces the page.
        links.add("zz-opposes", (PIER, "lamp"), "contradicts", BERTH)
        first = names(await shown(page), end)[:2]
        # Only a link that ends on the page can replace it. One that starts there ranks with the contradictions.
        assert first == ["zz-replaces", "zz-opposes"] if end == "incoming" else set(first) == {"zz-replaces", "zz-opposes"}

        # A link that ended is no reason to doubt the page, so it comes after all that hold.
        links.clear()
        fill(links, 13)
        links.add("aa-ended", (PIER, ENDED), RETIRES, BERTH)
        found = (await shown(page))["stored_links"][end]
        assert found["total"] == 14 and "aa-ended" not in [item["id"] for item in found["items"]]
        assert "aa-ended" in [item["id"] for item in await follow(client, found["rest"], listed)]

    linked_pages(scenario)


def test_the_named_call_goes_on_to_every_link_of_a_page_with_very_many(linked_pages, vault_root):  # noqa: F811
    async def scenario(client, links, shown, refused):
        kinds = sorted(relation_registry.load_registry(vault_root).core)
        made = []
        for kind in kinds:
            for line in LINES:
                made.append(f"{line}-{kind}")
                links.add(made[-1], (PIER, line), kind, BERTH)
        assert len(made) > 64
        for name, end in ((PIER, "outgoing"), (BERTH, "incoming")):
            found = (await shown(name))["stored_links"][end]
            assert found["total"] == len(made) and " To go on, " in found["rest"]
            everything = await follow(client, found["rest"], lambda reply, end=end: (
                {"next_after": None, **reply["stored_links"]["incoming"]} if end == "incoming"
                else reply["stored_relationships"]))
            assert sorted(item["id"] for item in everything) == sorted(made)
            places = [(item["kind"], item["id"]) for item in everything]
            assert places == sorted(places)

    linked_pages(scenario)


def test_the_links_of_one_unit_that_matter_most_come_first(linked_pages):  # noqa: F811
    async def scenario(client, links, shown, refused):
        targets = [*((PIER, name) for name in ("lamp", *ENDS)), (BERTH, "neap"), (BERTH, "spring"), BERTH, BARE]

        def fill(unit: str, count: int) -> list[str]:
            links.clear()
            for at, target in enumerate(targets[:count]):
                links.add(f"plain-{at:02}", (PIER, unit), "derived_from", target)
            return [f"plain-{at:02}" for at in range(count)]

        plain = fill("closes", 10)
        found = (await links.opened(PIER, "closes"))["stored_relationships"]
        assert [item["id"] for item in found["items"]] == plain
        assert list(found) == ["status", "total", "next_after", "items"] and found["next_after"] is None

        # All of one rank: the first ten of the store's order, whose cursor leads to the others.
        plain = fill("closes", 13)
        found = (await links.opened(PIER, "closes"))["stored_relationships"]
        assert found["next_after"] == ["derived_from", plain[9]]
        assert sorted(item["id"] for item in await follow(client, found["rest"], lambda reply: reply["stored_relationships"])) == plain

        # The one that replaces has the last name in that order, so no cursor of the ten would reach all the others.
        links.add("zz-replaces", (PIER, "closes"), RETIRES, BERTH)
        found = (await links.opened(PIER, "closes"))["stored_relationships"]
        assert list(found) == ["status", "total", "rest", "items"]
        assert (found["total"], [item["id"] for item in found["items"]]) == (14, ["zz-replaces", *plain[:9]])
        everything = await follow(client, found["rest"], lambda reply: reply["stored_relationships"])
        assert [item["id"] for item in everything] == [*plain, "zz-replaces"]

    linked_pages(scenario)


def test_a_withheld_link_that_replaces_changes_nothing_of_what_a_limited_reader_sees(vault_root, engine):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    links, rules = Links(vault_root), vault_root / "Knowledge Base/_access.yaml"
    sealed = "Knowledge Base/Notes/Archive/Sealed berth.md"
    closed = "excluded: [Notes/Archive]\n"

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            async def written(rel: str, text: str) -> None:
                await asyncio.to_thread(save, vault_root, rel, text)
                await derived(vault_root, rel)

            units = {}

            async def told() -> list[str]:
                replies = []
                for args in ({"page": PIER}, {"page": BERTH}, {"page": PIER, "options": {"unit_ref": units["closes"]}},
                             {"page": PIER, "options": {"relationship_limit": 50}}):
                    replies.append(json.dumps(await python_read(client, args)))
                    served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                    assert served.status == "not_served", args
                return replies

            for rel in (PIER, BERTH, BARE):
                await written(rel, LINKED[rel])
            listed = await python_read(client, {"page": PIER, "part": "units"})
            units.update({unit["unit_ref"].rsplit("#", 1)[1]: unit["unit_ref"] for unit in listed["units"]})
            for at, (kind, target) in enumerate(
                    (kind, target) for kind in ("cites", "derived_from", "mentions", "observed_in")
                    for target in ((BERTH, "neap"), (BERTH, "spring"), BERTH)):
                links.add(f"seen-{at:02}", (PIER, "closes"), kind, target)
            rules.write_text(closed, encoding="utf-8")
            without = await told()
            assert all(" Not shown here: 2 of 12." in reply for reply in without[:3]) and '"total": 12' in without[3]
            rules.unlink()
            await written(sealed, "---\ntype: insight\n---\n\n- [fact] The berth is closed ^closed\n")
            links.add("zz-from-sealed", (sealed, "closed"), "supersedes", BERTH)
            links.add("zz-to-sealed", (PIER, "closes"), "supersedes", sealed)
            assert names(await python_read(client, {"page": BERTH}), "incoming")[0] == "zz-from-sealed", "the link is there"
            assert names(await python_read(client, {"page": PIER}), "outgoing")[0] == "zz-to-sealed", "the link is there"
            rules.write_text(closed, encoding="utf-8")
            assert await told() == without

    asyncio.run(scenario())
