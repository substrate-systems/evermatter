"""Compare the engine's audit of links, citations and lineage with Python's.

Python is the oracle: ``commands.op_audit`` on the same vault. A reply must be the same text, with the keys in Python's
order at every depth. Every case that the engine leaves to Python names the reason, and each test counts what the engine
served, so a test that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from contextlib import closing, nullcontext
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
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
from test_recall_parity import indexed  # noqa: E402
from test_review_parity import held_at, passed  # noqa: E402
from test_search_parity import serving, settled  # noqa: E402

from evermatter import (  # noqa: E402
    access,
    commands,
    context_catalogue,
    init,
    page_lineage,
    read_engine_audit_links_state,
    read_engine_audit_state,
    read_engine_client,
    request_budget,
    source_corrections,
    vault,
)
from evermatter.collection_store import connection, ownership  # noqa: E402
from evermatter.governance import policy  # noqa: E402
from evermatter.vault_store import derivation  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# `native/` has no conftest, as `test_review_parity` says.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

LAYOUTS = {"nested": "Knowledge Base/", "root": ""}
OLD_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
LINKS = ["forward_reference", "broken_wikilink"]


class Side:
    """One vault with the engine open on it, and the two answers to an audit."""

    def __init__(self, root: Path, engine_client, managed: str) -> None:
        self.root, self.engine, self.managed = root, engine_client, managed
        self.told: Counter = Counter()

    def path(self, below: str) -> str:
        return self.managed + below

    async def save(self, pages: dict[str, str | bytes]) -> None:
        """Write the exact bytes of these pages in one commit."""
        def commit() -> None:
            writes = [vault.PlannedWrite(path=self.root / self.path(rel), content=text) for rel, text in pages.items()]
            vault.batch_atomic_write(writes, vault_root=self.root)
        await asyncio.to_thread(store_media.on_store_thread, self.root, commit)

    async def write(self, pages: dict[str, str | bytes]) -> None:
        """The same, and wait for their rows and files."""
        await self.save(pages)
        await settled(self.root, [self.path(rel) for rel in pages])

    def beside(self, files: dict[str, str | bytes]) -> None:
        """Put files on the disk, by their path from the root of the vault, which the store does not hold."""
        for rel, text in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())

    def python(self, args: dict, budget: bool = False) -> str:
        with request_budget.window(120) if budget else nullcontext():
            return json.dumps(commands.op_audit(self.root, **args), ensure_ascii=False)

    def frame(self, budget: bool = False) -> dict:
        frame = owner_frame(self.root)
        with request_budget.window(120) if budget else nullcontext():
            frame["state"]["audit"] = read_engine_audit_state.audit_frame_state(self.root, read_engine_audit_links_state.CATEGORIES)
        catalogue = context_catalogue.sidecar_path(self.root)
        if catalogue.exists():
            frame["store"]["files"][catalogue.name] = read_engine_client.file_identity(catalogue)
        return frame

    def ask(self, args: dict, budget: bool = False, **frame) -> read_engine_client.EngineReply:
        request = self.frame(budget)
        for name, change in frame.items():
            request[name] = change(request[name])
        return self.engine.request("audit", args, **request)

    async def refused(self, args: dict, reason: str, **frame) -> None:
        served = await asyncio.to_thread(self.ask, args, **frame)
        # A frame that cannot be read is an error of the worker, not a shape that Python answers.
        status = "error" if reason == "bad_frame" else "not_served"
        assert (served.status, served.reason) == (status, reason), (args, served)
        self.told[reason] += 1

    async def same(self, args: dict, refusals: tuple[str, ...] = (), budget: bool = False) -> dict | None:
        """Python's reply, which the engine gives too, or None where it refuses by one of ``refusals``."""
        for attempt in range(3):
            oracle = await asyncio.to_thread(self.python, args, budget)
            served = await asyncio.to_thread(self.ask, args, budget)
            # Work of the service between the two calls can change the vault.
            if served.status == "served" and json.dumps(served.reply, ensure_ascii=False) == oracle:
                self.told["served"] += 1
                self.records = {record["path"]: record["revision"] for record in served.records}
                assert not passed({"mode": "audit", **args}, served), (args, oracle[:2000])
                return json.loads(oracle)
            if served.status != "served" and served.reason in refusals:
                self.told[served.reason] += 1
                return None
            await asyncio.sleep(0.3 * (attempt + 1))
        assert served.status == "served", (args, served.reason, oracle[:3000])
        assert json.dumps(served.reply, ensure_ascii=False, indent=1) == json.dumps(json.loads(oracle), ensure_ascii=False, indent=1), args
        raise AssertionError(args)

    def change(self, *statements: str) -> None:
        """Set rows of the store that only an edit outside the service leaves."""
        with closing(sqlite3.connect(connection.store_path(self.root))) as store, store:
            for statement in statements:
                store.execute(statement)

    async def both(self, *categories: str) -> dict:
        """The full reply for these categories, compared in each detail, with and without a budget."""
        asked = {"categories": list(categories)}
        await self.same(asked)
        await self.same({**asked, "detail": "actionable", "legacy_sample_limit": 0}, budget=True)
        await self.same({**asked, "detail": "full"}, budget=True)
        return await self.same({**asked, "detail": "full"})


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, LAYOUTS[request.param])


def page(title: str | None, body: str, **front) -> str:
    fields = {"type": "insight", **({"title": title} if title else {}), "updated": "2026-02-03", **front}
    header = "".join(f"{name}: {json.dumps(value, ensure_ascii=False)}\n" for name, value in fields.items())
    return f"---\n{header}---\n\n{body}"


def faults(reply: dict, below: str) -> list[tuple[str, str]]:
    """The category and the target of each link that the reply reports on one page, in their order."""
    return [(finding["category"], finding["detail"].split("[[", 1)[1].split("]]", 1)[0])
            for finding in reply["findings"] if finding["path"].endswith(below)]


# --- Links -----------------------------------------------------------------------------------

#: Pages that a link can mean, by path, file name, title, alias or prior path.
SHELF = {
    "Shelf/Oak plane.md": page("Smoothing plane", "A plane."),
    "Shelf/deep/Rasp.md": page("Wood rasp", "A rasp."),
    "Shelf/2026-01-02-tide-table.md": page("Tide table", "High water."),
    "Shelf/Zinc.md": page("Metal", "One."), "Bench/Zinc.md": page("Metal", "Two."),
    "Shelf/Aliased.md": page("Named otherwise", "It has an alias.", aliases=["Quay lamp"]),
    "Shelf/Slashed.md": page("Garden / greenhouse plan", "Glass."),
    "Shelf/v1.2 notes.md": page("Release notes", "Text."),
    "Shelf/Été.md": page("Écluse", "Composed."),
    "Shelf/Twice.md.md": page("Twice", "Two endings."),
    "Shelf/Clash.md": page("Clash", "It has a namesake."),
    "Shelf/Number.md": "---\ntype: insight\ntitle: 1984\n---\n\nA title that is a number.\n",
    "Sources/Notes/Kept slip.md": page("Kept slip", "See [[No such quay]] and [[Zinc]].", type="source"),
}
#: Each link with what an audit says of it: nothing, a forward reference or a broken link.
LINKED = {
    "Oak plane": None, "Shelf/Oak plane": None, "Shelf/Oak plane.md": "f", "Oak plane.md": None, "/Shelf/Oak plane": None,
    "deep/Rasp": "f", "Rasp": None, "Wood rasp": None, "wood  rasp": "f", "WOOD RASP": None, "rasp": "f", " Rasp ": None,
    "Tide table": None, "2026-01-02-tide-table": None, "Zinc": "b", "Shelf/Zinc": None, "Metal": "b", "Quay lamp": "f",
    "Garden / greenhouse plan": None, "Garden / glass plan": "f", "v1.2 notes": None, "v1.3 notes": "b", "Été": None,
    "É\u0301cluse": "f", "E\u0301cluse": None, "E\u0301te\u0301": "f", "été": "f", "Twice.md": None, "Twice": None, "Twice.md.md": None,
    "1984": "f", "Number": None, "Oak plane#Part": None, "Oak plane#^block": None, "#Only an anchor": None, "No page#Part": "f",
    "Shelf/": None, "Shelf/No page": "f", "Loose leaf": None, "Notes outside/Loose leaf": None, "drawing.png": None,
    "Drawings/drawing.png": None, "Drawings/drawing.pdf": "b", "Drawings/drawing": "b", "Drawings/other": "f", "Drawings": "f",
    "../Drawings/drawing.png": "b", "Drawings/sub.dir": "b", "a: b.png": "b", "a: b": "f", "No page.MD": "f", "^block": "f",
    "_Schema/SKILL": "f", "Kept slip": None, "Loud": None, "Loud.MD": "f", "Drawings/": None, "No such é": "f",
}
#: In a vault without a managed folder, a file that the store does not hold is no page.
UNHELD = {"Loose leaf": "f", "Notes outside/Loose leaf": "f", "Loud": "f"}
#: What stands around a link decides whether it is one.
AROUND = """![[Embedded nowhere]] and ![[Oak plane]] and [[Nowhere|a label]] and [[Oak plane|a label]].

`[[In code]]` and ``[[In long code]]`` and [[:space:]] and `[[:space:]]`.

```sh
[[ -f plan ]] && [[In a fence]]
```

    [[Indented]]

[[Broken
over lines]] and [[]] and [[ ]] and [[|label]] and [[One]][[Two]] and [[Open and [[Nested]] here.

~~~
[[In an open fence]]
"""


