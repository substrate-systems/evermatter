"""Compare the engine's memory reviews with Python's.

Python is the oracle: ``commands.op_review_memory`` on the same vault. A reply must be the same text, with the keys in
Python's order at every depth. Every case that the engine leaves to Python names the reason, and each test counts what
the engine served, so a test that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import ctypes
import dataclasses
import hashlib
import json
import os
import random
import select
import signal
import subprocess
import sys
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from _public_call import public_call  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_search_parity import CARGO, extracted, python_search, serving, settled  # noqa: E402
from test_vector_search_parity import embedded, install_encoder, warmed  # noqa: E402

from evermatter import (  # noqa: E402
    access,
    commands,
    context_pack,
    dataset_values,
    evolution,
    find,
    init,
    ranking_config,
    read_door_lookups,
    read_door_names,
    read_engine_client,
    read_engine_review_state,
    read_engine_search_state,
    readiness,
    source_corrections,
    vault,
)
from evermatter.collection_store import ownership  # noqa: E402
from evermatter.governance import egress, policy  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# `native/` has no conftest. The other modules here get the shared fixtures from `-p conftest`, which pytest refuses
# in one run with a file of `tests/`. Held by the module, they isolate its tests in both.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

LAYOUTS = {"nested": "Knowledge Base/", "root": ""}
OLD_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


def passed(asked: dict, served: read_engine_client.EngineReply) -> bool:
    """Whether the door would leave this reply to the worker: a text in it names a file without a record, or no form knows
    the field that holds it."""
    return read_door_names.unrecorded("review_memory", asked, served.reply, served.records)


class Side:
    """One vault with the engine open on it, and the two answers to a review."""

    #: The mode of ``review_memory`` that asks what this side asks by another command, whose arguments name no mode.
    mode: str | None = None

    def __init__(self, root: Path, engine_client, managed: str) -> None:
        self.root, self.engine, self.managed = root, engine_client, managed
        self.told: Counter = Counter()
        self.recorded: set[str] = set()

    def path(self, below: str) -> str:
        return self.managed + below

    async def write(self, pages: dict[str, str | bytes]) -> None:
        """Write the exact bytes of these pages in one commit and wait for their rows and files."""
        def commit() -> None:
            writes = [vault.PlannedWrite(path=self.root / self.path(rel), content=text) for rel, text in pages.items()]
            vault.batch_atomic_write(writes, vault_root=self.root)
        await asyncio.to_thread(store_media.on_store_thread, self.root, commit)
        await settled(self.root, [self.path(rel) for rel in pages])

    async def opened(self, client) -> None:
        """The first write through the service makes the index of pending writes, which a search asks."""
        made = await client.call_tool(*public_call("create_note", {
            "title": "Anvil", "type": "insight", "unlinked_reason": "standalone", "content": "The forge has one.\n\n## Observations\n- [finding] An anvil rings #iron"}))
        assert "error" not in made.structured_content, made
        await settled(self.root, [])

    def python(self, args: dict) -> str:
        return json.dumps(commands.op_review_memory(self.root, **args), ensure_ascii=False)

    def frame(self) -> dict:
        frame = owner_frame(self.root)
        frame["state"]["review"] = read_engine_review_state.review_frame_state()
        search = frame["state"]["search"] = read_engine_search_state.search_frame_state(self.root)
        # The derived files that the state names are granted with the store's own.
        folder = Path(frame["store"]["root"])
        vectors, images = (search[name] or {} for name in ("vectors", "images"))
        for name in (vectors and vectors["sidecar"]["file"], images.get("file"), search["values"]["file"]):
            if name and (folder / name).exists():
                frame["store"]["files"][name] = read_engine_client.file_identity(folder / name)
        return frame

    def ask(self, args: dict, **frame) -> read_engine_client.EngineReply:
        request = self.frame()
        for name, change in frame.items():
            request[name] = change(request[name])
        return self.engine.request("review", args, **request)

    async def refused(self, args: dict, reason: str, **frame) -> None:
        served = await asyncio.to_thread(self.ask, args, **frame)
        # A frame that cannot be read is an error of the worker, not a shape that Python answers.
        status = "error" if reason == "bad_frame" else "not_served"
        assert (served.status, served.reason) == (status, reason), (args, served)
        self.told[reason] += 1

    async def same(self, args: dict, refusals: tuple[str, ...] = (), formed: bool = True) -> dict | None:
        """Python's reply, which the engine gives too, or None where it refuses by one of ``refusals``. ``recorded`` holds
        the files that the engine sent a record for. ``passed`` says whether the door would leave the reply to the worker,
        which only a reply that is not ``formed`` may meet."""
        for attempt in range(3):
            oracle = await asyncio.to_thread(self.python, args)
            served = await asyncio.to_thread(self.ask, args)
            # Work of the service between the two calls can change the vault.
            if served.status == "served" and json.dumps(served.reply, ensure_ascii=False) == oracle:
                self.told["served"] += 1
                self.recorded = {record["path"] for record in served.records}
                # The door passes each other mode before the engine works, so nobody declares what the fields of its reply name.
                asked = {"mode": self.mode, **args}
                self.passed = asked["mode"] in (*read_door_lookups._REVIEWS, "audit") and passed(asked, served)
                assert not (formed and self.passed), (args, self.recorded, oracle[:2000])
                return json.loads(oracle)
            if served.status != "served" and served.reason in refusals:
                self.told[served.reason] += 1
                return None
            await asyncio.sleep(0.3 * (attempt + 1))
        assert served.status == "served", (args, served.reason, oracle[:2000])
        assert json.dumps(served.reply, ensure_ascii=False, indent=1) == json.dumps(json.loads(oracle), ensure_ascii=False, indent=1), args
        raise AssertionError(args)


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, LAYOUTS[request.param])


@pytest.fixture(params=list(LAYOUTS))
def meaning(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """A vault whose pages have vectors too, by an encoder small enough to build here. It needs the package `onnx`."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        install_encoder(tmp_path / "model", monkeypatch)
        readiness.reset()
        try:
            yield Side(root, engine_client, LAYOUTS[request.param])
        finally:
            readiness.reset()


def page(title: str, body: str, **front) -> str:
    fields = {"type": "insight", "title": title, "updated": "2026-02-03", **front}
    header = "".join(f"{name}: {json.dumps(value, ensure_ascii=False)}\n" for name, value in fields.items())
    return f"---\n{header}---\n\n{body}"


