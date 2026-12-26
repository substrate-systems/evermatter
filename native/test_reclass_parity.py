"""Preview a source's new kind or domain through Python and through the engine, and compare the replies.

Python's ``propose-reclassification`` of ``manage_memory_file`` is the oracle. Each shape below gives the same reply from
both, or the engine refuses it by the name that the test states. Both layouts of a vault run.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_reclass_parity.py``
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sqlite3
import threading
import time
import unicodedata
from contextlib import closing
from pathlib import Path

import pytest
from test_drift_parity import base, put, root, run  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import SURFACE, owner_frame, same_reply, vault_root  # noqa: F401

from evermatter import (
    access,
    capabilities,
    commands,
    read_engine_client,
    read_engine_reclass_state,
    read_engine_search_state,
    reclassification_preview,
)
from evermatter.collection_store import connection
from evermatter.governance import lifecycle, policy

pytestmark = pytest.mark.timeout(400)

OPERATION = "propose-reclassification"


def source(kind: str | None = "book", domain: str | None = None, body: str = "\nOak and brass.\n", more: str = "") -> str:
    kept = "" if kind is None else f"source_type: {kind}\n"
    about = "" if domain is None else f"domain: {domain}\n"
    return f"---\ntype: source\ntitle: A page about planes\n{kept}{about}{more}---\n{body}"


def note(body: str, more: str = "") -> str:
    return f"---\ntype: insight\ntitle: A note\n{more}---\n\n{body}"


def python(root: Path, path: str, **args) -> dict:  # noqa: F811
    with capabilities.active_surface(SURFACE):
        return commands.op_manage_memory_file(root, operation=OPERATION, path=path, **args)


def frame_of(root: Path) -> dict:  # noqa: F811
    frame = owner_frame(root)
    with capabilities.active_surface(SURFACE):
        frame["state"]["search"] = read_engine_search_state.search_frame_state(root)
        frame["state"]["reclass"] = read_engine_reclass_state.reclass_frame_state(root)
    return frame


class Asker:
    """Both sides, and what the engine did with each shape."""

    def __init__(self, root: Path, engine) -> None:  # noqa: F811
        self.root, self.process, self.socket = root, engine[0], engine[1]
        self.client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
        self.client.reopen_store(1)
        self.served: list[str] = []

    async def reply(self, path: str, change: dict | None = None, **args) -> read_engine_client.EngineReply:
        frame = {**await asyncio.to_thread(frame_of, self.root), **(change or {})}
        sent = {"operation": OPERATION, "path": path, **args}
        return await asyncio.to_thread(lambda: self.client.request("reclass", sent, **frame))

    async def same(self, shape: str, path: str, **args) -> dict:
        """Both replies are one, byte for byte, and each page that the reply names has its record."""
        oracle = await asyncio.to_thread(lambda: python(self.root, path, **args))
        served = await self.reply(path, **args)
        same_reply(oracle, served, shape)
        assert json.dumps(served.reply) == json.dumps(oracle), (shape, "the keys of each part come in Python's order")
        referrers = oracle["referrers"]
        named = {oracle["path"], *referrers["rewritten"], *(refusal["path"] for refusal in oracle["refusals"])}
        named.update(page for pages in referrers["append_only_unchanged"].values() for page in pages)
        recorded = [record["path"] for record in served.records]
        assert len(recorded) == len(set(recorded)) and named <= set(recorded), shape
        assert len(recorded) > (oracle["references"] > 0), shape
        self.served.append(shape)
        return oracle

    async def governs(self, text: str) -> None:
        """Store this registry, and wait until the rows of the vault follow it."""
        await put(self.root, {registry(self.root): text})
        async with asyncio.timeout(120):
            while (await self.reply("Sources/no such page.md")).reason in ("registry_behind", "derivation_behind"):
                await asyncio.sleep(0.05)

    async def refused(self, shape: str, why: str, path: str, change: dict | None = None, **args) -> None:
        reply = await self.reply(path, change, **args)
        assert (reply.status, reply.reason, reply.reply) == ("not_served", why, None), shape


def folder(root: Path, kind: str, domain: str = "") -> str:  # noqa: F811
    """Where a source of this kind and domain is filed. A vault without a managed folder files it by its kind alone."""
    below = f"{base(root)}Sources/{kind}/"
    return f"{below}{domain}/" if domain and base(root) else below


#: An overlay with neutral additions: a kind, a domain with an alias, and an old domain with its replacement.
REGISTRY = """schema_version: 1
source_kinds:
  field-guide: {label: Field guide, path_label: Field Guides, aliases: [guides]}
