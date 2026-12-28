"""Read pages that do not exist through Python and through the built read engine, and compare the refusals.

The engine says that no page exists only where nothing of that name is there for Python either. The other half of these
tests names what is there, or may be, and the engine then leaves the read to Python.

``PYTHONPATH=tests pytest -p conftest native/test_missing_names_parity.py``
"""

from __future__ import annotations

import asyncio

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    HEADER,
    INSIGHTS,
    WITH_LINKS,
    call,
    derived,
    engine_read,
    gone,
    landed,
    python_read,
    same_reply,
    save,
    underived,
    vault_root,
)
from test_root_layout_pages_parity import root_vault  # noqa: F401

from evermatter import kbdir, read_engine_client
from evermatter import server as server_module
from evermatter.vault_store import derivation

pytestmark = pytest.mark.timeout(400)

QUAY_ID = "7f1c2a90-3b4d-4e5f-8a6b-0c1d2e3f4a5b"


def page(title: str, page_id: str | None = None) -> str:
    named = f"exomem_id: {page_id}\n" if page_id else ""
    return f"---\ntype: insight\n{named}title: {title}\n---\n\n# Heading\n\nPlain body.\n"


@pytest.fixture(params=["nested", "root"])
def vault(request):
    return request.getfixturevalue({"nested": "vault_root", "root": "root_vault"}[request.param])


def test_a_page_that_does_not_exist_is_refused_in_pythons_words_and_no_other_one_is(vault, engine, monkeypatch):  # noqa: F811
    """Catches a page that the engine denies although Python finds it, and a refusal in other words than Python's."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    managed = kbdir.managed_root(vault).relative_to(vault).as_posix().removeprefix(".")
    folder = INSIGHTS if managed else "Insights"
    records = f"{managed}/Records" if managed else "Records"

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def both(name: str, **asked):
                args = {"page": name, **asked}
                oracle = await python_read(client, args)
                return oracle, await asyncio.to_thread(engine_read, engine_client, vault, args)

            async def denied(*names: str, **asked) -> None:
                for name in names:
                    oracle, served = await both(name, **asked)
                    assert oracle["error"]["code"] == "NOT_FOUND", (name, oracle)
                    same_reply(oracle, served, f"{name!r} {asked}")

            async def left(name: str, reason: str = "name_unresolved") -> dict:
                """The engine has no answer. The reply is Python's."""
                oracle, served = await both(name)
                assert (served.status, served.reason, served.reply) == ("not_served", reason, None), (name, oracle)
                return oracle

            async def saved(pages: dict[str, str]) -> None:
                for rel, text in pages.items():
                    await asyncio.to_thread(save, vault, rel, text)
                for rel in pages:
                    await derived(vault, rel)

            quay, berth = f"{folder}/quay-log.md", f"{folder}/Quay berth plan.md"
            await saved({quay: page("Harbour log", QUAY_ID), berth: page("Berth plan of the quay")})
            nothing = (
                "No such page", "no-such-page", "no-such-page.md", "abcdefg", "Höhenmarke", "None", "A title, with (some) signs",
                "x" * 150, f"{folder}/No such page.md", f"{folder}/No such page", f"{folder}/Höhenmarke.md",
                f"{folder}/quay-log/deeper.md", "Elsewhere/none.md", "Elsewhere/none", "Knowledge Base/Nowhere/none.md",
            )
            await denied(*nothing)
            await denied("", "../outside.md", "Elsewhere/../../outside.md", f"{folder}/..")
            for asked in (HEADER, WITH_LINKS, {"options": {"include_raw": True}}, {"options": {"offset": 5}}, {"part": "units"}):
                await denied("No such page", f"{folder}/No such page.md", "", **asked)
            same_reply(*await both("Harbour log"), "control: a page that is there")

            # Names that Python reads in a way of its own, whether or not a page answers.
            for name in (
                "No  such page", "x" * 201, "No.such.page", "No such page?", " No such page", "[[No such page]]", "No such page#part",
                "evermatter://memory/not-a-uuid", f"{records}/Tides/none.md", f"{folder}/con.md", "a/b\\c.md",
            ):
                assert "error" in await left(name), name

            # A page answers to the path and to the file name that it left, and to the head of its id.
            now = f"{folder}/South berth plan.md"
            await call(client, "manage_memory_file", {"operation": "move", "old_path": berth, "new_path": now})
            await derived(vault, now)
            for name in (berth, "Quay berth plan"):
                assert (await left(name))["path"] == now, name
            await denied("Quay berth plans", f"{folder}/Quay berth plans.md")
            head = (await python_read(client, {"page": quay}))["id"].partition(".")[0]
            assert (await left(head))["path"] == quay
            assert (await left(QUAY_ID))["path"] == quay
            assert (await left(QUAY_ID.replace("-", "")))["path"] == quay

            # A page that was deleted is no page any more, by none of its names.
            await call(client, "manage_memory_file", {
                "operation": "delete", "path": now, "confirm": True, "force_orphan": True})
            await derived(vault, now)
            await gone(vault, now)
            await denied(now, "Berth plan of the quay", "South berth plan")

            # While a page waits for its rows, Python says so, and not that no page exists.
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await asyncio.to_thread(save, vault, quay, page("Quay diary", QUAY_ID))
                assert await asyncio.to_thread(underived, vault, quay)
                await landed(vault, quay)
                assert "error" in await left("Harbour log", "derivation_behind")
                assert "error" in await left("No such page", "derivation_behind")
            await saved({quay: page("Quay diary", QUAY_ID)})
            await denied("Harbour log", "No such page")

            # A file that the store does not hold carries the title, the file name or the path.
            for place, name in {
                "Outside/moon.md": "Moon table", ".kept/tide-chart.md": "tide-chart", f"{records}/Tides/Items/r-1.md": "Moon table",
                "Outside/plain.md": "Outside/plain.md",
            }.items():
                await saved({f"{folder}/tick.md": page(f"Before {place}")})
                await denied(name)
                file = vault / place
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(page("Moon table"), encoding="utf-8")
                # Python looks at these files again only after the next save.
                await saved({f"{folder}/tick.md": page(f"Beside {place}")})
                # In the root layout every folder is the store's to hold, and Python counts no title of a file beside it.
                await (left if managed or place != "Outside/moon.md" else denied)(name)
                file.unlink()
                await saved({f"{folder}/tick.md": page(f"After {place}")})
                await denied(name)

            # The same name in another Unicode form is a file that Python opens.
            twin = vault / folder / "Ho\u0308henmarke.md"
            twin.write_text(page("A mark"), encoding="utf-8")
            await left(f"{folder}/Höhenmarke.md")

    asyncio.run(scenario())