# --- Provenance ------------------------------------------------------------------------------

#: One page for each shape of a tag. Keys come out of alphabetical order, so a reply that sorts them differs.
TAGGED = {
    "Plain slip": "# Plain slip\n\nNo tag here, and 2 < 3 -- so far.\n",
    "Saw choice": "# Saw choice\n\n- The ryoba cuts both ways <!-- shop:Quayside conv:2026-06-01 -->\n",
    "Plane choice": "Two comments <!-- tool:plane bench:north --> on a line <!-- conv:x:y tool:Block-Plane -->\n\nplain\n"
                    "| oak | <!-- Shop:quayside --> |\n",
    "Fenced": "```\n<!-- tool:hidden -->\n```\n\n    <!-- tool:indented -->\n\n`<!-- tool:inline -->` <!-- tool:shown -->\n"
              "~~~ text\n<!-- tool:open-fence -->\n",
    "Long comment": "<!-- tool:first\nconv:second -->\n\\<!-- tool:escaped --> text\n<!-- zone:kept -->\n<!-- tool:never-closed\n",
    "Windows ends": "one\r\ntwo <!-- tool:saw -->\r\n\r\nthree <!-- bench:south -->\r\n",
    "Origin": "a\n\n<!-- exomem-origin tool:carrier\nmore:text -->\n\nb <!-- tool:below --> <!-- exomem-origin x:y -->\n",
    "Odd tokens": "<!-- : a: b 9:x k-e_y:v tool : spaced é:y ключ:v a:é --> <!--> x:y --> <!---->\n<!-- nothing at all -->\n",
    "Listed": "- a\n\n      <!-- tool:list-code -->\n\n  <!-- tool:list-text -->\n> quote <!-- tool:quoted -->\n> ```\n> <!-- tool:q -->\n",
}
REFUSED_TAGS = {
    # The words of a link definition belong to no paragraph, which the port does not follow.
    "Definition": "[a]: b\n\n`c` <!-- tool:after -->\n",
    # An object with both fields gets a third from `response_marks`.
    "Marked": "<!-- ref:shelf-7 fingerprint:grain -->\n",
}
FILTERS = (
    {}, {"tag": "tool"}, {"tag": "TOOL:Saw"}, {"tag": "conv:x:y"}, {"key": "Shop"}, {"key": "shop", "value": "QUAYSIDE"},
    {"value": "saw"}, {"tag": "conv:x", "key": "tool"}, {"tag": "bench:north", "value": "south"}, {"tag": "", "key": "", "value": ""},
    {"tag": ":x"}, {"tag": "tool:", "value": "plane"}, {"tag": "bench", "key": "tool", "value": "saw"}, {"key": "no-such-key"},
    {"tag": "é"},
)


def test_the_engine_reports_the_tags_of_a_page_exactly_as_python_does(side):
    async def scenario():
        async with serving():
            await side.write({f"Shelf/{title}.md": page(title, body) for title, body in (TAGGED | REFUSED_TAGS).items()})
            found = Counter()
            for title in TAGGED:
                for chosen in FILTERS:
                    reply = await side.same({"mode": "provenance", "path": side.path(f"Shelf/{title}.md"), **chosen})
                    found[title] += len(reply["findings"])
            assert found["Plain slip"] == 0 and all(found[title] for title in TAGGED if title != "Plain slip"), found
            for title in REFUSED_TAGS:
                await side.refused({"mode": "provenance", "path": side.path(f"Shelf/{title}.md")}, "page_unported")
            for path in ("Shelf/No such slip.md", "Shelf/Saw choice", "_Schema/SKILL.md"):
                await side.refused({"mode": "provenance", "path": side.path(path)}, "name_unresolved")
            for path in ("Saw choice", "Elsewhere/Saw choice.md", "../Saw choice.md"):
                await side.refused({"mode": "provenance", "path": path}, "name_unresolved")

    asyncio.run(scenario())
    assert side.told["served"] == len(TAGGED) * len(FILTERS)


def test_the_engine_reports_the_tags_of_the_whole_vault_exactly_as_python_does(side):
    layer = ownership.layer_folders()[0]

    async def scenario():
        async with serving():
            pages = {f"Shelf/{title}.md": page(title, body) for title, body in TAGGED.items()}
            pages |= {"Shelf/deep/er/Zinc.md": page("Zinc", "<!-- metal:zinc -->"), "Bare.md": "no header <!-- metal:tin -->\n",
                      "_archive/Old.md": page("Old", "<!-- metal:lead -->"), "_trash/Gone.md": page("Gone", "<!-- metal:rust -->"),
                      "Shelf/_archive/Older.md": page("Older", "<!-- metal:slag -->"),
                      "Sources/Notes/Kept.md": page("Kept", "<!-- metal:iron -->", type="source")}
            await side.write(pages)
            for chosen in FILTERS:
                await side.same({"mode": "provenance", **chosen})
            reply = await side.same({"mode": "provenance", "key": "metal"})
            assert [finding["tags"]["metal"] for finding in reply["findings"]] == ["tin", "zinc", "iron"]
            assert (await side.same({"mode": "provenance"}))["summary"]["tool"] > 3

            managed = side.root / side.managed
            # What lies on the disk beside the store's pages: files of a layer and of hidden folders are read there.
            (managed / "Shelf/.hidden").mkdir()
            strays = {
                f"{Path(layer).name}/Loose.md": "a\n\n<!-- metal:brass -->\n", "Shelf/.hidden/Dot.md": "<!-- metal:nickel -->\n",
                "Shelf/.dot.md": "<!-- metal:cobalt -->\n", "Shelf/Zinc.sync-conflict-1.md": "<!-- metal:copy -->\n",
                "Shelf/notes.txt": "<!-- metal:text -->\n", ".obsidian/Plug.md": "<!-- metal:plug -->\n",
                "_Imports/Staged.md": "<!-- metal:staged -->\n", "Shelf/.bytes.md": b"\xff <!-- metal:bytes -->",
                "Shelf/.md": "<!-- metal:nameless -->\n",
            }
            for rel, text in strays.items():
                (managed / rel).parent.mkdir(parents=True, exist_ok=True)
                (managed / rel).write_bytes(text if isinstance(text, bytes) else text.encode())
            os.link(managed / "Shelf/.dot.md", managed / "Shelf/.linked.md")
            (managed / "Shelf/.symbolic.md").symlink_to(managed / "Shelf/.hidden/Dot.md")
            reply = await side.same({"mode": "provenance", "key": "metal"})
            metals = {finding["tags"]["metal"] for finding in reply["findings"]}
            assert {"brass", "nickel"} <= metals and not metals & {"cobalt", "copy", "text", "nameless"}, metals
            # The store decides a page whose file differs, and a page without a file is no page of the walk.
            (managed / "Shelf/deep/er/Zinc.md").write_text("<!-- metal:edited -->\n")
            (managed / "Bare.md").unlink()
            await side.same({"mode": "provenance", "key": "metal"})
            await side.same({"mode": "provenance", "path": side.path("Shelf/deep/er/Zinc.md")})

            shouted = managed / "Shelf/.LOUD.MD"
            shouted.write_text("<!-- metal:loud -->\n")
            await side.refused({"mode": "provenance"}, "name_unresolved")
            shouted.unlink()
            await side.write({"Shelf/Definition.md": page("Definition", REFUSED_TAGS["Definition"])})
            await side.refused({"mode": "provenance"}, "page_unported")

    asyncio.run(scenario())
    assert side.told["served"] == len(FILTERS) + 5


