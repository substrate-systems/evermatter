"""The engine saves and restores source kinds and domains as Python does, and answers a proposal alike.

Both registries live in one overlay, each in its own section. The frame of these tests, and how to run them, is that of
``test_schema_saves.py``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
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
from write_conformance import cases_schema_taxonomy, cli, histories

from evermatter import save_state_schema, source_taxonomy
from evermatter.vocabulary import registry, registry_specs

pytestmark = pytest.mark.timeout(1500)

KINDS, DOMAINS = "source-kinds", "domains"

#: The saves of each case that Python makes, by the engine's name for the reason.
KEPT: dict[str, dict[str, int]] = {
    "kinds": {},
    "topics": {},
    "both_sections": {},
    "written_by_hand": {"page_unported": 1},  # the text of a hand has comments, which no save writes
    "clashing": {"args_unported": 6},
    "owner_value": {"args_unported": 3},
    "many_kinds": {"args_unported": 1},  # the oldest version is gone
    "kinds_refused": {"args_unported": 10},
    "meanwhile_schema": {"registry_skew": 1},
    "taxonomy_governed": {"governance": 1},
}


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("cases", [
    ("kinds", "clashing"), ("topics", "owner_value"), ("both_sections", "written_by_hand", "kinds_refused"),
    ("many_kinds",), ("meanwhile_schema", "taxonomy_governed"),
], ids="+".join)
def test_a_save_of_the_engine_stores_and_answers_what_python_does(
    cases: tuple[str, ...], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    named = [part for case in cases for part in ("--case", f"{COMMAND}/{case}")]
    code = cli.main(["--candidate", "served", *named, "--layout", layout, "--out", str(tmp_path)])
    assert code == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = board["layouts"][layout]["commits"]
    by_core = made.pop("core", 0)
    kept: dict[str, int] = {}
    for case in cases:
        for reason, count in KEPT[case].items():
            kept[f"Python: {COMMAND} {reason}"] = kept.get(f"Python: {COMMAND} {reason}", 0) + count
    assert made == kept
    assert by_core > 0 or not any(case in cases for case in ("kinds", "topics", "both_sections", "many_kinds"))


def test_the_step_of_another_writer_is_the_harnesses() -> None:
    assert cases_schema_taxonomy._ANOTHER == histories.ANOTHER


#: What the vault of a service says of its promotions: the registry and the key of each.
PROMOTED = """
import json, os
from pathlib import Path
from evermatter import promotions
entries = promotions.ledger(Path(os.environ["EVERMATTER_VAULT_PATH"])).values()
print(json.dumps([[each.get("registry"), each.get("key")] for entry in entries for each in entry["subjects"]]))
"""


@pytest.mark.parametrize(("subject", "axis"), [(KINDS, "source_kind"), (DOMAINS, "domain")])
def test_a_service_goes_on_from_a_save_of_the_engine(service: Service, subject: str, axis: str) -> None:  # noqa: F811
    """Catches a read or a capture that does not know what was saved a moment ago, a key that is recorded for no review,
    and an engine that saves under rules of access that came after its plan."""
    def called(tool: str, operation: str, **arguments: Any) -> dict[str, Any]:
        reply = service.mcp(tool, {"operation": operation, "arguments": {"subject": subject, **arguments}}, service.owner)
        assert "error" not in reply, (reply, service.tail())
        return reply

    def rows() -> dict[str, Any]:
        return {row["key"]: row for row in called("inspect_memory", "schema.inspect")["entries"]}

    def saved(key: str) -> dict[str, int]:
        """Who made the save of this key."""
        before, held = _by_writer(service, COMMAND), called("inspect_memory", "schema.inspect")["content_hash"]
        called("manage_memory", "schema.save", expected_hash=held, why="An invented word.", proposal=_upsert(key, label=key.title()))
        assert rows()[key]["label"] == key.title()
        return dict(_by_writer(service, COMMAND) - before)

    kept: list[str] = []

    def by_core() -> bool:
        kept.append(f"{axis.replace('_', '-')}-{'abcdefghijklmnopqrstuvwxyz'[len(kept)]}")
        return saved(kept[-1]) == {"core": 1} or bool(time.sleep(2))

    service.until(by_core, 120)
    filed = service.mcp("save_source", {"title": f"Buoys by {axis}", "content": f"The invented {axis} is green.",
                                        "source_kind": "letter", axis: kept[-1]}, service.owner)
    assert "error" not in filed and kept[-1] in str(service.mcp("read_page", {"page": filed["path"]}, service.owner))
    assert [subject, kept[-1]] in service.run(PROMOTED)

    if subject == DOMAINS:  # the last one, since the policy stays
        (service.root / "fault").write_text("policy")
        assert saved("late-word") == {"conflict": 1}
        assert saved("later-word") == {"governance": 1}


#: An overlay that a person wrote: comments, line ends of another system, the sections in another order, a row that is
#: only a label, one that is nothing, keys that are not canonical, a section of nobody, and no end of the last line.
WRITTEN = """# Our own words.
domains:
  "Rope Work":   # not canonical
    label: Rope work
    aliases: [Knots & Hitches, "Splicing "]
  gardens: Gardens of the pier
  tide-pools:
  bird-ringing:
    label: "1_000"
    path_label: "Ringing."
    status: Active
    parent: Gardens
    requires_url: no
    description: >-
      Rings that a watcher
      put on birds.
  old-ropes: {status: deprecated, replaced_by: rope-work, proactive_capture: null}