def test_a_path_that_names_nothing_is_left_to_python_until_the_vaults_files_are_listed(vault, engine):  # noqa: F811
    """Catches a refusal of a path for which the engine walks the whole vault, which can take longer than a read may."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def both(name: str):
                args = {"page": name}
                oracle = await python_read(client, args)
                assert oracle["error"]["code"] == "NOT_FOUND", (name, oracle)
                return oracle, await asyncio.to_thread(engine_read, engine_client, vault, args)

            folder = INSIGHTS if kbdir.managed_root(vault) != vault else "Insights"
            await asyncio.to_thread(save, vault, f"{folder}/quay-log.md", page("Harbour log"))
            await derived(vault, f"{folder}/quay-log.md")
            paths = (f"{folder}/No such page.md", "Elsewhere/none", "Elsewhere/../../outside.md")
            for name in paths:
                _, served = await both(name)
                assert (served.status, served.reason, served.reply) == ("not_served", "name_unresolved", None), name
            assert engine_client.listing() == "none", "a path that names nothing makes no listing"
            # The door asks for such a name when it starts. After it, a look at the files costs little.
            same_reply(*await both("No such page"), "a bare name")
            assert engine_client.listing() == "kept"
            for name in paths:
                same_reply(*await both(name), name)

    asyncio.run(scenario())


def test_a_continuation_or_an_offset_that_a_page_never_gave_is_refused_in_pythons_words(vault_root, engine):  # noqa: F811
    """Catches a refusal of the engine where Python reads on, and one in other words than Python's."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    quay, letter = f"{INSIGHTS}/quay-log.md", "Knowledge Base/Sources/letter.md"

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def both(name: str, **asked):
                args = {"page": name, **asked}
                oracle = await python_read(client, args)
                return oracle, await asyncio.to_thread(engine_read, engine_client, vault_root, args)

            async def left(reason: str, name: str, **asked) -> dict:
                oracle, served = await both(name, **asked)
                assert (served.status, served.reason, served.reply) == ("not_served", reason, None), (name, asked, oracle)
                return oracle

            long = "A line of the letter.\n" * 2_000
            for rel, text in {
                quay: page("Harbour log", QUAY_ID), letter: f"---\ntype: source\n---\n\n# Letter\n\n## Extracted text\n\n{long}",
            }.items():
                await asyncio.to_thread(save, vault_root, rel, text)
                await derived(vault_root, rel)

            for name in (quay, "Harbour log", "quay-log", f"evermatter://memory/{QUAY_ID}", letter,
                         "evermatter://memory/00000000-0000-4000-8000-00000000abcd"):
                for more in ("not-a-token", "x" * 5_000, "5b22zz"):
                    oracle, served = await both(name, more=more)
                    assert oracle["error"]["code"] == "INVALID_CONTINUATION", (name, oracle)
                    same_reply(oracle, served, f"{name} {more[:20]}")
            # Hexadecimal text may be a continuation, and a part of a page has continuations of its own.
            assert "error" in await left("args_unported_more", quay, more="5b5d")
            assert "error" not in await left("args_unported_more", quay, more=b'["a", "b", 1]'.hex())
            await left("args_unported_more", quay, more="not-a-token", part="history")
            await left("name_unresolved", "No such page", more="not-a-token")

            for name in (quay, "Harbour log"):
                for asked in ({"offset": 1}, {"offset": 4_000}, {"offset": 1, "links": True}):
                    oracle, served = await both(name, options=asked)
                    assert oracle["error"]["code"] == "INVALID_OFFSET", (name, oracle)
                    same_reply(oracle, served, f"{name} {asked}")
            same_reply(*await both(quay, options={"offset": 0}), "control: the start of a page")
            oracle, served = await both(letter, options={"offset": 40})
            assert oracle["window"]["offset"] == 40, oracle
            same_reply(oracle, served, "control: an offset into a long text")
            # Past the end of the text the refusal names both numbers, and Python words it.
            assert "error" in await left("args_unported", letter, options={"offset": 1_000_000})

    asyncio.run(scenario())