def test_a_replaced_source_gives_no_tag(side):
    async def scenario():
        async with serving():
            await side.write({"Sources/Notes/Old lathe.md": page("Old lathe", "<!-- tool:lathe -->", type="source", exomem_id=OLD_ID),
                              "Shelf/New lathe.md": page("New lathe", f"For {OLD_ID}. <!-- tool:new-lathe -->")})
            asked = {"mode": "provenance", "key": "tool"}
            assert (await side.same(asked))["summary"] == {"tool": 2}
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{OLD_ID}.json").write_text("{}")
            assert (await side.same(asked))["summary"] == {"tool": 1}
            await side.refused({"mode": "provenance", "path": side.path("Sources/Notes/Old lathe.md")}, "replaced")
            await side.same({"mode": "provenance", "path": side.path("Shelf/New lathe.md")})

    asyncio.run(scenario())
    assert side.told["served"] == 3


PIECES = ("<!-- wood:elm -->",) * 5 + ("`", "``", "```", "~~~", "<!-- wood:oak -->", "<!-- wood:ash", "-->", "<!--", "<!-- Tool:saw tool:plane -->", "\\", "\t", "    ",
          "  ", " ", "- ", "* ", "1. ", "2) ", "> ", ">", "#", "# h", "---", "===", "***", "text", "[a](b)", "[x]", "[a]: b", "<div>",
          "</div>", "<b>", '<i a="1">', "<pre>", "</pre>", "<script>", "<?", "?>", "<!X", "é", "\u00a0", "`x`", "``a`b``",
          "<!-- exomem-origin z:y", "<!-- exomem-origin q:r -->", "|", "(", ")", "<http://a.b>", "*b*", "10. ", "+ ", "a: b")


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_generated_pages_give_the_same_tags(side):
    rng = random.Random(16)

    def line() -> str:
        return rng.choice(("", "", "", "  ", "    ", "\t", "> ", "- ", "1. ")) + "".join(rng.choices(PIECES, k=rng.choice((0, 1, 1, 2, 3, 5))))

    async def scenario():
        async with serving():
            pages = {f"Shelf/Slip {at}.md": page(f"Slip {at}", "\n".join(line() for _ in range(rng.randint(1, 9)))) for at in range(300)}
            await side.write(pages)
            found = 0
            for rel in pages:
                reply = await side.same({"mode": "provenance", "path": side.path(rel)}, refusals=("page_unported",))
                found += len(reply["findings"]) if reply else 0
            assert found > 100, "the generated pages have tags to compare"

    asyncio.run(scenario())
    assert side.told["served"] > 200, side.told


# --- Evolution -------------------------------------------------------------------------------


def chain(name: str, count: int, body=lambda at: f"# Version {at}\n\nThe bench is {at} hands high.\n", link=None, **front) -> dict[str, str]:
    """`count` versions of a page, each linked to the next and to the one before it."""
    link = link or (lambda at: f"[[Shelf/{name} {at}]]")
    pages = {}
    for at in range(1, count + 1):
        # The dates run against the links, which alone give the order.
        fields = {"updated": f"2026-03-{(count - at) % 28 + 1:02d}", "status": "superseded" if at < count else "active", **front}
        if at < count:
            fields["superseded_by"] = [link(at + 1)]
        if at > 1:
            fields["supersedes"] = [link(at - 1)]
        pages[f"Shelf/{name} {at}.md"] = page(f"{name} {at}", body(at), **fields)
    return pages


CLAIMED = """

- The oak top   holds
* and the vice stays

second paragraph

## Decision:

Use oak.
+ With a wax finish that goes on and on and on, layer over layer, coat over coat, until the whole of the top has a shine that no visitor of the workshop can fail to see from the door, whatever the light is there.

not this
```
## Why
hidden
```
### WHY

1. Oak is heavy
2. Ash is not
3. Pine bends
4. Elm warps
#Odd
## Odds and ends
"""


