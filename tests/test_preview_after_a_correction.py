"""A page's preview never states a claim that the page itself has corrected without saying so.

A preview is the short text a reply shows in place of a page: the authored summary, or the first
paragraph. A correction is added to the page as a new observation that `replaces` the old one, and the old
text stays. Every preview was built from the top of the page alone, so it was the same before and after
the correction, and only a full read showed what holds now.

Each case writes an invented page in two states, as first saved and as corrected, and reads every reply
field that previews it.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built, _write
from test_unit_supersession import _call
from test_working_set_index import _seed_structure

from evermatter import (
    commands,
    context_catalogue,
    context_pack,
    epistemic_graph,
    lexstore,
    memory_refs,
    page_preview,
    relation_registry,
    semantic_index,
    topic_brief,
    unit_edges,
    working_set,
)
from evermatter import find as find_module
from evermatter.find_types import Hit
from evermatter.governance.principal import owner_principal, request_scope

KB = "Knowledge Base"
WINCH = f"{KB}/Entities/Concepts/Harbour Winch.md"
WINCH_ID = "00000000-0000-4000-8000-0000000000a1"
LINKING = f"{KB}/Notes/Insights/quay-work-plan.md"
LINKING_ID = "00000000-0000-4000-8000-0000000000a2"
TURN = "What are the Harbour Winch constraints?"
LIMIT = 240

OLD = "The winch lifts 400 kg."
NEW = "The winch lifts 250 kg after the frame test."
NEWEST = "The winch lifts 300 kg with the new drum."


def _winch(body: str, *, summary: str = "") -> str:
    front = f"summary: {summary}\n" if summary else ""
    return (
        f"---\ntype: entity\nentity_type: concept\nstatus: active\nexomem_id: {WINCH_ID}\nupdated: 2026-09-02\n"
        f"{front}---\n\n# Harbour Winch\n\n{body}"
    )


def _claim(anchor: str, text: str, *, replaces: str = "") -> str:
    relation = f"- relations: supersedes: [[#{replaces}]]\n" if replaces else ""
    return f"\n## Claim\n- id: {anchor}\n{relation}\n{text}\n"


#: name -> (the page as first saved, the page once corrected, the text that holds now)
CORRECTED = {
    "the opening line is the corrected observation": (
        _winch(f"- [fact] {OLD} ^load\n"),
        _winch(f"- [fact] {OLD} ^load\n" + _claim("load-2", NEW, replaces="load")),
        NEW,
    ),
    "the opening prose repeats an observation corrected further down": (
        _winch(f"A winch for the north quay. {OLD}\n" + _claim("load", OLD)),
        _winch(f"A winch for the north quay. {OLD}\n" + _claim("load", OLD) + _claim("load-2", NEW, replaces="load")),
        NEW,
    ),
    "the authored summary is older than the correction": (
        _winch("A quay winch.\n" + _claim("load", OLD), summary=f"North quay winch. {OLD}"),
        _winch("A quay winch.\n" + _claim("load", OLD) + _claim("load-2", NEW, replaces="load"), summary=f"North quay winch. {OLD}"),
        NEW,
    ),
    "the correction was itself corrected": (
        _winch(f"- [fact] {OLD} ^load\n"),
        _winch(f"- [fact] {OLD} ^load\n" + _claim("load-2", NEW, replaces="load") + _claim("load-3", NEWEST, replaces="load-2")),
        NEWEST,
    ),
    "the opening paragraph fills the whole preview": (
        _winch(f"{OLD} " + "One hand runs it from the north quay. " * 12 + "\n" + _claim("load", OLD)),
        _winch(
            f"{OLD} " + "One hand runs it from the north quay. " * 12 + "\n"
            + _claim("load", OLD) + _claim("load-2", NEW, replaces="load")
        ),
        NEW,
    ),
}


def _seed(vault: Path, winch: str) -> None:
    _seed_structure(vault)
    _write(vault, WINCH, winch)
    _write(
        vault, LINKING,
        "---\ntype: insight\nstatus: active\nupdated: 2026-09-03\n---\n\n# Quay work plan\n\n"
        f"The plan for the quay.\n\n## Relations\n\n- depends_on [[{WINCH.removesuffix('.md')}]]\n",
    )
    _index(vault)


def _index(vault: Path) -> None:
    find_module.clear_cache()
    _built(vault).close()
    lexstore.ensure_fresh(vault)


def _previews(vault: Path) -> dict[str, str]:
    """Every reply field that shows the winch's page in a few words, by the field's name."""
    shown: dict[str, str] = {}
    packet = _activate(vault, turn=TURN)
    for block in ("turn_slice", "map"):
        for item in packet[block]["items"]:
            if item.get("ref") == memory_refs.memory_ref(WINCH_ID) and item.get("description"):
                shown[block] = item["description"]
    catalogue = context_catalogue.ContextCatalogue(vault)
    entries = {entry.path: entry for entry in catalogue.entries()}
    shown["catalogue"] = entries[WINCH].description
    with request_scope(owner_principal(surface="library")):
        links = working_set.read_connections(
            vault, [LINKING], by_path=entries, visible=None, per_seed=5, quote_prose=True,
        )
        assert links is not None
        shown["connection"] = next(link.why for link in links[LINKING][0] if link.target_path == WINCH)
        (identity,) = working_set._entity_lane(
            vault, SimpleNamespace(id="identity", description=""), anchors=[SimpleNamespace(path=WINCH)],
        )
        shown["identity"] = identity.text
        statement = working_set._recent_frontmatter_statement(vault, WINCH)
        if statement.startswith("summary"):
            shown["recent"] = statement
        pack = context_pack.assemble_pack(vault, [_hit(WINCH)])
        shown["pack"] = pack["claims"][WINCH]["lede"]
        around = context_pack.assemble_pack(vault, [_hit(LINKING)])
        shown["neighbour"] = next(item["lede"] for item in around["neighborhood"] if item["path"] == WINCH)
    return shown


def _hit(rel: str) -> Hit:
    return Hit(path=rel, type=None, scope=None, title="", updated="", excerpt="")


def _stale(previews: dict[str, str], now: str) -> dict[str, str]:
    """The fields that state the old claim and not the text that holds now."""
    old = OLD.rstrip(".")
    return {field: text for field, text in previews.items() if old in text and now.rstrip(".") not in text}


def _brief_header(vault: Path) -> str:
    """The line a topic brief shows for a note: its authored summary."""
    topic_brief._CACHE.clear()
    with request_scope(owner_principal(surface="library")):
        brief = commands.op_read_memory(vault, path=LINKING, brief=True)
    return next(item["text"] for item in brief["items"] if item.get("path") == LINKING and item["kind"] == "note")


def test_a_brief_does_not_state_a_corrected_summary_alone(vault: Path) -> None:
    _seed(vault, _winch("A quay winch.\n"))
    _write(
        vault, LINKING,
        f"---\ntype: insight\nstatus: active\nexomem_id: {LINKING_ID}\nupdated: 2026-09-03\nsummary: {OLD}\n---\n\n"
        "# Quay work plan\n\nThe plan for the quay.\n" + _claim("load", OLD) + _claim("load-2", NEW, replaces="load"),
    )
    _index(vault)
    assert _stale({"brief": _brief_header(vault)}, NEW) == {}


@pytest.mark.parametrize("form", CORRECTED)
def test_no_preview_states_a_corrected_claim_alone(vault: Path, form: str) -> None:
    _before, corrected, now = CORRECTED[form]
    _seed(vault, corrected)
    assert _stale(_previews(vault), now) == {}


@pytest.mark.parametrize("form", CORRECTED)
def test_a_correction_changes_every_preview_that_stated_the_claim(vault: Path, form: str) -> None:
    """The fault in one line: the first look at the page is the same before and after the correction."""
    before, corrected, _now = CORRECTED[form]
    _seed(vault, before)
    first = _previews(vault)
    assert any(OLD.rstrip(".") in text for text in first.values()), first
    _write(vault, WINCH, corrected)
    _index(vault)
    second = _previews(vault)
    unchanged = {field for field, text in first.items() if OLD.rstrip(".") in text and second.get(field) == text}
    assert unchanged == set()


def test_a_correction_saved_through_the_tool_reaches_the_previews(vault: Path) -> None:
    """The form that `add_observation(replaces=...)` writes, folded in by the delta and not by a rebuild."""
    _seed(vault, _winch(f"- [fact] {OLD} ^load\n"))
    with request_scope(owner_principal(surface="cli")):
        _call("add_observation", vault, {
            "note": WINCH, "category": "fact", "text": NEW, "replaces": OLD, "why": "the frame was tested",
        })
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    find_module.clear_cache()
    catalogue = context_catalogue.ContextCatalogue(vault)
    catalogue.update()
    catalogue.close()
    assert _stale(_previews(vault), NEW) == {}


def test_every_description_keeps_the_size_limit(vault: Path) -> None:
    _before, corrected, _now = CORRECTED["the opening paragraph fills the whole preview"]
    _seed(vault, corrected)
    previews = _previews(vault)
    assert {field: len(previews[field]) for field in ("catalogue", "identity", "turn_slice") if len(previews[field]) > LIMIT} == {}


def test_a_page_without_a_correction_keeps_its_preview(vault: Path) -> None:
    """An addition is no correction: nothing is said, and the text is the page's own."""
    _seed(vault, _winch(f"A quay winch. {OLD}\n" + _claim("colour", "The winch is red.")))
    previews = _previews(vault)
    assert previews["catalogue"] == previews["identity"] == previews["pack"] == f"A quay winch. {OLD}"
    assert previews["neighbour"] == "A quay winch."
    assert previews["connection"] == f"depends_on (outbound): A quay winch. {OLD}"


