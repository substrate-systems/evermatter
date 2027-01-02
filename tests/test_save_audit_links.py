"""What the daily audit says of the links of an observation, of a new Entity and of an accepted suggestion.

Python's own tool makes each save, in a vault of either layout, and the test leaves beside it what the core leaves. For a
wrong one the journal has another request than the one that Python carried out, so the store holds what nobody asked for.
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_save_audit import audited, room, spoil  # noqa: F401 - a fixture among them
from test_save_audit_asked import judged
from test_save_audit_moves import (  # noqa: F401 - a fixture among them
    Harbour,
    called,
    elsewhere,
    harbour,
    left_by_core,
    marked,
    note,
)
from test_save_rebuild import _open, _replay
from test_vault_store_default_migration import vault_root  # noqa: F401 - a fixture
from test_vault_store_read_write import rows

from evermatter import (
    commands,
    public_surface,
    relation_queue,
    save_audit,
    save_audit_accepts,
    save_settle,
    save_state_accept,
    semantic_contract,
    stored_rows,
)
from evermatter.collection_store import connection
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.save_audit_accepts import OTHER_RELATION, OTHER_SUGGESTION
from evermatter.save_audit_asked import LINKS_LOST
from evermatter.save_audit_entities import NEW_ENTITY, ONE_OR_TWO
from evermatter.save_audit_names import (
    OTHER_NAME,
    OTHER_TARGET,
    OTHER_VERSION,
    TAKEN_NAME,
)
from evermatter.save_audit_pages import REPLACED_TEXT

pytestmark = pytest.mark.timeout(900)

_CHANGES = itertools.count(1)
CLAIM = "\n## Hypothesis\n- category: finding\n- id: strong\n\nThe crane lifts a boat.\n"


def edited(harbour: Harbour, page: str, action: str, *, asked: Mapping[str, Any] | None = None, **given: Any) -> str:  # noqa: F811
    """Have Python make an edit of ``page``, and leave what the core leaves with it, whose journal has ``asked`` for the
    arguments that differ."""
    # A reason of its own, by which the history of the links tells the edits apart. The log has no reason of a link.
    args = {"note": page, "action": action, "why": f"The invented change {next(_CHANGES)}.", **given}
    mark = marked(harbour.root)
    tool, wire = public_surface.public_surface().unspell("edit_note", args)
    with request_scope(owner_principal(surface="mcp")):
        leaf = next(each for each in commands.product_commands_for("mcp") if each.name == tool).leaf(harbour.root, **wire)
    token = left_by_core(harbour, action, {}, {"path": page, **leaf}, mark)
    return restated(harbour, token, "edit_note", {**args, **(asked or {})}, page, mark)


def restated(harbour: Harbour, token: str, command: str, args: Mapping[str, Any], page: str, mark: Any) -> str:  # noqa: F811
    """What the core leaves with a save of another command than `left_by_core` knows: its name in the journal, and for a
    ``page`` that kept its bytes a line there and a word in the reply."""
    journal = connection.store_path(harbour.root).with_name(save_audit.JOURNAL_DIRNAME) / f"{token}.jsonl"
    lines = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    lines[0].update(command=command, args=dict(args))
    if page in mark.pages and page not in {line.get("path") for line in lines}:
        lines.append({"path": page, **dict(zip(("revision", "sha256", "body"), mark.pages[page], strict=True))})
        key = save_settle.RESULT + token
        ((reply,),) = rows(harbour.root, "SELECT value FROM store_meta WHERE key = ?", key)
        reply = json.loads(reply)
        reply["intents"][0]["wrote"].append(page)
        reply["intents"][0]["kept"] = [page]
        spoil(harbour.writer, ("UPDATE store_meta SET value = ? WHERE key = ?", (json.dumps(reply), key)))
    journal.write_text("".join(f"{json.dumps(line)}\n" for line in lines), encoding="utf-8")
    return token


def links(*named: tuple[str, str]) -> dict[str, Any]:
    return {"links": [{"relation": relation, "page": page} for relation, page in named]}


def pages(harbour: Harbour, *cranes: str) -> list[str]:  # noqa: F811
    """A page with a claim under a heading and one in a line for each of ``cranes``, beside two pages to link to."""
    held = {harbour.at(name): note(name, f"The {name.casefold()} is green.", number) + CLAIM
            for number, name in enumerate(cranes, 100)}
    harbour.write({**held, harbour.at("Quay"): note("Quay", "It is long.", 90), harbour.at("Jetty"): note("Jetty", "It is old.", 91)})
    return list(held)


def line_of(harbour: Harbour, page: str) -> str:  # noqa: F811
    """The words of the line observation of a page, by which an edit names it."""
    return re.search(r"^- \[finding\] (.*?) #harbor$", harbour.text(page), re.MULTILINE)[1]


def claim_of(harbour: Harbour, page: str) -> str:  # noqa: F811
    """The reference of the claim under a heading of a page."""
    return f"evermatter://memory/{re.search(r'^exomem_id: (.*)$', harbour.text(page), re.MULTILINE)[1]}#strong"


def test_right_links_of_an_observation_have_no_difference(harbour):  # noqa: F811
    """Catches a rule that blames what Python itself saves: a claim whose page keeps its bytes, a line that becomes a claim, a
    second link beside the first, links that an edit replaces, takes away or leaves, and another save right after them."""
    crane, winch, rope = pages(harbour, "Crane", "Winch", "Rope")
    before = harbour.text(crane)
    edited(harbour, crane, "link_observation", unit="strong", **links(("supports", "Quay")))
    edited(harbour, crane, "link_observation", unit="strong", **links(("supports", "Quay"), ("refines", "Jetty")))
    assert harbour.text(crane) == before
    edited(harbour, winch, "link_observation", span=line_of(harbour, winch), kind="hypothesis", **links(("supports", "Jetty")))
    assert harbour.text(winch) != note("Winch", "The winch is green.", 101) + CLAIM
    edited(harbour, rope, "edit_observation", observation=claim_of(harbour, rope), text="The rope is strong.", **links(("supports", "Quay")))
    edited(harbour, rope, "edit_observation", observation=claim_of(harbour, rope), text="The rope is strong.",
           **links(("refines", "Jetty"), ("supports", "Quay")))
    edited(harbour, rope, "edit_observation", observation=claim_of(harbour, rope), text="The rope is weak.", **links(("refines", "Jetty")))
    edited(harbour, rope, "edit_observation", observation=claim_of(harbour, rope), text="The rope is new.")
    audit = audited(harbour.root)
    assert (judged(audit), elsewhere(audit)) == (({}, {}, 7), {})


def test_a_line_that_gets_links_stays_a_line(harbour):  # noqa: F811
    """Catches a rule that wants a heading over a line that only got a link: the first one names it, the next one leaves every
    byte. A line under a name that the save did not give is a difference."""
    crane, winch = pages(harbour, "Crane", "Winch")
    words = line_of(harbour, crane)
    edited(harbour, crane, "link_observation", span=words, **links(("supports", "Quay")))
    named = harbour.text(crane)
    assert re.search(rf"^- \[finding\] {re.escape(words)} #harbor \^\S+$", named, re.MULTILINE), named
    edited(harbour, crane, "link_observation", span=words, kind="observation", **links(("refines", "Jetty")))
    assert harbour.text(crane) == named
    wrong = edited(harbour, winch, "link_observation", span=line_of(harbour, winch), asked=links(("refines", "Quay")),
                   **links(("supports", "Quay")))
    audit = audited(harbour.root)
    assert (judged(audit), elsewhere(audit)) == (({wrong: [LINKS_LOST]}, {}, 3), {})


#: What the journal says the caller asked for, in place of one link to "Quay" on the claim "strong".
OTHER_LINKS: dict[str, dict[str, Any]] = {
    "another relation": links(("refines", "Quay")),
    "another page": links(("supports", "Jetty")),
    "one more": links(("supports", "Quay"), ("supports", "Jetty")),
}


@pytest.mark.parametrize("other", OTHER_LINKS)
def test_links_that_nobody_asked_for_are_found(harbour, other):  # noqa: F811
    """Catches an observation that leads to another page than its request named, or has another relation or one too few."""
    asked = OTHER_LINKS[other]
    crane, winch, rope = pages(harbour, "Crane", "Winch", "Rope")
    wrong = [
        edited(harbour, crane, "link_observation", unit="strong", asked=asked, **links(("supports", "Quay"))),
        edited(harbour, winch, "link_observation", span=line_of(harbour, winch), kind="hypothesis", asked=asked,
               **links(("supports", "Quay"))),
        edited(harbour, rope, "edit_observation", observation=claim_of(harbour, rope), text="The rope is strong.", asked=asked,
               **links(("supports", "Quay"))),
    ]
    assert judged(audited(harbour.root))[0] == dict.fromkeys(wrong, [LINKS_LOST])


def test_an_edit_that_leaves_an_earlier_link_is_found(harbour):  # noqa: F811
    """Catches a core that adds the links of an edit to those that the observation had, in place of them."""
    (crane,) = pages(harbour, "Crane")
    edited(harbour, crane, "link_observation", unit="strong", **links(("refines", "Jetty")))
    wrong = edited(harbour, crane, "link_observation", unit="strong", **links(("supports", "Quay")))
    journal = connection.store_path(harbour.root).with_name(save_audit.JOURNAL_DIRNAME) / f"{wrong}.jsonl"
    first, rest = journal.read_text(encoding="utf-8").split("\n", 1)
    line = json.loads(first)
    line["args"] = {"note": crane, "action": "edit_observation", "why": "An invented change.", "observation": claim_of(harbour, crane),
                    "text": "The crane lifts a boat.", **links(("supports", "Quay"))}
    journal.write_text(f"{json.dumps(line)}\n{rest}", encoding="utf-8")
    assert judged(audited(harbour.root))[0] == {wrong: [LINKS_LOST]}


def test_a_page_that_did_not_keep_its_bytes_is_found(harbour):  # noqa: F811
    """Catches a core that says of a page that only its links changed, while the page is not the one that it was."""
    crane, _winch = pages(harbour, "Crane", "Winch")
    edited(harbour, crane, "link_observation", unit="strong", **links(("supports", "Quay")))
    spoil(harbour.writer, ("UPDATE store_pages SET body = CAST(replace(CAST(body AS TEXT), 'lifts a boat', 'lifts two') AS BLOB) "
                           "WHERE path = ?", (crane,)),
          ("UPDATE store_pages SET sha256 = ? WHERE path = ?", ("0" * 64, crane)))
    found = audited(harbour.root)
    assert stored_rows.UNPROVED in json.dumps(elsewhere(found)), found


def test_a_withdrawal_derives_both_ends_of_a_link_again(harbour):  # noqa: F811
    """Catches rows of the core that stay after its owner took the command back: a link leaves no entry of its two pages in the
    audit, because it changes the text of neither."""
    (crane,) = pages(harbour, "Crane")
    ends = (crane, harbour.at("Quay"))
    assert _open(harbour.writer, command="edit_note")
    edited(harbour, crane, "link_observation", unit="strong", **links(("supports", "Quay")))
    harbour.settle()

    def derived() -> list[Any]:
        return [rows(harbour.root, f"SELECT * FROM {table} WHERE {column} = ? ORDER BY 1, 2, 3", end)  # noqa: S608 - fixed names
                for table, column in (("graph_edges", "source_path"), ("graph_nodes", "path")) for end in ends]

    expected = derived()
    assert any("supports" in str(row) for row in expected[0]), expected
    spoil(harbour.writer, ("DELETE FROM graph_edges WHERE source_path = ?", (crane,)),
          *(("UPDATE graph_nodes SET text = 'Wrong graph text' WHERE path = ?", (end,)) for end in ends))
    assert derived() != expected
    _replay(harbour.writer)
    assert derived() == expected


# --- a new Entity -----------------------------------------------------------------------------------

PILOT = {"entity_type": "person", "name": "Ilse Brandt", "summary": "A pilot of the invented harbor."}


def entity(harbour: Harbour, asked: Mapping[str, Any] | None = None, **given: Any) -> str:  # noqa: F811
    """Have Python make an Entity, and leave what the core leaves with it."""
    args = {**PILOT, **given}
    mark = marked(harbour.root)
    leaf = called(harbour.root, NEW_ENTITY, args)
    token = left_by_core(harbour, NEW_ENTITY, args, leaf, mark)
    return restated(harbour, token, "connect_memory", {"operation": NEW_ENTITY, "arguments": {**args, **(asked or {})}}, "", mark)


def test_right_entities_have_no_difference(harbour):  # noqa: F811
    """Catches a rule that blames the page that Python makes: of each form of a name, with tags, other names, a relation, a
    decision that it is another thing than the one that has the name, and a mention below a fence that the summary leaves open."""
    pages(harbour)
    entity(harbour)
    entity(harbour, entity_type="library", name="Tide gauge (north)", summary="It shows the height.", tags=["Harbor", "tide"],
           aliases=["Gauge N"], why_in_kb="The log names it.")
    entity(harbour, entity_type="organization", name="Sandbar Rowing Club", summary="They row.", slug="sandbar-rowers",
           relations=[{"kind": "part_of", "target": "Ilse Brandt"}], connections=["Jetty"])
    entity(harbour, entity_type="concept", name="Open crate", summary="A crate.\n\n```text\nopen", connections=["Jetty"])
    audit = audited(harbour.root)
    assert (judged(audit), elsewhere(audit)) == (({}, {}, 4), {})


def test_an_entity_with_two_names_for_one_page_is_left_open(harbour):  # noqa: F811
    """Catches a rule that blames Python for the one line that it writes, where the store cannot say that both names lead to one
    page."""
    pages(harbour)
    entity(harbour)
    for name, *targets in (("Oar loft", "[[Ilse Brandt]]", "Ilse Brandt"), ("Sail loft", "[[Ilse Brandt]]", "ilse brandt")):
        entity(harbour, entity_type="organization", name=name, relations=[{"kind": "part_of", "target": each} for each in targets])
    audit = audited(harbour.root)
    assert (judged(audit), elsewhere(audit)) == (({}, {ONE_OR_TWO: 1}, 2), {})


@pytest.mark.parametrize(("asked", "found"), [
    ({"summary": "A cook of the invented harbor."}, None), ({"name": "Ilse Brandl"}, None), ({"tags": ["harbor"]}, None),
    ({"entity_type": "organization"}, None), ({"aliases": ["Ilse"]}, None), ({"slug": "The pilot"}, OTHER_NAME),
    ({"relations": [{"kind": "relates_to", "target": "Quay"}]}, None), ({"connections": ["Quay"]}, None),
], ids=["summary", "name", "tag", "type", "other name", "file name", "relation", "connection"])
def test_an_entity_that_nobody_asked_for_is_found(harbour, asked, found):  # noqa: F811
    """Catches an Entity of another kind or name, and one that lacks what its request says of it."""
    pages(harbour)
    wrong = entity(harbour, asked)
    blamed, _, _ = judged(audited(harbour.root))
    assert blamed.keys() == {wrong} and (found is None or found in blamed[wrong]), blamed


def test_a_second_entity_of_one_name_is_found(harbour):  # noqa: F811
    """Catches the harm of a new Entity: two pages for one thing, which nobody said are two."""
    entity(harbour)
    (path,) = [path for path, in rows(harbour.root, "SELECT path FROM store_pages WHERE path LIKE '%Ilse Brandt.md'")]
    other = path.replace("Ilse Brandt", "The pilot")
    text = harbour.text(path)
    mark = marked(harbour.root)
    twin = re.sub(r"(?<=_id: )[0-9a-f-]{36}", "5f0c1a00-0000-4000-8000-000000000777", text)
    harbour.write({other: twin})
    args = {**PILOT, "slug": "The pilot"}
    token = left_by_core(harbour, NEW_ENTITY, args, {"path": other}, mark)
    restated(harbour, token, "connect_memory", {"operation": NEW_ENTITY, "arguments": args}, "", mark)
    assert TAKEN_NAME in judged(audited(harbour.root))[0][token]


# --- an accepted suggestion -------------------------------------------------------------------------


def suggested(harbour: Harbour, page: str, to: str) -> dict[str, Any]:  # noqa: F811
    """What the queue suggests from one page to another."""
    semantic_contract.publish_store_corpus(harbour.root)  # a service keeps it at hand, and the list needs it
    with request_scope(owner_principal(surface="mcp")):
        queue = relation_queue.build_queue(harbour.root)
    found = [item for group in queue["groups"] for item in group["items"] if (item["from"], item["to"]) == (page, to)]
    assert len(found) == 1, queue
    return found[0]


def accepted(
    harbour: Harbour, page: str, to: str, *, asked: Mapping[str, Any] | None = None, relation: str | None = "supports",  # noqa: F811
) -> str:
    """Accept what the queue suggests from ``page`` to ``to``, and leave what the core leaves with it."""
    item = suggested(harbour, page, to)
    args = {"ref": item["ref"], "path": page, "expected_hash": item["source_content_hash"], "expected_fingerprint": item["fingerprint"],
            "why": "The text says so.", **({"requested_relation": relation} if relation else {})}
    mark = marked(harbour.root)
    leaf = next(each for each in commands.product_commands_for("mcp") if each.name == "connect_memory").leaf
    with request_scope(owner_principal(surface="mcp")):
        made = leaf(harbour.root, operation="accept-relation", **args)
    call = {"operation": save_state_accept.OPERATION, "arguments": {**args, **(asked or {})}}
    return restated(harbour, left_by_core(harbour, save_state_accept.OPERATION, args, {"path": page, **made}, mark),
                    "connect_memory", call, page, mark)


def naming(harbour: Harbour, *names: str, more: str = "") -> list[str]:  # noqa: F811
    """A page for each of ``names`` whose text names "Quay" and "Jetty"."""
    pages(harbour)
    held = {harbour.at(name): note(name, f"The {name.casefold()} follows [[Quay]] and [[Jetty]].{more}", number)
            for number, name in enumerate(names, 300)}
    harbour.write(held)
    return list(held)


@pytest.mark.usefixtures("corpus_cache_on")
def test_right_suggestions_have_no_difference(harbour):  # noqa: F811
    """Catches a rule that blames the line that Python writes: the first one of a page, one beside another, and the relation
    that was suggested where the request names none."""
    (round_,) = naming(harbour, "Round")
    accepted(harbour, round_, harbour.at("Quay"))
    accepted(harbour, round_, harbour.at("Jetty"), relation="refines")
    audit = audited(harbour.root)
    assert (judged(audit), elsewhere(audit)) == (({}, {}, 2), {})
    assert not audit["commands"]["connect_memory"]["asked"]["unjudged"]  # a save does not make the audit unsure of its own line


@pytest.mark.usefixtures("corpus_cache_on")
@pytest.mark.parametrize(("asked", "found"), [
    ({"requested_relation": "refines"}, OTHER_RELATION),
    ({"ref": relation_queue.relation_review_ref("0" * 24)}, OTHER_SUGGESTION),
    ({"path": "Jetty"}, OTHER_TARGET), ({"expected_hash": "0" * 64}, OTHER_VERSION),
], ids=["relation", "suggestion", "page", "version"])
def test_a_line_that_nobody_accepted_is_found(harbour, asked, found):  # noqa: F811
    """Catches a core that writes the line of another suggestion, or the right one with another relation, on another page or
    over a later text than the person saw."""
    (round_,) = naming(harbour, "Round")
    wrong = accepted(harbour, round_, harbour.at("Quay"), asked=asked)
    audit = audited(harbour.root)
    assert found in judged(audit)[0].get(wrong, ()), (judged(audit), elsewhere(audit))


def _accepted_as(harbour: Harbour, link: str, *, text: str = "The round follows") -> list[str]:  # noqa: F811
    """What the audit says of an accepted suggestion whose page has ``link`` in its new line, and ``text`` in its first one."""
    (round_,) = naming(harbour, "Round")
    item = suggested(harbour, round_, harbour.at("Quay"))
    args = {"ref": item["ref"], "path": round_, "expected_hash": item["source_content_hash"], "expected_fingerprint": item["fingerprint"],
            "why": "The text says so.", "requested_relation": "supports"}
    page, mark = harbour.text(round_), marked(harbour.root)
    harbour.write({round_: page.replace("The round follows", text).rstrip("\n") + f"\n\n## Relations\n- supports {link}\n"})
    token = left_by_core(harbour, save_state_accept.OPERATION, args, {"path": round_}, mark)
    restated(harbour, token, "connect_memory", {"operation": save_state_accept.OPERATION, "arguments": args}, round_, mark)
    return judged(audited(harbour.root))[0][token]


@pytest.mark.usefixtures("corpus_cache_on")
def test_an_accepted_suggestion_changes_one_line_of_its_page(harbour):  # noqa: F811
    """Catches a core that loses or changes a line of the page beside the one that it writes."""
    assert _accepted_as(harbour, "[[Quay]]", text="The rounds follow") == [REPLACED_TEXT]


@pytest.mark.usefixtures("corpus_cache_on")
@pytest.mark.parametrize(("link", "is_another"), [("[[Quay]]", False), ("[[Quay#Care]]", True)], ids=["the page", "a part of it"])
def test_an_accepted_suggestion_names_the_whole_page(harbour, link, is_another):  # noqa: F811
    """Catches a core whose new line names a part of the page that was suggested."""
    assert (OTHER_SUGGESTION in _accepted_as(harbour, link)) is is_another


def test_the_rule_knows_each_way_in_which_a_suggestion_is_found():
    """Catches a new way: the id of each of its suggestions then belongs, as the rule has it, to another suggestion."""
    source = "".join(Path(module.__file__).read_text(encoding="utf-8") for module in _finders())
    assert {*save_audit_accepts.METHODS} == {*re.findall(r'"method": "(\w+)"', source)}


def _finders() -> list[Any]:
    from evermatter import epistemic_graph, relation_sensor

    return [epistemic_graph, relation_queue, relation_sensor]
