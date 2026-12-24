"""The engine exports a pack as Python does, or hands the call back before anything is written.

The first tests put each call to both on one vault of files: the reply is the same text, and the zip has the same files in
the same order with the same bytes. `write_conformance` then compares the saves of the service, rows and files.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_pack_export.py``.
"""

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import unicodedata
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent.parent / "benchmarks"))

from conftest import _drain_background_threads  # noqa: E402
from test_latency_gate import _seed_freshness_live  # noqa: E402
from test_note_plans import binary  # noqa: E402, F401
from write_conformance import cli, served  # noqa: E402

from evermatter import (  # noqa: E402
    context_catalogue,
    epistemic_graph,
    freshness,
    init,
    kbdir,
    memory_refs,
    save_state_packs,
    vault,
    working_set_index,
    working_set_runtime,
)
from evermatter.cli_ops import OpError  # noqa: E402
from evermatter.domain_packs import export_checks, operations, record  # noqa: E402
from evermatter.domain_packs import install as pack_install  # noqa: E402
from evermatter.domain_packs import plan as pack_plan  # noqa: E402
from evermatter.governance.principal import owner_principal, request_scope  # noqa: E402

pytestmark = pytest.mark.timeout(900)

OWNER, ALIAS, OTHER = "Copper Lantern", "Grand Lamplighter", "Silver Thimble"
PLANE_ID, SHELF_ID = "0f8fad5b-d9cb-469f-a165-70867728950e", "7c9e6679-7425-40de-944b-e07fc1f90ae7"


class Bench:
    """One vault of files, and each call with what Python made of it."""

    def __init__(self, root: Path, folder: Path) -> None:
        self.root, self.folder = root, folder
        self.calls: list[dict[str, Any]] = []
        self.expected: list[tuple[str, Any, bytes | None]] = []
        self.then: list[str] = []

    def zipped(self, pack: str, version: str = "1.0.0") -> Path:
        return self.root / record.export_rel(pack, version)

    def write(self, page: str, text: str) -> str:
        """Write a page below the managed folder, and return its path in the vault."""
        path = kbdir.managed_join(page)
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_bytes(text.encode())
        return path

    def skill(self, name: str, *, description: str = "Use when a tool is kept.", body: str = "Keep it.\n", more: str = "",
              folder: str | None = None) -> str:
        return self.write(f"Skills/{folder or name}/SKILL.md", f"---\nname: {name}\ndescription: {description}\n{more}---\n\n{body}")

    def collection(self, name: str, *, fields: str = "", more: str = "", body: str = "Tools on a shelf.\n",
                   identity: str = SHELF_ID, title: str | None = None) -> str:
        return self.write(f"Records/{name}/_collection.md", (
            f"---\ntype: collection\nexomem_id: {identity}\ntitle: {title or name}\nsemantic_profile: records\n"
            "collection_version: 1\nschema_version: 1\nlifecycle: active\n"
            "storage: {strategy: markdown-items, source: Entries, format_version: 1}\n"
            f"item_schema:\n  natural_key: [tool]\n  fields:\n    tool: {{type: string, required: true}}\n{fields}{more}---\n\n{body}"))

    def entity(self, title: str, more: str = "") -> str:
        return self.write(f"Entities/People/{title}.md",
                          f"---\ntype: entity\nentity_type: person\nstatus: active\n{more}---\n\n# {title}\n\n## Summary\n\nInvented.\n")

    def fold(self) -> None:
        """Bring the published indexes up to the files, as the background upkeep does."""
        _drain_background_threads()
        _seed_freshness_live(self.root)
        epistemic_graph.EpistemicGraphIndex(self.root).rebuild_all()
        checkpoint = freshness.live_recall_checkpoint(self.root, "kb")
        assert checkpoint is not None
        working_set_index.WorkingSetIndex(self.root).rebuild(freshness_stamp=working_set_runtime.name_lookup_stamp(checkpoint))
        context_catalogue.ContextCatalogue(self.root).rebuild()

    def call(self, name: str, *, pack: str = "", accept: Iterable[str] | str | None = None, back: str | None = None,
             **selection: Any) -> dict[str, Any]:
        """Put one export to Python, and keep it for the engine. ``accept`` may be ``all``. ``back`` is the engine's
        reason for a call that it leaves to Python. Every other call has to be answered."""
        pack = pack or f"pack-{len(self.calls)}"
        chosen = {"version": "1.0.0", "title": "Tool shelf", "description": "Keep the tools.", **selection}
        accepted = [] if accept in (None, "all") else list(accept)
        reply = self._python(pack, chosen, accepted)
        if accept == "all":
            accepted = [item["id"] for item in reply["listed"]]
            reply = self._python(pack, chosen, accepted)
        zipped = self.zipped(pack, chosen["version"])
        data = zipped.read_bytes() if zipped.exists() else None
        if data is not None:
            zipped.rename(self.folder / f"{len(self.calls)}.zip")
        self.expected.append((name, {"back": back} if back else reply, None if back else data))
        self.calls.append(self.asked(pack, chosen, accepted))
        return reply

    def _python(self, pack: str, selection: dict[str, Any], accept: list[str]) -> dict[str, Any]:
        try:
            return operations.run(self.root, "export", pack=pack, selection=selection, accept=accept)
        except OpError as error:
            return {"error": f"{error.code}: {error.message}", "listed": [], "refused": [], "status": "error"}

    def asked(self, pack: str, selection: dict[str, Any], accept: list[str], **more: Any) -> dict[str, Any]:
        call = {"operation": "pack.export", "arguments": {"pack": pack, "selection": selection, "accept": accept, **more}}
        state = save_state_packs.export_state(self.root, call)
        if (facts := state["facts"]) is not None:
            # The store owns a collection by its row. The store that the proof makes has one for each manifest here.
            owned = {path: identity for identity, path in self._identities() if path.endswith("_collection.md")}
            named = [item["ref"] if isinstance(item, dict) else item for item in selection.get("collections") or ()]
            facts["collections"] = [{"id": owned[page], "manifest": page} if page in owned else None for page in named]
        return {"args": call, "state": state}

    def _pages(self) -> list[str]:
        return sorted(page.relative_to(self.root).as_posix() for page in self.root.rglob("*") if page.suffix in (".md", ".yaml"))

    def _identities(self) -> list[tuple[str, str]]:
        found = []
        for page in (page for page in self._pages() if page.endswith(".md")):
            try:
                front = vault.parse_frontmatter((self.root / page).read_text(encoding="utf-8"))[0]
            except (vault.FrontmatterError, UnicodeDecodeError):
                continue
            if identity := memory_refs.normalize_id(str(front.get("exomem_id") or front.get("evermatter_id") or "")):
                found.append((identity, page))
        return found

    def vault(self) -> dict[str, Any]:
        identities = self._identities()
        return {"root": str(self.root), "pages": self._pages(), "identities": identities, "then": self.then,
                "collections": [pair for pair in identities if pair[1].endswith("_collection.md")]}

    def made(self, binary: str, calls: Sequence[dict[str, Any]], fault: str = "") -> list[dict[str, Any]] | int:  # noqa: F811
        """What the engine makes of the calls (`src/packs/export.rs`), or the signal that ended it."""
        private = self.folder / "private"
        private.mkdir(exist_ok=True)
        (self.folder / "calls.json").write_text(
            json.dumps({"vault": self.vault(), "calls": calls, "private": str(private)}), encoding="utf-8")
        run = subprocess.run(  # noqa: S603
            [binary, "--ignored", "--exact", "packs::export::proof::answer_the_exports"], timeout=300, capture_output=True,
            text=True, env={**os.environ, "EVERMATTER_EXPORT_CALLS": str(self.folder), "EVERMATTER_EXPORT_FAULT": fault})
        if run.returncode < 0:
            return run.returncode
        assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
        return json.loads((self.folder / "made.json").read_text(encoding="utf-8"))

    def compare(self, binary: str, *, answered: int, saved: int) -> None:  # noqa: F811
        """Every call is answered as Python answered it, and ``saved`` of them leave a zip."""
        made, wrong, zips = self.made(binary, self.calls), [], 0
        assert isinstance(made, list)
        for call, ours, (name, theirs, data) in zip(self.calls, made, self.expected, strict=True):
            arguments = call["args"]["arguments"]
            zipped = self.zipped(arguments["pack"], arguments["selection"]["version"])
            left = zipped.read_bytes() if zipped.exists() else None
            # Text, since two objects are equal whose fields are in another order.
            if "back" in ours and ours != theirs:
                wrong.append(f"{name}: handed back for {ours['back']}")
            elif json.dumps(ours, ensure_ascii=False) != json.dumps(theirs, ensure_ascii=False):
                fields = {**theirs, **ours}.keys()
                wrong.append("\n".join([name, *(f"  {field}\n    python {theirs.get(field)}\n    engine {ours.get(field)}"
                                                for field in fields if theirs.get(field) != ours.get(field))]))
            elif (left is None) != (data is None) or data is not None and opened(left) != opened(data):
                wrong.append(f"{name}: another zip")
            zips += left is not None
        assert not wrong, f"{len(wrong)} of {len(made)} differ\n\n" + "\n".join(wrong)[:6000]
        assert (sum("back" not in ours for ours in made), zips) == (answered, saved)