def test_the_engine_gives_the_versions_of_a_page_exactly_as_python_does(side):
    async def scenario():
        async with serving():
            pages = {"Shelf/Alone.md": page("Alone", "Nothing replaced it.")}
            pages |= chain("Bench", 2, lambda at: f"# Bench\n{CLAIMED}")
            pages |= chain("Lamp", 30, link=lambda at: f"[[Lamp {at}|the lamp]]")
            pages |= chain("Path", 4, link=lambda at: f"[[{side.path(f'Shelf/Path {at}.md')}#Top]]")
            pages |= chain("Plain", 3, link=lambda at: f"Shelf/Plain {at}")
            # The second version names one that is not there, so each half is a chain of its own.
            pages |= {rel: text for rel, text in chain("Gap", 5).items() if rel != "Shelf/Gap 3.md"}
            ring = chain("Ring", 3)
            ring["Shelf/Ring 3.md"] = page("Ring 3", "round", superseded_by="[[Shelf/Ring 1]]", supersedes="[[Shelf/Ring 2]]")
            ring["Shelf/Ring 1.md"] = page("Ring 1", "round", superseded_by="[[Shelf/Ring 2]]", supersedes=["[[Shelf/Ring 3]]"])
            pages |= ring
            pages |= {
                "Shelf/Self.md": page("Self", "x", superseded_by=["[[Self]]"]),
                "Shelf/Lost.md": page("Lost", "x", superseded_by=["[[No such page]]", "[[Alone]]"]),
                "Shelf/Leaves.md": page("Leaves", "x", superseded_by=["[[../Alone]]"]),
                "Shelf/Empty.md": page("Empty", "x", superseded_by=["[[#Top]]"], supersedes=[""]),
                # One way only: the page that is named says nothing of it, and the first link counts.
                "Shelf/One way.md": page("One way", "", type="note", updated="", superseded_by=["[[Alone]]", "[[Bench 1]]"]),
                "Shelf/Back.md": page("Back", "Kept.", status="draft", supersedes="[[Alone]]", captured="2026-01-01"),
                "Sources/Notes/Raw 1.md": page("Raw 1", "a\n\n<!-- exomem-origin x -->\n\nb", type="source", superseded_by="[[Raw 2]]"),
                "Shelf/Raw 2.md": page("Raw 2", "a <!-- exomem-origin x --> c\n\nb", supersedes="[[Raw 1]]"),
            }
            log = "\n".join((
                "# Log\n", "## [2026-05-04] edit | Shelf/Bench 2\n\nIt has superseded the pine one.\n",
                "## [2026-05-03] replace | Shelf/Bench 2\n\n- why: oak is heavier\n- kept: the vice\n",
                "## [2026-05-02] replace | Shelf/Bench 2\n\nan older reason\n",
                "## [2026-05-01T08:30:00Z] edit | Shelf/Path 2\n\nThis SUPERSEDES the first path.\n",
                "## [2026-04-30] edit | Shelf/Path 3\n\nA word was wrong.\n",
                "## [2026-04-29] replace | Shelf/Path 4  \n",
            ))
            await side.write({**pages, "log.md": log})

            told = {}
            for rel in pages:
                reply = await side.same({"mode": "evolution", "path": side.path(rel)})
                told[Path(rel).stem] = reply["timelines"][0] if reply["timelines"] else None
                assert bool(reply["truncation"]) == rel.startswith("Shelf/Lamp")
            return told

    told = asyncio.run(scenario())
    alone = {name for name, timeline in told.items() if timeline is None}
    assert alone == {"Alone", "Self", "Lost", "Leaves", "Empty"}
    bench = told["Bench 1"]
    assert bench["versions"][0]["transition"] == {"reason": "- why: oak is heavier\n- kept: the vice", "date": "2026-05-03"}
    assert [section[:10] for section in bench["versions"][0]["claims"]["sections"]] == ["Decision::", "WHY: 1. Oa"]
    reasons = [(version["transition"] or {}).get("date") for version in told["Path 3"]["versions"]]
    assert reasons == ["2026-05-01T08:30:00Z", None, "2026-04-29", None]
    middle = told["Lamp 14"]
    assert middle["span"]["n_versions"] == 30 and len(middle["versions"]) == 25 and middle["versions"][-1]["title"] == "Lamp 30"
    assert [len(told[f"Gap {at}"]["versions"]) for at in (1, 2, 4, 5)] == [2, 2, 2, 2]
    assert side.told == {"served": len(told)}


def test_every_page_that_a_history_speaks_of_has_a_record(side):
    """The door decides a page by its record. Without one it would not see the page that the caller asked for, or a
    successor of which the reply gives the reason alone."""
    async def scenario():
        async with serving():
            await side.write({
                "Shelf/Alone.md": page("Alone", "Nothing replaced it."),
                # The new stool names the old one, and the old one names the tall stool. So the history of the new stool ends
                # with the old one, and says why the tall one replaced it.
                "Shelf/Old stool.md": page("Old stool", "Three legs.", superseded_by="[[Shelf/Tall stool]]"),
                "Shelf/New stool.md": page("New stool", "Four legs.", supersedes="[[Shelf/Old stool]]"),
                "Shelf/Tall stool.md": page("Tall stool", "Long legs."),
                "log.md": "# Log\n\n## [2026-05-03] replace | Shelf/Tall stool\n\nthe bench became higher\n",
            })
            told = {}
            for name in ("Alone", "New stool"):
                reply = await side.same({"mode": "evolution", "path": side.path(f"Shelf/{name}.md")})
                told[name] = reply["timelines"], side.recorded
            return told

    told = asyncio.run(scenario())
    assert told["Alone"] == ([], {side.path("Shelf/Alone.md")})
    [timeline], recorded = told["New stool"]
    assert [(version["title"], version["transition"]) for version in timeline["versions"]] == [
        ("Old stool", {"reason": "the bench became higher", "date": "2026-05-03"})]
    assert recorded == {side.path(rel) for rel in ("Shelf/New stool.md", "Shelf/Old stool.md", "Shelf/Tall stool.md", "log.md")}


def test_a_successor_whose_name_a_file_outside_of_the_store_shares_is_left_to_python(side):
    """Python takes a link by such a name for ambiguous and tells no history. Without the file the link names the page."""
    async def scenario():
        async with serving():
            await side.write({"Shelf/Old lamp.md": page("Old lamp", "Oil.", superseded_by="[[Season lamp]]"),
                              "Shelf/Season lamp.md": page("The lamp of the season", "Gas.")})
            asked = {"mode": "evolution", "path": side.path("Shelf/Old lamp.md")}
            assert (await side.same(asked))["timelines"]
            own = side.root / side.path("Planning/Season lamp.md")
            own.parent.mkdir(parents=True, exist_ok=True)
            own.write_text(page("Another lamp", "Of my own."), encoding="utf-8")
            await side.refused(asked, "name_unresolved")

    asyncio.run(scenario())


def test_the_state_carries_how_many_versions_a_timeline_shows(side, monkeypatch):
    async def scenario():
        async with serving():
            pages = chain("Lamp", 5)
            await side.write(pages)
            for most, shown in (("2", 2), ("0", 5), ("-1", 5), ("five", 5), (" 3 ", 3)):
                monkeypatch.setenv("EVERMATTER_EVOLUTION_MAX_VERSIONS", most)
                monkeypatch.setenv("EVERMATTER_EVOLUTION_MAX_CHAINS", "1")
                reply = await side.same({"mode": "evolution", "path": side.path("Shelf/Lamp 2.md")})
                assert len(reply["timelines"][0]["versions"]) == shown

    asyncio.run(scenario())
    assert side.told == {"served": 5}