domains:
  workshop: {label: Workshop, path_label: Workshop, aliases: [joiner-s, bench]}
  gardens: {label: Gardens, path_label: Gardens}
  plots: {label: Plots, path_label: Plots, status: deprecated, replaced_by: gardens}
  sheds: {label: Sheds, path_label: Sheds, status: deprecated}
"""


def registry(root: Path) -> str:  # noqa: F811
    return f"{base(root)}_Schema/source-taxonomy.yaml"


def test_without_values_the_reply_says_what_the_page_shows(root, engine):  # noqa: F811
    asker = Asker(root, engine)

    async def scenario() -> None:
        books, five = folder(root, "Books"), f"{base(root)}Sources/Books/" + ("" if base(root) else "Shelf/")
        address = "https://example.org/planes"
        pages = {
            "a kind and a domain": (f"{folder(root, 'Books', 'Equipment')}whole.md", source("book", "equipment")),
            "a kind alone": (f"{books}kind.md", source()),
            "no kind": (f"{books}none.md", source(None)),
            "an empty kind and domain": (f"{books}blank.md", source("''", "''")),
            "a kind that is no text": (f"{books}number.md", source("12", "[equipment]")),
            "a kind that nobody chose": (f"{books}unchosen.md", source("unclassified", "equipment")),
            "an old kind that says nothing": (f"{books}other.md", source("other", "equipment")),
            "an address": (f"{books}address.md", source("unclassified", more=f"url: {address}\n")),
            "a blank address": (f"{books}space.md", source("unclassified", more="url: '  '\n")),
            "an address that is a list": (f"{books}list.md", source("unclassified", more=f"url:\n- {address}\n")),
            "an address that is a date": (f"{books}date.md", source("unclassified", more="url: 2026-08-01\n")),
            "a long address of wide letters": (
                f"{books}wide.md", source("unclassified", more=f"url: '  {address}/{'鉋é' * 60}  '\n")),
            "a kind of nobody": (f"{books}foreign.md", source("zine", "harbours")),
            "a page without a header": (f"{books}bare.md", "Only a text.\n"),
            "an empty page": (f"{books}empty.md", ""),
            "only a header": (f"{books}header.md", "---\ntype: source\nsource_type: book\n---"),
            "no line end": (f"{books}end.md", source().rstrip("\n")),
            "a list item below an empty line": (f"{books}item.md", source(more="tags:\n\n- brass\n")),
            "deeper than a domain": (f"{five}Equipment/Deep/six.md", source()),
        }
        await put(root, dict(pages.values()))
        for shape, (path, _text) in pages.items():
            reply = await asker.same(shape, path)
            assert reply["proposed_kind"] is None and "refusal_scope" not in reply, shape
        assert "records no origin URL" in (await asker.same("no address", pages["no kind"][0]))["kind_evidence"]
        shown = (await asker.same("cut", pages["a long address of wide letters"][0]))["kind_evidence"][0]
        assert shown.count("鉋") > 20 and f"{address}/" in shown
        for shape, spelling in {
            "without the managed folder": pages["a kind alone"][0].removeprefix(base(root)),
            "without its ending": pages["a kind alone"][0].removesuffix(".md"),
            "with other strokes": " /" + pages["a kind alone"][0].replace("/", "\\") + " ",
        }.items():
            assert (await asker.same(shape, spelling))["path"] == pages["a kind alone"][0]
        assert len(asker.served) == len(pages) + 5

    run(scenario)


def test_the_folder_of_a_page_is_evidence_for_its_domain(root, engine):  # noqa: F811
    asker = Asker(root, engine)

    async def scenario() -> None:
        # The path has five parts. In a vault without a managed folder, that is one folder deeper.
        shelf = f"{base(root)}Sources/Books/" + ("" if base(root) else "Shelf/")
        await asker.governs(REGISTRY)
        pages = {
            "a domain": (f"{shelf}Equipment/a.md", "equipment"),
            "an alias": (f"{shelf}Bench/b.md", "workshop"),
            "a quote in the name": (f"{shelf}Joiner's/c.md", "workshop"),
            "another letter case": (f"{shelf}TRAVEL/d.md", "travel"),
            "a folder that is no domain": (f"{shelf}2024/e.md", None),
            "an old domain without a replacement": (f"{shelf}Sheds/f.md", "sheds"),
        }
        for shape, (path, domain) in pages.items():
            await put(root, {path: source("unclassified" if domain is None else "book")})
            if shape == "a quote in the name" and base(root):
                # Two folders now stand for one domain, so there is no place, and that is no error.
                reply = await asker.same(shape, path)
                assert reply["destination"] is None and '"Joiner\'s"' in reply["domain_evidence"][0]
                continue
            reply = await asker.same(shape, path)
            assert reply["proposed_domain"] == domain, shape
            # A vault without a managed folder files the source by its kind alone, so the correction moves it.
            place = None if domain is None else path if base(root) else f"Sources/Books/{Path(path).name}"
            assert reply["destination"] == place, shape
        if base(root):
            assert (await asker.same("the domain stays", pages["a domain"][0]))["refusal_scope"]
        await put(root, {f"{shelf}Harbours/g.md": source()})
        await asker.refused("a folder that the registry does not know", "page_unported", f"{shelf}Harbours/g.md")
        assert len(asker.served) >= 6

    run(scenario)


def test_values_that_leave_the_source_in_its_place(root, engine):  # noqa: F811
    asker = Asker(root, engine)

    async def scenario() -> None:
        await asker.governs(REGISTRY)
        tools = f"{folder(root, 'Books', 'Equipment')}planes.md"
        plain = f"{folder(root, 'Books')}plain.md"
        guide = f"{folder(root, 'Field Guides', 'Workshop')}saws.md"
        await put(root, {tools: source("book", "equipment"), plain: source("book"), guide: source("field-guide", "workshop")})
        for shape, path, args, expected in (
            ("both", tools, {"source_kind": "book", "domain": "equipment"}, ("book", "equipment")),
            ("kind only", tools, {"source_kind": "book"}, ("book", None)),
            ("domain only", tools, {"domain": "equipment"}, (None, "equipment")),
            ("an alias of a kind", tools, {"source_kind": "Books"}, ("book", None)),
            ("a label", tools, {"domain": " EQUIPMENT "}, (None, "equipment")),
            ("wide letters", tools, {"domain": "Ｅｑｕｉｐｍｅｎｔ"}, (None, "equipment")),
            ("a kind of a page without a domain", plain, {"source_kind": "book"}, ("book", None)),
            ("a kind and a domain of the vault", guide, {"source_kind": "guides", "domain": "Bench"},
             ("field-guide", "workshop")),
        ):
            reply = await asker.same(shape, path, **args)
            assert (reply["proposed_kind"], reply["proposed_domain"]) == expected, shape
            assert reply["destination"] == path and not reply["relocation_required"], shape
            assert list(reply)[-1] == "refusal_scope", shape
        if base(root):
            # The folder that is there stands for the domain, however it is spelled.
            lower = f"{base(root)}Sources/Papers/equipment/a.md"
            await put(root, {lower: source("paper", "equipment")})
            assert (await asker.same("the folder in small letters", lower, domain="equipment"))["destination"] == lower
            (root / f"{base(root)}Sources/Papers/Equipment tools").mkdir()
            assert (await asker.same("another folder", lower, domain="equipment"))["destination"] == lower
            shutil.rmtree((root / lower).parent)
            stored = await asker.same("a folder that the store alone holds", lower, domain="equipment")
            assert stored["destination"] == lower
            (root / f"{base(root)}Sources/Papers/EQUIPMENT").mkdir()
            await asker.refused("two folders for one domain", "page_unported", lower, domain="equipment")
        unusable = f"{folder(root, 'Books')}unusable.md"
        await put(root, {unusable: source("book", "'2024'")})
        assert (await asker.same("a domain that is no key", unusable, source_kind="book"))["destination"] is None
        await put(root, {unusable: source("'2024'", "equipment")})
        assert (await asker.same("a kind that is no key", unusable, domain="equipment"))["destination"] is None
        # A damaged registry gives no place to a domain of the caller, and leaves that of the page.
        await asker.governs(REGISTRY + "  gardens: {label: Twice}\n")
        assert (await asker.same("a damaged registry, a domain", tools, domain="equipment"))["destination"] is None
        assert (await asker.same("a damaged registry, a kind", tools, source_kind="book"))["destination"] == tools
        await asker.governs("- not a mapping\n")
        assert (await asker.same("no registry at all", tools, source_kind="book"))["destination"] == tools
        assert len(asker.served) >= 12

    run(scenario)


def linking(root: Path, path: str) -> dict[str, str]:  # noqa: F811
    """One page for each way to link to the source, and not in the order of their paths."""
    name, below = Path(path).stem, path.removeprefix(base(root)).removesuffix(".md")
    notes, evidence = f"{base(root)}Notes/", f"{base(root)}Evidence/"
    return {
        f"{notes}z-name.md": note(f"[[{name}]]\n"),
        f"{notes}a-path.md": note(f"[[{below}]] and once more [[{below}|the planes]].\n"),
        f"{notes}m-whole.md": note(f"[[{path}]] [[{base(root)}{below}#Soles]]\n"),
        f"{notes}field.md": note("Nothing.\n", more=f"source: '[[{below}]]'\n"),
        f"{notes}bare field.md": note("Nothing.\n", more=f"source: {below}\n"),
        f"{notes}title.md": note("[[A page about planes]]\n"),
        f"{notes}code.md": note(f"```\n[[{below}]]\n```\n\nand `[[{name}]]`\n"),
        f"{notes}case.md": note(f"[[{name.upper()}]] [[{below.lower()}]]\n"),
        f"{notes}two.md": note(f"- uses [[{name}]] [[z-name]]\n- uses [[z-name]] [[{name}]]\n"),
        f"{evidence}Tools/kept.md": note(f"[[{name}#Soles]]\n"),
        f"{evidence}Tools/also kept.md": note(f"[[{below}.md]] [[{name}]]\n"),
        f"{base(root)}Sources/Books/index.md": note(f"[[{below}]]\n"),
        f"{base(root)}Sources/Books/reader.md": source(body=f"\n[[{name}]] [[ {below} ]]"),
    }


def test_the_pages_that_link_here_are_counted_as_python_counts_them(root, engine):  # noqa: F811
    asker = Asker(root, engine)

    async def scenario() -> None:
        path = f"{folder(root, 'Books', 'Equipment')}smoothing planes.md"
        alone = source("book", "equipment")
        await put(root, {path: alone})
        assert (await asker.same("no page", path))["references"] == 0
        for at, (rel, text) in enumerate(linking(root, path).items(), 1):
            await put(root, {rel: text})
            await asker.same(f"{at} pages, the last one {rel}", path)
            await asker.same(f"{at} pages and a value, the last one {rel}", path, source_kind="book", domain="equipment")
        reply = await asker.same("a value", path, source_kind="book", domain="equipment")
        assert reply["references"] > 12 and not reply["referrers"]["rewritten"]
        assert {form: len(pages) for form, pages in reply["referrers"]["append_only_unchanged"].items()} == {
            "basename": 3, "path": 2}
        # A page that links to itself is none of them, and a second page of the name takes the bare links away.
        await put(root, {path: source("book", "equipment", body="\n[[smoothing planes]]\n")})
        assert (await asker.same("a link to itself", path))["references"] == reply["references"]
        await put(root, {f"{base(root)}Notes/Shelf/smoothing planes.md": note("Another one.\n")})
        fewer = await asker.same("a name that two pages have", path, source_kind="book")
        assert 0 < fewer["references"] < reply["references"]
        # An earlier place of the page gives no link to it.
        old = f"{base(root)}Sources/Papers/jointers.md"
        await put(root, {path: source("book", "equipment", more=f"moved_from:\n- path: {old}\n"),
                         f"{base(root)}Notes/old.md": note(f"[[{old.removesuffix('.md')}]]\n")})
        assert (await asker.same("a link to an earlier place", path))["references"] == fewer["references"]
        assert len(asker.served) > 25

    run(scenario)


def test_a_correction_that_moves_the_source_names_each_page_it_changes(root, engine):  # noqa: F811
    asker = Asker(root, engine)

    async def scenario() -> None:
        path = f"{folder(root, 'Books', 'Equipment')}smoothing planes.md"
        below = path.removeprefix(base(root))
        notes = f"{base(root)}Notes/"
        await put(root, {path: source("book", "equipment")})
        await asker.governs(REGISTRY)
        values = {"source_kind": "guides", "domain": "bench"}
        place = f"{folder(root, 'Field Guides', 'Workshop')}smoothing planes.md"
        alone = await asker.same("no page", path, **values)
        assert (alone["destination"], alone["relocation_required"]) == (place, True) and alone["preview_digest"]
        for shape, change in {
            "kind only": {"source_kind": "paper"}, "domain only": {"domain": "travel"},
            "the replacement of an old domain": {"domain": "plots"}, "an old domain without one": {"domain": "sheds"},
        }.items():
            reply = await asker.same(shape, path, **change)
            assert reply["relocation_required"] is bool(base(root) or "source_kind" in change), shape
        assert (await asker.same("the replacement", path, domain="plots"))["proposed_domain"] == "gardens"

        captured = f"{base(root)}Evidence/Tools/also kept.md"
        reader = f"{base(root)}Sources/Books/reader.md"
        plain = {reader: source(body="\n[[smoothing planes]]\n")}
        for rel, text in {**linking(root, path), **plain}.items():
            if rel != captured:
                await put(root, {rel: text})
                await asker.same(f"with {rel}", path, **values)
        mentions = {
            f"{notes}says.md": note(f"See {below}, on the shelf.\n"),
            f"{notes}says whole.md": note(f"A code span: `{path}`.\n"),
            f"{notes}says in a link.md": note(f"[planes]({below}#Soles)\n"),
            f"{notes}says in its header.md": note("Nothing.\n", more=f"file: {below}\n"),
            f"{notes}says another.md": note(f"{below}.bak and old/{below} and {below}-2 and x{below}\n"),
            f"{notes}says an address.md": note(f"https://example.org/?at={below}\n"),
            f"{notes}says it in capitals.md": note(f"{below.upper()}\n"),
            f"{notes}says both.md": note(f"[[{below}]] is {below}\n"),
            f"{notes}Shelf/index.md": note(f"See {below}.\n"),
            f"{notes}says in a fence.md": note(f"```\n{below}\n```\n"),
            f"{base(root)}Evidence/Tools/told.md": note(f"It was at {below} then.\n"),
            f"{base(root)}Sources/Books/told too.md": source(body=f"\n[[smoothing planes]] at {below}\n"),
        }
        for rel, text in mentions.items():
            await put(root, {rel: text})
            await asker.same(f"with {rel}", path, **values)
        whole = await asker.same("every page", path, **values)
        rewritten, unchanged = whole["referrers"]["rewritten"], whole["referrers"]["append_only_unchanged"]
        for name in ("a-path", "m-whole", "field", "says", "says whole", "says in a link", "says both", "says in a fence"):
            assert f"{notes}{name}.md" in rewritten, name
        for name in ("z-name", "code", "says in its header", "says another", "says an address", "says it in capitals"):
            assert f"{notes}{name}.md" not in rewritten, name
        assert f"{base(root)}Sources/Books/index.md" in rewritten
        assert set(unchanged) == {"basename", "mention"} and len(unchanged["mention"]) == 2
        assert whole["preview_digest"] == alone["preview_digest"]

        # The governed pointer write would change a captured page, so its digest is Python's.
        for rel, text in {captured: note(f"[[{below}]]\n"), reader: source(body=f"\n[[{path}|x]]\n")}.items():
            await put(root, {rel: text})
            await asker.refused(f"a captured page that links by the path, {rel}", "citations", path, **values)
            assert (await asker.same("and the source stays", path, source_kind="book"))["destination"] == path
            await put(root, {rel: note("Nothing.\n")})
        await asker.same("without them", path, **values)

        # The source names itself, and its new place is taken.
        await put(root, {path: source("book", "equipment", body=f"\n[[{below}]]\n")})
        itself = await asker.same("a link to itself", path, **values)
        assert [refusal["code"] for refusal in itself["refusals"]] == ["APPEND_ONLY"] and "preview_digest" not in itself
        await put(root, {place: source("field-guide")})
        both = await asker.same("and a place that is taken", path, **values)
        assert [refusal["code"] for refusal in both["refusals"]] == ["APPEND_ONLY", "DEST_EXISTS"]
        await put(root, {path: source("book", "equipment", body=f"\n`[[{below}]]` [[smoothing planes]] {below}\n")})
        taken = await asker.same("a place that is taken", path, **values)
        assert [refusal["code"] for refusal in taken["refusals"]] == ["DEST_EXISTS"]
        assert len(asker.served) > 30

    run(scenario)


def test_a_place_is_taken_only_by_a_page_of_the_same_spelling(root, engine):  # noqa: F811
    asker = Asker(root, engine)

    async def scenario() -> None:
        books, papers = folder(root, "Books"), folder(root, "Papers")
        composed = unicodedata.normalize("NFC", "café.md")
        await put(root, {f"{books}planes.md": source(), f"{books}{composed}": source()})
        await put(root, {f"{papers}Planes.md": source("paper"),
                         f"{papers}{unicodedata.normalize('NFD', composed)}": source("paper")})
        for shape, name in {"another letter case": "planes.md", "another form of a letter": composed}.items():
            reply = await asker.same(shape, f"{books}{name}", source_kind="paper")
            assert reply["destination"] == f"{papers}{name}" and not reply["refusals"], shape
        # A file that the store does not hold takes no place.
        await put(root, {f"{books}rasps.md": source()})
        (root / f"{papers}rasps.md").write_text(source("paper"), encoding="utf-8")
        assert (await asker.same("a file beside the store", f"{books}rasps.md", source_kind="paper"))["preview_digest"]

    run(scenario)


def test_a_move_that_only_python_can_tell(root, engine):  # noqa: F811
    asker = Asker(root, engine)

    async def scenario() -> None:
        books, notes = folder(root, "Books"), f"{base(root)}Notes/"
        path, to = f"{books}planes.md", {"source_kind": "paper"}
        below = path.removeprefix(base(root))
        await put(root, {path: source(), f"{notes}a.md": note(f"[[{below}]]\n")})
        assert (await asker.same("before", path, **to))["referrers"]["rewritten"] == [f"{notes}a.md"]
        beside = {
            "the file that the page stands for": "planes", "a page of notes": "planes-notes.md",
            "an older page of a kept file": "planes.md.md",
        }
        for shape, name in beside.items():
            file = root / f"{books}{name}"
            file.write_text("Oak.\n", encoding="utf-8")
            await asker.refused(shape, "page_unported", path, **to)
            assert (await asker.same(f"{shape}, and no move", path, source_kind="book"))["destination"] == path
            file.unlink()
        for name in ("planes-notes.md", "planes.md.md"):
            await put(root, {f"{books}{name}": source()})
            await asker.refused(name, "page_unported", f"{books}{name}", **to)
        single = f"{books}rasps.md"
        await put(root, {single: source(), f"{notes}says.md": note(f"At {books}rasps.md.\n")})
        assert (await asker.same("a mention", single, **to))["referrers"]["rewritten"] == [f"{notes}says.md"]
        longer = root / f"{books}rasps.md copy"
        longer.write_text("Oak.\n", encoding="utf-8")
        await asker.refused("a longer name beside it", "page_unported", single, **to)
        longer.unlink()
        said = f"{single.removeprefix(base(root))}"
        for shape, text in {
            "a record of an origin, and the path": note(f"<!-- exomem-origin {said} --> {said}\n"),
            "a record of an origin with a link": note(f"[[{said}]] <!-- exomem-origin x -->\n"),
            "carriage returns": note(f"[[{said}]]\n").replace("\n", "\r\n"),
            "an address with letters of another script": note(f"https://é.example/?at={said}\n"),
        }.items():
            await put(root, {f"{notes}odd.md": text})
            await asker.refused(shape, "page_unported", single, **to)
        await put(root, {f"{notes}odd.md": note(f"<!-- exomem-origin {said} -->\n")})
        await asker.same("only a record of an origin has the path", single, **to)
        frame = await asyncio.to_thread(frame_of, root)
        ours = frame["state"]["reclass"]
        for reason, change in (
            ("index_missing", {"searchable": False}), ("page_unported", {"originals_apart": True}), ("page_unported", {"shuts": True}),
        ):
            state = {**frame["state"], "reclass": {**ours, "moves": {**ours["moves"], **change}}}
            assert (await asker.reply(single, {"state": state}, **to)).reason == reason
        # Python refuses a move out of a protected folder and into one, and names the rule.
        assert ours["moves"]["shuts"] is False
        rules = access.access_config_path(root)
        rules.write_text("readonly: [Sources/Books]\n", encoding="utf-8")
        assert read_engine_reclass_state.reclass_frame_state(root)["moves"]["shuts"] is True
        rules.unlink()

    run(scenario)


def test_more_pages_than_one_call_looks_at_are_python_s(root, engine):  # noqa: F811
    asker = Asker(root, engine)

    async def scenario() -> None:
        path, most = f"{folder(root, 'Books')}planes.md", reclassification_preview._INLINE_CANDIDATES  # noqa: SLF001
        await put(root, {path: source()})
        pages = {f"{base(root)}Notes/Rack/{at:03}.md": note("[[planes]]\n") for at in range(most)}
        await put(root, pages)
        assert (await asker.same("as many as there may be", path, source_kind="book"))["references"] == most
        await put(root, {f"{base(root)}Notes/one more.md": note("[[planes]]\n")})
        await asker.refused("one more", "citations", path, source_kind="book")

    run(scenario)


def test_what_the_engine_gives_back(root, engine):  # noqa: F811
    asker = Asker(root, engine)

    async def scenario() -> None:
        books = folder(root, "Books")
        path = f"{books}planes.md"
        await put(root, {path: source()})
        await asker.governs(REGISTRY)
        await asker.same("before", path)
        for shape, reason, args in (
            ("a run of a preview", "args_unported", {"preview_run_id": "a"}),
            ("the next page of one", "args_unported", {"cursor": "a", "preview_run_id": "a"}),
            ("another argument", "args_unported", {"reason": "because"}),
            ("a value that is no text", "args_unported", {"source_kind": 7}),
            ("an empty kind", "args_unported", {"source_kind": ""}),
            ("a kind that is no key", "args_unported", {"source_kind": "../.."}),
            ("a kind of nobody", "args_unported", {"source_kind": "zine"}),
            ("nearly a kind", "args_unported", {"source_kind": "bok"}),
            ("a domain of nobody", "args_unported", {"domain": "harbours"}),
            ("a name of a device", "args_unported", {"domain": "nul"}),
            ("letters that the engine cannot spell", "page_unported", {"domain": "鉋"}),
            ("a kind that says that nobody chose", "args_unported", {"source_kind": "unclassified"}),
            ("the old one of these", "args_unported", {"source_kind": "other"}),
            ("a kind that only the server files", "args_unported", {"source_kind": "episode"}),
            ("a very long value", "page_unported", {"domain": "a" * 300}),
        ):
            await asker.refused(shape, reason, path, **args)
        recap = f"{folder(root, 'Episodes')}talk.md"
        await put(root, {recap: source("episode")})
        await asker.same("a recap without a value", recap)
        await asker.refused("a recap with a value", "args_unported", recap, domain="equipment")
        for shape, other in {
            "no path": "", "no page": f"{books}gone.md", "a note": f"{base(root)}Notes/a.md",
            "out of the vault": "../planes.md", "another case of the path": path.replace("planes", "Planes"),
            "another ending": path.replace(".md", ".MD"), "a way round": path.replace("Books/", "Books/../Books/"),
            "a folder": books,
        }.items():
            await asker.refused(shape, "name_unresolved", other)
        composed = unicodedata.normalize("NFC", f"{books}café.md")
        await put(root, {composed: source()})
        await asker.same("a composed name", composed)
        await asker.refused("a decomposed name", "name_unresolved", unicodedata.normalize("NFD", composed))

        # Pages that the engine does not read as Python does.
        odd = f"{books}odd.md"
        for shape, text in {
            "an anchor": source(more="other: &a x\n"),
            "an alias": source(more="a: &a x\nb: *a\n"),
            "an entry without a colon": source(more="tags\n"),
            "a header that never ends": "---\ntype: source\nsource_type: book\n",
            "an empty header": "---\n---\nText.\n",
            "carriage returns": source().replace("\n", "\r\n"),
            "a mark of the byte order": "\ufeff" + source(),
            "a large page": source(body="\n" + "brass " * 200_000),
        }.items():
            await put(root, {odd: text})
            await asker.refused(shape, "page_unported", odd)
        (root / f"{books}loose.md").write_text(source(), encoding="utf-8")
        await asker.refused("a page beside the store", "name_unresolved", f"{books}loose.md")

        # Who asks, and how.
        frame = await asyncio.to_thread(frame_of, root)
        read, search, ours = (frame["state"][part] for part in ("read", "search", "reclass"))
        for shape, reason, change in (
            ("a second caller", "not_owner", {"principal": {**frame["principal"], "is_owner": False}}),
            ("a caller with a ceiling", "connector_boundary",
             {"principal": {**frame["principal"], "unrestricted": False}}),
            ("a vault of files", "file_mode",
             {"state": {**frame["state"], "read": {**read, "vault": {**read["vault"], "store_mode": False}}}}),
            ("a policy", "governance",
             {"state": {**frame["state"], "read": {**read, "vault": {**read["vault"], "policy_empty": False}}}}),
            ("a preview that a job makes", "file_mode", {"state": {**frame["state"], "reclass": {**ours, "managed": True}}}),
            ("no vocabulary", "registry_skew",
             {"state": {**frame["state"], "reclass": {**ours, "registry": {"overlays": [], "taxonomy": None}}}}),
            ("a registry of another moment", "registry_skew", {"state": {**frame["state"], "reclass": {
                **ours, "registry": {**ours["registry"], "overlays": [
                    {**overlay, "sha256": "0" * 64} for overlay in ours["registry"]["overlays"]]}}}}),
            ("a reply that is too long", "page_unported", {"state": {**frame["state"], "reclass": {
                **ours, "limits": {**ours["limits"], "reply_bytes": 100}}}}),
            ("no state", "bad_frame", {"state": {"read": read, "search": search}}),
        ):
            reply = await asker.reply(path, change)
            assert (reply.reason, reply.reply) == (reason, None), shape

        # A page that waits for its rows, and a call that has no time.
        with closing(sqlite3.connect(connection.store_path(root))) as store:
            store.execute(
                "INSERT INTO store_derivation_queue(path, revision, operation, queued_at, failed_code, retry_at) "
                "VALUES(?, 1, 'derive', '2026-08-01T00:00:00Z', 'DERIVE_FAILED', '9999-12-31T00:00:00Z')",
                (f"{books}odd.md",))
            store.commit()
            await asker.refused("a page that waits for its rows", "derivation_behind", path)
            store.execute("DELETE FROM store_derivation_queue")
            store.commit()
        looks = asker.socket.with_name("looks")
        looks.write_text("4", encoding="utf-8")
        await asker.refused("no time", "deadline", path)
        looks.unlink()
        await asker.same("time again", path)

    run(scenario)


def test_a_policy_that_comes_while_the_call_runs_stops_the_reply(root, engine):  # noqa: F811
    asker = Asker(root, engine)

    async def scenario() -> None:
        kept = folder(root, "Books", "Equipment")
        path = f"{kept}planes.md"
        await put(root, {path: source("book", "equipment")})
        await asker.same("before", path, domain="equipment")
        # The engine looks for the folder of the domain among these, and holds their folder open meanwhile.
        parent = root / f"{base(root)}Sources/Books"
        for at in range(3000):
            (parent / f"empty {at}").mkdir()
        descriptors, came = Path(f"/proc/{asker.process.pid}/fd"), threading.Event()
        tombstones = policy.governance_root(root) / lifecycle.TOMBSTONE_DIR

        def interfere() -> None:
            until = time.monotonic() + 60
            while time.monotonic() < until:
                for descriptor in descriptors.iterdir():
                    try:
                        is_open = os.readlink(descriptor) == str(parent)
                    except OSError:
                        continue
                    if is_open:
                        os.kill(asker.process.pid, signal.SIGSTOP)
                        tombstones.mkdir(parents=True)
                        os.kill(asker.process.pid, signal.SIGCONT)
                        came.set()
                        return

        frame = await asyncio.to_thread(frame_of, root)
        thread = threading.Thread(target=interfere)
        thread.start()
        reply = await asyncio.to_thread(
            lambda: asker.client.request("reclass", {"path": path, "domain": "equipment"}, **frame))
        await asyncio.to_thread(thread.join)
        assert came.is_set(), "the engine never opened the folder"
        assert (reply.status, reply.reason, reply.reply) == ("not_served", "governance", None)
        tombstones.rmdir()
        await asker.same("after", path, domain="equipment")

    run(scenario)
