"""The engine saves and restores the registries whose overlay may touch a shipped entry as Python does, and answers a
proposal alike: the fields of a page, the formats of an export and the roles of a relationship.

The frame of these tests, and how to run them, is that of ``test_schema_saves.py``.
"""

from __future__ import annotations

import json
import pickle
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from read_conformance import fixtures
from read_door_service import Service
from test_read_engine import built_engine  # noqa: F401
from test_save_route import _made as _by_writer
from test_save_route import service  # noqa: F401
from test_schema_saves import (  # noqa: F401
    COMMAND,
    TRAPS,
    _frame,
    _made,
    _proposed,
    _upsert,
    binary,
    coordinator_url,
    inputs,
    needs_engine,
    owner,
    vault_root,
)
from write_conformance import cli, drawn
from write_conformance.cases import OPEN
from write_conformance.score import OPENING

from evermatter import export_parsers, page_fields, save_state_schema
from evermatter.vocabulary import contract, registry, registry_specs

pytestmark = pytest.mark.timeout(1500)

FIELDS, FORMATS, ROLES = "page-fields", "source-formats", "relationship-roles"
Proposal = tuple[str, str | None, Any, str | None]


def _attributes(key: str, **attributes: Any) -> dict[str, Any]:
    return _upsert(key, attributes=attributes)


def _rows(rows: str) -> str:
    return f"schema_version: 1\nentries: {{{rows}}}\n"


#: An overlay that a person wrote: comments, line ends of another system, another order, and no end of the last line.
RETIRED = """# Fields that we do not use.
entries:
  uploader:
    status: deprecated   # nobody asks for it
    label: Uploader
    attributes: {source: link, link: uploader, role: provenance, field: uploader}
  "projects":
    attributes: {}
    status: "deprecated"
schema_version: 1""".replace("\n", "\r\n")

#: Each proposal with its registry and the overlay that it meets, and the reason of one that Python answers.
OF_FIELDS: list[Proposal] = [
    (FIELDS, None, {"deprecate": {"uploader": None}}, None),
    (FIELDS, None, {"deprecate": {"uploader": ""}}, None),
    (FIELDS, None, _upsert("uploader", status="deprecated"), None),
    (FIELDS, None, _upsert("projects", status="deprecated", label="Projects", attributes={
        "shape": "list", "role": "pointer", "field": "projects", "carries": "project-key"}), None),
    (FIELDS, None, _upsert("uploader"), None),
    (FIELDS, None, _upsert("uploader", label=None, attributes={}), None),
    (FIELDS, None, {"upsert": {}}, None),
    (FIELDS, RETIRED, {"upsert": {}}, None),
    (FIELDS, RETIRED, {"deprecate": {"published": None}}, None),
    (FIELDS, RETIRED, _upsert("uploader"), None),  # its row loses all but its status
    (FIELDS, RETIRED, {"deprecate": {"uploader": None}}, None),
    (FIELDS, RETIRED, {"upsert": {"part-of": {"status": "deprecated"}}, "deprecate": {"next-part": None}}, None),
    (FIELDS, RETIRED, _upsert("uploader", status="active"), "args_unported"),
    (FIELDS, None, {"deprecate": {"uploader": "published"}}, "args_unported"),
    (FIELDS, None, _upsert("uploader", label="Sender"), "args_unported"),
    (FIELDS, None, _upsert("uploader", label=" "), "args_unported"),
    (FIELDS, None, _upsert("uploader", description="Who sent it."), "args_unported"),
    (FIELDS, None, _attributes("uploader", link="sender"), "args_unported"),
    (FIELDS, None, _attributes("uploader", shape="list"), "args_unported"),
    (FIELDS, None, _attributes("uploader", field=None), "args_unported"),
    (FIELDS, None, _attributes("uploader", colour="red"), "args_unported"),
    (FIELDS, None, _upsert("buoy-number", label="Buoy number", attributes={"field": "buoy", "role": "pointer"}), "args_unported"),
    (FIELDS, None, {"deprecate": {"buoy-number": None}}, "args_unported"),
    (FIELDS, None, {"alias": {"uploader": ["sender"]}}, "args_unported"),
    (FIELDS, None, {"remove": ["uploader"]}, "args_unported"),
    (FIELDS, RETIRED, {"remove": ["uploader"]}, "args_unported"),
    (FIELDS, None, {"deprecate": {"uploader": None, "published": None}}, "args_unported"),
    *((FIELDS, text, {"deprecate": {"published": None}}, "page_unported") for text in (
        _rows("buoy-number: {status: deprecated}"), _rows("uploader: {label: Sender}"), _rows("uploader: {status: resting}"),
        _rows("uploader: {aliases: [sender]}"), _rows("uploader: null"), _rows("5: {status: deprecated}"),
        _rows("Uploader: {status: deprecated}"), _rows("uploader: {attributes: {field: on}}"),
        _rows("uploader: &one {status: deprecated}, published: *one"), _rows("uploader: {}, uploader: {status: deprecated}"),
        "entries: {}\n", "schema_version: 1.0\nentries: {}\n", "schema_version: 1\nentries: null\n")),
]