def opened(data: bytes | None) -> list[tuple[Any, ...]]:
    """All that a zip says of its files but how small it made them."""
    assert data is not None
    with zipfile.ZipFile(io.BytesIO(data)) as held:
        return [(one.filename, one.date_time, one.compress_type, one.create_system, one.create_version, one.extract_version,
                 one.flag_bits, one.external_attr, one.internal_attr, one.extra, one.comment, one.CRC, held.read(one))
                for one in held.infolist()]


@pytest.fixture(params=[kbdir.Layout.NESTED, kbdir.Layout.ROOT], ids=["nested", "root"])
def bench(request, tmp_path, monkeypatch) -> Iterable[Bench]:
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", request.param)
    root = tmp_path / "vault"
    with request_scope(owner_principal(surface="mcp")):
        init.init_vault(root)
        yield Bench(root, tmp_path)


def named(bench: Bench) -> None:
    """The owner's page and the page of another, both in the published indexes."""
    bench.entity(OWNER, f"self: true\naliases: [{ALIAS}, Lampwright, \"Vale\u0301rie-Lampe\"]\n")
    bench.entity(OTHER, "aliases: [Thimble & Sons, \"O'Tool Shed\"]\n")
    bench.fold()


#: One text for each check, with the kinds of finding that Python has for it.
FOUND: dict[str, tuple[str, set[str]]] = {
    "address": ("Read https://tools.example/guide?a=b first", {"url"}),
    "drive": (f"It lies at {chr(92).join(['D:', 'sheds', 'one'])} there", {"vault_path"}),
    "owner": (f"Ask {OWNER} about it", {"owner_name"}),
    "alias": (f"Ask the {ALIAS.lower()} about it", {"owner_name"}),
    "owner joined": ("Ask copper-lantern about it", {"owner_name"}),
    "owner in one word": ("Ask CopperLantern about it", {"owner_name"}),
    "one word": ("Ask Lampwright about it", {"owner_name"}),
    "accents": ("Ask Valérie-Lampe about it", {"owner_name"}),
    "other": (f"Ask {OTHER} about it", {"name"}),
    "other twice": (f"{OTHER} and {OTHER}", {"name"}),
    "link": ("Read [[Notes/A page elsewhere]] first", {"link_outside"}),
}


def quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def test_each_check_finds_its_text_in_each_place_where_text_can_stand(bench, binary):  # noqa: F811
    """A finding that the engine misses lets a name or a path out of the vault. So each text stands in each place, and
    Python's own answer has to hold the finding there."""
    makers: list[tuple[str, set[str], dict[str, Any]]] = []
    for at, (check, (text, kinds)) in enumerate(FOUND.items()):
        name = f"tool-{at}"
        plain = bench.skill(f"{name}-plain")
        places: dict[str, dict[str, Any]] = {
            "body": {"skills": [bench.skill(f"{name}-body", body=f"Keep it.\n\n{text}.\n")]},
            "value": {"skills": [bench.skill(f"{name}-value", description=quoted(text))]},
            "list": {"skills": [bench.skill(f"{name}-list", more=f"tools:\n  - plane\n  - {quoted(text)}\n")]},
            "deep": {"skills": [bench.skill(f"{name}-deep", more=f"shelf:\n  rows:\n    - of: [{quoted(text)}]\n")]},
            "key": {"skills": [bench.skill(f"{name}-key", more=f"shelf:\n  {quoted(text)}: one\n")]},
            "name": {"skills": [bench.write(f"Skills/{name}-name/SKILL.md", f"---\nname: {quoted(text)}\ndescription: A tool.\n---\n\nKeep.\n")]},
            "title": {"skills": [plain], "title": text},
            "description": {"skills": [plain], "description": text},
            "capability": {"skills": [{"ref": plain, "id": "keeper"}], "capabilities": [{
                "id": "shelf", "description": text, "optional": True, "used_by": ["keeper"], "without_it": "None."}]},
            "without": {"skills": [{"ref": plain, "id": "keeper"}], "capabilities": [{
                "id": "shelf", "description": "A shelf.", "optional": False, "used_by": ["keeper"], "without_it": text}]},
            "several lines": {"skills": [bench.skill(f"{name}-lines", more=f"notes: |\n  one\n  {text}\n  three\n")]},
        }
        makers += [(f"{check} in {place}", kinds, given) for place, given in places.items()]
    named(bench)
    for case, kinds, given in makers:
        place = case.rpartition(" in ")[2]
        # A header that YAML writes with a `?` for its key is Python's to write.
        reply = bench.call(case, back="page_unported" if case == "link in key" else None, **given)
        seen = {item["kind"] for item in (*reply["refused"], *reply["listed"])} - {"owner_unchecked", "names_unchecked"}
        # A link counts where a document can hold one: not in a key, and not in what the call says of the pack.
        is_no_link = kinds == {"link_outside"} and place in ("key", "title", "description", "capability", "without")
        assert seen == (set() if is_no_link else kinds), (case, reply)
        if kinds <= {"url", "name"}:
            bench.call(f"{case}, accepted", accept="all", **given)
    # More pages have the name of a skill's file than a lookup of one word reads, and Python says so of each pack here.
    assert all("names_unchecked" in {item["kind"] for item in reply["listed"]} for _, reply, _ in bench.expected if "back" not in reply)
    saved = sum(data is not None for *_, data in bench.expected)
    bench.compare(binary, answered=len(bench.calls) - 1, saved=saved)
    assert saved >= 3 * 11


def test_a_folder_or_an_id_with_a_name_is_found_too(bench, binary):  # noqa: F811
    plain = bench.skill("plane")
    pages = [bench.skill("plane", folder=folder) for folder in (OWNER, OTHER, "Silver_Thimble", "copper.lantern")]
    named(bench)
    for page in pages:
        # A pack takes no part from a folder with a dot, which Python would say after it said this.
        back = "page_unported" if "." in page.removesuffix(".md") else None
        assert bench.call(page, back=back, skills=[page])["status"] != "written"
        bench.call(page, back=back, skills=[{"ref": page, "id": "copper-lantern"}])
    assert bench.call("the id of the pack", pack="silver-thimble", skills=[plain])["listed"]
    # Here every name was looked up.
    assert not any(item["kind"].endswith("_unchecked") for _, reply, _ in bench.expected for item in reply.get("listed", ()))
    bench.compare(binary, answered=len(bench.calls) - 2, saved=0)


#: Spellings of the two names, some of which are found and some not. Both sides have to agree on each.
SPELLINGS = (
    "Copper%20Lantern", "Copper%2520Lantern", "COPPER LANTERN", "copper_lantern", "copper.lantern.md", "Copper\nLantern",
    "Copper  Lantern", "Copper\u00a0Lantern", "Copper\u200bLantern", "Copper\u00adLantern", "xCopperLanternx",
    "Copper Lantern's", "Copper Lanterns", "Lantern, Copper", "Lantern Copper", "`Copper Lantern`", "Copper-\nLantern",
    "<b>Copper Lantern</b>", "Cópper Lantern", "Co\u0301pper Lantern", "ＣＯＰＰＥＲ Lantern", "Copper Lantern Copper Lantern",
    "lampwright", "LAMPWRIGHT", "Lampwright's", "Lampwrights", "lamp wright", "Valerie-Lampe", "vale\u0301rie lampe",
    "VALÉRIE-LAMPE", "ValérieLampe", "valerielampe", "Silver Thimble", "silver thimble", "silver-thimble", "SilverThimble",
    "Silver%20Thimble", "`Silver Thimble`", "# Silver Thimble", "```\nSilver Thimble\n```", "<!-- Silver Thimble -->",
    "[Silver Thimble](x)", "**Silver Thimble**", "Silver\nThimble", "| Silver Thimble | b |", "Thimble & Sons",
    "thimble sons", "ThimbleSons", "O'Tool Shed", "O’Tool Shed", "otoolshed", "O Tool Shed", "Silver Thimble%20", "%C3%A9 %zz %",
    "Silver Thimble\r\nCopper Lantern", "\u0130 Silver Thimble", "ß Copper Lantern", "ﬃ Copper Lantern", "Ǆ Silver Thimble",
    "one\u2028Silver Thimble", "one\u0085Copper Lantern", "http://silver-thimble.example/copper/lantern",
    "mailto:shed@tools.example", "www.tools.example", "shed@tools.example", "//tools.example/a", "ftp://tools.example",
    "10.0.0.1", "tools.example", "https://tools.example/a_(b), and", "<https://tools.example>", "[a](https://tools.example/x)",
    "C:/example/one", "xC:/one", "c:\\example\\one", "C:one", "https:/one", "Ç:/one", "1:/one", "knowledge base/One", "KNOWLEDGE BASE/", "Knowledge  Base/",
    "[[@keeper]]", "[[#Part]]", "[[ ]]", "[[a|b]]", "[[a#b|c]] and [[a]]", "`[[a]]`", "```\n[[a]]\n```", "[[a\nb]]", "[[a]b]]", "![[a.png]]",
)