def test_a_chain_does_not_cross_a_replaced_source(side):
    async def scenario():
        async with serving():
            await side.write({
                "Sources/Notes/Old lathe.md": page("Old lathe", "x", type="source", exomem_id=OLD_ID, superseded_by="[[Shelf/New lathe]]"),
                "Shelf/New lathe.md": page("New lathe", f"For {OLD_ID}.", supersedes="[[Sources/Notes/Old lathe]]"),
            })
            asked = {"mode": "evolution", "path": side.path("Shelf/New lathe.md")}
            assert (await side.same(asked))["timelines"]
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{OLD_ID}.json").write_text("{}")
            assert not (await side.same(asked))["timelines"]
            await side.refused({"mode": "evolution", "path": side.path("Sources/Notes/Old lathe.md")}, "replaced")

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_a_chain_with_an_excluded_page_stays_with_python(side):
    """Catches an engine that shows a page of a chain which the access rules exclude, by path or by topic."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            pages = chain("Vice", 3, lambda at: f"# Vice {at}\n\nThe workshop vice in its form {at}.\n")
            pages["Shelf/Drafts/Quillwort.md"] = pages.pop("Shelf/Vice 1.md").replace("Vice 1", "Quillwort")
            pages["Shelf/Vice 2.md"] = pages["Shelf/Vice 2.md"].replace("[[Shelf/Vice 1]]", "[[Shelf/Drafts/Quillwort]]")
            await side.write(pages)
            rules = access.access_config_path(side.root)
            forms = {"mode": "evolution", "query": "workshop vice"}, {"mode": "evolution", "path": side.path("Shelf/Vice 3.md")}
            for asked in forms:
                assert "Quillwort" in json.dumps(await side.same(asked))
                rules.write_text("excluded:\n  - Shelf/Drafts\n")
                await side.refused(asked, "governance")
                rules.unlink()

    asyncio.run(scenario())
    assert side.told == {"served": 2, "governance": 2}


CLAIM_PIECES = ("# ", "## ", "### ", "####### ", "#", "Decision", "why", "Summary", "TL;DR", ":", "```", "~~~", "- ", "* ", "+ ", "text", "a  b", "\t",
                "\u00a0", "\u2028", "\x0b", "\x1f", "\x85", "é", "İ", "word " * 30, "x" * 90, "<!-- exomem-origin q:r -->", "`", "> ", "1. ")


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_generated_pages_make_the_same_claims(side):
    rng = random.Random(61)
    headings = sorted(context_pack.RECOGNIZED_SECTIONS)

    # Beside a mark of an origin the engine refuses a control character, so most pages have one or the other.
    marked = [piece for piece in CLAIM_PIECES if piece.isprintable() or piece == "\u00a0"]
    plain = [piece for piece in CLAIM_PIECES if "origin" not in piece]

    def line(pieces: list[str]) -> str:
        if rng.random() < 0.2:
            return f"{'#' * rng.choice((1, 2, 2, 2, 3, 6, 7))} {rng.choice(headings).title()}{rng.choice(('', ':', ' : ', '::'))}"
        return "".join(rng.choices(pieces, k=rng.choice((0, 0, 1, 1, 2, 4))))

    async def scenario():
        async with serving():
            pages = {}
            for at in range(0, 300, 2):
                pieces = rng.choice((marked, plain, plain, CLAIM_PIECES))
                pages |= chain(f"Slip {at}", 2, lambda _at, pieces=pieces: "\n".join(line(pieces) for _ in range(rng.randint(1, 40))))
            await side.write(pages)
            claims = Counter()
            for rel in list(pages)[::2]:
                reply = await side.same({"mode": "evolution", "path": side.path(rel)}, refusals=("page_unported",))
                for version in reply["timelines"][0]["versions"] if reply else ():
                    claims.update(name for name in ("lede", "sections", "outline") if version["claims"][name])
            assert min(claims.values()) > 100 and len(claims) == 3, (claims, side.told)

    asyncio.run(scenario())
    assert side.told["served"] > 100, side.told


def test_the_engine_gives_the_chains_of_a_topic_exactly_as_python_does(side):
    def told(noun: str):
        return lambda at: f"# {noun} {at}\n\nThe workshop {noun.lower()} in its form {at}.\n"

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            pages = chain("Bench", 3, told("Bench")) | chain("Lamp", 28, told("Lamp")) | chain("Vice", 2, told("Vice"))
            pages |= {"Shelf/Broom.md": page("Broom", "The workshop broom was never replaced."),
                      "Sources/Notes/Seen.md": page("Seen", "The workshop as a visitor saw it.", type="source")}
            await side.write(pages)
            found = {}
            for query in ("workshop", "workshop bench", "vice", "broom", "no such thing at all", "lamp form 7"):
                for limit in (None, 1, 2, 0, -3, 7, 40):
                    reply = await side.same({"mode": "evolution", "query": query, "limit": limit})
                    found[query, limit] = len(reply["timelines"]), len(reply["truncation"])
            return found

    found = asyncio.run(scenario())
    # Several hits lie on one chain, which is told once, and the limit counts chains.
    assert found["workshop", 0][0] == 3 and found["workshop", 1][0] == 1 and found["workshop", 1][1] >= 1, found
    assert found["broom", None] == (0, 0) and found["vice", None][0] == 1, found
    assert side.told == {"served": len(found)}


def test_a_topic_looks_for_no_values_of_a_dataset(side):
    """`search_memory` ranks the values of small datasets too. The search of a review never does, so a dataset that no
    search has read yet keeps no topic from the engine."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            data = b"tool,shelf\nworkshop bench,2\n"
            table = side.path("Sources/Data/tools.csv")
            await side.write(chain("Bench", 3, lambda at: f"# Bench {at}\n\nThe workshop bench in its form {at}.\n") | {
                "Sources/Data/tools.csv.md": page(
                    "Tools", "# Tools\n\nThe tools by shelf.\n", type="dataset", data_file=table,
                    binary_sha256=hashlib.sha256(data).hexdigest(), binary_size=len(data), inspection_status="ready")})
            (side.root / table).write_bytes(data)
            values = dataset_values.store_path(side.root)
            assert not values.exists(), "control: a search has read the datasets"
            for query in ("workshop bench", "bench form 2"):
                assert (await side.same({"mode": "evolution", "query": query}))["timelines"], query
            assert not values.exists(), "control: Python's own review has read the datasets"

    asyncio.run(scenario())
    assert side.told == {"served": 2}