def test_a_summary_that_already_states_the_correction_is_left_alone(vault: Path) -> None:
    summary = f"North quay winch. {NEW}"
    _seed(vault, _winch("A quay winch.\n" + _claim("load", OLD) + _claim("load-2", NEW, replaces="load"), summary=summary))
    assert _previews(vault)["catalogue"] == summary


def test_a_later_paragraph_that_names_nothing_is_not_called_a_correction(vault: Path) -> None:
    """The limit of this repair: the page records no replacement here, so no preview may claim one."""
    _seed(vault, _winch(f"{OLD}\n\nA later test found that the winch lifts 250 kg.\n"))
    assert _previews(vault)["catalogue"] == OLD


def test_the_slice_says_what_its_description_is(vault: Path) -> None:
    """A noted correction leaves the description's origin as it was: the words are still the page's own."""
    _before, corrected, _now = CORRECTED["the authored summary is older than the correction"]
    _seed(vault, corrected)
    (item,) = [item for item in _activate(vault, turn=TURN)["turn_slice"]["items"] if item.get("ref") == memory_refs.memory_ref(WINCH_ID)]
    assert item["description_origin"] == context_catalogue.ORIGIN_AUTHORED


def test_a_catalogue_from_before_the_corrections_notes_them_in_one_fold(vault: Path) -> None:
    """An upgrade keeps the rows, and the first full fold notes what each page corrected."""
    _before, corrected, now = CORRECTED["the opening line is the corrected observation"]
    _seed(vault, corrected)
    catalogue = context_catalogue.ContextCatalogue(vault)
    conn = catalogue._connect()
    assert conn is not None
    with conn:
        conn.execute("ALTER TABLE entries DROP COLUMN correction")
        conn.execute("UPDATE entries SET description = ?, entry_digest = 'older' WHERE path = ?", (OLD, WINCH))
        conn.execute("UPDATE catalogue_meta SET value = '1' WHERE key = 'entry_tags_filled'")
    catalogue.close()

    catalogue = context_catalogue.ContextCatalogue(vault)
    rows = len(catalogue.entries())
    assert (catalogue.tags_filled(), catalogue.corrections_filled()) == (True, False)
    assert next(entry for entry in catalogue.entries() if entry.path == WINCH).description == OLD
    catalogue.update(fill_tags=True)

    assert catalogue.corrections_filled() is True
    assert len(catalogue.entries()) == rows
    assert now in next(entry for entry in catalogue.entries() if entry.path == WINCH).description