#: One format of the vault's own for each parser. The names stand in no alphabetical order, since a preview keeps the
#: order of the caller.
LOGBOOK = {"parser": "chatgpt-conversations", "item_keys": ["tide", "berth"], "file_glob": "logbook-*.json", "item_kind": "session",
           "untitled": "Untitled watch", "roles": {"pilot": "The pilot", "keeper": "The keeper"}, "attachment": "Chart"}
HERBARIUM = {"root": "herb-export", "file_glob": "*.herb", "parser": "evernote-notes", "item_kind": "app-note", "untitled": "Untitled leaf",
             "words": {"updated": "Pressed again", "created": "Pressed", "tags": "Beds", "source": "Garden", "kept": "kept in the press",
                       "attachments": "Leaves", "extracted": "filed alone", "cut_short": "[leaf cut]"}}
POSTBAG = {"parser": "gmail-mbox", "file_glob": "postbag?.mbox", "label_header": "X-Postbag", "skip_labels": [], "item_kind": "correspondence",
           "untitled": "No heading", "words": {"kept": "kept in the bag", "attachments": "Parcels", "cut_short": "[cut]", "extracted": "filed alone"}}
SLIDES = {"parser": "photo-sidecar", "replaced": {"?": "_", "&": "-", "#": "on"[0]}, "item_keys": ["title", "shutter"], "file_glob": "*.slide.json",
          "suffix_word": "slide-facts", "media_name_limit": 47, "sidecar_name_limit": 255}
OWN = {"harbor-logbook": LOGBOOK, "claude-logbook": {**LOGBOOK, "parser": "claude-conversations"}, "herb-notes": HERBARIUM,
       "postbag-letters": POSTBAG, "slide-facts": SLIDES}


def _format(key: str, **changed: Any) -> dict[str, Any]:
    return _attributes(key, **{**OWN[key], **changed})


def _without(key: str, name: str) -> dict[str, Any]:
    return _attributes(key, **{held: value for held, value in OWN[key].items() if held != name})


EXPORTS = """# The exports of the harbor.
entries:
  old-slides:
    label: 'Slides'
    attributes: {suffix_word: slide-facts, parser: photo-sidecar, media_name_limit: 0x2F, sidecar_name_limit: 1_0, # odd numbers
      item_keys: [title, "on"], file_glob: '*.slide.json', replaced: {"?": _, '&': "-"}}
  gmail-mbox:
    status: deprecated
    label: Gmail mailbox
    attributes: {untitled: "No heading", parser: gmail-mbox}
  chatgpt-conversations: {attributes: {roles: {tool: "1e3", user: Me}}}
schema_version: 1
""".replace("\n", "\r\n")
#: The renderer does not prove that it writes this line end as Python does, but no line of a format has one.
UNPRINTED = {trap for trap in TRAPS if not trap.isprintable()}