#: The spellings that Python judges alone: a line end that is no plain one, a percent sign that is no escape, and another's
#: name in a text whose Markdown the engine does not take apart.
PYTHONS = {
    "%C3%A9 %zz %", "Silver Thimble\r\nCopper Lantern", "one\u2028Silver Thimble", "one\u0085Copper Lantern",
    "**Silver Thimble**", "<!-- Silver Thimble -->",
}


def test_the_two_agree_on_each_spelling_of_a_name_an_address_a_path_and_a_link(bench, binary):  # noqa: F811
    pages = [bench.skill(f"tool-{at}", body=f"One {text} two.\n\nThree\n{text}\n", more=f"said: {json.dumps(text)}\n")
             for at, text in enumerate(SPELLINGS)]
    named(bench)
    statuses = {bench.call(repr(text), skills=[page], accept="all", back="page_unported" if text in PYTHONS else None)["status"]
                for text, page in zip(SPELLINGS, pages, strict=True)}
    assert statuses == {"refused", "written"}
    bench.compare(binary, answered=len(SPELLINGS) - len(PYTHONS), saved=sum(data is not None for *_, data in bench.expected))


MARKS = ("private", "[private, sealed]", "[]", "''", "false", "true", "7", "{of: private}", "[1, [2]]", "2026-03-06", "~")
#: The literals of a view, in each form that a view has them in.
VIEWS = (
    "views:\n  open:\n    filters: {tool: plane, count: 3, ratio: 1.5, big: 1e22, small: 1.0e-7, whole: 2.0, lent: true, none: ~}\n",
    "views:\n  open:\n    filters: {tool: [plane, [saw, 2]], day: 2026-03-06, at: 2026-03-06 07:08:09, zone: 2026-03-06T07:08:09.5+02:00}\n",
    "views:\n  open:\n    where:\n      all:\n        - {column: tool, op: eq, value: plane}\n        - {op: in, value: [saw, 'two\n\n          lines']}\n"
    "        - {value: alone}\n        - {column: tool, value: {deep: x}}\n",
    "views:\n  open: {date_from: 2026-03-01, date_to: 2026-03-31, note: plain}\n",
    "views:\n  sums: {sql: 'select 1'}\n",
    "views:\n  sums: {sql: 'select 1'}\n  open: {filters: {tool: plane}}\n",
    "views: {}\n",
)


def test_a_mark_and_a_literal_are_listed_and_a_view_in_sql_stays_at_home(bench, binary):  # noqa: F811
    skills = [bench.skill(f"tool-{at}", more=f"sensitivity: {mark}\n") for at, mark in enumerate(MARKS)]
    shelves = [bench.collection(f"Shelf {at}", more=views, identity=f"00000000-0000-4000-8000-{at:012x}")
               for at, views in enumerate(VIEWS)]
    marked = bench.collection("Marked shelf", more="sensitivity: [private, sealed]\n")
    named(bench)
    kinds = set()
    for text, page in zip(MARKS, skills, strict=True):
        back = "page_unported" if "{" in text or "[2]" in text else None  # Python shows a mapping or a list as its own text
        kinds |= {item["kind"] for item in bench.call(f"mark {text}", back=back, skills=[page])["listed"]}
        bench.call(f"mark {text}, accepted", back=back, skills=[page], accept="all")
    for text, page in zip((*VIEWS, "marked"), (*shelves, marked), strict=True):
        reply = bench.call(text, collections=[page])
        assert reply["status"] in ("needs_acceptance", "written"), (text, reply)
        kinds |= {item["kind"] for item in reply["listed"]}
        bench.call(f"{text}, accepted", collections=[page], accept="all")
    assert {"sensitivity", "view_literal"} <= kinds
    assert all(b"sql" not in (data or b"") for *_, data in bench.expected)
    bench.compare(binary, answered=len(bench.calls) - 4, saved=sum(data is not None for *_, data in bench.expected))


def test_a_caller_accepts_none_one_all_or_an_item_that_is_not_there(bench, binary):  # noqa: F811
    page = bench.skill("plane", body="Read https://tools.example/one and https://tools.example/two.\n", more="sensitivity: private\n")
    named(bench)
    items = [item["id"] for item in bench.call("none", skills=[page])["listed"]]
    assert len(items) == 3
    for accept in (items[:1], items[1:], [*items, "L-00000000"], ["L-00000000"], items[::-1]):
        bench.call(f"accept {accept}", skills=[page], accept=accept)
    assert sorted(reply["status"] for _, reply, _ in bench.expected) == ["needs_acceptance"] * 4 + ["written"] * 2
    bench.compare(binary, answered=6, saved=2)


def added(bench: Bench, entries: Mapping[str, Mapping[str, Any]]) -> None:
    """The vault's own relations: ``entries``, as a save of the registry leaves them."""
    from evermatter import relation_registry, vocabulary
    from evermatter.vocabulary import registry

    snapshot = registry.load(relation_registry.SPEC, bench.root)
    after = registry.apply_delta(relation_registry.SPEC, snapshot, {"upsert": dict(entries)})[0]
    page = vocabulary.registry_spec("relations").overlay(bench.root)
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(relation_registry.SPEC.adapter.render(after), encoding="utf-8")