def test_one_page_whose_units_cannot_be_read_does_not_stop_the_fold(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    _before, corrected, _now = CORRECTED["the opening line is the corrected observation"]
    read = semantic_index.selected_parent_index_state

    def unreadable(root: Path, path: str, *args, **kwargs):
        if path == WINCH:
            raise OSError("unreadable")
        return read(root, path, *args, **kwargs)

    monkeypatch.setattr(semantic_index, "selected_parent_index_state", unreadable)
    _seed(vault, corrected)
    entries = {entry.path: entry for entry in context_catalogue.ContextCatalogue(vault).entries()}
    assert OLD in entries[WINCH].description and page_preview.LEAD_IN not in entries[WINCH].description
    assert LINKING in entries
    assert "the corrections of a page could not be read" in caplog.text


def test_replacements_that_the_store_cannot_list_at_once_are_read_page_by_page(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _before, corrected, now = CORRECTED["the opening line is the corrected observation"]
    read = unit_edges.current_supersessions

    def one_page_only(root: Path, paths, registry):
        paths = tuple(paths)
        if len(paths) > 1:
            raise OSError("too many")
        return read(root, paths, registry)

    monkeypatch.setattr(unit_edges, "current_supersessions", one_page_only)
    _seed(vault, corrected)
    entries = {entry.path: entry for entry in context_catalogue.ContextCatalogue(vault).entries()}
    assert now in entries[WINCH].description


def _corrections(vault: Path, body: str, stored_by_anchor: tuple[tuple[str, str], ...] = ()) -> tuple[page_preview.Correction, ...]:
    _seed(vault, _winch(body))
    document = semantic_index.selected_parent_index_state(vault, WINCH).document
    refs = {unit.anchor: unit.unit_ref for unit in document.units}
    stored = tuple((refs[source], refs[target]) for source, target in stored_by_anchor)
    return page_preview.of_document(document, WINCH, relation_registry.load_registry(vault), stored)


def test_a_replacement_that_only_the_store_holds_is_a_correction(vault: Path) -> None:
    body = _claim("load", OLD) + _claim("load-2", NEW)
    assert _corrections(vault, body) == ()
    assert _corrections(vault, body, (("load-2", "load"),)) == (page_preview.Correction(OLD, NEW),)


def test_observations_that_replace_each_other_have_no_text_that_holds_now(vault: Path) -> None:
    body = _claim("load", OLD, replaces="load-2") + _claim("load-2", NEW, replaces="load")
    assert _corrections(vault, body) == ()


def test_a_notice_names_the_correction_of_what_the_preview_states() -> None:
    corrections = (page_preview.Correction(OLD, NEW), page_preview.Correction("It is red.", "It is blue."))
    assert page_preview.notice(corrections, OLD) == f"Later correction: {NEW} (+1 more)"
    assert page_preview.notice(corrections, "It is red.") == "Later correction: It is blue. (+1 more)"
    assert page_preview.notice((), OLD) == ""


@pytest.mark.parametrize(("text", "mark", "limit", "shown"), [
    ("one two", "Later: three", 40, "one two Later: three"),
    ("one two three four", "Later: five", 24, "one two\u2026 Later: five"),
    ("one two three four", "Later: five six seven", 24, "one\u2026 Later: five six\u2026"),
    ("\u00f5" * 9, "Later: \u00f5", 14, "\u00f5" * 4 + "\u2026 Later: \u00f5"),
])
def test_words_and_notice_share_the_room(text: str, mark: str, limit: int, shown: str) -> None:
    """The native engine holds the same cases (`native/read-engine/src/recall/work/links.rs`)."""
    assert page_preview.noted(text, mark, limit) == shown
    assert len(shown) <= limit