OF_FORMATS: list[Proposal] = [
    *((FORMATS, text, _upsert(key, attributes=attributes, label="Ours", description="An invented export."), None)
      for key, attributes in OWN.items() for text in (None, EXPORTS)),
    *((FORMATS, None, _format("harbor-logbook", untitled=trap), "args_unported" if trap in UNPRINTED or len(trap) > 80 else None) for trap in TRAPS),
    *((FORMATS, None, _format("harbor-logbook", item_keys=[trap, "berth"]),
       "args_unported" if trap in UNPRINTED or len(trap) > 128 else None) for trap in TRAPS),
    *((FORMATS, None, _format("harbor-logbook", roles={trap: trap, "keeper": "K"}),
       "args_unported" if trap in UNPRINTED or len(trap) > 64 else None) for trap in TRAPS),
    *((FORMATS, None, _upsert("harbor-logbook", attributes=LOGBOOK, description=trap), {"a\u0085b": "edge_check"}.get(trap)) for trap in TRAPS),
    (FORMATS, EXPORTS, {"upsert": {}}, None),
    # A shipped format, whose row holds each word that a vault may change.
    (FORMATS, None, {"deprecate": {"evernote-notes": None}}, None),
    (FORMATS, None, {"deprecate": {"google-photos-sidecar": None}}, None),
    (FORMATS, None, _attributes("evernote-notes", untitled="Untitled leaf"), None),
    (FORMATS, None, _attributes("chatgpt-conversations", roles={"user": "Me", "assistant": "It"}, attachment="Chart"), None),
    (FORMATS, None, _attributes("evernote-notes", words=HERBARIUM["words"], root="en-export"), None),
    (FORMATS, None, _attributes("gmail-mbox", skip_labels=["Offers", "on"]), None),
    (FORMATS, None, _attributes("google-photos-sidecar", replaced={"?": "_", "&": "_"}), None),
    (FORMATS, EXPORTS, _attributes("chatgpt-conversations", untitled="Untitled watch"), None),
    (FORMATS, EXPORTS, _upsert("chatgpt-conversations", status="deprecated"), None),
    (FORMATS, EXPORTS, _upsert("gmail-mbox", attributes={"skip_labels": []}), None),
    (FORMATS, EXPORTS, _upsert("old-slides", description="1_000"), None),
    (FORMATS, EXPORTS, _attributes("old-slides", replaced={"&": "-", "?": "_"}), None),
    (FORMATS, EXPORTS, {"deprecate": {"old-slides": None}}, None),
    (FORMATS, EXPORTS, {"upsert": {"herb-notes": {"attributes": HERBARIUM}}, "deprecate": {"old-slides": None}}, None),
    (FORMATS, EXPORTS, {"deprecate": {"gmail-mbox": None}}, None),
    (FORMATS, EXPORTS, _upsert("gmail-mbox", status="active"), "args_unported"),
    (FORMATS, None, {"deprecate": {"evernote-notes": "harbor-logbook"}}, "args_unported"),
    (FORMATS, EXPORTS, {"deprecate": {"old-slides": "evernote-notes"}}, "args_unported"),
    *((FORMATS, None, proposal, "args_unported") for proposal in (
        _upsert("evernote-notes", label="Notes"), _attributes("evernote-notes", root="herb-export"),
        _attributes("evernote-notes", item_kind="session"), _attributes("evernote-notes", file_glob="*.herb"),
        _attributes("google-photos-sidecar", sidecar_name_limit=47), _attributes("google-photos-sidecar", sidecar_name_limit=46.0),
        _attributes("google-photos-sidecar", untitled="Untitled slide"), _attributes("chatgpt-conversations", words={"kept": "kept"}),
        _attributes("evernote-notes", words={"kept": "kept"}), _attributes("evernote-notes", words=None),
        {"alias": {"evernote-notes": ["leaves"]}}, {"remove": ["evernote-notes"]}, _upsert("harbor-logbook"),
        _attributes("harbor-logbook", parser="harbor-logbook"), _attributes("harbor-logbook", parser=["gmail-mbox"]),
    )),
    *((FORMATS, None, _without(key, name), "args_unported") for key, attributes in OWN.items() for name in attributes),
    # A fact of a wrong shape, and those at the bound of a right one.
    *((FORMATS, None, _format(key, **{name: value}), reason) for key, name, value, reason in (
        ("harbor-logbook", "file_glob", "logs/*.json", "args_unported"), ("harbor-logbook", "file_glob", "logs\\*", "args_unported"),
        ("harbor-logbook", "file_glob", ".logbook", "args_unported"), ("harbor-logbook", "file_glob", "*?*", "args_unported"),
        ("harbor-logbook", "file_glob", "*a", None), ("harbor-logbook", "file_glob", "a" * 255, None),
        ("harbor-logbook", "file_glob", "a" * 256, "args_unported"), ("harbor-logbook", "file_glob", "höfen ö*", None),
        ("harbor-logbook", "item_keys", [], "args_unported"), ("harbor-logbook", "item_keys", "tide", "args_unported"),
        ("harbor-logbook", "item_keys", ["tide", 5], "args_unported"), ("harbor-logbook", "item_keys", ["tide", "tide"], None),
        ("harbor-logbook", "item_keys", [["tide"]], "args_unported"), ("harbor-logbook", "item_kind", "k" * 65, "args_unported"),
        ("harbor-logbook", "item_kind", "k" * 64, None), ("harbor-logbook", "roles", {}, "args_unported"),
        ("harbor-logbook", "roles", {"pilot": 5}, "args_unported"), ("harbor-logbook", "roles", {"pilot": {"a": "b"}}, "args_unported"),
        ("harbor-logbook", "roles", ["pilot"], "args_unported"), ("harbor-logbook", "untitled", "höfen" * 16, None),
        ("harbor-logbook", "untitled", "höfen" * 16 + "x", "args_unported"), ("harbor-logbook", "untitled", True, "args_unported"),
        ("harbor-logbook", "attachment", "a\u00adb", "args_unported"), ("harbor-logbook", "attachment", "a\u0378b", "args_unported"),
        ("herb-notes", "root", "herb export", "args_unported"), ("herb-notes", "root", "kräuter", None),
        ("herb-notes", "words", {**HERBARIUM["words"], "more": "More"}, "args_unported"),
        ("herb-notes", "words", {**HERBARIUM["words"], "kept": " "}, "args_unported"),
        ("postbag-letters", "label_header", "X-Post:bag", "args_unported"), ("postbag-letters", "label_header", "X Post", "args_unported"),
        ("postbag-letters", "skip_labels", ["Offers"] * 64, None), ("postbag-letters", "skip_labels", ["Offers"] * 65, "args_unported"),
        ("postbag-letters", "skip_labels", None, "args_unported"), ("postbag-letters", "words", HERBARIUM["words"], "args_unported"),
        ("slide-facts", "suffix_word", "slide.facts", "args_unported"), ("slide-facts", "suffix_word", "fäcts", "args_unported"),
        ("slide-facts", "sidecar_name_limit", 0, "args_unported"), ("slide-facts", "sidecar_name_limit", 256, "args_unported"),
        ("slide-facts", "sidecar_name_limit", 46.5, "args_unported"), ("slide-facts", "sidecar_name_limit", 46.0, "args_unported"),
        ("slide-facts", "sidecar_name_limit", True, "args_unported"), ("slide-facts", "sidecar_name_limit", 10**30, "args_unported"),
        ("slide-facts", "sidecar_name_limit", "46", "args_unported"), ("slide-facts", "replaced", {}, "args_unported"),
        ("slide-facts", "replaced", {"ab": "_"}, "args_unported"), ("slide-facts", "replaced", {"ö": "", "a": "b"}, "args_unported"),
        ("slide-facts", "replaced", {chr(97 + at): "_" for at in range(16)}, None),
        ("slide-facts", "replaced", {chr(97 + at): "_" for at in range(17)}, "args_unported"),
        ("slide-facts", "replaced", {"\U0001f6a2": " ", "\t": "\u00a0"}, None),
    )),
    # Python reports a row that it refuses and keeps the others. The engine gives such an overlay back.
    *((FORMATS, _rows(rows), {"deprecate": {"evernote-notes": None}}, "page_unported") for rows in (
        "harbor-logbook: {status: deprecated}", "gmail-mbox: {label: Post}", "gmail-mbox: {attributes: {words: {kept: kept}}}",
        "gmail-mbox: {attributes: {untitled: on}}", "gmail-mbox: {attributes: {untitled: 2026-03-06}}",
        "google-photos-sidecar: {attributes: {sidecar_name_limit: 4.6e+1}}", "google-photos-sidecar: {attributes: {media_name_limit: 100000000000000000000000}}",
        "Gmail-Mbox: {status: deprecated}", "gmail-mbox: {colour: red}")),
]

