"""The context of a page (``connect_memory``'s ``context``) through Python and through the built read engine.

The vault, the frame and the calls are those of ``test_graph_context_parity``, which compares the graph in the same
reply. This file compares the page's text, what a pack quotes of it, its provenance, its lifecycle and its history.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_connect_context_parity.py`` runs it.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time

import pytest
from test_connect_parity import entity, page, page_id, run, silence
from test_graph_context_parity import (
    Around,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    related,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    side,  # noqa: F401
)
from test_hunt_Q1 import mounted

from evermatter import context_pack
from evermatter.governance import policy

pytestmark = pytest.mark.timeout(400)


@pytest.fixture(autouse=True)
def whole_context(monkeypatch):
    monkeypatch.setattr(Around, "operation", "context")


async def context(side, path: str, **args) -> dict:  # noqa: F811
    return await side.same(operation="context", path=path, **args)


# --- the page ---------------------------------------------------------------------------------


def test_a_page_shows_each_part_that_it_has(side):  # noqa: F811
    notes, base = side.notes, side.base
    link = f"[[{base}Sources/Articles/Timber]]"
    pages = {
        f"{notes}/Bare.md": page(None, "Bare"),
        f"{notes}/Quoted.md": page(1, "Quoted", "It says so.", status="active", updated="2025-03-04", tags=["wood"],
                                   sources=[link, link, f"[[{base}Sources/Articles/Timber|timber]]", ["[[Elm]]", None, ""]],
                                   evidence="[[Photo]]", evidences=["[[Photo]]", "[[Second photo|two]]"], evidence_paths={"b": "x.png", "a": "y.png"},
                                   supersedes=["[[Bare]]", " [[Elm]] "], superseded_by=""),
        f"{notes}/Unquoted.md": "---\ntype: insight\nexomem_id: " + page_id(2) + "\ntitle: 7\nstatus: 3\nupdated: 2025-03-04 10:11:12\ncaptured: 2025-01-01\n"
                                "sources:\n- [[Elm]]\n- 2025-01-02\n- 12\n- true\nevidence:\n  - [[Oak's, Elm]]\nsupersedes: [[Bare]]\n---\n\n\n\nText.",
        f"{notes}/Loose lines.md": "---\r\ntype: insight\r\ntitle: Loose lines\r\n---\r\n\r\n# Loose lines\r\n\r\nOne\r\ntwo\u2028three\x0cfour\r\n",
        f"{notes}/No header.md": "No header at all.",
        f"{notes}/Header.md": "---\ntype: insight\ntitle: Header\n---\n",
        f"{notes}/Status.md": page(3, "Status", "x", status=["active"], type=""),
        f"{base}Sources/Articles/Timber.md": page(4, "Timber", "Text on timber.", type="source", source_type="article"),
    }

    async def scenario():
        await side.fill(pages)
        for path in pages:
            await context(side, path)
        quoted = await context(side, "Quoted", query="which wood")
        assert quoted["provenance"][0]["evidence"] == ["Photo", "Second photo", "x.png", "y.png"]
        assert quoted["seed"]["query"] == "which wood" and quoted["seed"]["ref"]
        assert "ref" not in (await context(side, f"{notes}/Bare.md"))["documents"][0]
        await context(side, f"{notes}/Bare.md", query="")

    run(side, scenario)


def test_a_text_is_cut_at_the_bound_of_the_call(side):  # noqa: F811
    notes = side.notes
    at = {length: f"{notes}/Long {length}.md" for length in (499, 500, 501, 6000, 6001)}
    pages = {path: "---\ntype: insight\ntitle: Long\n---\n" + ("\u00e9\u6728 \U0001fab5 a" * length)[:length] for length, path in at.items()}
    pages[f"{notes}/Spaces.md"] = "---\ntype: insight\ntitle: Spaces\n---\n" + "a" * 400 + " \n" * 80 + "end"

    async def scenario():
        await side.fill(pages)
        for length, path in at.items():
            for most in (-3, 0, 499, 500, 501, 3000, 6000, 9000):
                shown = (await context(side, path, max_body_chars=most))["documents"][0]
                assert shown.get("body_truncated", False) is (length > min(max(most, 500), 6000)), (length, most)
        assert (await context(side, f"{notes}/Spaces.md", max_body_chars=500))["documents"][0]["body_truncated"]

    run(side, scenario)


def test_the_history_is_the_last_ten_entries_of_the_log(side):  # noqa: F811
    notes, base = side.notes, side.base
    short = f"{notes.removeprefix(base)}/Plane"
    entry = "## [2025-01-{:02}] {} | {}\n\nChanged {}.\n- why\n\n".format
    log = "# Log\n\n" + "".join(entry(28 - at, "edit" if at % 2 else "create", short if at % 3 else "Other", at) for at in range(20))
    pages = {f"{notes}/Plane.md": page(11, "Plane", "It cuts."), f"{notes}/Saw.md": page(12, "Saw", "It cuts."),
             f"{base}log.md": log + f"## [2025-01-01] edit | {notes.removeprefix(base)}/Saw\r\nOnce."}

    async def scenario():
        await side.fill(pages)
        plane = await context(side, f"{notes}/Plane.md")
        entries = plane["history"][f"{notes}/Plane.md"]
        assert len(entries) == 10 and entries[0]["summary"].startswith("Changed 1."), entries
        assert len((await context(side, f"{notes}/Saw.md"))["history"][f"{notes}/Saw.md"]) == 1
        assert (await context(side, f"{notes}/First slip.md" if side.nested else "First slip"))["available"]

    run(side, scenario)


# --- what a pack quotes -----------------------------------------------------------------------


def test_claims_quote_the_first_lines_of_the_page(side):  # noqa: F811
    notes = side.notes
    named = sorted(context_pack.RECOGNIZED_SECTIONS)
    bodies = {
        "Plain": "\n# Plain\n\n- *Cuts*   well\n  + and long\n\n## Claim:\n\none\ntwo\nthree\nfour\n\n### " + named[0].upper() + "\n```\n# code\n```\n* starred\n",
        "Many": "".join(f"## {name}\nText of {name}.\n\n" for name in named) + "".join(f"## Extra {at}\n\n" for at in range(20)),
        "Long": "word " * 100 + "\n\n## " + named[1] + "\n" + "long " * 60,
        "Hashes": "#Tag\n####### deep\n##\n## \n##\tTabbed  \n   ## Indented ##\n~~~\nopen to the end\n## Hidden",
        "Marks": "- * + \u2014 dash\n#\nEnd.",
    }
    pages = {f"{notes}/{name}.md": page(20 + at, name, "").removesuffix(f"# {name}\n\n\n") + body for at, (name, body) in enumerate(bodies.items())}

    async def scenario():
        await side.fill(pages)
        claims = {path: (await context(side, path))["claims"][path] for path in pages}
        assert len(claims[f"{notes}/Many.md"]["sections"]) == 8 and len(claims[f"{notes}/Many.md"]["outline"]) == 16
        assert claims[f"{notes}/Long.md"]["lede"].endswith("\u2026")

    run(side, scenario)


def test_units_fill_the_pack_within_its_bounds(side, monkeypatch):  # noqa: F811
    notes = side.notes
    rich = ("## Decision\nid: keep-{0}\nas_of: 2025-0{0}-02\nowner: bench {0}\nrelations:\n- supports: [[Saw]]\n- refutes: [[Saw|{1}]]\n\n"
            "Text {0} {1}\n\n").format
    many = "\n".join(f"- [finding] Finding {at} on the iron #t{at} (context {at})" for at in range(12))
    # No file name is this long, but a path can be.
    far = "/".join(["x" * 100] * 3)
    tags = " ".join(f"#tag{at}" for at in range(20)) + " #" + "t" * 80
    relations = "".join(f"- supports: [[Saw {at}{far if at < 2 else ''}]]\n" for at in range(10))
    rows = "".join(f"row_{at}: {'v' * (170 if at == 3 else 3)}\n" for at in range(11)) + "k" * 70 + ": x\n"
    pages = {
        f"{notes}/Rich.md": page(31, "Rich", "".join(rich(at, "x" * at * 100) for at in range(1, 6)), status="active"),
        f"{notes}/Many.md": page(32, "Many", f"## Observations\n{many}\n\n## Risk\n\nIt slips."),
        f"{notes}/Wide.md": page(33, "Wide", f"## Observations\n- [finding] {'long ' * 100}{tags} ({'c' * 300})\n\n## Risk\n{rows}relations:\n{relations}\n"
                                             f"{'body ' * 90}\n\n## {'Title ' * 40}\n\nx", sources=[f"[[S{at}]]" for at in range(11)] + [far],
                                 evidence=[far[:241]], supersedes=[f"[[Old {at}]]" for at in range(9)]),
        f"{notes}/Saw.md": page(34, "Saw", "It cuts. It is old."),
        f"{notes}/No id.md": page(None, "No id", "".join(rich(at, "x" * at * 20) for at in range(1, 6))),
    }

    async def scenario():
        await side.fill(pages)
        told = {path: (await context(side, path)) for path in pages}
        assert len(told[f"{notes}/Rich.md"]["semantic_blocks"][f"{notes}/Rich.md"]) >= 5
        said = " ".join(line for reply in told.values() for line in reply["truncation"])
        for part in ("per-page cap", "provenance/lifecycle value(s)", "semantic-unit field value(s)"):
            assert part in said, (part, said)
        # Each bound at its edge: the whole pack takes some characters, and one fewer leaves a unit out.
        cuts = set()
        for total in range(200, 9000, 350):
            monkeypatch.setenv("EVERMATTER_PACK_MAX_UNIT_TOTAL_CHARS", str(total))
            for path in (f"{notes}/Rich.md", f"{notes}/Many.md"):
                cuts.add(tuple((await context(side, path))["truncation"]))
        assert len(cuts) > 8 and any("character cap" in line for cut in cuts for line in cut), cuts
        # The pack of a page without an id names none, which leaves more room for its units than the reference of its path.
        for total in range(300, 3000, 40):
            monkeypatch.setenv("EVERMATTER_PACK_MAX_UNIT_TOTAL_CHARS", str(total))
            await context(side, f"{notes}/No id.md")
        monkeypatch.delenv("EVERMATTER_PACK_MAX_UNIT_TOTAL_CHARS")
        for name, value in (("MAX_UNITS", "2"), ("MAX_UNITS_PER_PAGE", "0"), ("UNIT_CHARS", "9"), ("UNIT_CHARS", "0"), ("CLAIM_CHARS", "4")):
            monkeypatch.setenv(f"EVERMATTER_PACK_{name}", value)
            for path in pages:
                await context(side, path)
            monkeypatch.delenv(f"EVERMATTER_PACK_{name}")

    run(side, scenario)


def test_the_neighbours_stand_in_pythons_order(side):  # noqa: F811
    notes, base = side.notes, side.base
    short = notes.removeprefix(base)
    pages = {
        f"{notes}/Vise.md": page(41, "Vise", f"[[Jaw]] [[Handle|the handle]] [[{short}/Screw#Part]] [[Jaw]] [[Vise]] [[Nowhere]] [[{short}/]] [[#Here]]\n\n"
                                             "`[[In code]]`\n\n```\n[[In code]]\n```"),
        f"{notes}/Jaw.md": page(42, "Jaw", "It grips e.g. wood! Always. [[Vise]]"),
        f"{notes}/Handle.md": page(43, "Handle", "", type="pattern"),
        f"{notes}/Screw.md": page(44, "Screw", "y" * 300),
        f"{notes}/In code.md": page(45, "In code", "[[Vise]] [[Vise]]"),
        f"{notes}/Bolt.md": page(46, "Bolt", f"[[{notes}/Vise.md]]"),
        f"{notes}/Gone.md": page(47, "Gone", "[[Vise]]"),
        f"{base}Entities/People/Mira Vane.md": entity(48, "Mira Vane", body="Holds the [[Vise]]."),
    }

    async def scenario():
        await side.fill(pages)
        silence(side, 47)
        around = (await context(side, f"{notes}/Vise.md"))["neighborhood"]
        assert [(row["title"], row["direction"]) for row in around][0] == ("Jaw", "both") and len(around) == 6, around
        for most in (0, 1, 5, 6, 7):
            reply = await context(side, f"{notes}/Vise.md", max_nodes=most)
            assert any("neighborhood capped" in line for line in reply["truncation"]) is (most < 6)
        # Each of them has a record, shown or only counted.
        reply = await side.ask({"operation": "context", "path": f"{notes}/Vise.md", "max_nodes": 1, "depth": 0})
        assert {record["path"] for record in reply.records} == {f"{notes}/Vise.md", *(row["path"] for row in around)}

    run(side, scenario)


# --- what goes back to Python -----------------------------------------------------------------


def test_a_page_that_the_port_does_not_show_goes_back(side):  # noqa: F811
    notes = side.notes
    pages = {
        f"{notes}/Picture.md": page(51, "Picture", "x", media_type="image"),
        f"{notes}/Commented.md": page(52, "Commented", "x <!-- exomem:origin x --> y"),
        f"{notes}/Fine.md": page(53, "Fine", related("supports [[Fine]]")),
    }

    async def scenario():
        await side.fill(pages)
        await context(side, f"{notes}/Fine.md")
        await side.left("page_unported", f"{notes}/Picture.md")
        await side.left("name_unresolved", f"{notes}/No such page.md", python_fails=True)
        reply = await side.ask({"operation": "context", "path": f"{notes}/Commented.md"})
        if reply.status == "served":
            await context(side, f"{notes}/Commented.md")

    run(side, scenario)


def test_a_policy_that_comes_during_the_call_stops_the_reply(side):  # noqa: F811
    """The rules are asked again after the walk. Without that look the engine showed the page after the policy stood."""
    notes = side.notes
    pages = {f"{notes}/Hub.md": page(61, "Hub", "".join(f"[[Spoke {at}]] " for at in range(60))),
             **{f"{notes}/Spoke {at}.md": page(100 + at, f"Spoke {at}", "[[Hub]]\n\n## Observations\n" + "- [finding] It turns\n" * 20)
                for at in range(60)}}

    async def scenario():
        await side.fill(pages)
        path = f"{notes}/Hub.md"
        args = {"operation": "context", "path": path, "depth": 3, "max_nodes": 200, "max_edges": 400}
        folder = policy.governance_root(side.root)
        folder.mkdir(exist_ok=True)
        file, aside = folder / "policy.yaml", side.root.parent / "policy aside.yaml"
        aside.write_text("rules: []\n")
        frames = side.state
        began = []

        def state(held: dict) -> dict:
            built = frames(held)
            began.append(time.monotonic())
            return built

        reply = await side.ask(args, state=state)
        assert reply.status == "served"
        took = time.monotonic() - began[0]
        landed = []

        def then_lands(held: dict) -> dict:
            built = frames(held)

            def land() -> None:
                aside.rename(file)
                landed.append(time.monotonic())
            threading.Timer(took / 2, land).start()
            return built

        reply = await side.ask(args, state=then_lands)
        answered = time.monotonic()
        assert landed and landed[0] < answered, "the policy came after the answer: nothing was tested"
        assert (reply.status, reply.reason) == ("not_served", "governance"), "the engine answered after the policy stood"
        file.rename(aside)
        await context(side, f"{notes}/Spoke 1.md", depth=0)

    run(side, scenario)


def test_a_vault_with_a_link_or_a_mount_on_the_way_goes_back(side, request):  # noqa: F811
    notes = side.notes
    outside = side.root.parent / "elsewhere"
    outside.mkdir()
    (outside / "Shelf.md").write_text(page(71, "Shelf", "Not of the vault."))
    pages = {f"{notes}/Bench.md": page(72, "Bench", "[[Shelf]] [[Rack]]"), f"{notes}/Rack.md": page(73, "Rack", "It holds.")}

    async def scenario():
        await side.fill(pages)
        await context(side, f"{notes}/Bench.md")
        # The files of these places are none of the store's pages, so nothing of them reaches a reply.
        (side.root / notes / "Shelf.md").symlink_to(outside / "Shelf.md")
        assert "Not of the vault" not in json.dumps((await side.ask({"operation": "context", "path": f"{notes}/Bench.md"})).reply)
        await side.left("name_unresolved", f"{notes}/Shelf.md")
        (side.root / notes / "Linked").symlink_to(outside)
        await side.left("name_unresolved", f"{notes}/Linked/Shelf.md")
        if mounted(request):
            folder = side.root / notes / "Mounted"
            folder.mkdir()
            subprocess.run(["mount", "--bind", outside, folder], check=True)
            try:
                await side.left("name_unresolved", f"{notes}/Mounted/Shelf.md")
            finally:
                subprocess.run(["umount", "-l", folder], check=True)

    run(side, scenario)


def test_the_time_of_a_call_ends_it(side, engine):  # noqa: F811
    notes = side.notes
    pages = {f"{notes}/{name}.md": page(80 + at, name, "[[Clamp]] [[Peg]]\n\n## Observations\n- [finding] It holds")
             for at, name in enumerate(("Clamp", "Peg"))}

    async def scenario():
        await side.fill(pages)
        args = {"operation": "context", "path": f"{notes}/Clamp.md", "depth": 2}
        await side.same(**args)
        looks, reasons = engine[1].with_name("looks"), []
        for number in range(0, 60, 3):
            looks.write_text(str(number))
            reasons.append((await side.ask(args)).reason)
        looks.unlink()
        assert set(reasons) <= {"deadline", None} and "deadline" in reasons, reasons
        await side.same(**args)

    run(side, scenario)