def test_each_check_finds_its_text_in_an_entry_of_a_registry(bench, binary):  # noqa: F811
    entry = {"parent": "supports", "description": "Is kept beside another tool", "attributes": {"origins": ["semantic_relation"]}}
    entries = {f"vault.tool_{at}": {**entry, "description": text} for at, (text, _) in enumerate(FOUND.values())}
    entries |= {f"vault.list_{at}": {**entry, "aliases": [name]} for at, name in enumerate(("copper_lantern", "silver_thimble"))}
    added(bench, {**entries, "vault.copper_lantern": entry, "vault.beside_silver_thimble": entry, "vault.plain": entry})
    named(bench)
    for at, (check, (_, kinds)) in enumerate(FOUND.items()):
        kinds = kinds - {"link_outside"}  # Python looks for a link in the documents of a pack, and an entry is none
        reply = bench.call(check, vocabulary={"relations": ["vault.plain", f"vault.tool_{at}"]})
        assert kinds <= {item["kind"] for item in (*reply["refused"], *reply["listed"])}, (check, reply)
    for key, kind in (("vault.list_0", "owner_name"), ("vault.list_1", "name"), ("vault.copper_lantern", "owner_name"),
                      ("vault.beside_silver_thimble", "name")):
        reply = bench.call(key, vocabulary={"relations": [key]})
        assert kind in {item["kind"] for item in (*reply["refused"], *reply["listed"])}, (key, reply)
    plain = bench.call("no name", vocabulary={"relations": ["vault.plain"]})
    assert plain["status"] == "written", plain
    bench.call("all of them", accept="all", vocabulary={"relations": [*entries]})
    bench.compare(binary, answered=len(bench.calls), saved=sum(data is not None for *_, data in bench.expected))


def linked(bench: Bench) -> dict[str, str]:
    """A collection, a skill and a registry that name each other, and pages that nobody selects."""
    entry = {"parent": "supports", "description": "Is kept beside another tool, größer: yes",
             "attributes": {"origins": ["semantic_relation", "collection_link"]}}
    added(bench, {"vault.kept_beside": entry, "vault.lent_with": entry})
    fields = (
        "    beside: {type: link, relation: vault.kept_beside}\n"
        "    others: {type: array, items: {type: link, relation: vault.lent_with}}\n"
        f"    of: {{type: string, references: {{collection: {SHELF_ID}}}}}\n"
    )
    skill = kbdir.managed_join("Skills/plane/SKILL.md")
    shelf = bench.collection("Tool shelf", fields=fields, body=f"See [[{skill}]] and [[Skills/plane/SKILL|the skill]].\n",
                             more=f"capture:\n  method: '[[{skill}]]'\n")
    bench.skill("plane", more=f"exomem_id: {PLANE_ID}\nstatus: active\n",
                body="Look in [[Records/Tool shelf/_collection]], [[Records/Tool shelf/_collection.md#Part|part]].\n")
    other = bench.skill("saw", more="exomem_id: 11111111-2222-4333-8444-555555555555\n", body="Another one.\n")
    return {"shelf": shelf, "skill": skill, "other": other}


def test_parts_that_name_each_other_travel_with_their_symbols(bench, binary):  # noqa: F811
    pages = linked(bench)
    named(bench)
    words = {"relations": ["vault.lent_with", "vault.kept_beside"]}
    everything = {"collections": [{"ref": pages["shelf"], "id": "shelf"}], "skills": [pages["skill"]], "vocabulary": words}
    whole = bench.call("all three", accept="all", **everything)
    assert whole["status"] == "written", whole
    packed = zipfile.ZipFile(io.BytesIO(bench.expected[-1][2]))
    assert b"[[@shelf#Part|part]]" in packed.read("skills/plane/SKILL.md") and b"@plane" in packed.read("collections/shelf.md")
    outside = bench.call("without the skill and the words", collections=everything["collections"])
    assert {item["kind"] for item in outside["refused"]} >= {"method_outside", "link_outside", "vocabulary_outside"}
    bench.call("without one word", **{**everything, "vocabulary": {"relations": ["vault.kept_beside"]}})
    bench.call("without the collection", skills=[pages["skill"]], vocabulary=words)
    bench.call("the words alone", vocabulary=words, accept="all")
    bench.call("no word", vocabulary={"relations": []}, accept="all", back="page_unported")
    ids = [("shelf", "shelf"), ("shelf", "plane"), ("a", "plane-2")]
    for one, two in ids:  # the skill takes a number where its name is taken
        bench.call(f"ids {one} {two}", collections=[{"ref": pages["shelf"], "id": one}],
                   skills=[pages["skill"], {"ref": pages["other"], "id": two}], vocabulary=words, accept="all",
                   back="args_unported" if one == two else None)
    bench.compare(binary, answered=len(bench.calls) - 2, saved=sum(data is not None for *_, data in bench.expected))


def test_a_reference_that_leaves_the_selection_is_a_finding(bench, binary):  # noqa: F811
    pages = linked(bench)
    other = "99999999-8888-4777-8666-555555555555"
    forms = {
        "another collection": f"    a: {{type: string, references: {{collection: {other}}}}}\n",
        "a selected one by its reference": f"    a: {{type: string, references: {{collection: 'exomem://memory/{SHELF_ID}'}}}}\n",
    }
    made = {name: bench.collection(f"Shelf {at}", fields=fields, identity=f"00000000-0000-4000-8000-{at:012x}")
            for at, (name, fields) in enumerate(forms.items())}
    methods = {method: bench.collection(f"Method {at}", more=f"capture: {{method: {method}}}\n", identity=f"00000000-0000-4000-8000-{at:012x}")
               for at, method in enumerate(["plane", "'[[Skills/saw/SKILL]]'", "Skills/plane/SKILL.md", "'@plane'"], 100)}
    named(bench)
    kinds = set()
    for name, page in {**made, **methods}.items():
        reply = bench.call(name, collections=[page, pages["shelf"]], skills=[pages["skill"]])
        kinds |= {item["kind"] for item in reply["refused"]}
    assert {"reference_outside", "method_outside"} <= kinds
    bench.compare(binary, answered=len(bench.calls), saved=0)