harbor notes: {zinc: 1.50, brass: [on, 2026-03-06, {a: ~}], copper: 1e3}
source_kinds:
  book: {label: Printed book, description: "", aliases: folio}
  logbook: {label: Logbook, sensitivity: [dock-notes, dock-notes, " crew "], requires_url: null}
  tide-chart: {path_label: ' tide.charts ', requires_url: yes}
schema_version: 1.0""".replace("\n", "\r\n")
CHAINED = """schema_version: 1
source_kinds: {}
domains:
  gardens: {label: Gardens}
  herb-beds: {label: Herb beds, parent: gardens}
"""
OWNED = """domains:
  gardens: {proactive_capture: silent}
  herb-beds: {proactive_capture: 'off', parent: gardens, status: deprecated}
  photography: {proactive_capture: advisory}
"""
#: Overlays in which Python finds a fault, and those that the engine does not read.
FAULTS = {
    "schema_version: 1\ndomains: {gardens: {proactive_capture: off}}\n": "page_unported",
    "domains: [gardens]\n": "page_unported",
    "domains: {gardens: [a]}\n": "page_unported",
    "domains: {5: Five}\n": "page_unported",
    "domains: {off: Off}\n": "page_unported",
    "domains: {con: Console}\n": "page_unported",
    "domains: {gardens: {parent: herb-beds}}\n": "page_unported",
    "domains: {gardens: {parent: herb-beds}, herb-beds: {parent: gardens}}\n": "page_unported",
    "domains: {gardens: {path_label: 'travel'}}\n": "page_unported",
    "domains: {gardens: {path_label: 'a/b'}}\n": "page_unported",
    "domains: {gardens: {status: resting}}\n": "page_unported",
    "domains: {gardens: {colour: green}}\n": "page_unported",
    "domains: {gardens: {aliases: [travel]}}\n": "page_unported",
    "domains: {gardens: {label: 5}}\n": "page_unported",
    "domains: {gardens: &bed {label: Beds}}\n": "page_unported",
    "domains: {gardens: {label: Beds}, gardens: {label: Plots}}\n": "page_unported",
    "source_kinds: {logbook: {path_label: Sessions}, tide-log: {path_label: sessions}}\n": "page_unported",
    "source_kinds: {logbook: {parent: book}}\n": "page_unported",
    "source_kinds: {episode: {path_label: Talks}}\n": "page_unported",
    "- gardens\n": "page_unported",
}
#: The renderer does not prove that it writes this line end as Python does.
REFUSED = {"a\u0085b": "edge_check"}
#: Labels of which Python makes a key, a folder or none, and those whose letters the engine cannot spell.
NAMES = ("Größe der Boote", "naïve ½", "It's 1,000 kg", "ﬁne ropes", "Tõnu’s knots", "a--b", "x² boat", "Ｗｉｄｅ boat")
SPELLED_BY_PYTHON = ("港口", "Ropes &amp; knots", "Ωmega")
NO_KEYS = ("1000 kg", "--", "con", "n" * 42)


def _attributes(key: str, **attributes: Any) -> dict[str, Any]:
    return _upsert(key, attributes=attributes)


#: Each proposal with its registry and the overlay that it meets, and the reason of one that Python answers.
PROPOSALS: list[tuple[str, str | None, Any, str | None]] = [
    *((KINDS, None, _upsert("knot-list", label="Knot list", description=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((DOMAINS, WRITTEN, _upsert("gardens", label=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((name, None, _upsert("knot-list", aliases=[alias]), None) for alias in NAMES for name in (KINDS, DOMAINS)),
    *((KINDS, None, _upsert("knot-list", aliases=[alias]), "args_unported") for alias in (*SPELLED_BY_PYTHON, *NO_KEYS)),
    (KINDS, None, _upsert("knot-list"), None),
    (DOMAINS, None, _upsert("map-2d-x", label=" ", description=None), None),
    (KINDS, None, {"upsert": {}}, None),
    (KINDS, WRITTEN, {"upsert": {}}, None),
    # A shipped entry, and one of the vault that lies over another.
    (KINDS, None, _upsert("book", description="A bound book."), None),
    (KINDS, WRITTEN, _upsert("book", description="A bound book."), None),
    (KINDS, WRITTEN, {"alias": {"book": ["Tome", "folio"]}}, None),
    (KINDS, WRITTEN, {"alias": {"paper": ["Scroll"]}}, None),
    (KINDS, None, {"deprecate": {"video": None}}, None),
    (KINDS, None, {"deprecate": {"video": "audio"}}, None),
    (KINDS, None, _upsert("episode", description="Another talk."), None),
    (DOMAINS, WRITTEN, _upsert("rope-work", label="Ropes"), None),  # its row has a key that is not canonical
    (DOMAINS, WRITTEN, _upsert("tide-pools", description="Pools."), None),
    (DOMAINS, WRITTEN, {"alias": {"bird-ringing": ["rings"]}}, None),
    (DOMAINS, WRITTEN, {"deprecate": {"gardens": "travel"}}, None),
    (DOMAINS, WRITTEN, {"deprecate": {"old-ropes": "rope-work"}}, None),
    (DOMAINS, WRITTEN, {"deprecate": {"old-ropes": "gardens"}}, "args_unported"),
    (DOMAINS, WRITTEN, {"deprecate": {"rope-work": None}}, "args_unported"),  # the old ropes then lead nowhere
    (DOMAINS, WRITTEN, {"upsert": {"reefs": {"parent": "tide-pools"}}, "alias": {"gardens": ["plots"]},
                        "deprecate": {"bird-ringing": None}}, None),
    # Attributes in the caller's order, and values that are not written.
    (KINDS, None, _attributes("web-shop", requires_url=True, path_label="Shops", sensitivity=["dock-notes", "crew"]), None),
    (KINDS, None, _attributes("web-shop", sensitivity=[], requires_url=False, path_label=None), None),
    (KINDS, WRITTEN, _attributes("logbook", sensitivity=["crew"]), None),
    (KINDS, WRITTEN, _attributes("tide-chart", requires_url=True, path_label="tide.charts"), None),
    (KINDS, WRITTEN, _attributes("logbook", requires_url=False), "args_unported"),
    (KINDS, None, _attributes("web-shop", requires_url="yes"), "args_unported"),
    (KINDS, None, _attributes("web-shop", sensitivity="crew"), "args_unported"),
    (KINDS, None, _attributes("web-shop", path_label=7), "args_unported"),
    (KINDS, None, _attributes("web-shop", path_label="a:b"), "args_unported"),
    (KINDS, None, _attributes("web-shop", path_label="Nul.txt"), "args_unported"),
    (KINDS, None, _attributes("web-shop", path_label="höfen 港口."), None),
    (KINDS, None, _attributes("book", path_label="Volumes"), "args_unported"),
    (KINDS, None, _attributes("web-shop", reserved_path=True), "args_unported"),
    # Collisions: by a word, which Python only tells, and by a key, an alias or a folder, which it refuses.
    (KINDS, None, _upsert("volumes", label="Books"), None),
    (KINDS, None, _upsert("bok", label="Bok"), None),
    (KINDS, None, _upsert("volumes", aliases=["Books"]), "args_unported"),
    (KINDS, None, _upsert("volumes", aliases=["book"]), "args_unported"),
    (KINDS, None, _upsert("books", label="Shelf"), "args_unported"),
    (KINDS, None, _attributes("volumes", path_label="bOOKS"), "args_unported"),
    (KINDS, None, _attributes("talks", path_label="sessions"), "args_unported"),
    # Parents.
    (DOMAINS, CHAINED, _upsert("mint", parent="herb-beds"), None),
    (DOMAINS, CHAINED, _upsert("mint", parent="Herb Beds"), None),
    (DOMAINS, CHAINED, _upsert("gardens", parent="herb-beds"), "args_unported"),
    (DOMAINS, CHAINED, _upsert("gardens", parent="gardens"), "args_unported"),
    (DOMAINS, CHAINED, _upsert("mint", parent="orchard"), "args_unported"),
    (KINDS, CHAINED, _upsert("mint", parent="book"), "args_unported"),
    # The owner's value.
    (DOMAINS, OWNED, _upsert("gardens", label="Plots"), None),
    (DOMAINS, OWNED, _upsert("herb-beds", label="Herbs"), None),
    (DOMAINS, OWNED, _upsert("photography", label="Pictures"), None),
    (KINDS, OWNED, _upsert("logbook"), None),
    (DOMAINS, OWNED, _upsert("mint", parent="gardens"), "args_unported"),  # it would take the value from its parent
    (DOMAINS, OWNED, {"deprecate": {"gardens": None}}, "args_unported"),
    (DOMAINS, OWNED, {"deprecate": {"photography": "media"}}, "args_unported"),
    (DOMAINS, OWNED, _attributes("gardens", proactive_capture="silent"), "args_unported"),
    (DOMAINS, None, _attributes("mint", proactive_capture=None), "args_unported"),
    # What Python alone answers.
    (KINDS, WRITTEN, {"remove": ["logbook"]}, "args_unported"),
    (KINDS, None, {"remove": ["book"]}, "args_unported"),
    (KINDS, None, _upsert("Web shop"), "args_unported"),
    (KINDS, None, _upsert("nul"), "args_unported"),
    (KINDS, None, _upsert("n" * 42), "args_unported"),
    (KINDS, None, _upsert("n" * 41), None),
    (KINDS, None, _upsert("web-shop", guidance="Ask."), "args_unported"),
    (KINDS, None, {"upsert": {"web-shop": {}, "tide-log": {}}}, "args_unported"),
    (KINDS, None, {"alias": {"web-shop": ["shop"]}}, "args_unported"),
    (KINDS, None, {"deprecate": {"web-shop": None}}, "args_unported"),
    (KINDS, None, {"deprecate": {"video": "web-shop"}}, "args_unported"),
    *((name, "# Nothing yet.\n", _upsert("web-shop"), None) for name in (KINDS, DOMAINS)),
    *((name, text, _upsert("web-shop"), reason) for text, reason in FAULTS.items() for name in (KINDS, DOMAINS)),
]


def test_a_proposal_is_answered_as_python_answers_it(binary, inputs, owner, tmp_path):  # noqa: F811
    roots = {None: tmp_path / "bare"}
    for at, text in enumerate(dict.fromkeys(text for _name, text, _proposal, _reason in PROPOSALS if text)):
        roots[text] = tmp_path / f"written-{at}"
        overlay = registry_specs()[KINDS].overlay(roots[text])
        overlay.parent.mkdir(parents=True)
        overlay.write_bytes(text.encode())
    registry_specs()[KINDS].overlay(roots[None]).parent.mkdir(parents=True)
    made = _made(binary, tmp_path, [_frame(roots[text], inputs, name, proposal=proposal)
                                    for name, text, proposal, _reason in PROPOSALS])
    wrong = []
    for (name, text, proposal, reason), ours in zip(PROPOSALS, made, strict=True):
        theirs = {"refused": reason} if reason else _proposed(roots[text], name, proposal)
        # Text, since two objects are equal whose fields are in another order.
        if json.dumps(ours, ensure_ascii=False) != json.dumps(theirs, ensure_ascii=False):
            wrong.append((name, proposal, theirs, ours))
    assert not wrong, "\n\n".join(f"{name} {proposal}\npython {theirs}\nengine {ours}" for name, proposal, theirs, ours in wrong)


def test_a_proposal_shows_how_many_pages_use_a_key(binary, inputs, owner, vault_root, tmp_path):  # noqa: F811
    """The counts of a vault with pages, which the state carries only for the answer to a proposal."""
    proposals = [(KINDS, _upsert("artikle", label="Artikle")), (DOMAINS, _upsert("trevel", label="Trevel"))]
    frames = [_frame(vault_root, inputs, name, proposal=proposal) for name, proposal in proposals]
    asked = [_proposed(vault_root, name, proposal) for name, proposal in proposals]
    assert [each["answer"]["counts"] for each in asked] == ["available"] * 2
    assert all("count" in row for each in asked for row in each["answer"]["near_duplicates"])
    assert _made(binary, tmp_path, frames) == asked
    saved = _frame(vault_root, inputs, KINDS, "schema.save", proposal=proposals[0][1], why="An invented word.", expected_hash="none")
    assert saved["state"]["schema"]["registry"]["grammar_state"]["counts"] is None


def test_the_engine_gives_back_an_overlay_that_it_reads_otherwise_than_python(binary, inputs, owner, tmp_path):  # noqa: F811
    root = tmp_path / "bare"
    overlay = registry_specs()[KINDS].overlay(root)
    overlay.parent.mkdir(parents=True)
    overlay.write_bytes(WRITTEN.encode())
    good = _frame(root, inputs, KINDS, proposal=_upsert("web-shop"))

    def changed(change: dict[str, Any], *path: Any) -> dict[str, Any]:
        frame = json.loads(json.dumps(good))
        held = frame["state"]["schema"]["registry"]
        for part in path:
            held = held[part]
        held.update(change)
        return frame

    asked = [
        ({**good, "text": good["text"] + "\n# more\n"}, "conflict"),
        (changed({"digest": "0"}), "page_unported"),
        (changed({"digest": "0"}, "grammar_state", "sections", 1), "page_unported"),  # the section beside the one it changes
        (changed({"is_clean": False}), "page_unported"),
        (changed({"grammar": "fixed"}), "registry_skew"),
        (changed({"more": 1}, "grammar_state"), "registry_skew"),
    ]
    made = _made(binary, tmp_path, [good, *(frame for frame, _reason in asked)])
    assert set(made[0]) == {"answer", "text"}
    assert made[1:] == [{"refused": reason} for _frame, reason in asked]


def test_the_state_names_each_registry_with_its_grammar(owner, tmp_path):  # noqa: F811
    def grammar(name: str) -> str | None:
        stated = save_state_schema.state(tmp_path, {"operation": "schema.save", "arguments": {"subject": name}})["registry"]
        return None if stated is None else stated["grammar"]

    stated = {name: grammar(name) for name in registry_specs()}
    assert {name for name, word in stated.items() if word == "source_taxonomy"} == {KINDS, DOMAINS}
    assert {name for name, word in stated.items() if word == "fixed"} == {
        "document-forms", "sync-providers", "measurement-units", "capture-date-name-formats"}


def test_an_overlay_of_the_engine_is_one_that_python_reads_without_a_finding(owner, tmp_path):  # noqa: F811
    """The faults of this file are faults to Python too, or a form that the engine does not read."""
    for text in FAULTS:
        spec = registry_specs()[KINDS]
        try:
            findings = spec.adapter.findings(spec.adapter.parse_document(spec.adapter.document(text)))
        except registry.RegistryError:
            continue
        is_unread = any(mark in text for mark in ("colour", "label: 5", "&bed", "gardens: {label: Plots}", "parent: book", "[gardens]"))
        assert bool(findings) or is_unread, text
    assert not source_taxonomy._parse_overlay_text(WRITTEN).findings
