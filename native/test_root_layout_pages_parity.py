"""Read pages of a vault in the root layout through Python and through the built read engine, and compare the replies.

A new vault keeps its notes in its own folder, and the other modules here read one whose notes lie in a folder of
Evermatter's. ``PYTHONPATH=tests pytest -p conftest native/test_root_layout_pages_parity.py``
"""

from __future__ import annotations

import asyncio
from collections import Counter

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_page_links_parity import LINKING, TARGETS, page
from test_page_roles_parity import KIT, KIT_FILES, KIT_PAGES, PAGES, SKILLED, WHOLE, opened, readers
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (
    HEADER,
    WITH_LINKS,
    call,
    correction_fixture,
    derived,
    engine_read,
    python_read,
    same_reply,
    save,
    store_vault,
)
from test_read_units_parity import HARBOUR, execute, identity
from test_read_units_parity import PAGES as UNIT_PAGES

from evermatter import init, kbdir, page_ids
from evermatter import server as server_module

pytestmark = pytest.mark.timeout(400)

INSIGHTS = "Insights"


def placed(text: str) -> str:
    """A path or a text of the nested layout, with each path as this layout has it."""
    return text.replace("Knowledge Base/", "").replace("Notes/Insights/", "Insights/")


def moved(pages: dict[str, str]) -> dict[str, str]:
    return {placed(rel): placed(text) for rel, text in pages.items()}


@pytest.fixture
def root_vault(tmp_path, monkeypatch, coordinator_url):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout.ROOT)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        assert kbdir.managed_root(root) == root
        yield root


async def saved(root, pages: dict[str, str]) -> None:
    for rel, text in pages.items():
        await asyncio.to_thread(save, root, rel, text)
    for rel in pages:
        await derived(root, rel)


def test_a_page_is_read_by_each_of_its_names(root_vault, engine):  # noqa: F811
    engine_client = opened(engine)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            both, refused = readers(client, engine_client, root_vault)
            created = await call(client, "create_note", {
                "title": "Retry policy", "type": "insight", "unlinked_reason": "standalone",
                "content": "# Retry policy\n\n## Observations\n\n- [operating constraint] Keep retries bounded #reliability\n",
            })
            path = created["path"]
            assert path.startswith(f"{INSIGHTS}/"), path
            pages = {**moved(PAGES), **moved(SKILLED)}
            await saved(root_vault, pages)
            ids = {}
            for rel in (path, *pages):
                oracle, served = await both(rel)
                ids[rel] = oracle["id"]
                same_reply(oracle, served, rel)
                same_reply(*await both(rel, **HEADER), f"the frontmatter of {rel}")
                same_reply(*await both(rel, **WHOLE), f"the file of {rel}")
                same_reply(*await both(rel, **WITH_LINKS), f"the links of {rel}")
                for name in (rel.removesuffix(".md"), *([oracle["ref"]] if "ref" in oracle else ())):
                    # A page of a kept file has the file's name with `.md` after it.
                    if "." not in name.rsplit("/", 1)[-1]:
                        same_reply(*await both(name), f"{rel} as {name}")
            # Python tells pages that share the head of their ids apart by the version, and the engine leaves them to it.
            heads = Counter(short.partition(".")[0] for short in ids.values())
            for rel, short in ids.items():
                if heads[short.partition(".")[0]] == 1:
                    same_reply(*await both(short), f"{rel} as {short}")
                else:
                    assert (await refused(short, "name_unresolved"))["id"] == short, rel
            assert sorted(set(heads.values()))[0] == 1 < len(set(heads.values())), heads
            read, _ = await both(path)
            assert "ref" in read and "cited_by" in read, read
            for name in ("Retry policy", "retry POLICY", path.rsplit("/", 1)[-1], "North quay", "tide log"):
                same_reply(*await both(name), name)
            same_reply(*await both(path, part="units"), "the units of a page")
            # This vault never had such a folder, so the name of the other layout leads nowhere.
            for name in (f"{INSIGHTS}/No such page.md", f"Knowledge Base/Notes/{path}"):
                oracle, served = await both(name)
                assert oracle["error"]["code"] == "NOT_FOUND", oracle
                same_reply(oracle, served, name)

            # A file outside the store shares the title of a page, and Python counts it, so the engine must see it too.
            # One in a folder of notes is the store's to hold, and neither counts it.
            title = "Moon table"
            await saved(root_vault, {f"{INSIGHTS}/moon.md": page("Plain.", title=title)})
            same_reply(*await both(title), title)
            for place, counted in {
                ".kept/note.md": True, "_Imports/box/note.md": True, "Records/Tides/Items/r-1.md": True,
                f"{INSIGHTS}/.kept/note.md": True, f"{INSIGHTS}/stray.md": False, "stray.md": False,
            }.items():
                file = root_vault / place
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(page("Plain.", title=title), encoding="utf-8")
                # Python looks at these files again only after the next save.
                await saved(root_vault, {f"{INSIGHTS}/tick.md": page(f"After {place}.", title="Tick")})
                if counted:
                    assert (await refused(title, "name_unresolved"))["error"]["code"] == "AMBIGUOUS_REFERENCE", place
                else:
                    same_reply(*await both(title), f"{title} beside {place}")
                file.unlink()
                await saved(root_vault, {f"{INSIGHTS}/tick.md": page(f"Without {place}.", title="Tick")})
                same_reply(*await both(title), f"{title} without {place}")

    asyncio.run(scenario())