def test_a_call_that_python_refuses_or_reads_otherwise_goes_back(bench, binary):  # noqa: F811
    pages = linked(bench)
    skill, shelf = pages["skill"], pages["shelf"]
    big = bench.skill("big", body="x" * (256 << 10))
    twice = bench.skill("twice", more="tool: a\ntool: b\n")
    bare = bench.write("Skills/bare/SKILL.md", "No header.\n")
    numbers = bench.skill("numbers", more="ratio: .nan\n")
    source = bench.write("Sources/SKILL.md", "---\nname: caught\n---\n\nText.\n")
    note = bench.write("Notes/Insights/Plane care.md", "---\ntype: insight\n---\n\nText.\n")
    named(bench)
    good = {"id": "shelf", "description": "A shelf.", "optional": True, "used_by": ["plane"], "without_it": "None."}
    asked: list[tuple[dict[str, Any], str]] = [
        ({}, "args_unported"), ({"skills": []}, "args_unported"), ({"skills": None, "collections": None}, "args_unported"),
        ({"skills": [skill], "version": "1.0"}, "args_unported"), ({"skills": [skill], "version": "２.０.０"}, "args_unported"),
        ({"skills": [skill], "version": "1.0.0\n"}, "args_unported"), ({"skills": [skill], "title": " "}, "args_unported"),
        ({"skills": [skill], "colour": "red"}, "args_unported"), ({"skills": [""]}, "args_unported"),
        ({"skills": [{"id": "a"}]}, "args_unported"), ({"skills": [{"ref": skill, "id": "A b"}]}, "args_unported"),
        ({"skills": [{"ref": skill, "id": "keeper\n"}]}, "args_unported"), ({"skills": skill}, "args_unported"),
        ({"skills": [skill] * 65}, "args_unported"), ({"vocabulary": {"no-such": []}}, "args_unported"),
        ({"vocabulary": {"relations": ["supports"]}}, "args_unported"), ({"vocabulary": {"relations": ["vault.gone"]}}, "args_unported"),
        ({"vocabulary": ["relations"]}, "args_unported"), ({"vocabulary": {"relations": "vault.kept_beside"}}, "args_unported"),
        *(({"skills": [skill], "capabilities": [{**good, **change}]}, "args_unported") for change in (
            {"id": " "}, {"description": " "}, {"optional": "yes"}, {"used_by": ["saw"]}, {"used_by": "plane"}, {"more": 1}, {"without_it": None})),
        ({"skills": [skill], "capabilities": [good, good]}, "args_unported"),
        *(({"skills": [page]}, "page_unported") for page in (
            big, numbers, source, note, "Skills/none/SKILL.md", "plane", "exomem://memory/99999999-8888-4777-8666-555555555555")),
        ({"collections": [note]}, "page_unported"), ({"collections": ["Tool shelf"]}, "page_unported"),
    ]
    for selection, back in asked:
        reply = bench.call(str(selection)[:200], back=back, **selection)
        assert "error" in reply, (selection, reply)
    # What Python reads and the engine leaves to it.
    for page in (twice, bare):
        bench.call(page, back="page_unported", skills=[page])
    bench.call("an entity of HTML", back="page_unported", skills=[skill], description="Planes &amp; saws.")
    for pack in ("A", "a b", "pack\n", ""):
        bench.expected.append((repr(pack), {"back": "args_unported"}, None))
        bench.calls.append(bench.asked(pack, {"version": "1.0.0", "title": "T", "description": "D", "skills": [skill]}, []))
    fine = {"version": "1.0.0", "title": "T", "description": "D", "collections": [shelf], "skills": [skill]}
    bench.expected.append(("to", {"back": "args_unported"}, None))
    bench.calls.append(bench.asked("fine", fine, [], to="/x"))
    for change, back in [({"is_open": False}, "governance"), ({"facts": None}, "page_unported"),
                         ({"facts": {}}, "registry_skew")]:
        call = bench.asked("fine", fine, [])
        bench.expected.append((str(change), {"back": back}, None))
        bench.calls.append({**call, "state": {**call["state"], **change}})
    call = json.loads(json.dumps(bench.asked("fine", fine, [])))
    call["state"]["facts"]["rests_on"][0][1] = "0" * 64  # an overlay that changed after the door read it
    bench.expected.append(("another registry", {"back": "conflict"}, None))
    bench.calls.append(call)
    bench.compare(binary, answered=0, saved=0)


def test_every_character_changes_as_python_changes_it(binary, tmp_path):  # noqa: F811
    """The rules for case, for composed forms and for joined names, over each character that this Python knows: alone,
    between two letters, and after a letter that takes an accent."""
    from evermatter import working_set_index as names

    known = [chr(code) for code in range(0x110000) if unicodedata.category(chr(code)) not in ("Cn", "Cs", "Co")]
    assert len(known) > 100_000
    # The ideographs and the syllables have one rule for all, and the ends of their ranges show it.
    known = [one for one in known if not ("\u3401" <= one <= "\u4dbe" or "\u4e01" <= one <= "\u9ffe" or one >= "\U00020001"
                                          and unicodedata.category(one) == "Lo" and not unicodedata.decomposition(one))]
    texts = [text for one in known for text in (one, f"a{one}b C", f"e{one}")]
    (tmp_path / "texts.json").write_text(json.dumps(texts), encoding="utf-8")
    subprocess.run(  # noqa: S603
        [binary, "--ignored", "--exact", "packs::checks::proof::read_the_texts"], check=True, timeout=300, capture_output=True,
        env={**os.environ, "EVERMATTER_EXPORT_CALLS": str(tmp_path)})
    made = json.loads((tmp_path / "read.json").read_text(encoding="utf-8"))
    wrong, alone = [], 0
    for text, ours in zip(texts, made, strict=True):
        kept, places = export_checks._squash(text)  # noqa: SLF001
        theirs = [export_checks._as_words(text), kept, places, names.normalize(text),  # noqa: SLF001
                  [export_checks._variants(text), [*export_checks._name_prefixes(text)]]]  # noqa: SLF001
        alone += ours[4] is None
        if ours != (theirs if ours[4] is not None else [*theirs[:4], None]):
            wrong.append((text, theirs, ours))
    assert not wrong, (len(wrong), wrong[:20])
    assert alone == 1  # `a&b`, which could be a named character of HTML


