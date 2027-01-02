"""The audit judges each edit of a note that names a part of the page: which fault it sees, and what it leaves alone.

The store's own writer stands in for the core, as in `test_save_audit_asked`. Each page below is written out, so a rule that
takes a wrong page from the writer's functions is found too.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import audited, commit, core_save, rows
from test_save_audit_asked import DAY, STAMP, judged, named_pages, short_named
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter import (
    memory_refs,
    observe_memory,
    page_ids,
    relation_registry,
    save_audit,
    semantic_units,
    unit_edges,
)
from evermatter.save_audit_asked import LINKS_LOST
from evermatter.save_audit_names import OTHER_VERSION
from evermatter.save_audit_pages import (
    BLANK_LINES,
    EARLIER_HEADER,
    EARLIER_TEXT,
    HEADER_LINE,
    HEADER_MOVED,
    LINK_ELSEWHERE,
    PYTHON_REFUSES,
    REPLACED_TEXT,
    UNASKED_LINE,
)
from evermatter.vault_store import relationships

pytestmark = pytest.mark.timeout(600)

#: The header and the text of the page before each edit. A save has the moment of now in place of the old one.
HEAD = """title: Bell log
type: note
exomem_id: {identity}
tags:
  - quay
  - bell
updated: 2026-01-01
severity: high"""
TEXT = "\n# Bell log\n\nThe first bell rang.\n\nThe second bell rang.\n"
NOW = HEAD.replace("2026-01-01", STAMP)
#: The header without its tags, which a save writes anew at the end.
OLD_TAGS = "tags:\n  - quay\n  - bell\n"
UNTAGGED = NOW.replace(OLD_TAGS, "")
TAGS = {"action": "set_tags", "tags": ["Harbor Log", "harbor_log", "tides"]}
TAGGED = f"{UNTAGGED}\ntags: [harbor-log, tides]"



def _field(name: str, value: object) -> dict[str, object]:
    return {"action": "set_fields", "fields": {name: value}}


def _words(heading: str, words: str, **more: object) -> dict[str, object]:
    return {"action": "replace_section", "heading": heading, "new_text": words, **more}


#: A page with sections, one of them inside another.
SECTIONS = "\n# Bell log\n\n## Log\nWind.\n\n### Night\nDark.\n\n## Gear\nA rope.\n"
#: The header without its moment, which a save writes anew below the field.
UNSTAMPED = NOW.replace(f"updated: {STAMP}\n", "")
LOW = _field("severity", "low")
LOWERED = f"{UNSTAMPED.replace('severity: high', 'severity: low')}\nupdated: {STAMP}"

#: A page with a line that has a name, one that has none, and a unit under a heading with a row that no tool writes.
LAMP, BELL = "- [finding] The lamp was dim #quay (at night) ^dim", "- [finding] The bell rang twice"
KNOT = """## Hypothesis
- category: finding
- id: knot
- verdict: confirmed
- as_of: 2026-01-02
- seen_by: a diver