def test_the_engine_gives_the_chains_of_a_topic_in_a_vault_with_a_collection_too(side):
    """There the release gate makes `search_memory` rank a larger pool. The search of a review never does."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write(chain("Lamp", 28, lambda at: f"# Lamp {at}\n\nThe workshop lamp in its form {at}.\n")
                             | chain("Bench", 3, lambda at: f"# Bench {at}\n\nThe workshop bench in its form {at}.\n"))
            manifest = side.path("Records/Cargo/_collection.md")
            made = await client.call_tool("manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": manifest, "manifest_text": CARGO, "why": "Invented sightings.", "scaffold": True}})
            assert "error" not in made.structured_content, made
            await settled(side.root, [])
            assert (await asyncio.to_thread(side.frame))["state"]["search"]["release_gate"], "the gate does not act"
            return {(query, limit): len((await side.same({"mode": "evolution", "query": query, "limit": limit}))["timelines"])
                    for query in ("workshop", "workshop bench", "lamp form 7") for limit in (None, 1, 0)}

    found = asyncio.run(scenario())
    assert found["workshop", 0] == 2 and found["workshop", 1] == 1, found
    assert side.told == {"served": len(found)}


def test_a_topic_is_searched_no_deeper_where_the_release_gate_acts(side, monkeypatch):
    """Catches an engine that ranks the larger pool of `search_memory` for a review. The drawknife ranks behind the first
    25 pages by its words and before all of them by its status, so the larger pool alone finds it."""
    # Each lane is read as deep as the pool, so a few pages show the difference.
    monkeypatch.setattr(ranking_config, "_ACTIVE_RANKING_LOADED", True)
    monkeypatch.setattr(ranking_config, "_ACTIVE_RANKING", dataclasses.replace(
        ranking_config.DEFAULT_RANKING, candidate_multiplier=1, candidate_floor=1))
    # No page holds the words as they are asked, so their stems alone find one.
    asked = {"mode": "evolution", "query": "spokeshaves handles", "limit": 1}
    words = "The handle of a spokeshave. "

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            # The rasp comes after the 20 pages whose links a search follows too.
            pages = {f"Shelf/Offcut {at}.md": page(f"Offcut {at}", f"{words * 14}{'Oak plank. ' * at}\n", status="superseded")
                     for at in range(21)}
            pages |= chain("Rasp", 2, lambda at: f"{words * 3}Rasp {at}.\n", status="superseded")
            pages |= {f"Shelf/Shaving {at}.md": page(f"Shaving {at}", f"{words}{'Ash curl. ' * at}\n", status="superseded")
                      for at in range(10)}
            pages |= chain("Drawknife", 2, lambda at: f"{words}{'Pine shelf and beech floor. ' * 60}\n", status="active")
            await side.write(pages)
            made = await client.call_tool("manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": side.path("Records/Cargo/_collection.md"), "manifest_text": CARGO,
                "why": "Invented sightings.", "scaffold": True}})
            assert "error" not in made.structured_content, made
            await settled(side.root, [])
            assert (await asyncio.to_thread(side.frame))["state"]["search"]["release_gate"], "the gate does not act"
            reply = await side.same(asked)

            search = find.find
            def deeper(*args, limit: int, **rest):
                return search(*args, limit=egress.pool_limit(limit), **rest)[:limit]
            with monkeypatch.context() as patch:
                patch.setattr(evolution.find_module, "find", deeper)
                return reply, json.loads(await asyncio.to_thread(side.python, asked))

    shown, deeper = (
        [timeline["chain_id"].rsplit("/")[-1] for timeline in reply["timelines"]] for reply in asyncio.run(scenario()))
    assert deeper == ["Drawknife 2.md"] and shown == ["Rasp 2.md"], "the larger pool would change nothing"
    assert side.told == {"served": 1}


def test_a_topic_whose_search_can_differ_stays_with_python(side):
    """`search_memory` lifts a transcript that it quotes above the note that cites it. The search of a review does not."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            call = "[00:00] Mira: The foreman wants a second hoist.\n[00:20] Tam: The hoist costs too much.\n[00:40] Mira: Agreed."
            await side.write(chain("Hoist rule", 2, lambda at: f"The foreman hoist waits. The foreman wants a second hoist {at}.\n",
                                   sources=["[[Sources/Talks/Hoist call]]"]) | chain("Dovetail", 2) | {
                # The words of a Source that no time marks are quoted too, and they lift nothing.
                "Sources/Notes/Glue.md": page("Glue", f"# Glue\n\n{extracted('The dovetail needs glue.')}", type="source"),
                # So does a page with times that is no Source by its type.
                "Sources/Talks/Joint list.md": page("Joint list", "# Joint list\n\n" + extracted(
                    "[00:00] Mira: The dovetail holds.\n[00:20] Tam: The dovetail is slow."))})
            asked = {"mode": "evolution", "query": "foreman wants a second hoist"}
            await side.same(asked)
            assert (await side.same({"mode": "evolution", "query": "dovetail"}))["timelines"]
            found = await asyncio.to_thread(find.find, side.root, query="dovetail")
            assert {hit.path for hit in found if hit.passage} == {
                side.path("Sources/Notes/Glue.md"), side.path("Sources/Talks/Joint list.md")}
            await side.write({"Sources/Talks/Hoist call.md": page("Hoist call", f"# Hoist call\n\n{extracted(call)}", type="source")})
            await side.refused(asked, "page_unported")
            await side.same({"mode": "evolution", "query": "dovetail"})

    asyncio.run(scenario())
    assert side.told == {"served": 3, "page_unported": 1}