#: Headers whose every value the writer has to give the bytes that Python gives it.
HEADERS = (
    "whole: 7\nbelow: -3\nround: 1_000\nhex: 0x1F\nold: 017\nhalf: 0.5\nbig: 1.0e+22\nsmall: 1.0e-7\nthird: 0.3333333333333333\n",
    "ok: 'yes'\nday: 2026-03-06\nat: 2026-03-06 07:08:09\nzone: 2026-03-06T07:08:09+02:00\nlike: '2026-03-06'\nnone: ~\nlent: true\n",
    "empty: {}\nnothing: []\nblank: ''\ndeep: {a: {b: [{c: 1, d: []}, [x, [y]]]}}\nrows:\n- - a\n  - b\n- c: d\n",
    "folded: >-\n  a long line that is folded in the page and that the writer has to fold where its own width ends, not before\n  and more\n"
    "literal: |\n  one\n    two\n\n  three\nkept: |+\n  end\n\n",
)


def test_a_header_is_written_with_the_bytes_of_python(bench, binary):  # noqa: F811
    from test_schema_saves import REFUSED, TRAPS

    pages = {repr(more): bench.skill(f"head-{at}", more=more) for at, more in enumerate(HEADERS)}
    plain = [trap for trap in TRAPS if trap not in REFUSED]
    for at, trap in enumerate(plain):
        text = json.dumps(trap)
        pages[repr(trap)] = bench.skill(f"trap-{at}", more=f"said: {text}\nlist: [{text}, {{of: {text}}}]\n")
    for name, page in pages.items():
        reply = bench.call(name, skills=[page], accept="all")
        assert reply["status"] in ("written", "error"), (name, reply)
        bench.call(f"{name} as a title", skills=[page], title=name.strip("'\"") or "T", accept="all")
    kept = {at for at, (_, reply, _) in enumerate(bench.expected) if reply["status"] == "error"}
    made = bench.made(binary, bench.calls)
    back = [at for at, ours in enumerate(made) if "back" in ours]
    # The engine hands back what Python refuses, and two texts more: a sign that only an old YAML quotes, and a line end.
    assert {bench.expected[at][0].removesuffix(" as a title") for at in set(back) - kept} == {repr("%tag"), repr("a\u2028b")}
    assert kept <= set(back)
    for at in back:
        name, _reply, _data = bench.expected[at]
        bench.expected[at] = (name, made[at], None)
    for at, _call in enumerate(bench.calls):  # and the comparison starts from nothing
        zipped = bench.zipped(f"pack-{at}")
        if zipped.exists():
            zipped.rename(bench.folder / f"first-{at}.zip")
    bench.compare(binary, answered=len(made) - len(back), saved=len(made) - len(back))


def left(bench: Bench) -> dict[str, bytes]:
    """Every file beside the exports, and what the engine keeps of its own."""
    folders = (bench.zipped("a").parent, bench.folder / "private/save-core")
    return {f"{folder.name}/{file.name}": file.read_bytes() for folder in folders if folder.exists() for file in folder.iterdir()}


def test_a_process_that_dies_leaves_the_earlier_zip_or_the_whole_new_one(bench, binary):  # noqa: F811
    """The engine settles the file, then gives it its name, then settles the folder. It is killed at each of the two."""
    page = bench.skill("plane")
    first = bench.call("first", pack="shelf", skills=[page], accept="all")
    second = bench.call("second", pack="shelf", skills=[page], accept="all", description="Keep more tools.")
    assert first["status"] == second["status"] == "written"
    new, later = bench.calls
    zipped = bench.zipped("shelf")
    name = f"exports/{zipped.name}"
    assert zipped.parent.name == "exports" and not zipped.exists()

    assert bench.made(binary, [new], "0:die") == -signal.SIGKILL
    assert left(bench) == {}
    assert bench.made(binary, [new], "1:die") == -signal.SIGKILL
    whole = left(bench)
    assert opened(whole.pop(name)) == opened(bench.expected[0][2]) and whole == {}
    earlier = zipped.read_bytes()
    assert bench.made(binary, [new]) == [first]  # the same call again
    assert left(bench) == {name: earlier}

    assert bench.made(binary, [later], "0:die") == -signal.SIGKILL
    after = left(bench)
    assert after.pop(name) == earlier
    assert not [other for other in after if other.startswith("exports/")]  # the new one waits outside the vault
    assert bench.made(binary, [later], "1:die") == -signal.SIGKILL
    now = left(bench)
    assert list(now) == [name] and opened(now[name]) == opened(bench.expected[1][2])
    assert bench.made(binary, [later]) == [second]
    assert left(bench) == now
    assert zipped.stat().st_mode & 0o777 == 0o600


