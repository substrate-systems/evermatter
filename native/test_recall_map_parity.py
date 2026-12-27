"""Read the vault map through Python and through the built read engine at one store revision, and compare every part.

Python is the oracle, as in ``test_read_page_parity``. The vaults are drawn by the generator of ``test_recall_hunt``.

``PYTHONPATH=tests pytest -p conftest native/test_recall_map_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

import test_recall_hunt as hunting  # noqa: E402
from _public_call import public_call  # noqa: E402
from test_agenda import dated_plan  # noqa: E402
from test_read_page_parity import NORMALISED, call, same_reply  # noqa: E402
from test_recall_behind import empty_url  # noqa: E402, F401
from test_recall_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    engine,  # noqa: F401
    indexed,
    owner_frame,
    published,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    seed,
    store_vault,
)
from test_search_parity import serving, settled  # noqa: E402

from evermatter import (  # noqa: E402
    commands,
    context_catalogue,
    context_views,
    init,
    kbdir,
    read_engine_client,
    read_engine_recall_state,
    read_engine_search_state,
    readiness,
    working_set_runtime,
    writer_lease,
)
from evermatter.collection_store import capability  # noqa: E402
from evermatter.governance.principal import (  # noqa: E402
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import importer  # noqa: E402

pytestmark = pytest.mark.timeout(550)

MAP = "evermatter://map"


def place_of(token: str) -> dict:
    return json.loads(bytes.fromhex(token.partition(".")[0]))


class Both:
    """One vault, read by both."""

    def __init__(self, root: Path, client, engine_client, monkeypatch) -> None:
        self.root, self.client, self.engine, self.patch = root, client, engine_client, monkeypatch
        #: Whether both take this process for a service, whose jobs stand still here (`test_recall_behind.Held`).
        self.managed = False
        for module in (working_set_runtime, context_catalogue):
            monkeypatch.setattr(module, "_managed", lambda: self.managed)
        monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda *_args, **_named: None)
        monkeypatch.setattr(context_catalogue, "_schedule", lambda *_args, **_named: None)

    async def python(self, args: dict, clock: float | None = None) -> dict:
        """Python's reply, at the time ``clock``."""
        with self.patch.context() as patch:
            patch.setattr(context_views, "_clock", lambda: clock or time.time())
            reply = await self.client.call_tool(*public_call("read_page", args), raise_on_error=False)
        return {key: value for key, value in reply.structured_content.items() if key not in NORMALISED}

    def frame(self) -> dict:
        """What the door will send with a read of the map."""
        frame = owner_frame(self.root)
        view = read_engine_recall_state.map_frame_state(self.root, managed=self.managed)
        frame["state"] |= {"search": read_engine_search_state.search_frame_state(self.root), "view": view}
        folder = Path(frame["store"]["root"])
        frame["store"]["files"] |= {name: read_engine_client.file_identity(folder / name)
                                    for name in view["files"].values() if (folder / name).exists()}
        return frame

    async def ours(self, args: dict, **state) -> read_engine_client.EngineReply:
        frame = await asyncio.to_thread(self.frame)
        frame["state"] |= state
        return await asyncio.to_thread(lambda: self.engine.request("read", args, **frame))

    async def same(self, args: dict) -> read_engine_client.EngineReply:
        """The engine's reply, once Python gave the same one at the second in which the engine made its token."""
        served = await self.ours(args)
        assert served.status == "served", (args, served.reason)
        token = served.reply["continuation"]
        same_reply(await self.python(args, token and place_of(token)["minted"]), served, str(args))
        return served

    async def parts(self) -> list[read_engine_client.EngineReply]:
        """Every part of the map. Each token is the same from both, so each side goes on from the other's."""
        self.managed = not self.managed
        found = [await self.same({"page": MAP})]
        while token := found[-1].reply["continuation"]:
            found.append(await self.same({"page": MAP, "more": token}))
        return found

    async def write(self, pages: dict[str, str]) -> None:
        await asyncio.to_thread(seed, self.root, pages)
        await settled(self.root, [path for path in pages if path.endswith(".md")])