def test_the_links_of_a_page_are_shown_as_python_shows_them(root_vault, engine):  # noqa: F811
    engine_client = opened(engine)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            both, _ = readers(client, engine_client, root_vault)
            pages = {f"{INSIGHTS}/{name}.md": placed(text) for name, text in {**TARGETS, **LINKING}.items()}
            await saved(root_vault, pages)
            for rel in pages:
                same_reply(*await both(rel), rel)
                same_reply(*await both(rel, **WITH_LINKS), f"the links of {rel}")
            oracle, _ = await both(f"{INSIGHTS}/rules.md")
            assert "- [[Tide table]] [[Tide table|the table]] [[Tide table#Low water]] ![[Tide table]]" in oracle["body"]
            assert "[[New berth]]" in oracle["body"] and "[[Settled]]" in oracle["body"]
            linked, _ = await both(f"{INSIGHTS}/tide-table.md", **WITH_LINKS)
            assert {f"{INSIGHTS}/{name}.md" for name in ("rules", "comments")} <= {
                link["path"] for link in linked["links"]["inbound"]}

    asyncio.run(scenario())


def test_history_corrections_and_stored_links_read_as_in_the_other_layout(root_vault, engine):  # noqa: F811
    engine_client = opened(engine)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            both, refused = readers(client, engine_client, root_vault)
            harbour = placed(HARBOUR)
            entry = f"## [2026-03-04] edit | {harbour.removesuffix('.md')}\n\nMoved the lamp.\n"
            await saved(root_vault, {**moved({HARBOUR: UNIT_PAGES[HARBOUR]}), "log.md": entry})
            oracle, served = await both(harbour, part="history")
            same_reply(oracle, served, "history")
            assert [row["summary"] for row in oracle["history"]] == ["Moved the lamp."]
            await refused(f"{INSIGHTS}/No such page.md", "name_unresolved", part="history")
            await refused(f"evermatter://memory/{identity(99)}", "name_unresolved", part="history")

            chain = await asyncio.to_thread(correction_fixture, root_vault, 0, length=3, folder="Sources")
            for path, _ in chain:
                await derived(root_vault, path)
            for name in (chain[0][0], chain[1][0], chain[0][1]):
                for options in ({}, HEADER, WITH_LINKS):
                    oracle, served = await both(name, **options)
                    assert oracle["source_resolution"]["selected_path"] == chain[-1][0], oracle
                    same_reply(oracle, served, (name, options))
            for options in ({"part": "units"}, {"part": "history"}, WHOLE):
                await refused(chain[0][0], "replaced", **options)
            # The corrected text is shown whole, so an offset into it is an error, and the redirect does not hide it.
            oracle, served = await both(chain[0][0], options={"offset": 5})
            assert "source_resolution" not in oracle and "error" in oracle, oracle
            same_reply(oracle, served, "an offset into a corrected source")

            anchors = ("closes", "slipway")
            execute(
                root_vault,
                *(("INSERT INTO store_unit_ids VALUES (?, ?, ?, ?)", (f"unit-{at}", harbour, f"exomem://memory/{identity(1)}", name))
                  for at, name in enumerate(anchors)),
                ("INSERT INTO store_relationships VALUES (?, ?, ?, ?, NULL, NULL, 1, NULL)", ("edge-0", "unit-1", "supersedes", "unit-0")),
            )
            for options in ({}, WHOLE, HEADER, {"part": "units"}):
                oracle, served = await both(harbour, **options)
                same_reply(oracle, served, ("stored links", options))
            assert (await both(harbour))[0]["stored_links"]

    asyncio.run(scenario())


def test_the_files_of_a_skill_are_listed(root_vault, engine):  # noqa: F811
    engine_client = opened(engine)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            kit, skill = placed(KIT), "---\nname: loose\ndescription: Do it.\n---\n\nStand by.\n"
            await saved(root_vault, {**moved(KIT_PAGES), "SKILL.md": skill})
            for name, content in KIT_FILES.items():
                file = root_vault / kit / name
                await asyncio.to_thread(file.parent.mkdir, parents=True, exist_ok=True)
                await asyncio.to_thread(file.write_bytes, content)
            args = {"page": f"{kit}/SKILL.md"}
            oracle = await python_read(client, args, current=root_vault)
            served = await asyncio.to_thread(engine_read, engine_client, root_vault, args)
            same_reply(oracle, served, kit)
            assert len(oracle["skill"]["files"]) > 5, oracle["skill"]
            # The vault's own folder holds all of Evermatter's files, so its listing is left to Python, and so is a page
            # there that is named by its path.
            for name, reason in {
                page_ids.page_id(None, "SKILL.md", "0" * 64): "page_unported", "SKILL.md": "name_unresolved",
            }.items():
                left = await asyncio.to_thread(engine_read, engine_client, root_vault, {"page": name})
                assert (left.status, left.reason, left.reply) == ("not_served", reason, None), name

    asyncio.run(scenario())