def test_a_write_that_fails_goes_back_and_one_that_is_not_proven_says_so(bench, binary, monkeypatch):  # noqa: F811
    from evermatter import _held_fs_posix

    page = bench.skill("plane")
    first = bench.call("first", pack="shelf", skills=[page], accept="all")
    zipped, call = bench.zipped("shelf"), bench.calls[0]
    assert bench.made(binary, [call], "0:fail") == [{"back": "page_unported"}]
    assert left(bench) == {}
    [unproven] = bench.made(binary, [call], "1:fail")
    earlier = zipped.read_bytes()
    assert opened(earlier) == opened(bench.expected[0][2])
    changed = {"skills": [page], "description": "Keep more tools."}
    accept = [item["id"] for item in first["listed"]]
    later = bench.asked("shelf", {**call["args"]["arguments"]["selection"], **changed}, accept)
    assert bench.made(binary, [later], "0:fail") == [{"back": "page_unported"}]
    assert left(bench) == {f"exports/{zipped.name}": earlier}

    # Python says the same when the folder cannot be settled after the new zip has its name.
    replace, fsync, replaced = _held_fs_posix._replace, _held_fs_posix._fsync, []  # noqa: SLF001

    def renaming(*arguments: Any, **more: Any) -> Any:
        found = replace(*arguments, **more)
        replaced.append(arguments[1] == zipped.name)
        return found

    def failing(descriptor: int) -> Any:
        if any(replaced):
            raise OSError(5, "the fault of the test")
        return fsync(descriptor)

    monkeypatch.setattr(_held_fs_posix, "_replace", renaming)
    monkeypatch.setattr(_held_fs_posix, "_fsync", failing)
    theirs = bench._python("shelf", later["args"]["arguments"]["selection"], accept)  # noqa: SLF001
    monkeypatch.undo()
    assert theirs["status"] == "publication_uncertain" and theirs["durability"] == "unknown"
    [ours] = bench.made(binary, [later], "1:fail")
    assert json.dumps(ours) == json.dumps(theirs)
    assert (unproven["status"], unproven["outcome"]) == (theirs["status"], theirs["outcome"])


def test_a_file_of_another_writer_is_never_replaced(bench, binary):  # noqa: F811
    page = bench.skill("plane")
    bench.call("first", pack="shelf", skills=[page], accept="all")
    zipped, call = bench.zipped("shelf"), bench.calls[0]
    taken = {**call, "taken": str(zipped)}  # it writes its file between the engine's plan and its commit
    assert bench.made(binary, [taken]) == [{"back": "conflict"}]
    assert zipped.read_bytes() == b"Another writer's file."
    assert bench.made(binary, [{**call, "taken": str(zipped)}]) == [{"back": "conflict"}]
    twin = zipped.with_name(zipped.name.upper())
    zipped.rename(twin)
    assert bench.made(binary, [call]) == [{"back": "case_twin"}]
    twin.rename(zipped)
    os.link(zipped, zipped.with_name("other.zip"))
    assert bench.made(binary, [call]) == [{"back": "page_unported"}]
    zipped.unlink()
    zipped.with_name("other.zip").rename(bench.folder / "gone.zip")
    zipped.symlink_to(bench.folder / "gone.zip")
    assert bench.made(binary, [call]) == [{"back": "page_unported"}]
    assert (bench.folder / "gone.zip").read_bytes() == b"Another writer's file."


def test_nothing_binds_the_bytes_of_an_exported_zip(bench, binary, tmp_path, monkeypatch):  # noqa: F811
    """The compressed bytes of the two zips may differ, as `declared.py` says. Python previews and installs both alike."""
    pages = linked(bench)
    words = {"relations": ["vault.lent_with", "vault.kept_beside"]}
    text = "Look at the plane, the saw and the adze, and oil them.\n" * 200
    fields = "    beside: {type: link, relation: vault.kept_beside}\n"  # and no reference, which only a collection store takes
    shelf = bench.collection("Bench shelf", fields=fields, identity=PLANE_ID.replace("0", "1"), body=f"See [[{pages['other']}]].\n")
    skills = [{"ref": bench.skill("adze", body=f"{text}See [[{shelf}]].\n"), "id": "adze"}, {"ref": pages["other"], "id": "saw"}]
    reply = bench.call("all", pack="shelf", collections=[shelf], vocabulary=words, accept="all", skills=skills)
    assert reply["status"] == "written", reply
    assert bench.made(binary, bench.calls) == [reply]
    zips = {"engine": bench.zipped("shelf").read_bytes(), "python": bench.expected[0][2]}
    assert opened(zips["engine"]) == opened(zips["python"])
    plans, installs = {}, {}
    for name, data in zips.items():
        source = tmp_path / "shelf.zip"
        source.write_bytes(data)
        fresh = tmp_path / f"fresh-{name}" / "vault"
        fresh.parent.mkdir()
        init.init_vault(fresh)
        plan = pack_plan.preview(fresh, {"path": str(source)}, None, surface="local")
        assert plan["plan_id"], plan["outcome"]
        plans[name] = plan
        other = zips["python" if name == "engine" else "engine"]
        source.write_bytes(other)  # the plan of one zip installs the other
        installed = pack_install.install(fresh, {"path": str(source)}, None, plan["plan_id"], surface="local")
        installs[name] = [(part["part"], part.get("action")) for part in installed.get("parts", ())]
        assert (fresh / kbdir.managed_join("Skills/adze/SKILL.md")).is_file()
    assert plans["engine"] == plans["python"] and installs["engine"] == installs["python"]


@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
@pytest.mark.parametrize("layout", ["root", "nested"])
def test_the_service_exports_by_the_engine_and_leaves_what_python_does(layout, tmp_path, capsys):
    """The cases of `cases_pack_export`, through the service's own door. A command that never reaches the engine fails."""
    code = cli.main(["--candidate", "served", "--command", "manage_packs", "--layout", layout, "--out", str(tmp_path)])
    told = "\n".join(capsys.readouterr())
    assert code == 0, told[:6000]
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = board["layouts"][layout]["commits"]
    assert made.pop("core") > 0
    assert {name.removeprefix("Python: manage_packs ") for name in made} == {
        # A text that only Python writes as YAML, and a refusal of its own; and two saves that only prepare a case.
        "page_unported", "Python: schema_memory args_unported", "Python: manage_memory_file page_unported"}
    for audit in board["audits"].values():
        assert audit["state"] in ("checked_pages_equal", "no_saves"), audit