#: Roles of the vault's own, and more forms of shipped ones.
CREW = """# Who is who.
entries:
  workshop-mentor:
    aliases: [the mentor, 'Meister', "mentor's"]   # three forms
    label: Mentor
    attributes: {bare: [Mentor, MEISTER]}
  partner:
    aliases: [co-founder, partners, "2026"]
    attributes: {bare: null}
  cousin: {status: deprecated}
schema_version: 1""".replace("\n", "\r\n")
#: What a form of a role may be: folded, plain words, at most three.
FORMS = ("Größe", "STRASSE", "ﬁne rope", "Ｗｉｄｅ", "õpetaja", "naïve", "учитель", "Σίσυφος", "שכן", "港口", "क्षेत्री", "o\u0301ar", "İpek", "x²",
         "on", "1000", "1e3", "rope-maker", "rope\u2010maker", "rope\u2011maker", "the maker\u2019s", "ro\u00adpe", "x² rope", "a b c", "third 3rd", "r" * 48)
NO_FORMS = ("½ boat", "1_000", "rope, maker", "a b c d", "r" * 49, "rope  maker", "(rope)", "rope/maker", "\U0001f6a2", "a\tb", "-rope", "'s", "rope\u2013maker",
            "a\u200db", "\u0378x", "Rope.", "a\u0301\u0378")