# --- A topic where vectors take part ---------------------------------------------------------


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_engine_gives_the_chains_that_vectors_find_exactly_as_python_does(meaning, monkeypatch):
    """The words of the encoder are those of `WORDS`, and it reads any other word as single letters."""
    side = meaning

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            told = {"Lantern": "winter survey ", "Adze": "stone wall "}
            pages = {}
            for noun, words in told.items():
                pages |= chain(noun, 3, lambda at, noun=noun, words=words: f"# {noun} {at}\n\n{words * 20}kelp {at}.\n")
            # More pages near the kelp than a lane is deep, so the vectors find no page that is far from it. The encoder
            # reads the kelp in their word, which is another one for the lane of words.
            # Their lengths, some tides and a number that it knows, below 100, keep their scores apart.
            pages |= {f"Shelf/Bed {at}.md": page(f"Bed {at % 100}", "kelpz " * (8 + at // 6) + "tide " * (at % 6) + f"{at % 100}.\n")
                      for at in range(150)}
            pages |= {f"_archive/{rel.split('/')[1]}": text for rel, text in
                      chain("Gimlet", 2, lambda at: f"# Gimlet {at}\n\nharbor census gimlet {at}.\n").items()}
            await side.write(pages)
            await embedded(side.root)
            await warmed(client, side.engine, side.root)

            async def lanes(query: str, noun: str) -> set[str]:
                """The lanes in which a review for five chains, whose search asks for 25 hits, finds a page of this chain."""
                reply = await python_search(client, {"query": query, "detail": "full", "limit": 25})
                hits = [hit for hit in reply["hits"] if f"/{noun} " in hit["path"]]
                return {name for hit in hits for name in hit["signals"] if name.endswith("_rank")}

            async def chains(query: str, limit: int | None = 5) -> list[str]:
                reply = await side.same({"mode": "evolution", "query": query, "limit": limit})
                return [timeline["chain_id"].rsplit("/")[-1].split()[0] for timeline in reply["timelines"]]

            # Words alone: the page lies beyond the last one that the vectors rank.
            assert await lanes("kelp lantern", "Lantern") == {"bm25_rank", "keyword_rank"}
            assert "Lantern" in await chains("kelp lantern")
            # A vector alone: no page holds the word.
            assert await lanes("stonewall", "Adze") == {"vector_rank"}
            assert "Adze" in await chains("stonewall")
            # Both, with each limit.
            assert {"bm25_rank", "vector_rank"} <= await lanes("stone wall", "Adze")
            for limit in (None, 1, 2, 0, 40):
                assert (await chains("stone wall", limit))[0] == "Adze"
            # No chain among the hits.
            assert await chains("kelpz tide") == []
            # Pages that recall leaves out: neither lane finds them, and no chain names them.
            assert await lanes("harbor census gimlet", "Gimlet") == set()
            assert "Gimlet" not in await chains("harbor census gimlet")
            served = side.told["served"]

            # A rule that hides the pages of a chain: Python leaves its chain out, and the engine leaves the question to Python.
            rules = access.access_config_path(side.root)
            rules.write_text("excluded:\n" + "".join(f"  - Shelf/Adze {at}.md\n" for at in (1, 2, 3)))
            asked = {"mode": "evolution", "query": "stone wall"}
            assert "Adze" not in await asyncio.to_thread(side.python, asked)
            await side.refused(asked, "governance")
            return served

    assert asyncio.run(scenario()) == 9 and side.told["governance"] == 1, side.told


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_chains_whose_pages_are_copies_stay_with_python(meaning):
    """The worker ranks two copies of one text in either order, and a review names their chains in that order."""
    side = meaning

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write(chain("Adze", 2, lambda at: f"# Adze {at}\n\nstone wall {at}.\n"))
            await embedded(side.root)
            await warmed(client, side.engine, side.root)
            asked = {"mode": "evolution", "query": "stone wall"}
            assert (await side.same(asked))["timelines"]
            copies = {}
            for shelf in ("Pine", "Beech", "Oak", "Ash"):
                copies |= {
                    f"Shelf/{shelf}/Lamp.md": page("Lamp", "lantern pilot " * 30, superseded_by=f"[[Shelf/{shelf}/New {shelf}]]"),
                    f"Shelf/{shelf}/New {shelf}.md": page(f"New {shelf}", f"The lamp of the {shelf} shelf."),
                }
            await side.write(copies)
            await embedded(side.root)
            for query in ("lantern pilot", "stone wall"):
                asked = {"mode": "evolution", "query": query}
                assert len(json.loads(await asyncio.to_thread(side.python, asked))["timelines"]) == 5
                await side.refused(asked, "vector_lane")

    asyncio.run(scenario())
    assert side.told == {"served": 1, "vector_lane": 2}


# --- What changes or hides a file while the engine reads -------------------------------------


IN_OPEN = 0x20


@contextmanager
def held_at(folder: Path, process: subprocess.Popen):
    """Stop the engine while it lists `folder`. The caller gets a function that waits until somebody opens the folder, and
    that says whether the engine had it open when it stood still. The service lists folders too."""
    libc = ctypes.CDLL(None, use_errno=True)
    watch = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    assert watch >= 0, os.strerror(ctypes.get_errno())

    def reached() -> bool:
        # A long run can give the watch a descriptor outside select()'s range.
        poll = select.poll()
        poll.register(watch, select.POLLIN)
        ready = poll.poll(60_000)
        assert ready and ready[0][1] & select.POLLIN, "the engine did not list the folder"
        process.send_signal(signal.SIGSTOP)
        until = time.monotonic() + 30
        while (state := Path(f"/proc/{process.pid}/stat").read_text().rpartition(")")[2].split()[0]) != "T":
            assert state != "Z" and time.monotonic() < until, f"the engine does not stand still but has the state {state}"
            time.sleep(0.001)
        # A socket or a file that is gone has a link that leads nowhere.
        return any(handle.exists() and handle.samefile(folder) for handle in Path(f"/proc/{process.pid}/fd").iterdir())

    try:
        assert libc.inotify_add_watch(watch, os.fsencode(folder), IN_OPEN) >= 0, os.strerror(ctypes.get_errno())
        yield reached
    finally:
        try:
            process.send_signal(signal.SIGCONT)
        finally:
            os.close(watch)


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_walk_leaves_the_review_to_python(side, engine, rule):  # noqa: F811
    """The engine is stopped where it lists the receipts of the corrections, which it does after it let the request in
    and before it reads the first page. The rule comes then."""
    async def scenario():
        async with serving():
            pages = chain("Bench", 3, lambda at: f"# Bench {at}\n\nOak <!-- wood:oak -->\n")
            await side.write(pages)
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            # A long listing leaves the time to stop the engine in it.
            for at in range(20_000):
                (receipts / f"note {at}.txt").touch()
            path = side.path("Shelf/Bench 1.md")
            rules = access.access_config_path(side.root) if rule == "access" else (
                policy.governance_root(side.root) / "rules" / "shelf.yaml")

            async def interrupted(asked: dict) -> read_engine_client.EngineReply | None:
                """The reply to a request during which the rule came, or None when the engine was past the listing."""
                # The listing is kept while the folder does not change.
                (receipts / "note 0.txt").rename(receipts / "note.txt")
                (receipts / "note.txt").rename(receipts / "note 0.txt")
                frame = await asyncio.to_thread(side.frame)
                with held_at(receipts, engine[0]) as reached:
                    asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "review", asked, **frame))
                    during = await asyncio.to_thread(reached)
                    if during:
                        rules.parent.mkdir(parents=True, exist_ok=True)
                        rules.write_text("excluded:\n  - Shelf/\n")
                served = await asking
                return served if during else None

            for asked in ({"mode": "provenance"}, {"mode": "provenance", "path": path}, {"mode": "evolution", "path": path}):
                await side.same(asked)
                for _ in range(20):
                    if served := await interrupted(asked):
                        break
                assert served and (served.status, served.reason) == ("not_served", "governance"), (asked, served)
                rules.unlink()
                if rule == "governance":
                    rules.parent.rmdir()

    asyncio.run(scenario())
    assert side.told["served"] == 3


