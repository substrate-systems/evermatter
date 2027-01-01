"""List a page's units, and read one unit by its address, through Python and through the built read engine.

A unit's address is what a later edit, link or citation of it uses, so a wrong one sends that edit to another unit. A unit
that a later one replaced, a verdict, a date or a doubt that the engine lost would come back as a plain current fact.
``PYTHONPATH=tests pytest -p conftest native/test_read_units_parity.py``
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import unicodedata
from contextlib import closing

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    INSIGHTS,
    ODD,
    call,
    correction_fixture,
    derived,
    engine_read,
    landed,
    python_read,
    same_reply,
    save,
    vault_root,
)

from evermatter import extraction_parts, read_engine_client, vault
from evermatter import server as server_module
from evermatter.collection_store import connection
from evermatter.semantic_unit_read import PARENT_CONTEXT_MAX_CHARS
from evermatter.vault_store import derivation, rederive
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(400)

SCHEMA = "Knowledge Base/_Schema"
#: The vault's own words: a kind, a category, a relation, and one of each that holds on some pages only.
OVERLAYS = {
    f"{SCHEMA}/semantic-language-registry.yaml": """schema_version: 1
categories:
  harbour_rule: {description: A rule of the harbour, aliases: [quay rule]}
  yard_rule: {description: A rule of one project, scope: {projects: [yard]}}
kinds:
  mooring: {description: Where a boat lies, heading_aliases: [berths], traits: [credence]}
  slipway: {description: A kind of one project, scope: {projects: [yard]}}
""",
    f"{SCHEMA}/relation-registry.yaml": """schema_version: 1
extensions:
  x.retires: {parent: supersedes, description: Retires an earlier view, aliases: [retires]}
""",
}


def identity(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012d}"


def header(number: int, title: str, *more: str) -> str:
    return "\n".join(("---", f"title: {title}", f"exomem_id: {identity(number)}", *more, "---", "", ""))


HARBOUR = f"{INSIGHTS}/Harbour log.md"
RICH = f"{INSIGHTS}/Tide claims.md"
OLD = f"{INSIGHTS}/Old rules.md"
PLAIN = f"{INSIGHTS}/No id tides.md"
EVIDENCE = "Knowledge Base/Evidence/Harbour/Letters/letter.md"
KEPT = "Knowledge Base/Evidence/Harbour/soundings.v2.txt.md"
SOURCE = "Knowledge Base/Sources/Documents/survey.md"
PAGES = {
    f"{INSIGHTS}/Odd scalars.md": ODD,
    HARBOUR: header(1, "Harbour log", "type: insight", "status: active", "updated: 2026-12-21") + """# Harbour log

Лодки плывут к причалу. Café Ünïcode 🌊.

## Observations

- [fact] The quay closes at six ^closes
- [decision] Same words
- [decision] Same words
- [Quay rule, fact] Two kinds, see [[Odd scalars.md]] #tide #log (from the log) ^two-kinds
- [fact] One name ^shared
- [fact] The other unit with that name ^shared
- [unheard of] Ein unbekanntes Wort ^Straße
- [fact] The slipway is shut ^slipway
- [Ｆact] Full width and ½

## Relations

- supports [[Odd scalars]]
""",
    RICH: header(2, "Tide claims", "type: insight", "status: active", "updated: 2026-12-21T10:00:00Z") + """# Tide claims

## Claim: a title that is no kind

- verdict: confirmed

## Claim