OF_ROLES: list[Proposal] = [
    *((ROLES, None, _upsert("supplier", label="Supplier", aliases=[form, "vendor"]), None) for form in FORMS),
    *((ROLES, CREW, _upsert("partner", aliases=[form]), None) for form in FORMS),
    *((ROLES, CREW, _attributes("supplier", bare=["Supplier"]) | {"alias": {"partner": [form]}}, None) for form in FORMS[:4]),
    *((ROLES, None, _upsert("supplier", aliases=[form]), "args_unported") for form in NO_FORMS),
    *((ROLES, None, {"alias": {"partner": [form]}}, "args_unported") for form in NO_FORMS),
    *((ROLES, None, _upsert("supplier", description=trap), {"a\u0085b": "edge_check"}.get(trap)) for trap in TRAPS),
    (ROLES, None, _upsert("supplier"), None),
    (ROLES, None, _upsert("supplier", label=" ", aliases=[" ", ""]), None),
    (ROLES, None, {"upsert": {}}, None),
    (ROLES, CREW, {"upsert": {}}, None),
    (ROLES, None, _upsert("supplier", aliases=[f"maker {at}" for at in range(47)]), None),
    (ROLES, None, _upsert("supplier", aliases=[f"maker {at}" for at in range(48)]), "args_unported"),
    (ROLES, None, _upsert("supplier", aliases=["Supplier", "SUPPLIER"], label="supplier"), None),
    # A bare form is one word, and a form of the role.
    (ROLES, None, _upsert("supplier", aliases=["the vendor", "Vendor"], attributes={"bare": ["vendor", "VENDOR"]}), None),
    (ROLES, None, _upsert("supplier", aliases=["the vendor"], attributes={"bare": ["the vendor"]}), "args_unported"),
    (ROLES, None, _attributes("supplier", bare=["vendor"]), "args_unported"),
    (ROLES, None, _attributes("supplier", bare="supplier"), "args_unported"),
    (ROLES, None, _attributes("supplier", bare=[5]), "args_unported"),
    (ROLES, None, _attributes("supplier", bare=[]), None),
    (ROLES, None, _attributes("supplier", bare=None), None),
    (ROLES, None, _attributes("supplier", colour="red"), "args_unported"),
    # A shipped role.
    (ROLES, None, _attributes("partner", bare=["partner", "Partners"]), None),
    (ROLES, None, _upsert("partner", label="Partner", aliases=["co-owner"], attributes={"bare": ["co-owner"]}), None),
    (ROLES, None, {"alias": {"partner": ["partners", "Partners", "co-owner"]}}, None),
    (ROLES, None, {"alias": {"partner": []}}, None),
    (ROLES, None, {"deprecate": {"partner": None}}, None),
    (ROLES, CREW, {"deprecate": {"partner": None}}, None),
    (ROLES, CREW, _attributes("partner", bare=[]), None),
    (ROLES, CREW, _upsert("cousin", aliases=["cousin of old"]), None),
    (ROLES, CREW, {"deprecate": {"cousin": None}}, None),
    (ROLES, CREW, _upsert("cousin", status="active"), "args_unported"),
    (ROLES, None, _upsert("partner", label="Co-owner"), "args_unported"),
    (ROLES, None, _upsert("partner", description="Who owns the boat too."), "args_unported"),
    (ROLES, None, {"deprecate": {"partner": "cousin"}}, "args_unported"),
    (ROLES, CREW, {"deprecate": {"workshop-mentor": "partner"}}, "args_unported"),
    (ROLES, None, {"remove": ["partner"]}, "args_unported"),
    (ROLES, CREW, {"remove": ["workshop-mentor"]}, "args_unported"),
    # A form belongs to one role that is in service.
    (ROLES, None, _upsert("supplier", aliases=["Partner"]), "args_unported"),
    (ROLES, None, {"alias": {"partner": ["COUSIN"]}}, "args_unported"),
    (ROLES, CREW, _upsert("supplier", aliases=["meister"]), "args_unported"),
    (ROLES, CREW, _upsert("supplier", status="deprecated", aliases=["meister"]), None),
    (ROLES, CREW, _upsert("supplier", aliases=["cousin"]), None),
    (ROLES, None, {"deprecate": {"partner": None}, "upsert": {"supplier": {"label": "Supplier"}}}, None),
    # Python takes this row, and refuses it when it reads the text that it saved, where the rows stand by their keys.
    (ROLES, _rows("partner: {status: deprecated}"), _upsert("boat-owner", aliases=["partner"]), "args_unported"),
    (ROLES, _rows("partner: {status: deprecated}"), _upsert("supplier", aliases=["partner"]), None),
    *((ROLES, _rows(rows), _upsert("supplier"), "page_unported") for rows in (
        "mentor: {aliases: [cousin]}", "mentor: {aliases: ['a, b']}", "mentor: {attributes: {bare: [teacher]}}", "partner: {label: Owner}",
        "mentor: {parent: partner}", "mentor: {aliases: on}", "mentor: {label: 5}", "Mentor: {}")),
]