@contextmanager
def vault_of(tmp_path, monkeypatch, url, nested: bool):
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED if nested else kbdir.Layout.ROOT)
    with store_vault(tmp_path, monkeypatch, url) as root:
        # The page read's vault releases only what its migration needs, so this comes after it.
        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        yield root


def run(root: Path, engine, monkeypatch, scenario) -> None:  # noqa: F811
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)

    async def whole() -> None:
        async with serving() as client:
            # Without one save through the service the engine does not know which writes still wait.
            await call(client, "create_note", hunting.FIRST_NOTE)
            await scenario(Both(root, client, engine_client, monkeypatch))

    readiness.reset()
    asyncio.run(whole())
    readiness.reset()


def products(count: int, base: str = "Knowledge Base/") -> dict[str, str]:
    """Pages that the map lists. Their order is not the order of their names."""
    return {
        f"{base}Products/Lamp {number}.md":
            f"---\ntype: note\nstatus: active\nupdated: 2026-0{number % 9 + 1}-02\n---\n\n# Lamp {number}\n\n"
            f"## Summary\n\nAn invented lamp of make {number}.\n"
        for number in range(count)
    }


def referring(base: str) -> dict[str, str]:
    """Pages whose text on the map begins with a reference in the spelling of before."""
    old = "exomem://memory/0d0c4b1e-0000-4000-8000-000000000001"
    front = "---\ntype: note\nstatus: active\nupdated: 2026-09-1{}\n{}---\n\n# {}\n\n{}\n"
    return {f"{base}Products/Wick.md": front.format(1, f"summary: {old} explains it.\n", "Wick", "An invented wick."),
            f"{base}Products/Shade.md": front.format(2, "", "Shade", f"{old} explains it.")}


def quoting(base: str) -> dict[str, str]:
    """A page whose state on the map is another page: the newest live one that it is linked to."""
    return {f"{base}Systems/Winch.md": "---\ntype: system\nstatus: active\nupdated: 2026-09-13\n---\n\n# Winch\n\n"
                                       "An invented winch.\n\n## Relations\n\n- relates_to [[Lamp 8]]\n"}