def test_the_engine_reports_the_links_exactly_as_python_does(side):
    async def scenario():
        async with serving():
            side.beside({
                "Notes outside/Loose leaf.md": "No header.\n", side.path("Drawings/drawing.png"): b"\x89PNG",
                side.path("Drawings/sub.dir/kept.txt"): "text", "Notes outside/Loud.MD": page("Loud one", "It ends in capitals."),
                side.path("Shelf/.hidden/Dot.md"): page("Dotted", "[[Nowhere at all]] [[Oak plane]]"),
            })
            listed = "\n".join(f"- [[{target}]]" for target in LINKED)
            await side.write(SHELF | {"Shelf/Links.md": page("Links", listed), "Shelf/Around.md": page("Around", AROUND),
                                      "Bare.md": "No header, no line end: [[Bare nowhere]]", "Empty.md": "",
                                      "Shelf/Header only.md": "---\ntype: insight\n---", "Shelf/Comment only.md": "---\n# none\n---\n[[Bare nowhere]]\n"})
            reply = await side.both(*LINKS)
            expected = [({"f": "forward_reference", "b": "broken_wikilink"}[fault], target.strip())
                        for target, fault in (LINKED if side.managed else LINKED | UNHELD).items() if fault]
            assert faults(reply, "Shelf/Links.md") == expected
            assert faults(reply, "Shelf/Around.md") == [("forward_reference", target) for target in (
                "Embedded nowhere", "Nowhere", ":space:", "Indented", "One", "Two", "Open and [[Nested")]
            assert faults(reply, "Dot.md") == [("forward_reference", "Nowhere at all")]
            assert faults(reply, "Bare.md") == [("forward_reference", "Bare nowhere")]
            kept = [finding for finding in reply["findings"] if finding["path"].endswith("Kept slip.md")]
            assert [(finding["severity"], finding["meta"]["immutable"]) for finding in kept] == [("info", True)] * 2
            # The two pages that make a name unclear decide the finding, and each page of a finding has its revision.
            assert {side.path("Shelf/Zinc.md"), side.path("Bench/Zinc.md"), side.path("Shelf/Links.md")} <= set(side.records)
            assert all(side.records[side.path(path)] > 0 for path in ("Shelf/Zinc.md", "Shelf/Links.md"))
            assert side.records[side.path("Shelf/.hidden/Dot.md")] == 0
            for category in LINKS:
                assert set((await side.both(category))["summary"]) == {category}

    asyncio.run(scenario())
    assert side.told["served"] == 12