The knot holds."""
UNITS = f"\n# Bell log\n\nIt hangs.\n\n## Observations\n{LAMP}\n{BELL}\n\n{KNOT}\n"
#: The header after a save that writes the day alone.
DAYED = HEAD.replace("2026-01-01", DAY)


def _unit(unit: str, text: str, **more: object) -> dict[str, object]:
    """A request to edit the ``unit``: ``#name`` stands for its reference, and ``id of WORDS`` for the id of the one that says
    them (`_named`)."""
    return {"action": "edit_observation", "observation": unit, "text": text, **more}


def _claim(text: str, **more: object) -> dict[str, object]:
    """A request to put a claim that says ``text`` in the place of the one that ``more`` names."""
    return {"action": "supersede_observation", "text": text, **more}


def _new(text: str, category: str = "finding", kind: str = "correction", more: str = "", **said: object) -> str:
    """A claim as Python puts it at the end of a page."""
    name = _name(kind, text, category, **said)
    return f"\n## {kind.capitalize()}\n- category: {category}\n- id: {name}\n{more}\n{text}\n"


def _name(kind: str, text: str, category: str = "finding", tags: tuple[str, ...] = (), context: str | None = None) -> str:
    """The name that Python makes for a unit without one."""
    said = json.dumps([kind, category, text, tags, context, []], separators=(",", ":"))
    return f"{'obs' if kind == 'observation' else 'unit'}-{hashlib.sha256(said.encode()).hexdigest()[:12]}"


def _changed(*pairs: str) -> str:
    """`UNITS` with each second text for the first one."""
    text = UNITS
    for old, new in zip(pairs[::2], pairs[1::2], strict=True):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


#: By case: the request, the page that the save left as its header and its text, and what the audit says. A page before the
#: save that is not the common one stands last, in the same form. A header of None is a page without one.
Side = tuple[str | None, str]
EDITS: dict[str, tuple] = {
    "other tags": (TAGS, (TAGGED, TEXT), None),
    "no tags": ({**TAGS, "tags": []}, (f"{UNTAGGED}\ntags: []", TEXT), None),
    "other tags after a preview": ({**TAGS, "review": "a-token"}, (TAGGED, TEXT), None),
    "other tags and blank lines at the end": (TAGS, (TAGGED, TEXT), None, (HEAD, f"{TEXT}\n\n")),
    "a tag that nobody asked for": (TAGS, (TAGGED.replace("tides", "tides, quay"), TEXT), HEADER_LINE),
    "a tag lost": (TAGS, (TAGGED.replace(", tides", ""), TEXT), HEADER_LINE),
    "a tag in another spelling": (TAGS, (TAGGED.replace("harbor-log", "Harbor Log"), TEXT), HEADER_LINE),
    "the tags as they were": (TAGS, (NOW, TEXT), HEADER_LINE),
    "other tags at the place of the old ones": (
        TAGS, (NOW.replace("tags:\n  - quay\n  - bell", "tags: [harbor-log, tides]"), TEXT), HEADER_MOVED),
    "other tags and the old moment": (TAGS, (TAGGED.replace(STAMP, "2026-01-01"), TEXT), HEADER_LINE),
    "other tags and another field changed": (TAGS, (TAGGED.replace("high", "low"), TEXT), EARLIER_HEADER),
    "other tags and a field that nobody asked for": (TAGS, (f"{TAGGED}\nstatus: draft", TEXT), UNASKED_LINE),
    "other tags and a line of the text lost": (TAGS, (TAGGED, TEXT.replace("The first bell rang.\n\n", "")), EARLIER_TEXT),
    **{f"a field with {what}": (_field("depth", value), (f"{UNSTAMPED}\ndepth: {written}\nupdated: {STAMP}", TEXT), None)
       for what, value, written in (
           ("a text", "low tide", "low tide"), ("a text that YAML reads as a number", "12", '"12"'), ("a day", "2026-03-01", '"2026-03-01"'),
           ("a number", 3, "3"), ("a yes", True, "true"), ("a list", ["ada", "no"], '[ada, "no"]'), ("no value in a list", [], "[]"))},
    "a field that the page had": (LOW, (LOWERED, TEXT), None),
    "a field and blank lines at the end": (LOW, (LOWERED, f"{TEXT}\n\n"), None, (HEAD, f"{TEXT}\n\n")),
    "a field and blank lines lost at the end": (LOW, (LOWERED, TEXT), BLANK_LINES, (HEAD, f"{TEXT}\n\n")),
    "a field that the page had in a list of lines": (
        _field("tags", ["Quay"]), (
            f"{UNSTAMPED.replace(OLD_TAGS, '')}\ntags: [Quay]\nupdated: {STAMP}", TEXT), None),
    "a field with another value": (LOW, (LOWERED.replace("low", "lower"), TEXT), HEADER_LINE),
    "a field left as it was": (LOW, (LOWERED.replace("low", "high"), TEXT), HEADER_LINE),
    "a number as a text": (_field("depth", 3), (f'{UNSTAMPED}\ndepth: "3"\nupdated: {STAMP}', TEXT), HEADER_LINE),
    "a field at its old place": (LOW, (NOW.replace("high", "low"), TEXT), HEADER_MOVED),
    "a field twice": (LOW, (LOWERED.replace("severity: low", "severity: low\nseverity: high"), TEXT), UNASKED_LINE),
    "a field and a tag lost": (LOW, (LOWERED.replace("  - bell\n", ""), TEXT), EARLIER_HEADER),
    "a field and a word of the text changed": (LOW, (LOWERED, TEXT.replace("second", "third")), EARLIER_TEXT),
    "a field of a page without a header": (LOW, (None, TEXT), PYTHON_REFUSES, (None, TEXT)),
    "two fields": ({**LOW, "fields": {"severity": "low", "depth": 3}}, (LOWERED, TEXT), PYTHON_REFUSES),
    "the identity of the page": (_field("exomem_id", "none"), (NOW, TEXT), PYTHON_REFUSES),
    "the title of the page": (_field("title", "Gong log"), (NOW, TEXT), "field_worked_out"),
    "the other names of the page": (
        _field("aliases", ["Gong"]), (f"{UNSTAMPED}\naliases: [Gong]\nupdated: {STAMP}", TEXT), "claimed_names"),
    "a name of a field that is no name": (
        _field("a: b", "low"), (f"{UNSTAMPED}\na: b: low\nupdated: {STAMP}", TEXT), "field_form"),
    **{f"words {case}": (_words(heading, words, **more), (NOW, left), says, (HEAD, SECTIONS)) for case, (heading, words, more, left, says) in {
        "at the end of a section": ("Log", "It is calm.", {}, SECTIONS.replace("### Night\nDark.\n", "### Night\nDark.\nIt is calm.\n"), None),
        "at the start of a section": (
            "## LOG", "It is calm.", {"position": "prepend"}, SECTIONS.replace("## Log\n", "## Log\nIt is calm.\n\n"), None),
        "in the place of a section and the deeper one in it": (
            "Log", "It is calm.", {"position": "replace"}, SECTIONS.replace("Wind.\n\n### Night\nDark.\n", "It is calm.\n"), None),
        "in the place of the deeper section": (
            "Night", "It is calm.", {"position": "replace"}, SECTIONS.replace("Dark.\n", "It is calm.\n"), None),
        "in the last section": ("Gear", "A lamp.", {}, f"{SECTIONS}A lamp.\n", None),
        "in a new section": ("Tide", "It is low.", {"create_missing": True}, f"{SECTIONS}\n## Tide\n\nIt is low.\n", None),
        "with a link": ("Gear", "See [[Rope log]].", {}, f"{SECTIONS}See [[Notes/Rope log]].\n", None),
        "with a link to another page": ("Gear", "See [[Rope log]].", {}, f"{SECTIONS}See [[Sources/Keel log]].\n", LINK_ELSEWHERE),
        "at the start, though the end was asked for": (
            "Log", "It is calm.", {}, SECTIONS.replace("## Log\n", "## Log\nIt is calm.\n"), REPLACED_TEXT),
        "in another section": ("Log", "It is calm.", {}, f"{SECTIONS}It is calm.\n", REPLACED_TEXT),
        "beside the text that was to go": (
            "Gear", "A lamp.", {"position": "replace"}, f"{SECTIONS}A lamp.\n", REPLACED_TEXT),
        "in place of a section, without the one below it": (
            "Log", "It is calm.", {"position": "replace"}, f"{SECTIONS.partition('Wind.')[0]}It is calm.\n", REPLACED_TEXT),
        "in a section that nobody has": ("Tide", "It is low.", {}, f"{SECTIONS}\n## Tide\n\nIt is low.\n", PYTHON_REFUSES),
        "in a new section of two lines": (
            "Tide\n## Ebb", "It is low.", {"create_missing": True}, f"{SECTIONS}\n## Tide\n## Ebb\n\nIt is low.\n", PYTHON_REFUSES),
        "in a section with a link in its heading": ("[[Rope log]]", "It holds.", {}, SECTIONS, "matched_by_title"),
    }.items()},
    "words in a section and a tag lost": (
        _words("Gear", "A lamp."), (NOW.replace("  - bell\n", ""), f"{SECTIONS}A lamp.\n"), EARLIER_HEADER, (HEAD, SECTIONS)),
    "words in a section of a page that ends in blank lines": (
        _words("Gear", "A lamp."), (NOW, f"{SECTIONS}A lamp.\n\n\n"), None, (HEAD, f"{SECTIONS}\n\n")),
    "words in a section, and the blank lines at the end of the page lost": (
        _words("Gear", "A lamp."), (NOW, f"{SECTIONS}A lamp.\n"), REPLACED_TEXT, (HEAD, f"{SECTIONS}\n\n")),
    "words in a section of a page without a header": (
        _words("Gear", "A lamp."), (None, f"{SECTIONS}A lamp.\n"), None, (None, SECTIONS)),
    **{f"an observation {case}": (_unit(unit, text, **more), (DAYED, left), says, (HEAD, UNITS)) for case, (unit, text, more, left, says) in {
        "with other words": ("#dim", "The lamp was lit", {}, _changed(LAMP, "- [finding] The lamp was lit ^dim"), None),
        "with everything new": (
            "id of The lamp", "The lamp was lit", {"category": ["Rule", "finding"], "tags": ["Harbor"], "context": "by day"},
            _changed(LAMP, "- [rule, finding] The lamp was lit #harbor (by day) ^dim"), None),
        "with another category alone": (
            "#dim", "The lamp was dim", {"category": "rule"}, _changed("[finding] The lamp", "[rule] The lamp"), None),
        "without a name": ("id of The bell", "The bell rang once", {}, _changed(
            BELL, f"- [finding] The bell rang once ^{_name('observation', 'The bell rang once')}"), None),
        "under a heading": ("id of The knot", "The knot held.", {}, _changed("The knot holds.", "The knot held."), None),
        "with other rows": ("#knot", "The knot holds.", {"verdict": "", "as_of": "2026-02-03"}, _changed(
            "- verdict: confirmed\n- as_of: 2026-01-02", "- as_of: 2026-02-03"), None),
        "with a link": ("#dim", "Read [[Rope log]]", {}, _changed(LAMP, "- [finding] Read [[Notes/Rope log]] ^dim"), None),
        "with a link to another page": (
            "#dim", "Read [[Rope log]]", {}, _changed(LAMP, "- [finding] Read [[Sources/Keel log]] ^dim"), LINK_ELSEWHERE),
        "at the version that was read": (
            "#dim", "The lamp was lit", {"expected_revision": "now"}, _changed(LAMP, "- [finding] The lamp was lit ^dim"), None),
        "at another version than was read": (
            "#dim", "The lamp was lit", {"expected_revision": 1}, _changed(LAMP, "- [finding] The lamp was lit ^dim"), OTHER_VERSION),
        "with words that nobody asked for": (
            "#dim", "The lamp was lit", {}, _changed(LAMP, "- [finding] The lamp was lit well ^dim"), REPLACED_TEXT),
        "with its old tag": ("#dim", "The lamp was lit", {}, _changed("was dim", "was lit", " (at night)", ""), REPLACED_TEXT),
        "without its name": ("#dim", "The lamp was lit", {}, _changed(LAMP, "- [finding] The lamp was lit"), REPLACED_TEXT),
        "and the one below it lost": (
            "#dim", "The lamp was lit", {}, _changed(LAMP, "- [finding] The lamp was lit ^dim", f"{BELL}\n", ""), REPLACED_TEXT),
        "in the place of another one": ("#dim", "The lamp was lit", {}, _changed(BELL, "- [finding] The lamp was lit ^dim"), REPLACED_TEXT),
        "without a row of the reader's own": ("#knot", "The knot held.", {}, _changed(
            "The knot holds.", "The knot held.", "- seen_by: a diver\n", ""), REPLACED_TEXT),
        "with another verdict than was asked for": ("#knot", "The knot holds.", {"verdict": "refuted"}, _changed(
            "- verdict: confirmed", "- verdict: mixed"), REPLACED_TEXT),
        "that changed since it was read": (
            "an old id of The lamp", "The lamp was lit", {}, _changed(LAMP, "- [finding] The lamp was lit ^dim"), PYTHON_REFUSES),
        "of one line with a verdict": (
            "#dim", "The lamp was lit", {"verdict": "confirmed"}, _changed(LAMP, "- [finding] The lamp was lit ^dim"), PYTHON_REFUSES),
        "with links": ("#dim", "The lamp was lit", {"links": [{"relation": "supports", "page": "Rope log"}]},
                       _changed(LAMP, "- [finding] The lamp was lit ^dim"), LINKS_LOST),
        "of a kind of the vault's own": (
            "#knot", "The knot held.", {"kind": "tide_mark"}, _changed("The knot holds.", "The knot held."), "unit_kind"),
        "that no page has": ("#gull", "A gull sat there", {}, UNITS, "unit_unknown"),
    }.items()},
    "an observation and the old day": (
        _unit("#dim", "The lamp was lit"), (HEAD, _changed(LAMP, "- [finding] The lamp was lit ^dim")), HEADER_LINE, (HEAD, UNITS)),
    "an observation and a tag lost": (
        _unit("#dim", "The lamp was lit"), (DAYED.replace("  - bell\n", ""), _changed(LAMP, "- [finding] The lamp was lit ^dim")),
        EARLIER_HEADER, (HEAD, UNITS)),
    **{f"a new claim {case}": (_claim("The bell rang once", **named), (DAYED, left), says, (HEAD, UNITS))
       for case, (named, left, says) in {
        "without the word that it replaces one": ({"unit": "dim"}, f"{UNITS}{_new('The bell rang once')}", LINKS_LOST),
        "for a claim that is named twice": (
            {"unit": "dim", "span": BELL}, f"{UNITS}{_new('The bell rang once')}", PYTHON_REFUSES),
        "for one that no page has": ({"span": "A gull sat there"}, f"{UNITS}{_new('The bell rang once')}", "unit_unknown"),
        "for a text with a link": ({"span": "[[Rope log]]"}, f"{UNITS}{_new('The bell rang once')}", "unit_unknown"),
        "of one line": ({"unit": "dim", "kind": "observation"}, f"{UNITS}- [finding] The bell rang once ^once\n", PYTHON_REFUSES),
    }.items()},
    "tags of a page without a header": (TAGS, (None, TEXT), PYTHON_REFUSES, (None, TEXT)),
}


def whole(side: Side, number: int) -> bytes:
    """The page of ``side`` with an identity and a title of its own."""
    header, text = side
    page = text if header is None else f"---\n{header.format(identity=short_named(number))}\n---\n{text}"
    return page.replace("Bell log", f"Bell log {number}").encode()


def _named(root, path: str, args: dict, identity: uuid.UUID) -> dict:
    """The request ``args`` with the names that the page at ``path`` gives its reader, in place of what `_unit` has for them."""
    if not isinstance(name := args.get("observation"), str):
        return args
    (revision, sha256, text), = rows(root, "SELECT revision, sha256, CAST(body AS TEXT) FROM store_pages WHERE path = ?", path)
    reference = memory_refs.memory_ref(str(identity))
    if args.get("expected_revision") == "now":
        args = {**args, "expected_revision": revision}
    if name.startswith("#"):
        return {**args, "observation": f"{reference}{name}"}
    age, _, words = name.partition("id of ")
    units = semantic_units.parse_semantic_units(text.partition("\n---\n")[2], parent_ref=reference).units
    unit, = (unit for unit in semantic_units.source_bound_units(units, sha256, revision) if words in unit.content)
    named = observe_memory.unit_id(unit)
    return {**args, "observation": f"{named[:-1]}{'0' if named[-1] != '0' else '1'}" if age else named}


def test_an_edit_leaves_the_page_that_its_request_asks_for(stored, writer, monkeypatch):  # noqa: F811
    """Catches a core that changes another part of a page than its edit names, and an audit that blames a right edit."""
    monkeypatch.setattr(save_audit, "KEPT_EXAMPLES", len(EDITS))
    named_pages(writer)
    expected, unsettled, case_of = {}, Counter(), {}
    for number, (case, (args, left, says, *before)) in enumerate(EDITS.items()):
        path = f"Knowledge Base/Notes/Bell {number}.md"
        commit(writer, "create_note", path, whole(before[0] if before else (HEAD, TEXT), number))
        asked = _named(stored, path, args, short_named(number))
        case_of[core_save(stored, writer, "edit_note", path, whole(left, number), args=asked)] = case
        if says and ":" in says:
            expected[case] = says.split()
        elif says:
            unsettled[says] += 1
    made = audited(stored)
    different, unchecked, checked = judged(made)
    assert {case_of[token]: classes for token, classes in different.items()} == expected
    partly = made["commands"]["edit_note"]["asked"]["unjudged"]
    assert Counter(unchecked) + Counter(partly) == unsettled
    assert checked == len(EDITS) - sum(unchecked.values())


#: By action: an edit that has a rule, and the page that it leaves.
ONE_OF_EACH = {
    "replace_section": "words in the last section", "set_tags": "other tags", "set_fields": "a field that the page had",
    "edit_observation": "an observation with other words",
    "supersede_observation": "a new claim without the word that it replaces one",
}


def test_each_edit_that_the_core_may_make_has_a_case_here():
    """Catches an edit that a release opens without a page that its rule finds wrong."""
    opened = {each.partition(" ")[0] for each in save_audit.JUDGED["edit_note"].operations}
    # The links of an observation have their wrong saves in test_save_audit_links.py.
    assert opened == ONE_OF_EACH.keys() | {"replace_text", "link_observation"}


@pytest.mark.parametrize("case", ONE_OF_EACH.values())
def test_an_edit_of_a_text_that_its_caller_had_not_read_is_a_fault(stored, writer, case):  # noqa: F811
    """Catches a core that edits a page which changed since the id in the request was read, and an audit that blames an edit
    by the id of the page as it stood."""
    args, left, _says, *before = EDITS[case]
    expected = {}
    for number, unread in enumerate((b"", b"\nAn older line.\n")):
        path, earlier = f"Knowledge Base/Notes/Bell {number}.md", whole(before[0] if before else (HEAD, TEXT), number)
        commit(writer, "create_note", path, earlier)
        name = page_ids.page_id(str(short_named(number)), path, hashlib.sha256(earlier + unread).hexdigest())
        asked = {**_named(stored, path, args, short_named(number)), "note": name}
        related = _replacing(path, "dim", _name("correction", _ONCE)) if args["action"] == "supersede_observation" else None
        token = core_save(stored, writer, "edit_note", path, whole(left, number), args=asked, related=related)
        expected |= {token: [OTHER_VERSION]} if unread else {}
    assert judged(audited(stored)) == (expected, {}, 2)


def test_an_edit_of_an_observation_that_names_no_link_changes_none(stored, writer):  # noqa: F811
    """Catches a core that takes the link of an observation away, or gives it one, while its words change as they should."""
    args, left, _says, before = EDITS["an observation with other words"]
    path = "Knowledge Base/Notes/Bell 0.md"
    commit(writer, "create_note", path, whole(before, 0))
    asked = _named(stored, path, args, short_named(0))
    lamp = relationships.UnitIdentity("lamp", path, "dim")
    change = relationships.Change(actor="owner", identities=(lamp,), added=(
        relationships.Relationship("relation", lamp.id, "supports", target_page_path="Knowledge Base/Notes/Rope log.md"),))
    named_pages(writer)
    token = core_save(stored, writer, "edit_note", path, whole(left, 0), args=asked, related=change)
    assert judged(audited(stored)) == ({token: [LINKS_LOST]}, {}, 1)


#: By case: the request for a new claim, the page that the save left, the older and the new claim that the store then has, the
#: other relations of the new one, and what the audit says of them.
_ONCE = "The bell rang once"
_AFTER = f"{UNITS}{_new(_ONCE)}"
_BELL = _name("observation", "The bell rang twice")
_NAMED = _changed(BELL, f"{BELL} ^{_BELL}") + _new(_ONCE)
_ROPE = ("supports", "Rope log")
CLAIMS: dict[str, tuple[dict, str, tuple[str, str], tuple[tuple[str, str], ...], str | None]] = {
    "for a line with a name": (_claim(_ONCE, unit="dim"), _AFTER, ("dim", _name("correction", _ONCE)), (), None),
    "for a line without one": (
        _claim(_ONCE, span="The bell rang twice"), _NAMED, (_BELL, _name("correction", _ONCE)), (), None),
    "for a line that gets no name": (
        _claim(_ONCE, span="The bell rang twice"), _AFTER, (_BELL, _name("correction", _ONCE)), (), REPLACED_TEXT),
    "for one under a heading, whose kind it takes": (
        _claim(_ONCE, unit="knot"), f"{UNITS}{_new(_ONCE, kind='hypothesis')}", ("knot", _name("hypothesis", _ONCE)), (), None),
    "with all that a call can name": (
        _claim(_ONCE, unit="dim", category="Rule", kind="finding", tags=["Harbor"], context="by day", as_of="2026-02-03",
               links=[{"relation": "supports", "page": "Rope log"}]),
        UNITS + _new(_ONCE, "rule", "finding", "- tags: harbor\n- context: by day\n- as_of: 2026-02-03\n",
                     tags=("harbor",), context="by day"),
        ("dim", _name("finding", _ONCE, "rule", ("harbor",), "by day")), (_ROPE,), None),
    "without the link that was asked for": (
        _claim(_ONCE, unit="dim", links=[{"relation": "supports", "page": "Rope log"}]), _AFTER,
        ("dim", _name("correction", _ONCE)), (), LINKS_LOST),
    "with a link that nobody asked for": (
        _claim(_ONCE, unit="dim"), _AFTER, ("dim", _name("correction", _ONCE)), (_ROPE,), LINKS_LOST),
    "for another claim than was named": (_claim(_ONCE, unit="dim"), _AFTER, ("knot", _name("correction", _ONCE)), (), LINKS_LOST),
    "with other words": (
        _claim(_ONCE, unit="dim"), f"{UNITS}{_new('It rang')}", ("dim", _name("correction", "It rang")), (), LINKS_LOST),
    "in the place of the older one": (
        _claim(_ONCE, unit="dim"), _changed(f"{LAMP}\n", "") + _new(_ONCE), ("dim", _name("correction", _ONCE)), (), REPLACED_TEXT),
}


@pytest.mark.parametrize("case", CLAIMS)
def test_a_new_claim_replaces_the_one_that_its_request_names(stored, writer, case):  # noqa: F811
    """Catches a core that writes the new claim as it should while the store says that it replaces another one, or nothing."""
    args, left, (older, newer), more, says = CLAIMS[case]
    path = "Knowledge Base/Notes/Bell 0.md"
    commit(writer, "create_note", path, whole((HEAD, UNITS), 0))
    named_pages(writer)
    token = core_save(stored, writer, "edit_note", path, whole((DAYED, left), 0), args=args, related=_replacing(path, older, newer, more))
    different, unchecked, _count = judged(audited(stored))
    assert unchecked == {}
    assert (says in different[token]) if says else not different, different


def test_a_claim_is_replaced_once(stored, writer):  # noqa: F811
    """Catches a core that gives a claim a second replacement, which Python refuses, so that two claims stand as the true one."""
    path = "Knowledge Base/Notes/Bell 0.md"
    commit(writer, "create_note", path, whole((HEAD, UNITS), 0))
    named_pages(writer)
    core_save(stored, writer, "edit_note", path, whole((DAYED, _AFTER), 0), args=_claim(_ONCE, unit="dim"),
              related=_replacing(path, "dim", _name("correction", _ONCE)))
    again = f"{_AFTER}{_new('It rang')}"
    token = core_save(stored, writer, "edit_note", path, whole((DAYED, again), 0), args=_claim("It rang", unit="dim"),
                      related=_replacing(path, "dim", _name("correction", "It rang"), is_known=True))
    assert judged(audited(stored)) == ({token: [PYTHON_REFUSES]}, {}, 2)


def _replacing(
    path: str, older: str, newer: str, more: tuple[tuple[str, str], ...] = (), *, is_known: bool = False,
) -> relationships.Change:
    """What the store gets beside a new claim: that ``newer`` replaces ``older``, and the other relations of the new one.
    ``is_known`` says that the store has the older one already."""
    relation, _ = unit_edges.supersession_edge(relation_registry.core_registry(), older)
    ends = [relationships.UnitIdentity(f"{path}#{name}", path, name) for name in (older, newer)]
    return relationships.Change(actor="owner", identities=tuple(ends[is_known:]), added=(
        relationships.Relationship(f"{path}#{newer} replaces", ends[1].id, relation, target_unit_id=ends[0].id),
        *(relationships.Relationship(f"{path}#{newer} {number}", ends[1].id, kind, target_page_path=f"Knowledge Base/Notes/{name}.md")
          for number, (kind, name) in enumerate(more))))