- id: opens
- Verdict: Confirmed
- check_by: 2027-01-02
- as-of: 2026-12-01
- as_of precision: month
- until: 2026-12-31
- until_precision: on_or_before
- category: Decision, quay rule
- asserted_by: Ada
- modality: Must
- quantity_value: 3.5
- quantity_unit: m
- quantity_error: 1e-2
- inference_mode: Testimony
- credence: 0.4
- occurred_at: 2026-12-01
- relations: supersedes: [[#closes-early]], x.retires: [[Tide claims#^spring]], no colon, supersedes:
- relations: retires: [[Knowledge Base/Notes/Insights/Tide%20claims.md#neap|the berth]], supports: [[#neap]]
- relations: supersedes: [[Harbour log#^moored]], supersedes: [[#nothing]], supersedes: [[#opens]], unheard_of: [[#spring]]

The north quay opens at [[Odd scalars.md]], not `[[Odd scalars.md]]`. ^inside

- supersedes: [[#moored]]

## Finding

- id: closes-early
- verdict: maybe so
- check_by: 2027-02-30
- as_of: soon
- as_of_precision: month
- until: 2026-01-31
- until_precision: century
- quantity_value: 12
- quantity_error: about 3
- modality: perhaps
- category: decision, decision

It closed early.

## Findings

A block with a name of its own. ^spring

## Berths

- id: neap
- credence: 0.7
- credence_holder: Ada
- credence_basis: the survey
- relations: supersedes: [[#^inside]]

The neap berth may reopen.

## Mooring

- id: moored
- credence: 0.7
- credence_holder: the pilot

No basis, so no number.

## Belief

- credence: Near-certain

## Belief

- credence: near-certain
- credence_holder: Cy

It may be so.

## Timeline

- occurred_at: 2026-12-01T10:30:00+02:00

The tide turned.

## Timeline event

- occurred_at: 2026-12-01T10:30:61

A minute that is not.

## Hypothesis

- category: , fact
- superseded_by: [[#opens]]

A row that names no category.

### Claim

Inside another unit.
""",
    OLD: header(3, "Old rules", "type: insight", "status: Superseded", "superseded_by: ['Harbour log', 7, null]") + """# Old rules

- [fact] It held once ^once
""",
    PLAIN: "---\ntype: insight\ntitle: Nameless berth\nupdated: 2026-12-21\nstatus: 3\nsuperseded_by: Harbour log\n---\n\n- [fact] No id ^Ünit\n- [fact] No name\n",
    EVIDENCE: "---\ntype: evidence\ncreated: 2026-12-21\n---\n\n# Harbour letter\n\n- [fact] See [[Odd scalars.md]] ^seen\n",
    SOURCE: "---\ntype: source\nsource_type: document\ntitle: Quay survey\nstatus: superseded\n---\n\n## Finding\n\nSee [[Odd scalars.md]].\n",
    KEPT: "---\ntype: evidence\n---\n\n- [fact] The page of a kept file ^kept\n",
    # The lines count from the first one where no header stands before them.
    f"{INSIGHTS}/Bare tides.md": "# Bare tides\n\n- [fact] No header ^bare\n\n## Claim\n\nSee [[Odd scalars.md]].\n",
    f"{INSIGHTS}/No units.md": header(4, "No units", "type: insight") + "# No units\n\nWords.\n",
    # A unit at the start, in the middle and at the end of a text longer than what goes with one, and one longer still.
    f"{INSIGHTS}/Long page.md": header(5, "Long page", "type: insight") + "- [fact] First ^first\n\n" + "Вода поднимается.\n\n" * 200
    + "- [fact] Middle ^middle\n\n" + "Вода опускается.\n\n" * 200 + "- [fact] Last ^last\n\n## Claim\n\n"
    + "Длинное утверждение. " * (PARENT_CONTEXT_MAX_CHARS // 10) + "\n\n## Notes\n\n- [fact] Closing ^closing\n",
}


def spelled(name: str) -> dict[str, str]:
    """Links that may name the page `name`. Python folds the letters of both and composes neither."""
    return {"as written": name, "in capitals": name.upper(), "decomposed": unicodedata.normalize("NFD", name),
            "by path": f"{INSIGHTS}/{name}.md", "in small letters": f"notes/insights/{name.lower()}", "of another": f"{name} two"}


#: Pages whose names have letters that fold to others, each with a unit that replaces one for each link in `spelled`.
FOLDED = {
    f"{INSIGHTS}/{name}.md": header(number, f"Fold {number}", "type: insight")
    + "".join(f"- [fact] Named {how} ^old-{at}\n" for at, how in enumerate(spelled(name)))
    + "\n## Claim\n\n- id: new\n- relations: "
    + ", ".join(f"supersedes: [[{link}#old-{at}]]" for at, link in enumerate(spelled(name).values())) + "\n\nThe later view.\n"
    for number, name in enumerate(("Große Quay liste", "Carnet Étiage", "Fahrt Über Quays"), 30)
}
PAGES |= FOLDED
#: The same letters in a page's own name, decomposed.
DECOMPOSED = unicodedata.normalize("NFD", f"{INSIGHTS}/Carnet Étiage deux.md")


def execute(root, *statements: tuple[str, tuple]) -> None:
    with closing(sqlite3.connect(connection.store_path(root), timeout=30)) as store, store:
        for sql, values in statements:
            store.execute(sql, values)


def test_the_units_of_a_page_read_as_python_shows_them(vault_root, engine, monkeypatch):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path)
    engine_client.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def both(**args):
                return (await python_read(client, args, current=vault_root),
                        await asyncio.to_thread(engine_read, engine_client, vault_root, args))

            async def same(shape: str, **args) -> dict:
                oracle, served = await both(**args)
                same_reply(oracle, served, shape)
                return oracle

            async def refused(reason: str, **args) -> dict:
                oracle, served = await both(**args)
                assert (served.status, served.reason, served.reply) == ("not_served", reason, None), args
                return oracle

            for rel, text in {**OVERLAYS, **PAGES}.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in PAGES:
                await derived(vault_root, rel)

            async def every(rel: str) -> dict[str, dict]:
                """The page's units, each also read by its address. By their first words, so that a case can name one."""
                page = await same(f"{rel}: units", page=rel, part="units")
                found = {}
                for unit in page["units"]:
                    one = await same(f"{rel}: {unit['text'][:40]}", page=rel, options={"unit_ref": unit["unit_ref"]})
                    found[unit["text"].splitlines()[0]] = {"listed": unit, **one}
                return found

            units = {rel: await every(rel) for rel in PAGES}
            # What the pages are for: without these the comparison above could agree on nothing.
            log = units[HARBOUR]
            assert len(log) == 6 and "One name" not in log, list(log)
            assert log["Two kinds, see [[Odd scalars]]"]["listed"]["categories"] == ["harbour_rule", "fact"]
            opens, neap = ({row: block["unit"][row] for row in rows} for block, rows in (
                (next(found for text, found in units[RICH].items() if "north quay" in text),
                 ("verdict", "as_of_precision", "until_precision", "quantity_value", "modality", "inference_mode", "credence")),
                (next(found for text, found in units[RICH].items() if "neap berth" in text), ("credence", "kind"))))
            assert opens == {"verdict": "confirmed", "as_of_precision": "month", "until_precision": "on_or_before",
                             "quantity_value": "3.5", "modality": "must", "inference_mode": "testimony", "credence": None}
            assert neap == {"credence": "0.7", "kind": "mooring"}
            replaced = {text for text, found in units[RICH].items() if found["listed"]["superseded_by"]}
            assert len(replaced) == 3, replaced
            for rel in FOLDED:
                replaced = {text.removeprefix("Named ") for text, found in units[rel].items() if found["listed"]["superseded_by"]}
                other = {"of another"} if "ß" in rel else {"of another", "decomposed"}
                assert replaced == set(spelled("")) - other, rel
            await asyncio.to_thread(save, vault_root, DECOMPOSED, header(40, "Fold 40", "type: insight") + "- [fact] One view ^one\n")
            await derived(vault_root, DECOMPOSED)
            await refused("name_unresolved", page=DECOMPOSED, part="units")
            await refused("page_unported", page=f"evermatter://memory/{identity(40)}", part="units")
            assert {found["status"] for found in units[OLD].values()} == {"superseded"}
            assert all("evidence_version" in found for found in units[EVIDENCE].values())
            long = [found["parent_context"] for found in units[f"{INSIGHTS}/Long page.md"].values()]
            assert {(cut["truncated_before"], cut["truncated_after"]) for cut in long} == {
                (False, True), (True, True), (True, False)}

            # An address in each form that a caller may still hold, and those that name no single unit.
            ref = f"evermatter://memory/{identity(1)}"
            closes = log["The quay closes at six"]
            nameless = log["Same words"]
            fingerprint = nameless["unit"]["fingerprint"]
            for status, address in {
                "found": f"{ref}#closes".replace("evermatter:", "Exomem:"),
                "ambiguous": f"{ref}#shared", "missing": f"{ref}#nothing",
                "stale": f"{ref}#unit-{'0' * 64}",
            }.items():
                assert (await same(status, page=HARBOUR, options={"unit_ref": address}))["status"] == status
            assert (await same("fingerprint", page=HARBOUR, options={"unit_ref": f"{ref}#unit-{fingerprint}"}))["status"] == "found"
            for address in ("", "words", ref, f"{ref}#", f"{ref}#unit-0", f"evermatter://memory/{identity(2)}#opens"):
                await same(f"address {address!r}", page=HARBOUR, options={"unit_ref": address})
            # Python shows the one unit, not the list that `part` names.
            one = await same("both", page=HARBOUR, part="units", options={"unit_ref": f"{ref}#closes"})
            assert one["status"] == "found" and "units" not in one
            await same("a false option", page=HARBOUR, part="units", options={"frontmatter_only": False})
            await same("by id, text stated", page=closes["parent"]["ref"], part="text", options={"unit_ref": f"{ref}#closes"})
            await same("no such page", page=f"evermatter://memory/{identity(99)}", options={"unit_ref": f"{ref}#closes"})

            # A replacement that only the store holds, and one that it has retired.
            await same("before saving a link", page=HARBOUR, part="units")
            anchors = ("closes", "two-kinds", "slipway", "Straße")  # The last is no anchor, so no unit has that name.
            execute(
                vault_root,
                *(("INSERT INTO store_unit_ids VALUES (?, ?, ?, ?)", (f"unit-{at}", HARBOUR, f"exomem://memory/{identity(1)}", name))
                  for at, name in enumerate(anchors)),
                *(("INSERT INTO store_relationships VALUES (?, ?, ?, ?, NULL, NULL, 1, ?)", (f"edge-{at}", source, kind, target, retired))
                  for at, (source, kind, target, retired) in enumerate((
                      ("unit-1", "supersedes", "unit-0", None), ("unit-2", "x.retires", "unit-0", None),
                      ("unit-3", "supersedes", "unit-0", None),
                      ("unit-0", "supports", "unit-1", None), ("unit-0", "supersedes", "unit-2", 1)))),
            )
            listed = {unit["text"]: unit for unit in (await same("a stored link", page=HARBOUR, part="units"))["units"]}
            assert (await same("a stored link beside the text", page=HARBOUR, part="text"))["stored_links"]
            await same("a stored link beside the whole file", page=HARBOUR, options={"include_raw": True})
            assert {text: len(unit["superseded_by"]) for text, unit in listed.items() if unit["superseded_by"]} == {
                "The quay closes at six": 2}
            # Python shows the links that the store holds of one unit, also when nobody asks for them.
            linked = {"page": HARBOUR, "options": {"unit_ref": f"{ref}#closes"}}
            assert (await same("a unit with a stored link", **linked))["stored_relationships"]["total"] == 1
            unlinked = await same("no stored link", page=HARBOUR, options={"unit_ref": f"{ref}#unit-{fingerprint}"})
            execute(vault_root, ("UPDATE store_relationships SET retired_revision = 1 WHERE id = ?", ("edge-3",)))
            retired = await same("a retired link", **linked)
            for one in (unlinked, retired):
                assert one["status"] == "found" and not [key for key in one if key.startswith("stored_relationships")], one
            # A page that the graph does not hold whole: Python says that it could not look.
            whole = "UPDATE graph_nodes SET metadata = json_set(metadata, '$.structural.structural_complete', json(?)) WHERE node_key = ?"
            execute(vault_root, (whole, ("false", f"file:{HARBOUR}")))
            assert "stored_relationships_unchecked" in await same("a unit whose links cannot be checked", **linked)
            execute(vault_root, (whole, ("true", f"file:{HARBOUR}")))
            await same("a page that the graph holds whole again", **linked)
            # One that the text names and the store holds too is one replacement. The store has the older scheme of the ref.
            twice, parent = next(iter(FOLDED)), f"exomem://memory/{identity(30)}"
            execute(
                vault_root,
                *(("INSERT INTO store_unit_ids VALUES (?, ?, ?, ?)", (f"twice-{name}", twice, parent, name)) for name in ("new", "old-0")),
                ("INSERT INTO store_relationships VALUES (?, ?, ?, ?, NULL, NULL, 1, NULL)",
                 ("edge-twice", "twice-new", "supersedes", "twice-old-0")),
            )
            listed = {unit["text"]: unit for unit in (await same("a link that the text has too", page=twice, part="units"))["units"]}
            assert len(listed["Named as written"]["superseded_by"]) == 1
            assert len(listed["The later view."]["supersedes"]) == len(spelled("")) - 1
            # Neither target has an outgoing link. A limited reader leaves before the store window opens.
            async def limited():
                reply = await asyncio.to_thread(
                    engine_read, engine_client, vault_root, {"page": PLAIN},
                    principal=lambda who: {**who, "ceiling": {**who["ceiling"], "denied_scope_ids": ["s"]}},
                )
                assert (reply.status, reply.reason, reply.reply, reply.revision) == ("not_served", "connector_boundary", None, None)

            await limited()
            execute(
                vault_root,
                ("INSERT INTO store_unit_ids VALUES ('other', ?, ?, 'opens')", (RICH, f"exomem://memory/{identity(2)}")),
                ("INSERT INTO store_relationships VALUES ('to-unit', 'unit-1', 'supports', 'other', NULL, NULL, 1, NULL)", ()),
                ("INSERT INTO store_relationships VALUES ('to-page', 'unit-1', 'supports', NULL, ?, NULL, 1, NULL)", (PLAIN,)),
            )
            await limited()
            assert (await same("a link to a unit", page=RICH, part="units"))["stored_links"]
            assert (await same("a link to a page", page=PLAIN))["stored_links"]
            await same("header only", page=PLAIN, options={"frontmatter_only": True})
            execute(vault_root, ("UPDATE store_relationships SET retired_revision = 1 WHERE retired_revision IS NULL", ()))
            await same("retired incoming unit link", page=RICH, part="units")
            await same("retired incoming page link", page=PLAIN)
            await same("retired outgoing links", page=HARBOUR, options={"include_raw": True})
            # An address that a unit has left: Python follows the unit, and no unit of the page may take the address.
            execute(vault_root, ("INSERT INTO store_unit_aliases VALUES (?, ?)", (f"exomem://memory/{identity(1)}#closes", "unit-1")))
            listed = await same("an address that is taken", page=HARBOUR, part="units")
            assert "The quay closes at six" not in {unit["text"] for unit in listed["units"]}
            await refused("name_unresolved", page=HARBOUR, options={"unit_ref": f"{ref}#closes"})

            # Words that mean something on the pages of one project only.
            for number, body in enumerate(("## Slipway\n\nWords.\n", "- [yard rule] Words\n"), 20):
                rel = f"{INSIGHTS}/Scoped {number}.md"
                await asyncio.to_thread(save, vault_root, rel, header(number, f"Scoped {number}", "type: insight") + body)
                await derived(vault_root, rel)
                await refused("page_unported", page=rel, part="units")
            await refused("args_unported_brief", page=HARBOUR, part="brief")
            for name, args in (
                ("options", {"part": "units", "options": {"frontmatter_only": True}}),
                ("links", {"options": {"unit_ref": f"{ref}#closes", "links": True}}),
                ("relationship_limit", {"options": {"unit_ref": f"{ref}#closes", "relationship_limit": 5}}),
                ("more", {"part": "units", "more": "next"}),
                ("unit_ref", {"options": {"unit_ref": "#^closes"}}),
            ):
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": HARBOUR, **args})
                assert (served.status, served.reason) == ("not_served", f"args_unported_{name}"), args

            # The rows are those of an older text until the derivation has run.
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await asyncio.to_thread(save, vault_root, OLD, PAGES[OLD].replace("It held once", "It never held"))
                await landed(vault_root, OLD)
                await same("the text of a waiting page", page=OLD)
                for args in ({"part": "units"}, {"options": {"unit_ref": f"evermatter://memory/{identity(3)}#once"}}):
                    served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": OLD, **args})
                    assert (served.status, served.reason) == ("not_served", "derivation_behind"), args

            # A source that another one stands for answers nothing, in no form.
            first = await call(client, "save_source", {
                "title": "Harbour rules", "source_kind": "manual-documentation", "detail": "full",
                "content": "- [fact] Moor at the north quay. ^moor",
            })
            path = first["path"]
            await derived(vault_root, path)
            before = await same("a source", page=path, part="units")
            unit, = before["units"]
            await same("a unit of a source", page=path, options={"unit_ref": unit["unit_ref"]})
            corrected = await call(client, "save_source", {
                "title": "Harbour rules of 2026", "source_kind": "manual-documentation", "detail": "full",
                "content": "Moor at the south quay.",
                "options": {"correction": {
                    "supersedes": before["ref"], "expected_hash": before["content_hash"], "reason": "the wrong quay"}},
            })
            await derived(vault_root, corrected["path"])
            await same("a source that corrects one", page=corrected["path"], part="units")
            await refused("replaced", page=path, part="units")
            await refused("replaced", page=path, options={"unit_ref": unit["unit_ref"]})
            await refused("args_unported_brief", page=path, part="brief")

    asyncio.run(scenario())


#: Two pages whose lines are linked, one without an identity, one in a folder that recall leaves out, and one whose name
#: the engine does not read. The last holds a heading that opens a unit on the pages of one project only.
PIER, BERTH, BARE, GONE = (f"{INSIGHTS}/{name}.md" for name in ("Pier log", "Berth list", "Bare berth", "Gone berth"))
TRASHED = "Knowledge Base/_trash/Notes/Old berth.md"
CYRILLIC, SCOPED = f"{INSIGHTS}/Причал.md", f"{INSIGHTS}/Slip list.md"
#: The end of each dated unit, in each precision that decides on which day it is past.
ENDS = {
    "day-past": "until: 2020-01-31", "day-open": "until: 9999-12-31",
    "month-open": "until: 9999-12-31\n- until_precision: month", "year-past": "until: 2020-06-30\n- until_precision: year",
    "bound-past": "until: 2020-01-31\n- until_precision: on_or_before",
    "no-such-precision": "until: 2020-01-31\n- until_precision: century", "no-such-day": "until: 2020-02-30\n- as_of: soon",
    "from-only": "as_of: 2020-01-31\n- as_of_precision: month",
}
#: The original of a kept Markdown file and the page that describes it.
RULES, RULES_PAGE = "Knowledge Base/Evidence/Harbour/rules.md", "Knowledge Base/Evidence/Harbour/rules-notes.md"
STRAY, STRAY_PAGE = "Knowledge Base/Evidence/Harbour/stray.md", "Knowledge Base/Evidence/Harbour/stray-notes.md"
LONG_SOURCE = "Knowledge Base/Sources/Documents/long survey.md"
LINKED = {
    PIER: header(51, "Pier log", "type: insight") + """# Pier log

- [fact] The pier closes at six ^closes
- [fact] The lamp is lit ^lamp
- [fact] One name ^shared
- [fact] The other unit with that name ^shared

""" + "\n\n".join(f"## Claim\n\n- id: {name}\n- {rows}\n\nThe berth {name}." for name, rows in ENDS.items()) + "\n",
    BERTH: header(52, "Berth list", "type: insight") + "- [fact] The neap berth ^neap\n- [fact] The spring berth ^spring\n",
    BARE: "---\ntype: insight\ntitle: Bare berth\n---\n\n- [fact] No id ^bare\n",
    GONE: header(53, "Gone berth", "type: insight") + "- [fact] It was here ^gone\n",
    TRASHED: header(54, "Old berth", "type: insight") + "- [fact] It was deleted ^old\n",
    CYRILLIC: header(55, "Berth", "type: insight") + "- [fact] A berth ^berth\n",
    SCOPED: header(56, "Slip list", "type: insight") + "- [fact] A slip ^slip\n\n## Slipway\n\nWords.\n",
    RULES: header(57, "Rules", "type: evidence") + "- [fact] Moor here ^moor\n",
    RULES_PAGE: f"---\ntype: evidence\nevidence_file: {RULES}\n---\n\n- [fact] The rules of the harbour ^about\n",
    STRAY: header(58, "Stray", "type: evidence") + "- [fact] Moor there ^there\n",
    STRAY_PAGE: f"---\ntype: evidence\nevidence_file: {RULES}\n---\n\nThe page of another file.\n",
    LONG_SOURCE: header(59, "Long survey", "type: source") + "- [fact] The first line ^first\n\n## Extracted text\n\n"
    + "The tide at the quay.\nIt turns.\n\n" * (extraction_parts.WINDOW_CHARS // 30),
}
NUMBERS = {PIER: 51, BERTH: 52, GONE: 53, TRASHED: 54, CYRILLIC: 55, SCOPED: 56, RULES: 57, STRAY: 58, LONG_SOURCE: 59}


class Links:
    """Rows of links between units and pages, as the store keeps them."""

    def __init__(self, root) -> None:
        self.root = root

    def reference(self, rel: str) -> str | None:
        return f"exomem://memory/{identity(NUMBERS[rel])}" if rel in NUMBERS else None

    def unit(self, rel: str, name: str, reference: str | None = None) -> str:
        reference = reference or self.reference(rel)
        key = f"{rel}#{name} {reference}"
        execute(self.root, ("INSERT OR IGNORE INTO store_unit_ids VALUES (?, ?, ?, ?)", (key, rel, reference, name)))
        return key

    def add(self, name: str, source, kind: str, target, reference: str | None = None) -> None:
        """A link from a named unit to a named unit, or to a page where `target` is a path."""
        ends = (self.unit(*target), None, None) if isinstance(target, tuple) else (None, target, reference)
        execute(self.root, ("INSERT INTO store_relationships VALUES (?, ?, ?, ?, ?, ?, 1, NULL)",
                            (name, self.unit(*source), kind, *ends)))

    def clear(self) -> None:
        execute(self.root, ("DELETE FROM store_relationships", ()), ("DELETE FROM store_unit_ids", ()))


@pytest.fixture
def linked_pages(vault_root, engine, monkeypatch):  # noqa: F811
    """Runs a scenario against the pages of `LINKED`, with the checks that it needs."""
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 10.0)  # a loaded host looks slowly
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    def run(scenario) -> None:
        async def whole():
            async with Client(server_module.build_server(require_auth=False)) as client:
                for rel, text in {**OVERLAYS, **LINKED}.items():
                    await asyncio.to_thread(save, vault_root, rel, text)
                for rel in LINKED:
                    await (landed if rel == TRASHED else derived)(vault_root, rel)

                async def both(args, **frame):
                    return (await python_read(client, args, current=vault_root),
                            await asyncio.to_thread(engine_read, engine_client, vault_root, args, **frame))

                async def shown(page: str, *, only=None, **frame) -> dict:
                    """What both readers show of the page's stored links, in each form of the read."""
                    fields = []
                    forms = ({}, {"part": "text"}, {"options": {"include_raw": True}}, {"part": "units"})
                    for args in forms if only is None else only:
                        oracle, served = await both({"page": page, **args}, **frame)
                        same_reply(oracle, served, f"{page} {args}")
                        found = {name: oracle[name] for name in ("stored_links", "stored_links_unchecked") if name in oracle}
                        assert json.dumps(served.reply.get("stored_links")) == json.dumps(oracle.get("stored_links")), args
                        if found:
                            assert list(oracle)[list(oracle).index("frontmatter") - 1] in found, "the field stands before it"
                        fields.append(found)
                        # The door decides each page that the reply names.
                        named = {item[end] for direction in ("outgoing", "incoming")
                                 for item in found.get("stored_links", {}).get(direction, {}).get("items", ())
                                 for end in ("source_path", "target_path")}
                        assert named <= {record["path"] for record in served.records} | {page}, args
                    assert all(found == fields[0] for found in fields), page
                    return fields[0]

                async def refused(reason: str, page: str, **frame) -> dict:
                    oracle, served = await both({"page": page}, **frame)
                    assert (served.status, served.reason, served.reply) == ("not_served", reason, None), page
                    return oracle

                async def opened(page: str, name: str, *, reason: str | None = None, **frame) -> dict:
                    """What both readers show of the stored links of one unit, read by its reference; or with `reason`,
                    that the engine leaves the read to Python."""
                    listed = await python_read(client, {"page": page, "part": "units"}, current=vault_root)
                    refs = {unit["unit_ref"].rsplit("#", 1)[1]: unit["unit_ref"] for unit in listed["units"]}
                    args = {"page": page, "options": {"unit_ref": refs[name]}}
                    oracle, served = await both(args, **frame)
                    found = {key: value for key, value in oracle.items() if key.startswith("stored_relationships")}
                    if reason is not None:
                        assert (served.status, served.reason, served.reply) == ("not_served", reason, None), name
                        return found
                    same_reply(oracle, served, f"{page} {name}")
                    assert oracle["status"] == "found", oracle["status"]
                    # The door decides each page that the reply names.
                    named = {item["target_path"] for item in found.get("stored_relationships", {}).get("items", ())}
                    assert named <= {record["path"] for record in served.records}, name
                    return found

                links = Links(vault_root)
                links.opened = opened
                await scenario(client, links, shown, refused)

        asyncio.run(whole())

    return run


def names(found: dict, direction: str) -> list[str]:
    return [item["id"] for item in found["stored_links"][direction]["items"]]


def test_the_stored_links_of_a_page_read_as_python_shows_them(linked_pages, vault_root):  # noqa: F811
    async def scenario(client, links, shown, refused):
        assert await shown(PIER) == {}

        # From a line to a line and to a page, and the same links seen from their other end.
        links.add("to-unit", (PIER, "closes"), "supports", (BERTH, "neap"))
        found = await shown(PIER)
        assert found["stored_links"]["outcome"] == "One stored link starts on this page."
        found = await shown(BERTH)
        assert found["stored_links"]["outcome"] == "One stored link from another page ends here."
        links.add("to-page", (PIER, "lamp"), "x.retires", BERTH, links.reference(BERTH))
        links.add("to-bare-page", (BERTH, "spring"), "supports", BARE)
        links.add("to-bare-unit", (PIER, "lamp"), "supports", (BARE, "bare"))
        links.add("from-bare", (BARE, "bare"), "supports", (PIER, "lamp"))
        # A link inside the page is counted once, where it starts.
        links.add("inside", (PIER, "lamp"), "supports", (PIER, "closes"))
        found = await shown(PIER)
        assert (sorted(names(found, "outgoing")), names(found, "incoming")) == (
            ["inside", "to-bare-unit", "to-page", "to-unit"], ["from-bare"])
        assert found["stored_links"]["outcome"] == (
            "4 stored links start on this page and one stored link from another page ends here.")
        assert (await shown(BERTH))["stored_links"]["incoming"]["total"] == 2
        assert names(await shown(BARE), "incoming") == ["to-bare-page", "to-bare-unit"]

        # Links with an end that does not stand, and one of each that Python leaves out for another reason.
        links.add("shared-name", (PIER, "shared"), "supports", BERTH)
        links.add("no-such-name", (PIER, "nothing"), "supports", BERTH)
        links.add("no-such-target", (PIER, "closes"), "supports", (BERTH, "nothing"))
        links.add("no-such-kind", (PIER, "closes"), "x.unheard", BERTH)
        links.add("no-such-page", (PIER, "closes"), "supports", f"{INSIGHTS}/Never saved.md")
        links.add("another-page-now", (PIER, "closes"), "supports", BERTH, links.reference(GONE))
        links.add("another-unit-now", (PIER, "closes"), "supports", (BERTH, "neap", links.reference(GONE)))
        links.add("deleted", (PIER, "closes"), "supports", TRASHED)
        links.add("from-deleted", (TRASHED, "old"), "supports", PIER)
        links.add("from-another", (BERTH, "neap", links.reference(GONE)), "supports", PIER)
        for page in (PIER, BERTH, BARE):
            left = await shown(page)
            assert not {"shared-name", "no-such-name", "no-such-target", "no-such-kind", "no-such-page", "another-page-now",
                        "another-unit-now", "deleted", "from-deleted", "from-another"} & {
                            *names(left, "outgoing"), *names(left, "incoming")}, page
        assert await shown(PIER) == found
        execute(vault_root, ("UPDATE store_relationships SET retired_revision = 1", ()))
        assert await shown(PIER) == {}

        # Links from units with each kind of date, and then more of them than a reply names.
        links.clear()
        ended = {"day-past", "year-past", "bound-past", "no-such-precision"}
        for at, name in enumerate(ENDS):
            links.add(f"dated-{at}", (PIER, name), "supports", BERTH)
        found = (await shown(BERTH))["stored_links"]["incoming"]
        assert {item["source_anchor"] for item in found["items"]} == set(ENDS)
        assert {item["source_anchor"] for item in found["items"] if item.get("history")} == ended
        for at, name in enumerate(ENDS):
            links.add(f"other-{at}", (PIER, name), "derived_from" if at % 2 else "supersedes", (BERTH, "neap"))
        assert (await shown(PIER))["stored_links"]["outgoing"]["total"] == 16
        found = (await shown(BERTH))["stored_links"]["incoming"]
        assert (found["total"], len(found["items"])) == (16, 10)
        # The eight that hold come before every one that ended.
        assert [item.get("history", False) for item in found["items"]] == [False] * 8 + [True] * 2
        assert {item["source_anchor"] for item in found["items"][:8]} == set(ENDS) - ended

        # A window of a long text says what the whole page has.
        links.clear()
        links.add("from-long", (LONG_SOURCE, "first"), "supports", BERTH)
        links.add("to-long", (PIER, "closes"), "supports", LONG_SOURCE)
        found = await shown(LONG_SOURCE, only=({}, {"options": {"offset": 0}}, {"options": {"offset": 40}}, {"options": {"include_raw": True}}))
        assert (names(found, "outgoing"), names(found, "incoming")) == (["from-long"], ["to-long"])
        # A read of the header alone says nothing of them, and neither does one unit's.
        assert await shown(LONG_SOURCE, only=({"options": {"frontmatter_only": True}},)) == {}

    linked_pages(scenario)


def test_the_stored_links_of_one_unit_read_as_python_shows_them(linked_pages, vault_root):  # noqa: F811
    async def scenario(client, links, shown, refused):
        assert await links.opened(PIER, "closes") == {}
        links.add("to-unit", (PIER, "closes"), "supports", (BERTH, "neap"))
        assert (await links.opened(PIER, "closes"))["stored_relationships"] == {
            "status": "available", "total": 1, "next_after": None,
            "items": [{"id": "to-unit", "kind": "supports", "target_path": BERTH, "target_anchor": "neap"}]}
        # A link that ends on the unit is none of its own.
        assert await links.opened(BERTH, "neap") == {}
        links.add("from-bare", (BARE, "bare"), "supports", (PIER, "lamp"))
        links.add("to-page", (PIER, "lamp"), "x.retires", BERTH, links.reference(BERTH))
        links.add("to-bare-unit", (PIER, "lamp"), "supports", (BARE, "bare"))
        links.add("inside", (PIER, "lamp"), "supports", (PIER, "closes"))
        found = await links.opened(PIER, "lamp")
        assert [item["id"] for item in found["stored_relationships"]["items"]] == ["inside", "to-bare-unit", "to-page"]
        assert (await links.opened(BARE, "bare"))["stored_relationships"]["total"] == 1

        # Links with an end that does not stand, and one of each that Python leaves out for another reason.
        links.add("no-such-target", (PIER, "closes"), "supports", (BERTH, "nothing"))
        links.add("no-such-kind", (PIER, "closes"), "x.unheard", BERTH)
        links.add("no-such-page", (PIER, "closes"), "supports", f"{INSIGHTS}/Never saved.md")
        links.add("another-page-now", (PIER, "closes"), "supports", BERTH, links.reference(GONE))
        links.add("another-unit-now", (PIER, "closes"), "supports", (BERTH, "neap", links.reference(GONE)))
        links.add("deleted", (PIER, "closes"), "supports", TRASHED)
        assert (await links.opened(PIER, "closes"))["stored_relationships"]["total"] == 1

        # More links than a read names: the ten that matter most, by relation and id within one rank.
        links.clear()
        targets = [(BERTH, "neap"), (BERTH, "spring"), *((PIER, name) for name in ENDS)]
        for at in range(13):
            # The store keeps one link of a kind between two units.
            links.add(f"many-{12 - at:02}", (PIER, "lamp"), "supports" if at % 2 else "derived_from", targets[at // 2])
        many = (await links.opened(PIER, "lamp"))["stored_relationships"]
        assert (many["total"], len(many["items"])) == (13, 10)
        assert "next_after" not in many and "Not shown here: 3 of 13." in many["rest"]
        order = [(item["kind"] != "supports", item["id"]) for item in many["items"]]
        assert order == sorted(order) and order[0][0] != order[-1][0]

        # Each link takes the dates of the unit that it starts from.
        links.clear()
        past = set()
        for name in ENDS:
            links.add(f"dated-{name}", (PIER, name), "supports", BERTH)
            item, = (await links.opened(PIER, name))["stored_relationships"]["items"]
            past |= {name} if item.get("history") else set()
        assert past == {"day-past", "year-past", "bound-past", "no-such-precision"}

    linked_pages(scenario)


def test_the_stored_links_of_one_unit_that_the_engine_cannot_check_or_read(linked_pages, vault_root, monkeypatch):  # noqa: F811
    async def scenario(client, links, shown, refused):
        links.add("to-berth", (PIER, "closes"), "supports", (BERTH, "neap"))
        hashed = "UPDATE graph_nodes SET metadata = json_set(metadata, '$.structural.parent_source_hash', ?) WHERE node_key = ?"
        with monkeypatch.context() as parked:
            # Each of these passes reads pages again after a save, and would put right what this test changes.
            parked.setattr(derivation, "drain", lambda *_a, **_k: None)
            parked.setattr(rederive, "pending", lambda *_a, **_k: rederive.IDLE)
            await asyncio.to_thread(store_media.on_store_thread, vault_root, lambda: None)
            # The units of the page at the other end wait to be read again, so the count is not known.
            execute(vault_root, (hashed, ("before", f"file:{BERTH}")))
            assert list(await links.opened(PIER, "closes")) == ["stored_relationships_unchecked"]
            # No time at all.
            with monkeypatch.context() as hurried:
                hurried.setattr(derivation, "READ_WAIT_SECONDS", 0)
                assert list(await links.opened(PIER, "closes")) == ["stored_relationships_unchecked"]

        def without(state: dict) -> dict:
            return {**state, "read": {**state["read"], "stored_links": None}}

        await links.opened(PIER, "closes", reason="link_vocabulary", state=without)
        for reason, page in {"link_place": CYRILLIC, "link_page": SCOPED}.items():
            links.clear()
            links.add(reason, (PIER, "closes"), "supports", page)
            assert (await links.opened(PIER, "closes", reason=reason))["stored_relationships"]["total"] == 1

    linked_pages(scenario)


def test_a_stored_link_of_one_unit_to_a_replaced_source(linked_pages, vault_root):  # noqa: F811
    async def scenario(client, links, shown, refused):
        chain = await asyncio.to_thread(correction_fixture, vault_root, 1, length=3)
        broken = await asyncio.to_thread(correction_fixture, vault_root, 2, fault="unreadable")
        for path, _ in (*chain, *broken):
            await derived(vault_root, path)
        links.add("to-first", (PIER, "closes"), "supports", chain[0][0])
        item, = (await links.opened(PIER, "closes"))["stored_relationships"]["items"]
        assert (item["target_path"], item["target_anchor"], item["linked_version"]) == (chain[2][0], None, chain[0][1])
        links.add("to-replaced", (PIER, "closes"), "supports", broken[0][0])
        await links.opened(PIER, "closes", reason="link_correction")

    linked_pages(scenario)


def test_a_stored_link_of_a_kept_file_shows_on_the_page_of_that_file(linked_pages):
    async def scenario(client, links, shown, refused):
        for rel in (RULES, STRAY):
            links.add(f"to {rel}", (PIER, "closes"), "supports", (rel, "moor" if rel == RULES else "there"))
            links.add(f"page {rel}", (PIER, "lamp"), "supports", rel)
        links.add("to-description", (PIER, "lamp"), "supports", (RULES_PAGE, "about"))
        found = (await shown(RULES_PAGE))["stored_links"]["incoming"]
        assert sorted(item["target_path"] for item in found["items"]) == [RULES_PAGE, RULES, RULES]
        assert (await shown(RULES))["stored_links"]["incoming"] == found
        # The page beside this file names another one, so each stands alone.
        assert (await shown(STRAY))["stored_links"]["incoming"]["total"] == 2
        assert await shown(STRAY_PAGE) == {}

    linked_pages(scenario)


def test_a_stored_link_to_a_replaced_source_shows_the_one_that_speaks_now(linked_pages, vault_root):  # noqa: F811
    async def scenario(client, links, shown, refused):
        chain = await asyncio.to_thread(correction_fixture, vault_root, 1, length=3)
        broken = [await asyncio.to_thread(correction_fixture, vault_root, serial, fault=fault)
                  for serial, fault in enumerate(("moved", "moved", "unreadable", "predecessor"), 2)]
        shared, twin = broken[1][-1][0], "Knowledge Base/Sources/Fenmere copy.md"
        save(vault_root, twin, vault.read_guarded_text(vault_root, vault_root / shared)[0])
        await derived(vault_root, twin)
        for path, _ in (*chain, *(page for pages in broken for page in pages)):
            await derived(vault_root, path)
        await shown(chain[-1][0], only=({},))
        links.add("to-first", (PIER, "closes"), "supports", chain[0][0])
        links.add("to-second", (PIER, "closes"), "supports", chain[1][0], chain[1][1].replace("evermatter:", "exomem:"))
        links.add("to-last", (PIER, "closes"), "supports", chain[2][0])
        found = await shown(PIER)
        assert [(item["target_path"], item.get("linked_version")) for item in found["stored_links"]["outgoing"]["items"]] == [
            (chain[2][0], chain[0][1]), (chain[2][0], None), (chain[2][0], chain[1][1])]
        now = await shown(chain[2][0])
        assert now["stored_links"]["incoming"] == found["stored_links"]["outgoing"]
        # A read of the first one follows the correction, and shows the links of the page that it leads to.
        assert await shown(chain[0][0], only=({}, {"part": "text"})) == now
        # Python decides about corrections that do not form one plain line.
        for pages in broken:
            links.clear()
            links.add("to-replaced", (PIER, "closes"), "supports", pages[0][0])
            reply = await refused("link_correction", PIER)
            # A successor that moved is looked for by its id. Two pages with that id end the search without an answer.
            shows = reply.get("stored_links", {"outgoing": {"items": []}})["outgoing"]["items"]
            assert [item["target_path"] for item in shows] == ([pages[-1][0]] if pages is broken[0] else [])
            assert ("stored_links_unchecked" in reply) is (pages is broken[1])

    linked_pages(scenario)


def test_a_stored_link_that_the_engine_cannot_check_is_named_so(linked_pages, vault_root, monkeypatch):  # noqa: F811
    async def scenario(client, links, shown, refused):
        links.add("to-berth", (PIER, "closes"), "supports", (BERTH, "neap"))
        links.add("from-bare", (BARE, "bare"), "supports", PIER)
        hashed = "UPDATE graph_nodes SET metadata = json_set(metadata, '$.structural.parent_source_hash', ?) WHERE node_key = ?"
        with monkeypatch.context() as parked:
            # Each of these passes reads pages again after a save, and would put right what this test changes.
            parked.setattr(derivation, "drain", lambda *_a, **_k: None)
            parked.setattr(rederive, "pending", lambda *_a, **_k: rederive.IDLE)
            await asyncio.to_thread(store_media.on_store_thread, vault_root, lambda: None)
            # The units of the page at the other end wait to be read again.
            execute(vault_root, (hashed, ("before", f"file:{BERTH}")))
            found = (await shown(PIER))["stored_links"]
            assert found["outcome"] == "Stored links from this page could not be checked and one stored link from another page ends here."
            assert found["outgoing"] == {"status": "unavailable"}
            execute(vault_root, (hashed, ("before", f"file:{BARE}")))
            assert list(await shown(PIER)) == ["stored_links_unchecked"]
            execute(vault_root, ("UPDATE store_relationships SET retired_revision = 1", ()))
            assert await shown(PIER) == {}
            execute(vault_root, ("UPDATE store_relationships SET retired_revision = NULL", ()))
            # No time at all.
            with monkeypatch.context() as hurried:
                hurried.setattr(derivation, "READ_WAIT_SECONDS", 0)
                assert list(await shown(PIER)) == ["stored_links_unchecked"]
            await asyncio.to_thread(save, vault_root, PIER, LINKED[PIER].replace("lamp is lit", "lamp is out"))
            await landed(vault_root, PIER)
            await shown(PIER, only=({}, {"options": {"include_raw": True}}))

    linked_pages(scenario)


def test_a_stored_link_that_the_engine_does_not_read_is_left_to_python(linked_pages):
    async def scenario(client, links, shown, refused):
        def without(state: dict) -> dict:
            return {**state, "read": {**state["read"], "stored_links": None}}

        # The words of the vault cannot be read: only a page with a link needs them.
        assert await shown(BERTH, only=({},), state=without) == {}
        links.add("to-berth", (PIER, "closes"), "supports", BERTH)
        assert await refused("link_vocabulary", BERTH, state=without)
        assert await shown(BERTH, only=({},))
        for reason, page in {"link_place": CYRILLIC, "link_page": SCOPED}.items():
            links.clear()
            links.add(reason, (PIER, "closes"), "supports", page)
            assert names(await refused(reason, PIER), "outgoing") == [reason]

    linked_pages(scenario)


def test_a_limited_reader_learns_nothing_of_a_stored_link_that_it_may_not_see(vault_root, engine):  # noqa: F811
    """The same memory without a withheld page and then with it and its links: each reply is the same, byte for byte."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    links, rules = Links(vault_root), vault_root / "Knowledge Base/_access.yaml"
    sealed = "Knowledge Base/Notes/Archive/Sealed berth.md"
    closed, lines = "excluded: [Notes/Archive]\n", [f"sealed-{at}" for at in range(12)]

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            async def written(rel: str, text: str) -> None:
                await asyncio.to_thread(save, vault_root, rel, text)
                await derived(vault_root, rel)

            async def told() -> list[str]:
                found = []
                for page, end in ((PIER, "outgoing"), (BERTH, "incoming")):
                    for form in ({}, {"options": {"include_raw": True}}, {"part": "units"}):
                        args = {"page": page, **form}
                        oracle = await python_read(client, args)
                        assert names(oracle, end) == ["seen"], oracle["stored_links"]
                        served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                        assert (served.status, served.reason) == ("not_served", "governance")
                        found += [json.dumps(oracle), repr((served.reply, served.records, served.intents, served.revision))]
                return found

            for rel in (PIER, BERTH):
                await written(rel, LINKED[rel])
            links.add("seen", (PIER, "closes"), "supports", (BERTH, "neap"))
            rules.write_text(closed, encoding="utf-8")
            without = await told()
            rules.unlink()
            await written(sealed, "---\ntype: insight\n---\n\n" + "".join(f"- [fact] {line} ^{line}\n" for line in lines))
            for at, line in enumerate(lines):
                links.add(f"from-{line}", (sealed, line), "derived_from", (BERTH, "neap") if at % 2 else BERTH)
                links.add(f"to-{line}", (PIER, "closes"), "derived_from", (sealed, line))
            for page, end in ((PIER, "outgoing"), (BERTH, "incoming")):
                assert (await python_read(client, {"page": page}))["stored_links"][end]["total"] == 13, "the links are there"
            rules.write_text(closed, encoding="utf-8")
            assert await told() == without

    asyncio.run(scenario())


def test_one_unit_of_a_page_whose_file_shapes_its_read_reads_as_python_shows_it(vault_root, engine):  # noqa: F811
    """A long text, a video, kept readings and a read picture shape the read of a page, and not of one unit of it."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    view = "- [fact] The quay is shut ^view\n\n"
    extracted = "## Extracted text\n\nThe tide at the quay.\n"
    long_text = extracted + "It turns.\n\n" * (extraction_parts.WINDOW_CHARS // 8) + "- [fact] The last [[long text]] ^last\n"
    photo = ("type: source", "media_type: image")
    #: Each page with whether the list of its units goes back to Python, as a read of the page's text would.
    pages = {
        "long text": (header(70, "Long tide", "type: source") + view + long_text, False),
        "video": (header(71, "Quay film", "type: source", "url: https://www.youtube.com/watch?v=abcdefghijk") + view, True),
        "readings": (header(72, "Quay photo", *photo, "reading_units: 1") + view
                     + "## Readings\n\n```json\n{}\n```\n\n" + extracted, True),
        "read picture": (header(73, "Quay sign", *photo, "processing_state: completed",
                                'extracted_by: "ocr-v1:1:tesseract"') + view + extracted, False),
    }

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def both(**args):
                return (await python_read(client, args, current=vault_root),
                        await asyncio.to_thread(engine_read, engine_client, vault_root, args))

            for number, (name, (text, listed_by_python)) in enumerate(pages.items(), 70):
                rel = f"Knowledge Base/Sources/Documents/{name}.md"
                await asyncio.to_thread(save, vault_root, rel, text)
                await derived(vault_root, rel)
                for anchor in ("view", "last"):
                    asked = f"evermatter://memory/{identity(number)}#{anchor}"
                    oracle, served = await both(page=rel, options={"unit_ref": asked})
                    same_reply(oracle, served, f"{name}: {anchor}")
                    assert anchor != "view" or oracle["status"] == "found", (name, oracle)
                oracle, served = await both(page=rel, part="units")
                if listed_by_python:
                    assert (served.status, served.reason) == ("not_served", "page_unported"), name
                else:
                    same_reply(oracle, served, f"{name}: units")
                    assert ("window" in oracle) == (name == "long text"), (name, list(oracle))

    asyncio.run(scenario())