def test_a_file_on_another_mount_stays_with_python(side, engine, runtime_dir, tmp_path):  # noqa: F811
    """A second engine runs where a folder of the vault is a real bind mount, which the test's own processes do not see."""
    enter = ["unshare", "-Urm"]
    try:
        able = subprocess.run([*enter, "true"], capture_output=True, timeout=30, check=False).returncode == 0
    except FileNotFoundError:
        able = False
    if not able:
        pytest.skip("this machine lets no test make a mount of its own (`unshare -Urm`)")

    async def scenario():
        async with serving():
            await side.write({"Shelf/Saw choice.md": page("Saw choice", TAGGED["Saw choice"])})
            hung = side.root / side.managed / "Shelf/.hung"
            hung.mkdir()
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            (elsewhere / "Loose.md").write_text("<!-- metal:brass -->\n")
            asked = {"mode": "provenance"}
            await side.same(asked)

            address = runtime_dir / "mounted.sock"
            started = [engine[0].args[0], "--socket", address, "--memory-grant-bytes", "1", "--watch-stdin"]
            process = subprocess.Popen(
                [*enter, "sh", "-ec", 'mount --bind "$1" "$2"; shift 2; exec "$@"', "sh", elsewhere, hung, *started],
                stdin=subprocess.PIPE)
            try:
                ends = time.monotonic() + 60
                while not address.exists():
                    assert process.poll() is None and time.monotonic() < ends, "the engine did not start"
                    await asyncio.sleep(0.01)
                side.engine = read_engine_client.ReadEngineClient(address, **PATIENT)
                side.engine.reopen_store(1)
                await side.refused(asked, "vault_layout")
                # A page of the store is read from the store, whatever is mounted.
                await side.same({**asked, "path": side.path("Shelf/Saw choice.md")})
            finally:
                process.stdin.close()
                process.wait(timeout=60)

    asyncio.run(scenario())
    assert side.told == {"served": 2, "vault_layout": 1}


# --- What the engine leaves to Python --------------------------------------------------------


def test_every_other_review_and_caller_stays_with_python(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Saw choice.md": page("Saw choice", TAGGED["Saw choice"])})
            path = side.path("Shelf/Saw choice.md")
            asked = {"mode": "provenance", "path": path}
            await side.same(asked)
            await side.same({**asked, "query": None, "limit": None})
            for args in ({}, {"mode": "attention"}, {"mode": "audit"}, {"mode": None}, {"mode": 7}, {"mode": "Provenance"},
                         {**asked, "limit": 3}, {**asked, "query": "saw"}, {**asked, "query": ""}, {**asked, "state": "open"},
                         {**asked, "unknown": True}, {**asked, "path": ""}, {**asked, "tag": ["tool"]}):
                await side.refused(args, "args_unported")
            who = lambda **change: lambda principal: {**principal, **change}  # noqa: E731
            await side.refused(asked, "not_owner", principal=who(is_owner=False))
            await side.refused(asked, "connector_boundary", principal=who(unrestricted=False))
            held = lambda part, **change: lambda state: {  # noqa: E731
                **state, "read": {**state["read"], part: {**state["read"][part], **change}}}
            await side.refused(asked, "governance", state=held("vault", policy_empty=False))
            await side.refused(asked, "file_mode", state=held("vault", store_mode=False))
            await side.refused(asked, "vault_layout", state=held("vault", layout="unmanaged"))
            await side.refused(asked, "bad_frame", state=lambda state: {"read": state["read"]})
            await side.refused(asked, "deadline", budget_ms=lambda _budget: 1)

            await side.write(chain("Bench", 2))
            of_page = {"mode": "evolution", "path": side.path("Shelf/Bench 1.md")}
            of_topic = {"mode": "evolution", "query": "bench"}
            await side.same({**of_page, "query": None, "limit": None})
            await side.same({**of_topic, "path": None})
            for args in ({"mode": "evolution"}, {**of_page, "query": "bench"}, {**of_page, "limit": 3}, {**of_page, "tag": "x"},
                         {**of_topic, "key": "x"}, {**of_topic, "limit": 2.5}, {**of_topic, "query": ""}, {**of_topic, "path": ""}):
                await side.refused(args, "args_unported")
            for path in ("Shelf/No bench.md", "Shelf/Bench 1"):
                await side.refused({"mode": "evolution", "path": side.path(path)}, "name_unresolved")
            for asked in (of_page, of_topic):
                await side.refused(asked, "not_owner", principal=who(is_owner=False))
                await side.refused(asked, "connector_boundary", principal=who(unrestricted=False))
                await side.refused(asked, "governance", state=held("vault", policy_empty=False))
                await side.refused(asked, "file_mode", state=held("vault", store_mode=False))
                await side.refused(asked, "vault_layout", state=held("vault", layout="unmanaged"))
                for part in ("review", "search"):
                    await side.refused(asked, "bad_frame", state=lambda state, part=part: {
                        name: held for name, held in state.items() if name != part})
                await side.refused(asked, "deadline", budget_ms=lambda _budget: 1)

    asyncio.run(scenario())
    assert side.told["served"] == 4