def planned(root: Path, base: str) -> None:
    """A plan with an item, which is an anchor without a page of its own."""
    path = f"{base}Planning/Pier/_collection.md"
    item = {"title": "Oil the winch", "kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "week"}
    [command] = (one for one in commands.PRODUCT_COMMANDS if one.name == "plan_memory")
    for args in ({"action": "create", "manifest_path": path,
                  "manifest_text": dated_plan().replace("strategy: markdown-items", "strategy: sqlite")},
                 {"action": "add", "collection": path, "item": item}):
        with request_scope(owner_principal(surface="mcp")), library_scope():
            made = writer_lease.invoke_command(command, root, why="An invented plan", **args)
        assert not made.get("error"), made
        published(root)
    # The watcher of a running service gives a manifest its rows after the store wrote its file.
    importer.Importer(root).import_paths([path])


def speaks_of(root: Path, reply: dict) -> set[str]:
    """Each page that a part of the map speaks of, as Python has them: of the rows, their states and their dates."""
    world = context_views._world(context_catalogue.ContextCatalogue(root), context_views.CallerView.current(root))
    ids = {context_views.context_refs.stored(row.ref): row.entry_id for row in world.rows}
    ids |= {context_views.context_refs.stored(context_views.topic_ref(key)): f"topic:{key}" for key in world.topic_activity}
    named = set()
    for item in reply["items"]:
        lender = world.lenders.get(ids[context_views.context_refs.stored(item["ref"])])
        named |= {item.get("path"), item.get("state", {}).get("path"), lender}
    return named - {None, ""}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize(("start", "nested"), [
    (start, nested) for start in map(int, os.environ.get("EVERMATTER_HUNT_SEEDS", "1 2 3").split()) for nested in (True, False)])
def test_every_part_of_a_drawn_map_is_python_s(engine, tmp_path, monkeypatch, empty_url, start, nested):  # noqa: F811
    """Catches another row, order, state, date or token, a page that no record names, and a map that changed between two
    parts and goes on."""
    vault = hunting.Vault(random.Random(start), nested)
    seen = Counter()

    async def scenario(both: Both) -> None:
        root = both.root
        await both.write({**vault.schema(), **vault.add(int(os.environ.get("EVERMATTER_HUNT_PAGES", 90)))})
        await both.write({**products(40, vault.base), **referring(vault.base)})
        await asyncio.to_thread(hunting.collected, root, vault, hunting.Tally())
        await asyncio.to_thread(planned, root, vault.base)
        await asyncio.to_thread(indexed, root)

        first = await both.ours({"page": MAP})
        if vault.odd and first.reason == "page_unported":
            pytest.skip("the engine leaves the whole of this vault to Python")
        assert (first.status, first.reason) == ("not_served", "token_key_missing"), "Python has made no key yet"
        await both.python({"page": MAP})
        assert [part.reply["stale"] for part in await both.parts()][:1] == [True], "a service calls its map stale"
        found = await both.parts()
        texts = {item["title"]: item["description"] for part in found for item in part.reply["items"]}
        assert all(texts[title].startswith("evermatter://memory/") for title in ("Wick", "Shade")), texts
        assert found[0].reply["stale"] is False and len(found) > 1 and len({part.reply["generation"] for part in found}) == 1
        for part in found:
            assert {record["path"] for record in part.records} == await asyncio.to_thread(speaks_of, root, part.reply)
            for item in part.reply["items"]:
                seen.update([item["kind"], f"anchor {item.get('anchor_kind')}", "state" if "state" in item else "none"])

        # The map changes between two parts.
        token = found[0].reply["continuation"]
        await both.write(products(41, vault.base))
        await asyncio.to_thread(indexed, root)
        assert (await both.ours({"page": MAP, "more": token})).reason == "token_stale"
        said = await both.python({"page": MAP, "more": token})
        assert said["error"]["code"] == "CONTINUATION_STALE", said
        assert (await both.parts())[0].reply["generation"] != found[0].reply["generation"]

    with vault_of(tmp_path, monkeypatch, empty_url, nested) as root:
        run(root, engine, monkeypatch, scenario)
    print(json.dumps({"seed": start, "nested": nested, **seen}))
    assert seen["topic"] and seen["anchor"] and seen["collection"] and seen["state"] and seen["none"], seen
    assert seen["anchor plan"] and seen["anchor project"], seen


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_token_that_is_not_good_here_and_a_read_that_is_not_ported_go_back(engine, tmp_path, monkeypatch, empty_url):  # noqa: F811
    """Catches a token that the engine takes and Python refuses, or the other way round, a map from rows that are behind,
    and one for a reader with rules or without a store."""

    async def scenario(both: Both) -> None:
        root = both.root
        assert (await both.ours({"page": MAP})).reason in ("index_missing", "index_behind", "catalogue_behind")
        await settled(root, [])
        await asyncio.to_thread(indexed, root)
        assert (await both.same({"page": MAP})).reply["continuation"] is None, "one part needs no key"
        await both.write(products(60))
        assert (await both.ours({"page": MAP})).reason in ("index_behind", "catalogue_behind")
        await asyncio.to_thread(indexed, root)
        token = (await both.python({"page": MAP}))["continuation"]
        assert (await both.same({"page": MAP, "more": token})).reply["items"], "Python's token goes on here"

        caller = await asyncio.to_thread(context_views.CallerView.current, root)
        secret = await asyncio.to_thread(lambda: context_catalogue.ContextCatalogue(root).secret())
        place = place_of(token)

        def minted(at: float, ref: str = MAP, who=caller, key: bytes = secret, **change) -> str:
            with monkeypatch.context() as patch:
                patch.setattr(context_views, "_clock", lambda: at)
                return context_views._mint(key, ref, who, place["generation"], change.get("offset", 40))

        now, ttl = time.time(), context_views.CONTINUATION_TTL_SECONDS
        stranger = context_views.replace(caller, binding="0" * 32)
        tokens = {
            "too old": minted(now - ttl - 2), "of a later time": minted(now + 60), "of another caller": minted(now, who=stranger),
            "of another view": minted(now, context_views.UNFILED_REF), "of another vault": minted(now, key=b"ab" * 32),
            "changed": token[:10] + ("0" if token[10] != "0" else "1") + token[11:], "empty": "", "no signature": token.partition(".")[0],
            "too long": token + "0" * context_views.CONTINUATION_MAX_CHARS, "before the first row": minted(now, offset=-1),
        }
        for name, one in tokens.items():
            assert (await both.ours({"page": MAP, "more": one})).reason == "token_invalid", name
            assert (await both.python({"page": MAP, "more": one}))["error"]["code"] == "INVALID_CONTINUATION", name
        await both.same({"page": MAP, "more": minted(now - ttl + 60)})
        await both.same({"page": MAP, "more": minted(now, offset=500)})

        for args in ({"page": MAP, "part": "units"}, {"page": MAP, "options": {"include_raw": True}}, {"page": f"{MAP}/unfiled"},
                     {"page": "exomem://map"}):
            assert (await both.ours(args)).reason == "args_unported", args

        frame = await asyncio.to_thread(both.frame)
        for change, reason in (
            (lambda one: one["principal"].update(is_owner=False), "not_owner"),
            (lambda one: one["principal"].update(unrestricted=False), "connector_boundary"),
            (lambda one: one["state"]["read"]["vault"].update(store_mode=False), "file_mode"),
            (lambda one: one["state"]["view"]["files"].update(catalogue="no-such-file"), "index_missing"),
        ):
            changed = json.loads(json.dumps(frame))
            change(changed)
            assert (await asyncio.to_thread(lambda one=changed: both.engine.request("read", {"page": MAP}, **one))).reason == reason

        # An index that holds no anchor says nothing of the vault. A new table makes a reader take it for another file.
        index = Path(frame["store"]["root"]) / frame["state"]["view"]["files"]["activation"]
        with closing(sqlite3.connect(index)) as emptied, emptied:
            emptied.executescript("DELETE FROM anchors; CREATE TABLE invented (x)")
        assert (await both.ours({"page": MAP})).reason == "index_missing"

        # A folder that the owner hides from every reader is on no map.
        (root / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Products/\n", encoding="utf-8")
        assert (await both.ours({"page": MAP})).reason == "governance"

    with vault_of(tmp_path, monkeypatch, empty_url, True) as root:
        run(root, engine, monkeypatch, scenario)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_part_after_a_write_is_of_the_map_as_it_is_now(engine, tmp_path, monkeypatch, empty_url):  # noqa: F811
    """Catches a map that the engine kept from its last read and serves although a state, a row, the plan or a page
    changed since."""

    async def scenario(both: Both) -> None:
        root, base = both.root, "Knowledge Base/"
        lamps = products(45, base)
        await both.write({**lamps, **quoting(base)})
        await asyncio.to_thread(planned, root, base)
        await asyncio.to_thread(indexed, root)
        await both.python({"page": MAP})
        generations = []

        async def read() -> str:
            parts = await both.parts()
            assert len(parts) > 1 and len({part.reply["generation"] for part in parts}) == 1
            # The same map once more, now that it is kept.
            assert [part.reply["items"] for part in await both.parts()] == [part.reply["items"] for part in parts]
            generations.append(parts[0].reply["generation"])
            return json.dumps([part.reply["items"] for part in parts])

        assert "latest active note: Lamp 8" in await read()
        # Only the page that a state quotes has another title now.
        at = f"{base}Products/Lamp 8.md"
        await both.write({at: lamps[at].replace("# Lamp 8", "# Lantern 8")})
        await asyncio.to_thread(indexed, root)
        assert "latest active note: Lantern 8" in await read()
        await both.write({at: lamps[at].replace("status: active", "status: archived")})
        await asyncio.to_thread(indexed, root)
        assert "latest active note" not in await read()
        assert len(set(generations)) == 3

    with vault_of(tmp_path, monkeypatch, empty_url, True) as root:
        run(root, engine, monkeypatch, scenario)