def _answers(binary: str, inputs: dict[str, Any], folder: Path, proposals: list[Proposal]) -> list[Any]:  # noqa: F811
    """What each proposal gives that the engine answers unlike Python, or gives back for another reason."""
    roots: dict[tuple[str, str | None], Path] = {}
    calls = []
    for name, text, proposal, _reason in proposals:
        if (name, text) not in roots:
            root = roots[name, text] = folder / f"written-{len(roots)}"
            overlay = registry_specs()[name].overlay(root)
            overlay.parent.mkdir(parents=True)
            if text is not None:
                overlay.write_bytes(text.encode())
        calls.append(_frame(roots[name, text], inputs, name, proposal=proposal))
    wrong = []
    for (name, text, proposal, reason), ours in zip(proposals, _made(binary, folder, calls), strict=True):
        try:
            theirs = {"refused": reason} if reason else _proposed(roots[name, text], name, proposal)
        except registry.RegistryError as error:
            theirs = str(error)
        # Text, since two objects are equal whose fields are in another order.
        if json.dumps(ours, ensure_ascii=False) != json.dumps(theirs, ensure_ascii=False):
            wrong.append(f"{name} {proposal}\n{text}\npython {theirs}\nengine {ours}")
    return wrong


@pytest.mark.parametrize("proposals", [OF_FIELDS, OF_FORMATS, OF_ROLES], ids=[FIELDS, FORMATS, ROLES])
def test_a_proposal_is_answered_as_python_answers_it(proposals, binary, inputs, owner, tmp_path):  # noqa: F811
    wrong = _answers(binary, inputs, tmp_path, proposals)
    assert not wrong, "\n\n".join(wrong)


def _is_left_to_python(proposal: Any) -> bool:
    """A removal, and two entries in one verb: Python may save these, and the engine gives them back in every registry."""
    return "remove" in proposal or any(isinstance(rows, dict) and len(rows) > 1 for rows in proposal.values())


def test_the_engine_gives_back_little_that_python_would_save(owner, tmp_path):  # noqa: F811
    """A proposal that the engine gives back although Python would save it may hide a rule that the engine has wrong."""
    kept = []
    for at, (name, text, proposal, reason) in enumerate([*OF_FIELDS, *OF_FORMATS, *OF_ROLES]):
        if reason != "args_unported" or _is_left_to_python(proposal):
            continue
        root = tmp_path / str(at)
        overlay = registry_specs()[name].overlay(root)
        overlay.parent.mkdir(parents=True)
        if text is not None:
            overlay.write_bytes(text.encode())
        try:
            if contract.propose(root, registry_specs()[name], proposal)["valid"]:
                kept.append((name, proposal))
        except TypeError:  # Python looks up a list among the names of the parsers
            assert proposal == _attributes("harbor-logbook", parser=["gmail-mbox"])
    assert kept == [
        # The row of a shipped entry has no place for a replacement, so Python takes it and loses it.
        (FORMATS, {"deprecate": {"evernote-notes": "harbor-logbook"}}),
        (ROLES, {"deprecate": {"partner": "cousin"}}),
        # Python saves a text in which it finds a fault afterwards.
        (ROLES, _upsert("boat-owner", aliases=["partner"])),
    ]


def test_the_state_names_each_registry_with_its_grammar(owner, tmp_path):  # noqa: F811
    def stated(name: str) -> dict[str, Any]:
        return save_state_schema.state(tmp_path, {"operation": "schema.save", "arguments": {"subject": name}})["registry"]

    assert {name: stated(name)["grammar"] for name in (FIELDS, FORMATS, ROLES)} == {
        FIELDS: "page_fields", FORMATS: "source_formats", ROLES: "relationship_roles"}
    # Each parser of the code has its turn in the tests, and the engine reads its facts from the state.
    assert {attributes["parser"] for attributes in OWN.values()} == set(export_parsers.PARSERS)


def _changed(frame: dict[str, Any], change: dict[str, Any], *path: Any) -> dict[str, Any]:
    changed = json.loads(json.dumps(frame))
    held = changed["state"]["schema"]["registry"]
    for part in path:
        held = held[part]
    held.update(change)
    return changed


@pytest.mark.parametrize(("name", "text", "key"), [
    (FIELDS, RETIRED, "published"), (FORMATS, EXPORTS, "old-slides"), (ROLES, CREW, "partner")], ids=[FIELDS, FORMATS, ROLES])
def test_the_engine_gives_back_a_state_or_an_overlay_that_is_not_the_one_it_knows(name, text, key, binary, inputs, owner, tmp_path):  # noqa: F811
    root = tmp_path / "written"
    overlay = registry_specs()[name].overlay(root)
    overlay.parent.mkdir(parents=True)
    overlay.write_bytes(text.encode())
    good = _frame(root, inputs, name, proposal=_upsert(key))
    asked = [
        ({**good, "text": good["text"] + "\n# more\n"}, "conflict"),
        (_changed(good, {"digest": "0"}), "page_unported"),
        (_changed(good, {"is_clean": False}), "page_unported"),
        (_changed(good, {"grammar": "fixed"}), "registry_skew"),
        (_changed(good, {"more": 1}, "grammar_state"), "registry_skew"),
        ({**good, "state": {**good["state"], "schema": {"is_open": False, "registry": None}}}, "governance"),
    ]
    made = _made(binary, tmp_path, [good, *(frame for frame, _reason in asked)])
    assert set(made[0]) == {"answer", "text"}
    assert made[1:] == [{"refused": reason} for _frame, reason in asked]