def test_a_vault_without_a_fault_gives_an_empty_report(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Oak plane.md": page("Smoothing plane", "See [[Oak plane]] and [[smoothing plane]].")})
            found = {finding["path"] for finding in (await side.both(*LINKS))["findings"]}
            assert not any("Oak plane" in path for path in found)

    asyncio.run(scenario())
    assert side.told["served"] == 4


def test_a_link_to_a_path_that_a_page_left_names_the_page(side):
    async def scenario():
        async with serving():
            left = lambda *paths: {page_lineage.LINEAGE_FIELD: [{"path": side.path(path)} for path in paths]}  # noqa: E731
            await side.write({
                "Bench/Lathe.md": page("Lathe", "Moved.", **left("Shelf/Old lathe.md", "Shelf/Both.md")),
                "Bench/Vice.md": page("Vice", "Moved.", **left("Shelf/Both.md", "Shelf/Lathe / vice.md")),
                "Bench/Clamp.md": page("Shelf/Both", "Its title is the path that two pages left."),
                "Shelf/Links.md": page("Links", f"[[Shelf/Old lathe]] [[{side.path('Shelf/Old lathe.md')}]] [[Shelf/Both]] [[Old lathe]] "
                                                "[[shelf/old lathe]] [[Shelf/Old lathe/]] [[Shelf/Never there]]"),
            })
            reply = await side.both(*LINKS)
            assert faults(reply, "Shelf/Links.md") == [("broken_wikilink", "Shelf/Both"), ("forward_reference", "Old lathe"),
                                                       ("forward_reference", "shelf/old lathe"), ("forward_reference", "Shelf/Never there")]
            assert {side.path("Bench/Lathe.md"), side.path("Bench/Vice.md")} <= set(side.records)

    asyncio.run(scenario())
    assert side.told["served"] == 4


def test_a_name_that_a_page_and_an_attachment_share(side):
    async def scenario():
        async with serving():
            side.beside({side.path("Drawings/Jig.png"): b"\x89PNG", side.path("Drawings/Jig.txt"): "text", side.path("Bench.svg"): "<svg/>",
                         "Rack.pdf": b"%PDF", side.path("Drawings/.draft.png"): b"\x89PNG", side.path("Drawings/archive.tar.gz"): b"1"})
            await side.write({
                "Shelf/Jig.md": page("Jig", "A page with the name of a drawing."),
                "Shelf/Links.md": page("Links", "[[Jig]] [[Jig.png]] [[Drawings/Jig]] [[Drawings/Jig.png]] [[Drawings/jig]] [[Bench]] [[Rack]] "
                                                "[[Rack.pdf]] [[Drawings/.draft]] [[Drawings/archive]] [[Drawings/archive.tar]] [[Drawings/archive.tar.gz]] "
                                                f"[[{side.path('Bench')}]] [[Drawings/Jig.PNG]] [[Drawings//Jig]] [[./Drawings/Jig.png]]"),
            })
            reply = await side.both(*LINKS)
            assert ("broken_wikilink", "Drawings/Jig") in faults(reply, "Links.md") and ("broken_wikilink", "Bench") in faults(reply, "Links.md")
            assert ("broken_wikilink", "Drawings/Jig.PNG") in faults(reply, "Links.md")
            assert not {"Jig", "Drawings/Jig.png", "Rack.pdf"} & {target for _, target in faults(reply, "Links.md")}

            linked = side.root / side.path("Drawings/Linked.png")
            linked.symlink_to(side.root / side.path("Drawings/Jig.png"))
            await side.write({"Shelf/More.md": page("More", "[[Drawings/Linked.png]]")})
            await side.refused({"categories": LINKS}, "vault_layout")
            linked.unlink()
            await side.same({"categories": LINKS})
            os.link(side.root / side.path("Drawings/Jig.txt"), linked)
            await side.refused({"categories": LINKS}, "vault_layout")

    asyncio.run(scenario())
    assert side.told["served"] == 5


#: Values for the front matter of a page, whose YAML text decides the signature of a forward reference.
VALUES = (
    "plain", "", " led", "trailed ", "two\nlines", "two\n\nlines\n", "a: b", "a #b", "#b", "- c", "-c", "?", "? x", "true", "No", "null", "~", "1", "1.5",
    "1e3", "0x1f", "010", "2026-01-02", "2026-01-02 10:00:00", "12:30", "=", "<<", "'q'", "it's", '"q"', "back\\slash", "tab\there", "é", "日本語", "\U0001f528 ham",
    "%x", "@x", "`x`", "[x]", "{x}", "a, b", "!x", "&x", "*x", "|", ">", "---", "...", "--- x", "nul\0", "bell\x07", "nbsp\u00a0x", "line\u2028sep", "\u2029", "next\u0085line",
    "\ufeffmark", "word " * 40, "x" * 200, "it's " * 40, "tab\t " * 30, "é\t" * 60, "a" * 78 + " b c  d", "'" * 90, " x" * 50, "a\n b", "a \nb",
    True, False, None, 0, -7, 1.0, 1e17, 1.5e-7, -0.5, 1e300, [], {}, [[]], [{}], ["a", ["b", "c"], {"d": 1, "a": [2, {"z": None}]}], {"b": {"a": 1}, "a": []},
    {"b": ["x", "y"], "a": {"long key " * 20: ["v"], "": "empty key"}}, [["n", ["m"]], []], {"yes": 1, "1": 2, "é": 3, "k: v": 4, "t\nk": 5, "null": None},
    {"x" * 122: 1, "x" * 123: 2}, [["word " * 30]], {"deep": {"deeper": {"deepest": ["word " * 30, "it's: " * 20]}}},
)
#: Front matter as a person writes it.
WRITTEN = (
    "when: 2026-01-02\nat: 2026-01-02 10:30:00\nzoned: 2026-01-02T10:30:00+02:00\nutc: 2026-01-02T10:30:00Z\nparts: 2026-01-02 10:30:00.250\n",
    "tags: [oak, 'ash wood', \"elm\", 1, 2.50, yes]\nmap: {b: 1, a: x}\n", "tags:\n- oak\n- b: 1\n  a: 2\n-   - x\n    - y\n",
    "text: |\n  two\n  lines\nfold: >-\n  one\n  line\nlast: 1\n", "n: .inf\nm: -.inf\nk: .nan\nj: 1_000\ni: 0b11\nh: 1:30\n", "none:\nother: ~\n",
    "zinc: 1\noak: 2\nAsh: 3\nelm: 4\n",
)


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_a_signature_is_the_hash_of_the_text_that_python_writes(side):
    rng = random.Random(24)

    async def scenario():
        async with serving():
            pages = {f"Shelf/Value {at}.md": page("Écluse n°1", f"[[Nowhere {at}]]\n", zz=value, aa=[value], mid={"k": value})
                     for at, value in enumerate(VALUES)}
            pages |= {f"Shelf/Written {at}.md": f"---\n{front}---\n[[Nowhere]]\n" for at, front in enumerate(WRITTEN)}
            texts = [value for value in VALUES if isinstance(value, str)]
            for at in range(300):
                made = rng.choice(("", " ")).join(rng.choices(texts, k=rng.randint(1, 5)))[:400]
                pages[f"Shelf/Made {at}.md"] = page("Made", "[[Nowhere]]\n", text=made, **{f"k{at}": {made[:140]: [made]}})
            await side.write({rel: escaped(text) for rel, text in pages.items()})
            reply = await side.same({"categories": ["forward_reference"], "detail": "full"})
            assert len({finding["path"] for finding in reply["findings"] if "/Shelf/" in finding["path"]}) == len(pages)
            assert len({finding["meta"]["signal_version"] for finding in reply["findings"]}) > 380

    asyncio.run(scenario())
    assert side.told["served"] == 1


def escaped(text: str) -> str:
    """The page with each character of its header that YAML reads in its own way behind an escape."""
    odd = lambda letter: letter if " " <= letter <= "~" or letter == "\n" else f"\\U{ord(letter):08X}"  # noqa: E731
    return "".join(map(odd, text))


# --- The files of the vault --------------------------------------------------------------------


def test_what_lies_beside_the_store_and_what_no_page_can_be(side):
    layer = ownership.layer_folders()[0]

    async def scenario():
        async with serving():
            await side.write({"Shelf/Oak.md": page("Oak", "[[Nowhere]]"), "Shelf/\u00c9cluse.md": page("Lock", "[[E\u0301cluse]] [[\u00c9cluse]]"),
                              "_archive/Old.md": page("Old", "[[Gone from here]]")})
            found = {finding["path"] for finding in (await side.both(*LINKS))["findings"]}
            assert side.path("Shelf/Oak.md") in found and side.path("Shelf/\u00c9cluse.md") in found
            assert side.path("_archive/Old.md") not in found
            side.beside({
                f"{layer}/Loose.md": "[[Nowhere in a layer]]\n", side.path("Shelf/.hidden/.deep/Dot.md"): page("Dot", "[[Nowhere hidden]]"),
                side.path("Shelf/.dot.md"): "[[Nowhere dotted]]", side.path("Shelf/.bytes.md"): b"\xff [[Nowhere in bytes]]",
                side.path("Shelf/.CAPS.MD"): "[[Nowhere in capitals]]", side.path("Shelf/Oak.sync-conflict-1.md"): "[[Nowhere twice]]",
                side.path("_trash/.gone/Gone.md"): "[[Nowhere gone]]", side.path("Shelf/.empty.md"): "", side.path("Shelf/.two.md.md"): "[[.two]] [[.two.md]]",
                "_Imports/0f8fad5b-d9cb-469f-a165-70867728950e/Staged.md": "[[Nowhere staged]]", "_Imports/Kept.md": "[[Nowhere kept]]",
            })
            # A second name of the same file, and a link to one, are no pages.
            os.link(side.root / side.path("Shelf/.dot.md"), side.root / side.path("Shelf/.linked.md"))
            (side.root / side.path("Shelf/.symbolic.md")).symlink_to(side.root / side.path("Shelf/.hidden/.deep/Dot.md"))
            reply = await side.both(*LINKS)
            told = {target for finding in reply["findings"] for target in [finding["detail"].split("[[", 1)[1].split("]]", 1)[0]]}
            assert {"Nowhere in a layer", "Nowhere hidden", "Nowhere in capitals"} <= told
            assert not {"Nowhere dotted", "Nowhere in bytes", "Nowhere twice", "Nowhere gone", "Nowhere staged", "Nowhere kept"} & told
            # The store decides a page whose file differs or is gone.
            (side.root / side.path("Shelf/Oak.md")).write_text("[[Edited on the disk]]")
            await side.same({"categories": LINKS})

    asyncio.run(scenario())
    assert side.told["served"] == 9


@pytest.mark.parametrize("header", ["kinds:\n- a\n\n  - b: [", "a line without a colon", "a: &kept oak\nb: *kept"], ids=["open", "bare", "alias"])
def test_a_page_that_the_engine_does_not_read_as_python_does_stays_with_python(side, header):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Oak.md": page("Oak", "[[Nowhere]]")})
            await side.same({"categories": LINKS})
            await side.write({"Shelf/Odd.md": f"---\n{header}\n---\n\n[[Nowhere]]\n"})
            await side.refused({"categories": LINKS}, "page_unported")
            await side.write({"Shelf/Odd.md": "---\nkinds:\n\n- a\n- b\n---\n\n[[Nowhere]]\n"})
            await side.same({"categories": LINKS})

    asyncio.run(scenario())
    assert side.told == {"served": 2, "page_unported": 1}


def test_a_file_that_python_cannot_open_stays_with_python(side):
    if os.geteuid() == 0:
        pytest.skip("root reads every file")

    async def scenario():
        async with serving():
            await side.write({"Shelf/Oak.md": page("Oak", "[[Nowhere]]")})
            shut = side.root / side.path("Shelf/.shut.md")
            shut.write_text("[[Nowhere]]")
            shut.chmod(0)
            await side.refused({"categories": LINKS}, "page_unported")
            shut.chmod(0o600)
            await side.same({"categories": LINKS})

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_a_page_that_waits_for_its_rows(side, monkeypatch):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Oak.md": page("Oak", "[[Ash]] [[Nowhere]]")})
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await side.save({"Shelf/Ash.md": page("Ash", "Just saved.")})
                # The names come from the bytes of the pages, so no link here asks the rows.
                assert "Ash" not in json.dumps((await side.same({"categories": LINKS, "detail": "full"}))["findings"])
                await side.save({"Shelf/Elm.md": page("Elm", "[[Shelf/Never there]]")})
                await side.refused({"categories": LINKS}, "derivation_behind")

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_a_replaced_source_answers_a_link_and_is_not_reported(side):
    async def scenario():
        async with serving():
            await side.write({
                "Sources/Notes/Old lathe.md": page("Old lathe", "[[Nowhere]] [[Lathe twin]]", type="source", exomem_id=OLD_ID),
                "Shelf/New lathe.md": page("New lathe", "[[Old lathe]] [[Lathe twin]]"),
            })
            before = await side.both(*LINKS)
            assert faults(before, "Old lathe.md")
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{OLD_ID}.json").write_text("{}")
            after = await side.both(*LINKS)
            assert not faults(after, "Old lathe.md")
            assert faults(after, "New lathe.md") == [("forward_reference", "Lathe twin")]
            # The reply leaves out what the replaced page would owe, so it stands on that page too.
            assert side.path("Sources/Notes/Old lathe.md") in side.records

    asyncio.run(scenario())
    assert side.told["served"] == 8


# --- What the engine leaves to Python ----------------------------------------------------------


def test_every_other_audit_and_caller_stays_with_python(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Oak.md": page("Oak", "[[Nowhere]]")})
            asked = {"categories": LINKS}
            await side.same(asked)
            await side.same({"categories": [LINKS[0], LINKS[0]], "legacy_sample_limit": 50})
            for args in ({}, {"categories": []}, {"categories": None}, {"categories": "broken_wikilink"}, {"categories": ["Broken_wikilink"]},
                         {"categories": [*LINKS, "name_drift"]}, {"categories": [1]}, {**asked, "detail": "brief"}, {**asked, "detail": None},
                         {**asked, "legacy_sample_limit": -1}, {**asked, "legacy_sample_limit": 51}, {**asked, "legacy_sample_limit": True},
                         {**asked, "legacy_sample_limit": 2.0}, {**asked, "legacy_sample_limit": None}, {**asked, "unknown": 1}):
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
            await side.refused(asked, "registry_skew", state=lambda state: {**state, "audit": {**state["audit"], "links": None}})
            await side.refused(asked, "deadline", budget_ms=lambda _budget: 1)

    asyncio.run(scenario())
    assert side.told["served"] == 2


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_walk_leaves_the_audit_to_python(side, engine, rule):  # noqa: F811
    """As in `test_review_parity`: the engine is stopped where it lists the receipts of the corrections, and the rule
    comes then."""
    async def scenario():
        async with serving():
            await side.write({"Shelf/Oak.md": page("Oak", "[[Nowhere]]")})
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            for at in range(20_000):
                (receipts / f"note {at}.txt").touch()
            rules = access.access_config_path(side.root) if rule == "access" else (
                policy.governance_root(side.root) / "rules" / "shelf.yaml")
            asked = {"categories": LINKS}
            await side.same(asked)

            async def interrupted() -> read_engine_client.EngineReply | None:
                (receipts / "note 0.txt").rename(receipts / "note.txt")
                (receipts / "note.txt").rename(receipts / "note 0.txt")
                frame = await asyncio.to_thread(side.frame)
                with held_at(receipts, engine[0]) as reached:
                    asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "audit", asked, **frame))
                    during = await asyncio.to_thread(reached)
                    if during:
                        rules.parent.mkdir(parents=True, exist_ok=True)
                        rules.write_text("excluded:\n  - Shelf/\n")
                served = await asking
                return served if during else None

            for _ in range(20):
                if served := await interrupted():
                    break
            assert served and (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told["served"] == 1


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
            await side.write({"Shelf/Oak.md": page("Oak", "[[Nowhere]] [[Shelf/.hung/drawing.png]]")})
            hung, elsewhere = side.root / side.path("Shelf/.hung"), tmp_path / "elsewhere"
            hung.mkdir()
            elsewhere.mkdir()
            (elsewhere / "Loose.md").write_text("[[Nowhere]]\n")
            await side.same({"categories": LINKS})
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
                await side.refused({"categories": LINKS}, "vault_layout")
            finally:
                process.stdin.close()
                process.wait(timeout=60)

    asyncio.run(scenario())
    assert side.told == {"served": 1, "vault_layout": 1}


# --- Entities that no page links to ----------------------------------------------------------

ORPHANS = ("orphan_entity",)


def entity(title: str, body: str = "An entity.", **front) -> str:
    return page(title, body, **{"type": "entity", "entity_type": "tool", **front})


def orphans(reply: dict) -> set[str]:
    return {finding["path"].rpartition("Entities/")[2] for finding in reply["findings"]}


def test_an_entity_without_a_link_is_an_orphan(side):
    async def scenario():
        async with serving():
            origin = "<!-- evermatter:source=[[Hidden saw]] -->"
            await side.write({
                "Entities/Tools/Zinc file.md": entity("Zinc file"), "Entities/Tools/Awl.md": entity("Awl"),
                "Entities/Tools/Bow saw.md": entity("Bow saw", "It links to itself: [[Bow saw]]."),
                "Entities/Tools/Hidden saw.md": entity("Hidden saw"), "Entities/Tools/it's a \"plane\".md": entity("Quoted"),
                "Entities/Tools/Hobel für Écluse.md": entity("Hobel"), "Entities/Tools/v1.2.md": entity("Dotted"),
                "Entities/Tools/Listed only.md": entity("Listed only"), "Entities/Tools/Moved.md": entity("Moved", **{
                    page_lineage.LINEAGE_FIELD: [{"path": side.path("Entities/Tools/Was here.md")}]}),
                "Entities/Tools/Twin.md": entity("Twin"), "Entities/Plants/Twin.md": entity("Twin of plants"),
                "Entities/Tools/In header.md": entity("In header"), "Entities/Tools/Deep in header.md": entity("Deep"),
                "Entities/Tools/In code.md": entity("In code"), "Entities/Tools/Case.md": entity("Case"),
                "Entities/index.md": page("Entities", "[[Listed only]]"), "Entities/Tools/index.md": page("Tools", "[[Awl]]"),
                "Shelf/Uses.md": page("Uses", "[[Moved]] [[Entities/Tools/Was here|as it was]] [[Twin]] `[[In code]]` [[case]] [[Hobel#Part]]\n"
                                              "[[Nowhere]] and the Zinc file is named here.\n", related=["[[In header]]"],
                                      kit={"parts": [{"tool": "see [[Deep in header|this]] and [[ ]]"}]}),
                "Shelf/Carried.md": page("Carried", f"{origin}\n\nA text.\n"),
            })
            reply = await side.both(*ORPHANS)
            assert {"Tools/Zinc file.md", "Tools/Bow saw.md", "Tools/Listed only.md", "Tools/Twin.md", "Plants/Twin.md", "Tools/In code.md"} <= orphans(reply)
            assert not {"Tools/Awl.md", "Tools/Moved.md", "Tools/In header.md", "Tools/Deep in header.md", "index.md"} & orphans(reply)
            assert reply["metadata"]["entities_with_only_name_mentions"]["status"] == "available"
            # The three checks together, in another order than Python's.
            await side.both("unresolved_source_citation", *ORPHANS, *LINKS)

    asyncio.run(scenario())
    assert side.told["served"] == 8


def test_a_name_in_prose_is_counted_and_is_no_link(side):
    async def scenario():
        async with serving():
            await side.write({f"Entities/Concepts/{name}.md": entity(name, entity_type="concept", status="active") for name in ("Marking gauge", "Dovetail key")})
            await side.write({"Notes/Insights/Bench day.md": page("Bench day", "The Marking gauge lay beside the oak. The Marking gauge was set.\n")})
            async with asyncio.timeout(25):
                # Python re-derives the pages that may name a new entity on its own time.
                while (reply := await asyncio.to_thread(side.python, {"categories": [*ORPHANS]})).count('"count": 1') == 0:
                    await asyncio.sleep(0.2)
            reply = await side.both(*ORPHANS)
            assert orphans(reply) == {"Concepts/Marking gauge.md", "Concepts/Dovetail key.md"}
            assert reply["metadata"]["entities_with_only_name_mentions"] == {"status": "available", "count": 1}
            assert side.path("Notes/Insights/Bench day.md") in side.records

    asyncio.run(scenario())
    assert side.told["served"] == 4


def test_a_vault_whose_entities_are_all_linked(side):
    async def scenario():
        async with serving():
            await side.write({"Entities/Tools/Awl.md": entity("Awl"), "Shelf/Uses.md": page("Uses", "[[Awl]]")})
            reply = await side.both(*ORPHANS)
            assert reply["findings"] == [] and reply["metadata"]["entities_with_only_name_mentions"]["count"] == 0
            await side.write({"Shelf/Code in link.md": page("Code", "[[A`w`l]]")})
            await side.same({"categories": [*ORPHANS]}, ("page_unported",))

    asyncio.run(scenario())
    assert side.told == {"served": 4, "page_unported": 1}


# --- Citations -------------------------------------------------------------------------------

CITED = ("unresolved_source_citation",)
IDS = [f"0f8fad5b-d9cb-469f-a165-7086772895{at:02x}" for at in range(1, 16)]


def slip(title: str, body: str = "Kept.", **front) -> str:
    return page(title, body, **{"type": "source", "source_type": "note", **front})


def receipt(side: Side, old: str, new: str, path: str, **change) -> None:
    folder = source_corrections.receipt_root(side.root)
    folder.mkdir(parents=True, exist_ok=True)
    entry = {"version": 1, "old_ref": f"exomem://memory/{old}", "new_ref": f"exomem://memory/{new}", "new_path": side.path(path),
             "expected_hash": "0" * 64, "reason": "A better copy.", "timestamp": "2026-01-02T03:04:05+00:00", **change}
    (folder / f"{old}.json").write_text(json.dumps(entry), encoding="utf-8")


def test_a_citation_that_names_no_captured_material(side):
    async def scenario():
        async with serving():
            await side.write({
                "Sources/Notes/Tide slip.md": slip("Tide slip", exomem_id=IDS[0]), "Sources/Notes/Not typed.md": page(None, "Text.", type="insight"),
                "Sources/Notes/No header.md": "Only text.\n", "Evidence/Tests/Load test.md": page("Load test", "Measured.", type="evidence"),
                "Sources/Notes/Zinc.md": slip("Metal"), "Sources/Books/Zinc.md": slip("Metal"),
                "Sources/Notes/Écluse.md": slip("Lock gate"), "Shelf/Oak.md": page("Oak", "No capture."),
                "Notes/Insights/Zebra wood.md": page("Zebra wood", "Text.", exomem_id=IDS[1], sources=[
                    "[[Tide slip]]", "[[Sources/Notes/Tide slip|the slip]]", side.path("Sources/Notes/Tide slip.md"), f"exomem://memory/{IDS[0]}",
                    f"EVERMATTER://memory/{IDS[0].upper()}", "Load test", "[[Lock gate]]", "[[Sources/Notes/Écluse#Part]]"]),
                "Notes/Insights/Été.md": page("Ete", "Text.", sources=[
                    "[[No such slip]]", "https://example.org/a", "[[Zinc]]", "[[Metal]]", "[[Oak]]", "[[Sources/Notes/Not typed]]", "[[Sources/Notes/No header]]",
                    f"exomem://memory/{IDS[9]}", "exomem://memory/none", "Écluse « gone »", 1984, None, True, 2.5, {"a": "[[b]]"}, ["x", 'it\'s "y"'], "é" * 200, "[[]]", ""]),
                "Notes/Insights/Apple.md": page("Apple", "Text.", sources="[[Nothing here]]"),
                "Notes/Insights/Empty.md": page("Empty", "Text.", sources=[]), "Shelf/Other type.md": page("Other", "Text.", type="hub", sources=["[[Nowhere]]"]),
                "Notes/Insights/Loud type.md": page("Loud", "Text.", type=" Insight ", exomem_id=IDS[2], sources=["[[Nowhere — ü]]"]),
            })
            reply = await side.both(*CITED)
            found = {finding["path"].rpartition("/")[2]: finding["meta"] for finding in reply["findings"]}
            assert {"Été.md", "Apple.md", "Loud type.md"} <= set(found) and not {"Zebra wood.md", "Empty.md"} & set(found)
            assert found["Été.md"]["unresolved_sources_truncated"] and found["Été.md"]["unresolved_source_count"] > 8
            assert side.path("Shelf/Oak.md") in side.records

    asyncio.run(scenario())
    assert side.told["served"] == 4


def test_no_page_cites_what_is_not_there(side):
    async def scenario():
        async with serving():
            await side.write({"Sources/Notes/Tide slip.md": slip("Tide slip"),
                              "Notes/Insights/Oak.md": page("Oak", "Text.", sources=["[[Tide slip]]"])})
            assert (await side.both(*CITED))["findings"] == []

    asyncio.run(scenario())
    assert side.told["served"] == 4


def test_a_citation_follows_the_corrections_of_its_source(side):
    async def scenario():
        async with serving():
            replaced = lambda at: {"exomem_id": IDS[at], "supersedes": f"exomem://memory/{IDS[at - 1]}"}  # noqa: E731
            await side.write({
                "Sources/Notes/One.md": slip("One", exomem_id=IDS[0]), "Sources/Notes/Two.md": slip("Two", **replaced(1)),
                "Sources/Notes/Three.md": slip("Three", **replaced(2)),
                "Sources/Notes/Lost.md": slip("Lost", exomem_id=IDS[4]), "Sources/Notes/Unanswered.md": slip("Unanswered", exomem_id=IDS[6]),
                "Sources/Notes/No answer.md": slip("No answer", exomem_id=IDS[7]), "Sources/Notes/Broken.md": slip("Broken", exomem_id=IDS[8]),
                "Sources/Notes/Ring.md": slip("Ring", exomem_id=IDS[10], supersedes=f"exomem://memory/{IDS[11]}"),
                "Sources/Notes/Ring two.md": slip("Ring two", exomem_id=IDS[11], supersedes=f"exomem://memory/{IDS[10]}"),
                **{f"Notes/Insights/On {name}.md": page(f"On {name}", "Text.", sources=[f"[[Sources/Notes/{name}]]"])
                   for name in ("One", "Two", "Three", "Lost", "Unanswered", "Broken", "Ring")},
            })
            receipt(side, IDS[0], IDS[1], "Sources/Notes/Two.md")
            receipt(side, IDS[1], IDS[2], "Sources/Notes/Three.md")
            receipt(side, IDS[4], IDS[5], "Sources/Notes/Nowhere.md")
            receipt(side, IDS[6], IDS[7], "Sources/Notes/No answer.md")
            receipt(side, IDS[8], IDS[2], "Sources/Notes/Three.md", reason=" ")
            receipt(side, IDS[10], IDS[11], "Sources/Notes/Ring two.md")
            receipt(side, IDS[11], IDS[10], "Sources/Notes/Ring.md")
            reply = await side.both(*CITED)
            assert [finding["path"].rpartition("On ")[2] for finding in reply["findings"]] == ["Broken.md", "Lost.md", "Ring.md", "Unanswered.md"]
            # The page moved after the correction, and Python then looks for its id.
            receipt(side, IDS[1], IDS[2], "Sources/Notes/Before.md")
            await side.same({"categories": [*CITED]}, ("replaced",))

    asyncio.run(scenario())
    assert side.told == {"served": 4, "replaced": 1}


# --- Identities ------------------------------------------------------------------------------

NAMED = ("reference_identity",)


def test_an_identity_that_names_no_page_or_two(side):
    async def scenario():
        async with serving():
            await side.write({
                "Shelf/Zinc.md": page("Zinc", "One.", exomem_id=IDS[0]), "Shelf/Awl.md": page("Awl", "Two.", exomem_id=IDS[0]),
                "Shelf/Écluse.md": page("Lock", "Three.", evermatter_id=IDS[0].upper()), "Shelf/Oak.md": page("Oak", "Four.", exomem_id="not an « id »"),
                "Shelf/Elm.md": page("Elm", "Five.", exomem_id=IDS[1], evermatter_id=IDS[2]), "Shelf/Ash.md": page("Ash", "Six.", exomem_id=12),
                "Shelf/Fine.md": page("Fine", "Seven.", exomem_id=IDS[3], evermatter_id=IDS[3]), "Shelf/Empty.md": page("Empty", "Eight.", exomem_id=""),
                "Shelf/None.md": page("None", "Nine.", exomem_id=None), "Shelf/List.md": page("List", "Ten.", exomem_id=[IDS[4]]),
            })
            reply = await side.both(*NAMED)
            kinds = Counter(finding["meta"]["kind"] for finding in reply["findings"])
            assert kinds["duplicate"] == 3 and kinds["conflict"] == 1 and kinds["malformed"] >= 2, kinds
            assert not any("Fine" in finding["path"] for finding in reply["findings"])

    asyncio.run(scenario())
    assert side.told["served"] == 4


def test_a_path_that_a_page_left_and_another_took(side):
    async def scenario():
        async with serving():
            left = lambda *paths: {page_lineage.LINEAGE_FIELD: [{"path": side.path(path)} for path in paths]}  # noqa: E731
            await side.write({"Shelf/Plain.md": page("Plain", "Text.")})
            assert (await side.both(*NAMED))["findings"] == []
            await side.write({
                "Bench/Lathe.md": page("Lathe", "Moved.", exomem_id=IDS[0], **left("Shelf/Taken.md", "Shelf/Both.md", "Shelf/Free.md")),
                "Bench/Vice.md": page("Vice", "Moved.", exomem_id=IDS[1], **left("Shelf/Both.md", "Shelf/Named.md")),
                "Shelf/Taken.md": page("Taken", "No identity."), "Shelf/Named.md": page("Named", "Its own.", exomem_id=IDS[2]),
                "Shelf/Both.md": page("Both", "No identity."), "Shelf/Links.md": page("Links", "[[Shelf/Taken]] [[Shelf/Named]] [[Shelf/Both]] [[Shelf/Free]]"),
                "Entities/Concepts/Taken too.md": entity("Taken too"),
            })
            reply = await side.both(*NAMED)
            assert {finding["meta"]["kind"] for finding in reply["findings"]} == {
                "prior_path_conflict", "reserved_path_occupied", "reserved_path_identified"}
            await side.both(*LINKS, *ORPHANS, *NAMED)

    asyncio.run(scenario())
    assert side.told["served"] == 12


OWNER = ("owner_identity",)


def test_the_pages_that_the_owner_marked(side):
    async def scenario():
        async with serving():
            mill = lambda title, **front: entity(title, entity_type="organization", **front)  # noqa: E731
            await side.write({"Entities/Organizations/Quay mill.md": mill("Quay mill", self=True), "Shelf/Oak.md": page("Oak", "Text.")})
            await side.refused({"categories": [*OWNER]}, "index_missing")
            await asyncio.to_thread(indexed, side.root)
            assert (await side.both(*OWNER))["findings"] == []
            await side.write({
                "Entities/Organizations/Zinc works.md": mill("Zinc works « ü »", self=True), "Entities/Organizations/Closed.md": mill("Closed", self=True, status="archived"),
                "Entities/Concepts/Tide.md": entity("Tide", entity_type="concept", self=True), "Entities/Concepts/Ebb.md": entity("Ebb", entity_type="concept", self=True),
                "Entities/Organizations/Unmarked.md": mill("Unmarked", self=False),
            })
            await asyncio.to_thread(indexed, side.root)
            reply = await side.both(*OWNER)
            assert [len(finding["paths"]) for finding in reply["findings"]] == [2, 2]
            await side.both(*LINKS, *OWNER)

            def wait() -> None:
                with closing(sqlite3.connect(context_catalogue.sidecar_path(side.root))) as catalogue, catalogue:
                    catalogue.execute("INSERT INTO pending(path, reason) VALUES ('Shelf/Oak.md', 'saved')")
            await asyncio.to_thread(wait)
            await side.refused({"categories": [*OWNER]}, "entries_behind")

    asyncio.run(scenario())
    assert side.told == {"served": 12, "index_missing": 1, "entries_behind": 1}


# --- Sources ---------------------------------------------------------------------------------

DOIS = ("source_identity_conflict",)
UNANSWERED = ("source_correction_unanswered",)


def test_a_source_whose_document_names_another_work(side):
    async def scenario():
        async with serving():
            conflict = lambda **dois: {"identity_check": {"state": "conflict", "claimed_dois": ["10.1000/a"], **dois}}  # noqa: E731
            await side.write({
                "Sources/Papers/Zebra wood.md": slip("Zebra", exomem_id=IDS[0], **conflict(declared_dois=["10.1000/B"], printed_dois=["10.1000/b"])),
                "Sources/Papers/Two.md": slip("Two", exomem_id=IDS[1], **conflict(declared_dois=["10.1000/b", "10.1000/c"], printed_dois=None)),
                "Sources/Papers/Écluse.md": slip("No id", **conflict(printed_dois=["10.1000/é", "10.1000/d", "10.1000/e", "10.1000/f"])),
                "Sources/Papers/Not shown.md": slip("Not shown", identity_check={"state": "not_shown", "claimed_dois": ["10.1000/a"]}),
                "Sources/Papers/Answered.md": slip("Answered", exomem_id=IDS[2], **conflict(printed_dois=["10.1000/b"])),
                "Sources/Papers/Unread.md": slip("Unread", exomem_id=IDS[3], **conflict(printed_dois=["10.1000/b"])),
                "Sources/Papers/Newer.md": slip("Newer", exomem_id=IDS[4], supersedes=f"exomem://memory/{IDS[2]}"),
                "Sources/Papers/Text.md": slip("Text", identity_check="conflict"), "Shelf/Oak.md": page("Oak", "Text.", **conflict(printed_dois=["10.1000/b"])),
                "Sources/Papers/Odd.md": slip("Odd", identity_check={"state": "conflict", "printed_dois": [10.5, None, True]}),
            })
            receipt(side, IDS[2], IDS[4], "Sources/Papers/Newer.md")
            receipt(side, IDS[3], IDS[5], "Sources/Papers/Gone.md", version=2)
            reply = await side.both(*DOIS)
            assert sorted(finding["path"].rpartition("/")[2] for finding in reply["findings"]) == ["Odd.md", "Two.md", "Zebra wood.md", "Écluse.md"]
            await side.write({"Sources/Papers/A text.md": slip("A text", **conflict(printed_dois="10.1000/b"))})
            await side.same({"categories": [*DOIS]}, ("page_unported",))

    asyncio.run(scenario())
    assert side.told == {"served": 4, "page_unported": 1}


def test_a_correction_that_leads_to_no_page(side):
    async def scenario():
        async with serving():
            await side.write({
                "Sources/Notes/One.md": slip("One", exomem_id=IDS[0]), "Sources/Notes/Two.md": slip("Two", exomem_id=IDS[1], supersedes=f"exomem://memory/{IDS[0]}"),
                "Sources/Notes/Zinc.md": slip("Zinc", exomem_id=IDS[2]), "Sources/Notes/Awl.md": slip("Awl", exomem_id=IDS[3]),
                "Sources/Notes/Moved.md": slip("Moved", exomem_id=IDS[4]), "Sources/Notes/Newer.md": slip("Newer", exomem_id=IDS[5]),
            })
            assert (await side.both(*UNANSWERED))["findings"] == []
            receipt(side, IDS[0], IDS[1], "Sources/Notes/Two.md")
            receipt(side, IDS[2], IDS[9], "Sources/Notes/Gone.md")
            receipt(side, IDS[3], IDS[9], "Sources/Notes/Gone.md", timestamp=7)
            receipt(side, IDS[4], IDS[5], "Sources/Notes/Before.md")
            receipt(side, IDS[10], IDS[11], "Sources/Notes/Neither.md")
            (source_corrections.receipt_root(side.root) / "no id.json").write_text("{}")
            reply = await side.both(*UNANSWERED)
            assert [finding["path"].rpartition("/")[2] for finding in reply["findings"]] == [f"{IDS[2]}.json", f"{IDS[3]}.json"]

    asyncio.run(scenario())
    assert side.told["served"] == 8


POINTERS = ("source_pointer_drift",)


def test_a_card_whose_pointer_names_no_file(side):
    async def scenario():
        async with serving():
            at = side.path
            side.beside({
                at("Sources/Files/scan.pdf"): b"%PDF 1", at("Sources/Moved/lost.pdf"): b"%PDF 2", at("Sources/a/twin.pdf"): b"1", at("Sources/b/twin.pdf"): b"2",
                at("Evidence/Moved/plan é \"x\".pdf"): b"3", at("Sources/Files/folder.pdf/inner.txt"): "text", at("Sources/_attachments/hidden.pdf"): b"4",
            })
            await side.write({
                "Sources/Files/Whole.md": slip("Whole", evidence_file=at("Sources/Files/scan.pdf"), binary_size=6),
                "Sources/Files/Zinc.md": slip("Zinc", evidence_file=at("Sources/Files/scan.pdf"), binary_size=7),
                "Sources/Files/Not counted.md": slip("Not counted", evidence_file=at("Sources/Files/scan.pdf"), binary_size="7"),
                "Sources/Files/Lost.md": slip("Lost", evidence_file=at("Sources/Files/lost.pdf"), data_file=at("Sources/Files/gone's.csv")),
                "Sources/Files/lost.pdf.md": slip("Bound", evidence_file=at("Sources/Files/lost.pdf")),
                "Sources/Files/Twin.md": slip("Twin", evidence_file=at("Sources/c/twin.pdf")), "Sources/Files/Hidden.md": slip("Hidden", evidence_file=at("Sources/Files/hidden.pdf")),
                "Sources/Files/Folder.md": slip("Folder", evidence_file=at("Sources/Files/folder.pdf")),
                "Sources/Files/Outside.md": slip("Outside", evidence_file="../scan.pdf"), "Sources/Files/Rooted.md": slip("Rooted", evidence_file="/scan.pdf"),
                "Evidence/Tests/Plan.md": slip("Plan", evidence_file=at('Evidence/Tests/plan é "x".pdf')), "Evidence/Tests/Out.md": slip("Out", evidence_file="a//b.pdf"),
                "Evidence/Tests/Gone.md": slip("Gone", evidence_file=at("Evidence/Tests/gone.pdf")),
                "Sources/Files/Companion.md": slip("Companion", governance_companion={"artifact_path": at("Sources/Files/scan.pdf"), "artifact_size": 5}),
                "Sources/Files/Reserved.md": slip("Reserved", evidence_file=at("_Governance/x.pdf")),
                "Sources/Files/Elsewhere.md": slip("Elsewhere", evidence_file=at("Shelf/none.pdf")),
                "Sources/Files/Cites.md": slip("Cites", (
                    f"See `{at('Sources/Files/scan.pdf')}` and ``{at('Sources/Files/cited.pdf')}:12`` and `{at('Sources/Files/folder')}` and\n"
                    f"`{at('Sources/Files/cited.pdf')}` and `{at('Shelf/other.pdf')}` and {at('Sources/Files/bare.pdf')}.\n\n"
                    f"```\n{at('Sources/Files/fenced.pdf')}\n```\n")),
                "Sources/Files/Pointed.md": slip("Pointed", f"`{at('Sources/Files/cited.pdf')}`", evidence_file=at("Sources/Files/scan.pdf")),
                "Shelf/No card.md": page("No card", "Text.", evidence_file=at("Sources/Files/none.pdf")),
            })
            reply = await side.both(*POINTERS)
            found = Counter(finding["path"].rpartition("/")[2] for finding in reply["findings"])
            assert found == {name: count for name, count in {
                "Zinc.md": 1, "Lost.md": 2, "lost.pdf.md": 1, "Twin.md": 1, "Hidden.md": 1, "Folder.md": 1, "Outside.md": 1, "Rooted.md": 1, "Plan.md": 1,
                "Out.md": 1, "Gone.md": 1, "Companion.md": 1, "Reserved.md": 1, "Elsewhere.md": 1, "Cites.md": 1}.items()}
            assert {finding["meta"]["problem"] for finding in reply["findings"]} == {"missing", "size", "outside_vault", "unreadable"}
            await side.write({"Sources/Files/Other form.md": slip("Other form", evidence_file=at("Sources/Files/e\u0301.pdf"))})
            await side.same({"categories": [*POINTERS]}, ("name_unresolved",))
            # Another page decides whether a card with this key may be read.
            await side.write({"Sources/Files/Kept shut.md": slip("Kept shut", raw_protection={"artifact_path": at("Sources/Files/none.pdf")})})
            await side.refused({"categories": [*POINTERS]}, "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 4, "name_unresolved": 1, "page_unported": 1}


def test_a_card_whose_file_is_a_link_stays_with_python(side):
    async def scenario():
        async with serving():
            side.beside({side.path("Sources/Files/scan.pdf"): b"%PDF"})
            await side.write({"Sources/Files/Card.md": slip("Card", evidence_file=side.path("Sources/Files/scan.pdf"))})
            assert (await side.both(*POINTERS))["findings"] == []
            file = side.root / side.path("Sources/Files/scan.pdf")
            file.rename(file.with_name("kept.pdf"))
            file.symlink_to(file.with_name("kept.pdf"))
            await side.refused({"categories": [*POINTERS]}, "vault_layout")
            file.unlink()
            os.link(file.with_name("kept.pdf"), file)
            await side.refused({"categories": [*POINTERS]}, "vault_layout")

    asyncio.run(scenario())
    assert side.told == {"served": 4, "vault_layout": 2}


# --- Versions --------------------------------------------------------------------------------

CHAINS = ("supersession_integrity",)


def test_a_chain_of_versions_that_is_broken_or_forked(side):
    async def scenario():
        async with serving():
            await side.write({
                # One page that three replaced, of which one is replaced too.
                "Shelf/Zinc one.md": page("Zinc one", "Old.", status="superseded", superseded_by="[[Shelf/Zinc two]]"),
                "Shelf/Zinc two.md": page("Zinc two", "Head.", supersedes=["[[Shelf/Zinc one]]"]),
                "Shelf/Awl three.md": page("Awl three", "Head.", supersedes="[[Zinc one|the old one]]", updated="2026-02-03T23:30:00-02:00"),
                "Shelf/Été.md": page("Four", "Not a head.", supersedes=["Zinc one#Part"], superseded_by=side.path("Shelf/Zinc two.md")),
                # A whole chain, a ring and a page that names itself.
                "Bench/One.md": page("Bench one", "Old.", superseded_by="[[Bench two]]"), "Bench/Two.md": page("Bench two", "New.", supersedes="[[Bench one]]"),
                "Bench/Ring.md": page("Ring", "A.", superseded_by="[[Ring two]]"), "Bench/Ring two.md": page("Ring two", "B.", superseded_by="[[Bench/Ring]]"),
                "Bench/Self.md": page("Self", "It.", supersedes="[[Bench/Self]]"),
                # Pointers into nothing.
                "Rack/Zero.md": page("Zero", "Gone.", superseded_by=["[[Gone « ü »|x]]", "", "[[Gone « ü »]]", 7], supersedes="[[it's \"gone\"]]"),
                "Rack/Named twice.md": page("Named twice", "Ambiguous.", superseded_by="[[Twin]]"), "Rack/a/Twin.md": page("T1", "1"), "Rack/b/Twin.md": page("T2", "2"),
                "Rack/Undated.md": "---\ntype: insight\nsuperseded_by: [[Nowhere]]\n---\nAn open list is a list of lists.\n",
                "Rack/Dated.md": "---\ntype: insight\nsuperseded_by: '[[Nowhere]]'\ncreated: 2026-01-02 23:00:00-03:00\n---\nText.\n",
                "Rack/index.md": page("Index", "None.", superseded_by="[[Nowhere]]"), "Rack/Empty.md": page("Empty", "None.", superseded_by=[], supersedes=""),
                "Rack/Folder.md": page("Folder", "The disk has it.", superseded_by="[[Drawings]]"), "Rack/Drawn.md": page("Drawn", "So.", superseded_by="[[Drawings/plan.png]]"),
                "Sources/Notes/Slip.md": slip("Slip", superseded_by="[[Nowhere]]"),
            })
            side.beside({side.path("Drawings/plan.png"): b"1", side.path("Drawings/Loose.md"): "Loose."})
            reply = await side.both(*CHAINS)
            found = Counter((finding["path"].rpartition("/")[2], finding["meta"]["defect"]) for finding in reply["findings"])
            assert found[("Awl three.md", "multi_headed_chain")] == 1 and sum(kind == "multi_headed_chain" for _, kind in found) == 1
            assert found[("Zero.md", "dangling_pointer")] == 5 and found[("Named twice.md", "dangling_pointer")] == 1
            assert not {"Folder.md", "Drawn.md", "index.md", "Slip.md", "Self.md", "Ring.md"} & {name for name, _ in found}

    asyncio.run(scenario())
    assert side.told["served"] == 4


def test_a_whole_chain_has_no_fault(side):
    async def scenario():
        async with serving():
            await side.write({"Bench/One.md": page("One", "Old.", superseded_by="[[Two]]", sources=["[[Slip]]"]),
                              "Bench/Two.md": page("Two", "New.", supersedes="[[One]]", sources=["[[Slip]]"]), "Sources/Notes/Slip.md": slip("Slip")})
            assert (await side.both(*CHAINS, *UNSOURCED, *RESTS))["findings"] == []

    asyncio.run(scenario())
    assert side.told["served"] == 4


# --- Sources of a page -----------------------------------------------------------------------

UNSOURCED = ("missing_sources",)
RESTS = ("derivation_double_counting",)


def note(title: str | None, body: str = "Text.", **front) -> str:
    return page(title, body, **{"type": "research-note", "status": "active", **front})


def test_a_current_page_that_names_no_source(side):
    async def scenario():
        async with serving():
            await side.write({
                "Notes/Research/Zinc.md": note("Zinc"), "Notes/Research/Été.md": note("Ete « ü »", sources=[]), "Notes/Research/Awl.md": note("Awl", sources=["[[Zinc]]"]),
                "Notes/Research/Old.md": note("Old", status="archived"), "Notes/Research/Blank.md": note("Blank", status=" "), "Notes/Research/Number.md": note("Number", status=3),
                "Notes/Research/Loud.md": note("Loud", type="Research-Note ", status="Active"), "Notes/Research/shop-architecture.md": note("Broad"),
                "Notes/Research/Shop-Snapshot.md": note("Broad too"), "Notes/Research/Tagged.md": note("Tagged", tags=["Hub", 2]), "Notes/Research/Tag text.md": note("Tag text", tags="hub"),
                "Notes/Research/index.md": note("Index"), "Sources/Notes/Slip.md": note("In the sources"), "Shelf/Other.md": page("Other", "x", type="entity"),
                "Notes/Research/Header.md": "---\ntype: research-note\n---\n",
            })
            reply = await side.both(*UNSOURCED)
            found = {finding["path"].rpartition("/")[2] for finding in reply["findings"]}
            assert {"Zinc.md", "Été.md", "Blank.md", "Number.md", "Loud.md", "Tag text.md", "Header.md"} == found
            await side.write({"Notes/Research/Own status.md": note("Own", status="on the bench")})
            await side.same({"categories": [*UNSOURCED]}, ("page_unported",))

    asyncio.run(scenario())
    assert side.told == {"served": 4, "page_unported": 1}


def test_sources_that_rest_on_one_another(side, monkeypatch):
    async def scenario():
        async with serving():
            on = lambda *names: {"sources": [f"[[{name}]]" for name in names]}  # noqa: E731
            await side.write({
                # Two of three sources rest on one page, through a tail of three.
                "Notes/Research/Zinc top.md": note("Top", **on("Left", "Notes/Research/Right", "Alone")), "Notes/Research/Left.md": note("Left", **on("Near")),
                "Notes/Research/Right.md": note("Right", **on("near.md", "Near")), "Notes/Research/Near.md": note("Near", **on("Far")), "Notes/Research/Far.md": note("Far", **on("Past end « ü »")),
                "Notes/Research/Alone.md": note("Alone"), "Notes/Research/Shop-snapshot.md": note("Broad", **on("Left", "Right")),
                "Notes/Research/Old top.md": note("Old top", status="archived", **on("Left", "Right")),
                # Two shared pages that do not rest on one another, and two that rest on each other.
                "Notes/Research/Two roots.md": note("Two roots", **on("Fork a", "Fork b")), "Notes/Research/Fork a.md": note("Fork a", **on("Root one", "Root two")),
                "Notes/Research/Fork b.md": note("Fork b", **on("Root two", "Root one")), "Notes/Research/Root one.md": note("Root one"), "Notes/Research/Root two.md": note("Root two"),
                "Notes/Research/On a ring.md": note("On a ring", **on("Ring b", "Ring a")),
                "Notes/Research/Ring a.md": note("Ring a", **on("Ring b")), "Notes/Research/Ring b.md": note("Ring b", **on("Ring c")), "Notes/Research/Ring c.md": note("Ring c", **on("Ring a")),
                "Notes/Research/Self.md": note("Self", **on("Self", "Alone")), "Notes/Research/Écho.md": note("Echo", **on("ÉCHO", "Alone")),
                "Notes/Research/Mixed.md": note("Mixed", sources={"a": "see [[Left]] and [[Right|r]]", "b": [["[[Left]]"]]}),
                "Sources/Notes/Slip.md": slip("Slip", **on("Notes/Research/Self")),
            })
            reply = await side.both(*RESTS)
            told = {(finding["path"].rpartition("/")[2], finding["meta"]["kind"]): finding["meta"] for finding in reply["findings"]}
            assert told[("Zinc top.md", "support_collapse")]["shared_ancestor"].endswith("Near.md")
            assert ("Two roots.md", "support_collapse") in told and ("Ring a.md", "cycle") in told and ("Self.md", "cycle") in told
            assert not {"Shop-snapshot.md", "Old top.md", "Alone.md"} & {name for name, _ in told}
            assert side.path("Notes/Research/Near.md") in side.records

            monkeypatch.setenv("EVERMATTER_DERIVATION_MAX_DEPTH", "1")
            reply = await side.both(*RESTS)
            assert reply["findings"][-1]["meta"]["kind"] == "truncated" or reply["findings"][0]["meta"]["kind"] == "truncated"
            monkeypatch.setenv("EVERMATTER_DERIVATION_MAX_EDGES", "3")
            await side.refused({"categories": [*RESTS]}, "not_ported")

    asyncio.run(scenario())
    assert side.told == {"served": 8, "not_ported": 1}


def test_a_replaced_source_in_a_chain(side):
    async def scenario():
        async with serving():
            await side.write({
                "Sources/Notes/Old slip.md": slip("Old slip", exomem_id=IDS[0]), "Sources/Notes/New slip.md": slip("New slip", exomem_id=IDS[1], supersedes=f"exomem://memory/{IDS[0]}"),
                "Notes/Research/A.md": note("A", sources=["[[Old slip]]", "[[B]]"]), "Notes/Research/B.md": note("B", sources=["[[Old slip]]"]), "Notes/Research/C.md": note("C", sources=["[[A]]", "[[B]]"]),
                "Notes/Research/X.md": note("X", supersedes="[[Old slip]]"), "Notes/Research/Y.md": note("Y", supersedes="[[Old slip]]"),
            })
            before = await side.both(*RESTS, *CHAINS)
            receipt(side, IDS[0], IDS[1], "Sources/Notes/New slip.md")
            after = await side.both(*RESTS, *CHAINS)
            assert len(before["findings"]) > len(after["findings"]) and any(finding["meta"].get("heads") for finding in after["findings"])

    asyncio.run(scenario())
    assert side.told["served"] == 8


# --- Stored relationships --------------------------------------------------------------------

KEPT = ("relationship_orphan",)


def test_a_stored_relationship_whose_end_is_gone(side):
    async def scenario():
        async with serving():
            referring = {f"Shelf/Refers {at:02}.md": page(f"Refers {at}", "![[Tide rule#^tide]]\n") for at in range(52)}
            await side.write({
                "Shelf/Tide rule.md": page("Tide rule", "- [rule] Check the tide. ^tide\n- [rule] Dry the ropes. ^ropes\n", exomem_id=IDS[0]),
                "Shelf/Zinc.md": page("Zinc", "- [rule] Oil the hinge. ^hinge\n", exomem_id=IDS[1]), "Shelf/Écluse.md": page("Ecluse", "![[Zinc#^hinge]]\n"), **referring,
            })
            assert (await side.both(*KEPT))["findings"] == []
            await side.write({"Shelf/Tide rule.md": page("Tide rule", "- [rule] Dry the ropes. ^ropes\n", exomem_id=IDS[0]),
                              "Shelf/Zinc.md": page("Zinc", "No rule.\n", exomem_id=IDS[1])})
            reply = await side.both(*KEPT)
            assert {finding["meta"]["referring_pages"]["total"] for finding in reply["findings"]} == {52, 1}
            assert [finding["meta"]["referring_pages"]["continuation"] is None for finding in reply["findings"]].count(False) == 1

            tide, zinc, gone = (side.path(f"Shelf/{name}.md") for name in ("Tide rule", "Zinc", "Never"))
            unit = "INSERT INTO store_unit_ids (id, parent_path, anchor, parent_ref) VALUES"
            edge = "INSERT INTO store_relationships (id, source_unit_id, relation_type, target_unit_id, target_page_path, target_page_ref, created_revision) VALUES"
            await asyncio.to_thread(
                side.change, f"{unit} ('unit-ropes', '{tide}', 'ropes', NULL), ('unit-lost', '{tide}', 'lost', NULL), ('unit-hinge', '{zinc}', 'hinge', NULL)",
                f"{edge} ('e1', 'unit-ropes', 'supports', 'unit-lost', NULL, NULL, 1), ('e2', 'unit-hinge', 'supports', NULL, '{gone}', NULL, 1), "
                f"('e3', 'unit-ropes', 'supports', NULL, '{zinc}', 'exomem://memory/{IDS[5]}', 1), ('e4', 'unit-ropes', 'supports', NULL, '{zinc}', 'exomem://memory/{IDS[1]}', 1)",
                f"INSERT INTO store_unit_block_conflicts (path, name, units) VALUES ('{tide}', 'ropes', 2)",
                f"INSERT INTO store_unit_referrer_reviews VALUES ('{zinc}', '[[Never#^x]]', 'detached', '{gone}', '^x'), ('{zinc}', '[[Tide rule#^ropes]]', 'alias', '{tide}', '^ropes')",
            )
            reply = await side.both(*KEPT)
            details = [finding["detail"] for finding in reply["findings"]]
            assert any("missing unit #lost" in detail for detail in details) and sum("missing page" in detail for detail in details) == 2
            assert not any("#hinge" in detail for detail in details) and any("share the block name" in detail for detail in details)
            assert not any("prior reference" in detail for detail in details)
            await asyncio.to_thread(side.change, f"INSERT INTO store_unit_aliases (old_ref, unit_id) VALUES ('exomem://memory/{IDS[0]}#ropes', 'unit-ropes')")
            assert any("prior reference" in finding["detail"] for finding in (await side.both(*KEPT))["findings"])
            await side.both(*reversed(audit_order()))

    asyncio.run(scenario())
    assert side.told["served"] == 20


def audit_order() -> list[str]:
    """Every category that the engine serves without the context catalogue."""
    return [*LINKS, *ORPHANS, *CITED, *NAMED, *CHAINS, *KEPT, *UNSOURCED, *RESTS, *POINTERS, *DOIS, *UNANSWERED]
