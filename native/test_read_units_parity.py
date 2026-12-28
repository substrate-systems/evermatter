"""List a page's units, and read one unit by its address, through Python and through the built read engine.

A unit's address is what a later edit, link or citation of it uses, so a wrong one sends that edit to another unit. A unit
that a later one replaced, a verdict, a date or a doubt that the engine lost would come back as a plain current fact.
``PYTHONPATH=tests pytest -p conftest native/test_read_units_parity.py``
"""

from __future__ import annotations

import asyncio
import sqlite3
import unicodedata
from contextlib import closing

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    INSIGHTS,
    ODD,
    call,
    derived,
    engine_read,
    landed,
    python_read,
    same_reply,
    save,
    vault_root,
)

from evermatter import read_engine_client
from evermatter import server as server_module
from evermatter.collection_store import connection
from evermatter.semantic_unit_read import PARENT_CONTEXT_MAX_CHARS
from evermatter.vault_store import derivation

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
            assert (await refused("unit_links", page=HARBOUR))["body"]
            assert (await refused("unit_links", page=HARBOUR, options={"include_raw": True}))["content"]
            listed = {unit["text"]: unit for unit in (await refused("unit_links", page=HARBOUR, part="units"))["units"]}
            await refused("unit_links", page=HARBOUR, part="text")
            assert {text: len(unit["superseded_by"]) for text, unit in listed.items() if unit["superseded_by"]} == {
                "The quay closes at six": 2}
            # Python shows the links that the store holds of one unit, also when nobody asks for them.
            linked = {"page": HARBOUR, "options": {"unit_ref": f"{ref}#closes"}}
            assert (await refused("unit_links", **linked))["stored_relationships"]["total"] == 1
            unlinked = await same("no stored link", page=HARBOUR, options={"unit_ref": f"{ref}#unit-{fingerprint}"})
            execute(vault_root, ("UPDATE store_relationships SET retired_revision = 1 WHERE id = ?", ("edge-3",)))
            retired = await same("a retired link", **linked)
            for one in (unlinked, retired):
                assert one["status"] == "found" and not [key for key in one if key.startswith("stored_relationships")], one
            # A page that the graph does not hold whole: Python says that it could not look.
            whole = "UPDATE graph_nodes SET metadata = json_set(metadata, '$.structural.structural_complete', json(?)) WHERE node_key = ?"
            execute(vault_root, (whole, ("false", f"file:{HARBOUR}")))
            assert "stored_relationships_unchecked" in await refused("unit_links", **linked)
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
            listed = {unit["text"]: unit for unit in (await refused("unit_links", page=twice, part="units"))["units"]}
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
            assert (await refused("unit_links", page=RICH, part="units"))["units"]
            assert (await refused("unit_links", page=PLAIN))["body"]
            await same("header only", page=PLAIN, options={"frontmatter_only": True})
            execute(vault_root, ("UPDATE store_relationships SET retired_revision = 1 WHERE retired_revision IS NULL", ()))
            await same("retired incoming unit link", page=RICH, part="units")
            await same("retired incoming page link", page=PLAIN)
            await same("retired outgoing links", page=HARBOUR, options={"include_raw": True})
            # An address that a unit has left: Python follows the unit, and no unit of the page may take the address.
            execute(vault_root, ("INSERT INTO store_unit_aliases VALUES (?, ?)", (f"exomem://memory/{identity(1)}#closes", "unit-1")))
            listed = await refused("unit_links", page=HARBOUR, part="units")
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
            await refused("unit_links", page=corrected["path"], part="units")
            await refused("replaced", page=path, part="units")
            await refused("replaced", page=path, options={"unit_ref": unit["unit_ref"]})
            await refused("args_unported_brief", page=path, part="brief")

    asyncio.run(scenario())