#: The saves of each case that Python makes, by the engine's name for the reason.
KEPT: dict[str, dict[str, int]] = {
    "fields": {},
    "own_page_field": {},
    "fields_by_hand": {},
    "fields_refused": {"args_unported": 9},
    "formats": {},
    "formats_by_hand": {},
    "formats_refused": {"args_unported": 7},
    "roles": {},
    "roles_by_hand": {},
    "roles_refused": {"args_unported": 7},
    "many_roles": {"args_unported": 1},  # the oldest version is gone
    "roles_governed": {"governance": 1},
}
#: The saves of other commands in a case, all of which Python makes: a field that marks the owner's page.
BESIDE = {"own_page_field": {"Python: edit_note args_unported": 1}}


@needs_engine
@pytest.mark.parametrize("layout", fixtures.LAYOUTS)
@pytest.mark.parametrize("cases", [
    ("fields", "fields_refused"), ("own_page_field", "fields_by_hand", "formats_by_hand"), ("formats", "formats_refused"),
    ("roles", "roles_refused"), ("roles_by_hand", "many_roles", "roles_governed"),
], ids="+".join)
def test_a_save_of_the_engine_stores_and_answers_what_python_does(
    cases: tuple[str, ...], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    named = [part for case in cases for part in ("--case", f"{COMMAND}/{case}")]
    code = cli.main(["--candidate", "served", *named, "--layout", layout, "--out", str(tmp_path)])
    assert code == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = Counter(board["layouts"][layout]["commits"])
    assert made.pop("core", 0) > 0
    kept: Counter[str] = Counter()
    for case in cases:
        kept.update({f"Python: {COMMAND} {reason}": count for reason, count in KEPT[case].items()})
        kept.update(BESIDE.get(case, {}))
    assert made == kept
    # No save of a case that is to be made by the engine is Python's.
    given_back = {step.partition("/")[2].partition("#")[0] for reason, steps in board["uncompared_reasons"].items()
                  if "no save that" not in reason for step in steps}
    assert given_back == {case for case in cases if KEPT[case] or case in BESIDE}


#: The format that the vault of a service sees in a file of this name, which holds these items.
RECOGNISED = """
import json, os, tempfile
from pathlib import Path
from evermatter import source_formats
file = Path(tempfile.mkdtemp()) / "logbook-1.json"
file.write_text(json.dumps([{"tide": 1, "berth": 2}]))
found = source_formats.recognise(Path(os.environ["EVERMATTER_VAULT_PATH"]), file)
print(json.dumps(None if found is None else [found.key, found.untitled]))
"""


def test_a_service_goes_on_from_a_save_of_the_engine(service: Service) -> None:  # noqa: F811
    """Catches a read or a filing that does not know what was saved a moment ago, and an engine that saves under rules of
    access that came after its plan."""
    def called(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        reply = service.mcp(tool, arguments, service.owner)
        assert "error" not in reply, (reply, service.tail())
        return reply

    def inspected(subject: str) -> dict[str, Any]:
        return called("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": subject, "limit": 50}})

    def saved(subject: str, proposal: dict[str, Any]) -> dict[str, int]:
        """Who made this save."""
        before = _by_writer(service, COMMAND)
        called("manage_memory", {"operation": "schema.save", "arguments": {
            "subject": subject, "proposal": proposal, "why": "An invented word.", "expected_hash": inspected(subject)["content_hash"]}})
        return dict(_by_writer(service, COMMAND) - before)

    def shown(subject: str, key: str) -> dict[str, Any]:
        return {row["key"]: row for row in inspected(subject)["entries"]}[key]

    tried: list[str] = []

    def by_core() -> bool:
        tried.append(f"rope-seller-{len(tried)}")
        return saved(ROLES, _upsert(tried[-1])) == {"core": 1} or bool(time.sleep(2))

    service.until(by_core, 120)

    assert saved(ROLES, _upsert("supplier", aliases=["rope vendor"])) == {"core": 1}
    assert shown(ROLES, "supplier")["aliases"] == ["rope vendor"]

    assert service.run(RECOGNISED) is None
    assert saved(FORMATS, _format("harbor-logbook")) == {"core": 1}
    assert service.run(RECOGNISED) == ["harbor-logbook", LOGBOOK["untitled"]]
    assert saved(FORMATS, {"deprecate": {"harbor-logbook": None}}) == {"core": 1}
    assert service.run(RECOGNISED) is None

    assert saved(FIELDS, {"deprecate": {"uploader": None}}) == {"core": 1}
    assert shown(FIELDS, "uploader")["status"] == "deprecated"

    (service.root / "fault").write_text("policy")  # the last one, since the policy stays
    assert saved(ROLES, _upsert("late-word")) == {"conflict": 1}
    assert saved(ROLES, _upsert("later-word")) == {"governance": 1}


#: How many cases of each kind the test below draws. Every third one changes what an earlier one made.
DRAWN = 9


def _drawer(seed: int) -> drawn._Draw:  # noqa: SLF001
    """One without a store: these cases hang on the seed alone."""
    draw = object.__new__(drawn._Draw)  # noqa: SLF001
    draw._begin(seed)  # noqa: SLF001
    return draw


#: A recall names a person by a form of the person's role, before a save adds the form and right after it.
_ASKED = {"tool": "recall_context", "arguments": {"turn": "What did my rope vendor bring?"}, "expect": "read"}
A_NEW_FORM = [
    {"tool": "manage_memory", "expect": "any", "arguments": {"operation": "connections.create_entity", "arguments": {
        "entity_type": "person", "name": "Brack Fenlow", "summary": "An invented name of the workshop.", "relationship": "supplier"}}},
    _ASKED,
    {"tool": "inspect_memory", "expect": "read", "arguments": {"operation": "schema.inspect", "arguments": {"subject": ROLES}}},
    {"tool": "manage_memory", "expect": "any", "arguments": {"operation": "schema.save", "detail": "full", "arguments": {
        "subject": ROLES, "proposal": _upsert("supplier", aliases=["rope vendor"]), "why": "An invented word.",
        "expected_hash": {"$reply": [2, "content_hash"]}}}},
    _ASKED,
]


def _reached(file: Path) -> list[bool]:
    """Whether each recall of the case above reached the person by what the turn says, and not by the map of all names."""
    replies = [step["reply"] for step in pickle.loads(file.read_bytes())["steps"] if step["tool"] == _ASKED["tool"]]
    return ["Brack Fenlow" in json.dumps(reply.get("turn_slice")) for reply in replies]


@needs_engine
@pytest.mark.parametrize("layout", fixtures.LAYOUTS)
def test_the_engine_makes_the_drawn_saves_of_these_registries(tmp_path: Path, layout: str) -> None:
    """A drawer that asks for what the engine hands back compares Python with itself, and nobody sees it in the morning."""
    built = tmp_path / "built"
    cli._child(["--work", str(built), "--build", OPEN, "--layout", layout], tmp_path / "build.log", "0")  # noqa: SLF001
    vault, state = built / "vault", built / "state"
    draw = _drawer(7)
    kinds = (draw.page_field_saved, draw.source_format_saved, draw.role_saved)
    lines = []
    for number in range(1000, 1000 + DRAWN * len(kinds)):
        steps = kinds[number % len(kinds)](number)
        assert len(steps) == 2 and steps[-1]["tool"] == "manage_memory"
        lines.append(json.dumps({"id": f"{steps[-1]['tool']}/{number}", "steps": steps}))
    lines.append(json.dumps({"id": "manage_memory/a_new_form", "steps": A_NEW_FORM}))
    file = tmp_path / "cases.jsonl"
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    run = cli.run_copy(["--saves", str(file)], vault, state, tmp_path, check=True, layout=layout, candidate=cli.SERVED)

    saves = [step for step in run.steps if step.at != OPENING and step.tool == "manage_memory"]
    assert not run.broken and len(saves) == len(lines) + 1, run.broken
    assert [(step.at, step.diffs) for step in run.steps if step.diffs] == []
    # The page of the person is no save that the engine is asked for.
    assert [step.at for step in saves if step.python_made is not None] == [("manage_memory/a_new_form", 0)]
    assert [_reached(tmp_path / f"copy-{twin}.pickle") for twin in ("reference", "candidate")] == [[False, True]] * 2


def test_a_seed_draws_fifty_different_saves_of_a_kind() -> None:
    """From the seed alone, whatever the store holds. Only a field of a page gives fewer: one save for each, and the restore."""
    def draws() -> dict[str, list[Any]]:
        draw = _drawer(7)
        return {kind.__name__: [kind(draw, number) for number in range(1000, 1060)]
                for kind in (drawn._Draw.page_field_saved, drawn._Draw.source_format_saved, drawn._Draw.role_saved)}  # noqa: SLF001

    made = draws()
    assert made == draws()
    different = {kind: len({json.dumps(steps, sort_keys=True) for steps in cases}) for kind, cases in made.items()}
    assert different == {"page_field_saved": len(registry.pack_entries(page_fields.PACK)) + 1, "source_format_saved": 60, "role_saved": 60}
