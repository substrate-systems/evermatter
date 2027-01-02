"""A page's preview never states a claim that the page itself has corrected without saying so.

A preview is the short text a reply shows in place of a page: the authored summary, or the first
paragraph. A correction is added to the page as a new observation that `replaces` the old one, and the old
text stays. Every preview was built from the top of the page alone, so it was the same before and after
the correction, and only a full read showed what holds now.

Each case writes an invented page in two states, as first saved and as corrected, and reads every reply
field that previews it.
"""

from __future__ import annotations

import sqlite3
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
    evolution,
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
#: A claim that is longer than every preview, and a correction that gives its value at the end.
LONG = "The winch lifts 400 kg when " + "one hand runs it from the north quay and " * 6 + "the frame holds."
LATE = "After the frame test of the second week, with the quay's own weights on the drum for a day, it lifts 250 kg."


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
    "the opening claim is longer than the preview": (
        _winch(f"- [fact] {LONG} ^load\n"),
        _winch(f"- [fact] {LONG} ^load\n" + _claim("load-2", NEW, replaces="load")),
        NEW,
    ),
    "the opening claim has two sentences": (
        _winch(f"{OLD} One hand runs it.\n" + _claim("load", f"{OLD} One hand runs it.")),
        _winch(
            f"{OLD} One hand runs it.\n" + _claim("load", f"{OLD} One hand runs it.")
            + _claim("load-2", NEW, replaces="load")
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


#: The most characters of each preview. The reason of a connection also holds its relation.
LIMITS = {"catalogue": LIMIT, "turn_slice": LIMIT, "map": LIMIT, "identity": LIMIT, "connection": 140, "pack": 280, "neighbour": 160}


@pytest.mark.parametrize("form", ["the opening paragraph fills the whole preview", "the opening claim is longer than the preview"])
def test_every_preview_keeps_its_size_limit(vault: Path, form: str) -> None:
    _before, corrected, _now = CORRECTED[form]
    _seed(vault, corrected)
    previews = _previews(vault)
    assert {field: len(text) for field, text in previews.items() if len(text) > LIMITS[field]} == {}


def test_a_long_correction_takes_the_room_that_the_preview_has(vault: Path) -> None:
    """The value stands at its end. Only a limit that the words and the correction do not both fit cuts it."""
    _seed(vault, _winch(f"{OLD}\n" + _claim("load", OLD) + _claim("load-2", LATE, replaces="load")))
    previews = _previews(vault)
    reason = previews.pop("connection")
    assert {field: text for field, text in previews.items() if text != f"{OLD} Later correction: {LATE}"} == {}
    assert reason.startswith(f"depends_on (outbound): {OLD} Later correction: After the frame test") and reason.endswith("…")


def test_a_timeline_does_not_state_a_corrected_claim_alone(vault: Path) -> None:
    """One page replaced another, and the newer one corrected a claim of its own."""
    older = f"{KB}/Notes/Insights/winch-notes.md"
    newer = f"{KB}/Notes/Insights/winch-notes-v2.md"
    _write(vault, older, (
        f'---\ntype: insight\nstatus: superseded\nsuperseded_by: "[[{newer.removesuffix(".md")}]]"\nupdated: 2026-09-01\n---\n\n'
        "# Winch notes\n\nA quay winch.\n"
    ))
    _write(vault, newer, (
        f'---\ntype: insight\nstatus: active\nsupersedes: "[[{older.removesuffix(".md")}]]"\nupdated: 2026-09-02\n---\n\n'
        f"# Winch notes (v2)\n\n{OLD}\n" + _claim("load", OLD) + _claim("load-2", NEW, replaces="load")
    ))
    find_module.clear_cache()
    with request_scope(owner_principal(surface="library")):
        (timeline,) = evolution.evolution_for_path(vault, path=newer)["timelines"]
    assert [version["claims"]["lede"] for version in timeline["versions"]] == [
        "A quay winch.", f"{OLD} Later correction: {NEW}",
    ]


RUNS = "One hand runs it from the north quay. "


def _described(vault: Path, summary: str, claim: str) -> str:
    _seed(vault, _winch("A quay winch.\n" + _claim("load", claim) + _claim("load-2", NEW, replaces="load"), summary=summary))
    return _previews(vault)["catalogue"]


def test_a_claim_that_the_cut_shortens_still_gets_its_correction(vault: Path) -> None:
    """The words are compared before they are cut, so the start of the old claim never stands alone."""
    description = _described(vault, f"{RUNS * 3}{LONG}", LONG)
    assert description.startswith(f"{RUNS * 3}{OLD[:-1]} when one hand") and description.endswith(f"\u2026 Later correction: {NEW}")
    assert len(description) <= LIMIT


def test_words_that_make_room_for_a_notice_do_not_lose_the_claim_that_it_corrects(vault: Path) -> None:
    """The claim starts in the last words, so its correction does not fit beside it. Then the words end before it."""
    assert len(RUNS * 5) < LIMIT < len(RUNS * 5 + OLD) + len(NEW)
    description = _described(vault, RUNS * 5 + OLD, OLD)
    assert description == f"{(RUNS * 5).strip()}\u2026 {ONE}"


SMALL = "The small winch lifts 90 kg."
LUNCH, LATER_LUNCH = "Lunch is at noon.", "Lunch is at one from March."


def _page_with(text: str, place: str, corrections: str) -> str:
    """The winch's page, which opens with this text or has it as its summary."""
    return _winch(f"{text}\n{corrections}") if place == "paragraph" else _winch(f"A quay winch.\n{corrections}", summary=text)


@pytest.mark.parametrize("place", ["paragraph", "summary"])
def test_a_claim_behind_the_cut_is_never_quoted_as_the_correction_of_the_words_in_view(vault: Path, place: str) -> None:
    """The words in view still hold. Only a later sentence of the same text was corrected."""
    text = f"{SMALL} {RUNS * 7}{OLD}"
    claim = _claim("load", OLD)
    _seed(vault, _page_with(text, place, claim))
    before = _previews(vault)
    _write(vault, WINCH, _page_with(text, place, claim + _claim("load-2", NEW, replaces="load")))
    _index(vault)
    previews = _previews(vault)
    assert set(previews) >= {"catalogue", "turn_slice", "map", "identity", "connection", "pack", "neighbour"}
    assert ("recent" in previews) == (place == "summary")
    assert {field: text for field, text in previews.items() if page_preview.LEAD_IN in text} == {}
    assert previews.pop("connection") == before["connection"]
    assert {field: text for field, text in previews.items() if not text.endswith(ONE)} == {}
    assert SMALL in previews["catalogue"] and len(previews["catalogue"]) > LIMIT - 20
    if place == "paragraph":
        assert previews["neighbour"] == f"{SMALL} {ONE}"


@pytest.mark.parametrize("place", ["paragraph", "summary"])
def test_the_claim_in_view_keeps_its_correction_when_a_hidden_one_was_corrected_later(vault: Path, place: str) -> None:
    corrections = (
        _claim("load", OLD) + _claim("lunch", LUNCH) + _claim("load-2", NEW, replaces="load")
        + _claim("lunch-2", LATER_LUNCH, replaces="lunch")
    )
    _seed(vault, _page_with(f"{OLD} {RUNS * 7}{LUNCH}", place, corrections))
    previews = _previews(vault)
    assert {field: text for field, text in previews.items() if LATER_LUNCH in text} == {}
    stating = {field: text for field, text in previews.items() if OLD[:-1] in text}
    assert set(stating) >= ({"catalogue", "identity", "connection", "pack", "neighbour"} if place == "paragraph" else {"catalogue", "recent"})
    assert stating.pop("connection", f"Later correction: {NEW}").endswith(f"Later correction: {NEW}")
    assert {field: text for field, text in stating.items() if not text.endswith(f"Later correction: {NEW} (+1 more)")} == {}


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


STAMP = "unmoved"


def _older_release(vault: Path, *, columns: bool, filled: str | None = "1") -> None:
    """The catalogue as a release before the corrections leaves it: its rows, its mark of a full fold, no notice.

    With `columns`, this release had added its own before, and the older one left them at their default.
    """
    with sqlite3.connect(context_catalogue.sidecar_path(vault)) as conn:
        for column in ("corrections", "replacements"):
            conn.execute(f"UPDATE entries SET {column} = ''" if columns else f"ALTER TABLE entries DROP COLUMN {column}")
        conn.execute("UPDATE entries SET description = ?, entry_digest = 'older' WHERE path = ?", (OLD, WINCH))
        conn.execute("DELETE FROM catalogue_meta WHERE key = 'entry_tags_filled'")
        if filled:
            conn.execute("INSERT INTO catalogue_meta (key, value) VALUES ('entry_tags_filled', ?)", (filled,))


def _ready(vault: Path, fold: str = context_catalogue.FOLD_INLINE) -> tuple[bool, str, int]:
    """What a reader gets of the catalogue while the vault stands still: whether it lags, the winch's row, the rows."""
    state, catalogue, unlisted = context_catalogue.ensure_unlisted(vault, freshness_stamp=STAMP, fold=fold)
    assert state == context_catalogue.READY and catalogue is not None
    entries = catalogue.entries()
    catalogue.close()
    return unlisted, next(entry.description for entry in entries if entry.path == WINCH), len(entries)


@pytest.mark.parametrize("filled", ["1", None])
@pytest.mark.parametrize("fold", [context_catalogue.FOLD_INLINE, context_catalogue.FOLD_DEFER])
def test_an_upgraded_server_schedules_the_fold_that_notes_the_corrections(
    vault: Path, monkeypatch: pytest.MonkeyPatch, fold: str, filled: str | None,
) -> None:
    """No page moved since the older release folded, so nothing but the upgrade asks for the fold."""
    _before, corrected, now = CORRECTED["the opening line is the corrected observation"]
    _seed(vault, corrected)
    _stale_rows, _noted, rows = _ready(vault)
    _older_release(vault, columns=False, filled=filled)
    scheduled: list[str] = []
    monkeypatch.setattr(context_catalogue, "_managed", lambda: True)
    monkeypatch.setattr(context_catalogue, "_schedule", lambda _root, _stamp, reason, **_options: scheduled.append(reason))

    # A reader that defers starts no pass here: told that the rows lag, it starts its own.
    assert _ready(vault, fold) == (True, OLD, rows)
    assert scheduled == (["corrections_not_filled"] if fold == context_catalogue.FOLD_INLINE else [])

    # The scheduled pass.
    lags, description, kept = _ready(vault, context_catalogue.FOLD_BACKGROUND)
    assert (lags, now in description, kept) == (False, True, rows)
    scheduled.clear()
    assert _ready(vault, fold) == (False, description, rows)
    assert scheduled == []


def test_an_upgrade_without_a_server_notes_the_corrections_at_the_first_read(vault: Path) -> None:
    _before, corrected, now = CORRECTED["the opening line is the corrected observation"]
    _seed(vault, corrected)
    _ready(vault)
    _older_release(vault, columns=False)
    assert now in _ready(vault)[1]


def test_going_back_to_an_older_release_and_forward_again_notes_the_corrections_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _before, corrected, now = CORRECTED["the opening line is the corrected observation"]
    _seed(vault, corrected)
    assert now in _ready(vault)[1]
    with sqlite3.connect(context_catalogue.sidecar_path(vault)) as conn:
        ((mark,),) = conn.execute("SELECT value FROM catalogue_meta WHERE key = 'entry_tags_filled'")
    # The older release asks for "1", so it folds every page itself and never serves a row that it cannot read.
    assert mark != "1"
    _older_release(vault, columns=True)
    monkeypatch.setattr(context_catalogue, "_managed", lambda: True)
    monkeypatch.setattr(context_catalogue, "_schedule", lambda *_arguments, **_options: None)
    assert _ready(vault)[:2] == (True, OLD)
    assert now in _ready(vault, context_catalogue.FOLD_BACKGROUND)[1]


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
        if paths is None or len(tuple(paths)) > 1:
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
    assert _corrections(vault, body, (("load-2", "load"),)) == (page_preview.Correction.of(OLD, NEW),)


def test_observations_that_replace_each_other_have_no_text_that_holds_now(vault: Path) -> None:
    body = _claim("load", OLD, replaces="load-2") + _claim("load-2", NEW, replaces="load")
    assert _corrections(vault, body) == ()


ONE = page_preview.ONE_LINE
#: name -> (the page, field -> what the field says)
NEUTRAL = {
    "the summary was written again after the correction": (
        _winch(
            "A quay winch.\n" + _claim("load", OLD) + _claim("load-2", NEW, replaces="load"),
            summary=f"North quay winch. {NEWEST}",
        ),
        {
            "catalogue": f"North quay winch. {NEWEST} {ONE}",
            "recent": f"summary: North quay winch. {NEWEST} {ONE}",
            "identity": f"A quay winch. {ONE}",
            "pack": f"A quay winch. {ONE}",
            "neighbour": f"A quay winch. {ONE}",
            "connection": "depends_on (outbound): A quay winch.",
        },
    ),
    "the summary states the corrected claim in other words": (
        _winch(
            "A quay winch.\n" + _claim("load", OLD) + _claim("load-2", NEW, replaces="load"),
            summary="A 400 kg winch for the north quay.",
        ),
        {"catalogue": f"A 400 kg winch for the north quay. {ONE}", "recent": f"summary: A 400 kg winch for the north quay. {ONE}"},
    ),
    "the correction is about something else": (
        _winch(f"A quay winch. {NEWEST}\n" + _claim("colour", "It is red.") + _claim("colour-2", "It is blue.", replaces="colour")),
        {
            "catalogue": f"A quay winch. {NEWEST} {ONE}",
            "identity": f"A quay winch. {NEWEST} {ONE}",
            "connection": f"depends_on (outbound): A quay winch. {NEWEST}",
        },
    ),
    "two corrections are about something else": (
        _winch(
            "A quay winch.\n" + _claim("colour", "It is red.") + _claim("colour-2", "It is blue.", replaces="colour")
            + _claim("load", OLD) + _claim("load-2", NEW, replaces="load")
        ),
        {
            "catalogue": "A quay winch. (2 corrected lines on this page)",
            "connection": "depends_on (outbound): A quay winch.",
        },
    ),
    "one line was corrected twice": (
        _winch(
            "A quay winch.\n" + _claim("load", OLD) + _claim("load-2", NEW, replaces="load")
            + _claim("load-3", NEWEST, replaces="load-2")
        ),
        {"catalogue": "A quay winch. (2 corrected lines on this page)", "connection": "depends_on (outbound): A quay winch."},
    ),
    "one correction replaced two lines": (
        _winch(
            "A quay winch.\n" + _claim("load", OLD) + _claim("reach", "The winch reaches 9 m.")
            + _claim("both", "The winch was taken down.", replaces="load").replace("[[#load]]", "[[#load]], supersedes: [[#reach]]")
        ),
        {"catalogue": "A quay winch. (2 corrected lines on this page)"},
    ),
    "the corrected number is a part of the number that the page opens with": (
        _winch("The winch stands in room 12.\n" + _claim("room", "Room 1.") + _claim("room-2", "Room 7.", replaces="room")),
        {
            "catalogue": f"The winch stands in room 12. {ONE}",
            "connection": "depends_on (outbound): The winch stands in room 12.",
        },
    ),
    "the text that holds now has an end date": (
        _winch(
            f"{OLD}\n" + _claim("load", OLD)
            + _claim("load-2", NEW, replaces="load").replace("- id: load-2\n", "- id: load-2\n- until: 2026-09-30\n")
        ),
        {"catalogue": f"{OLD} {ONE}", "connection": f"depends_on (outbound): {OLD} {ONE}"},
    ),
}


@pytest.mark.parametrize("form", NEUTRAL)
def test_words_that_state_no_replaced_text_are_not_called_corrected(vault: Path, form: str) -> None:
    """The count says that the page holds a correction. It names no value, and no time before or after.

    Nothing compares meanings, so a claim in other words is counted too, and its preview keeps the old value.
    """
    page, expected = NEUTRAL[form]
    _seed(vault, page)
    previews = _previews(vault)
    assert {field: previews[field] for field in expected} == expected
    assert [field for field, text in previews.items() if page_preview.LEAD_IN.strip() in text] == []


def test_a_text_that_holds_now_as_a_link_is_counted_and_not_quoted(vault: Path) -> None:
    _seed(vault, _winch(
        "- [fact] The winch is run by [[Quay Crew]]. ^run\n"
        + _claim("run-2", "The winch is now run by [[Dock Crew]].", replaces="run")
    ))
    previews = _previews(vault)
    assert [field for field, text in previews.items() if "Dock Crew" in text or "now run by" in text] == []
    assert all(text.endswith(ONE) for field, text in previews.items() if field != "connection"), previews
    (entry,) = [entry for entry in context_catalogue.ContextCatalogue(vault).entries() if entry.path == WINCH]
    assert entry.corrections and "Crew" not in entry.corrections


def _reason(vault: Path, winch: str, line: str) -> str:
    """Why the work plan is linked to the winch, when it says so in this line."""
    _seed(vault, winch)
    _write(
        vault, LINKING,
        f"---\ntype: insight\nstatus: active\nupdated: 2026-09-03\n---\n\n# Quay work plan\n\nThe plan.\n\n{line}\n"
        + _claim("crew", "Four hands work there.") + _claim("crew-2", "Two hands work there.", replaces="crew"),
    )
    _index(vault)
    find_module._get_query_resolver(vault)  # a reader only borrows it
    with request_scope(owner_principal(surface="library")):
        entries = {entry.path: entry for entry in context_catalogue.ContextCatalogue(vault).entries()}
        links = working_set.read_connections(vault, [LINKING], by_path=entries, visible=None, per_seed=5, quote_prose=True)
    assert links is not None
    return next(link.why for link in links[LINKING][0] if link.target_path == WINCH)


def test_a_connection_answers_only_for_the_line_that_it_quotes(vault: Path) -> None:
    corrected = CORRECTED["the opening line is the corrected observation"][1]
    link = f"[[{WINCH.removesuffix('.md')}]]"
    # The line is the plan's. Neither the winch's correction nor the plan's other one is about it.
    untouched = _reason(vault, corrected, f"The heavy lift uses the {link}.")
    assert untouched.endswith("The heavy lift uses the Harbour Winch.")


def test_a_connection_whose_own_line_was_corrected_says_so(vault: Path) -> None:
    link = f"[[{WINCH.removesuffix('.md')}]]"
    why = _reason(vault, _winch("A quay winch.\n"), f"At the {link}: Four hands work there.")
    assert why.endswith("Four hands work there. Later correction: Two hands work there.")


def test_a_link_at_the_cut_does_not_bring_the_claim_behind_it_into_view():
    """A pack and the recent summaries show a link as the page writes it, and the corrections are found without links."""
    text = "The quay has [[Projects/Old North Quay Winch by the third shed]] and it lifts 400 kg."
    corrections = (page_preview.Correction.of("it lifts 400 kg", "It lifts 250 kg after the frame test."),)

    assert page_preview.noted(text, corrections, 90) == "The quay has\u2026 (1 corrected line on this page)"
    assert page_preview.noted(text, corrections, 110) == (
        "The quay has [[Projects/Old North Quay Winch by the third shed]] and\u2026 (1 corrected line on this page)"
    )
    # A neighbour's first sentence can end at a full stop inside a link.
    sentence = text.replace("Old North", "No. 4 North")
    assert page_preview.noted("The quay has [[Projects/No.", corrections, 150, said=sentence) == (
        "The quay has [[Projects/No. (1 corrected line on this page)"
    )
    assert page_preview.noted(text, corrections, 150) == f"{text} Later correction: It lifts 250 kg after the frame test."


def test_a_linking_line_is_judged_on_the_words_that_it_shows(vault: Path) -> None:
    """The name of a link takes room in the reason, and the claim is compared without it."""
    link = f"[[{WINCH.removesuffix('.md')}]]"
    line = f"At the {link} the work of the whole north quay starts at six in the morning. {{}} work there."
    # The correction does not fit beside the claim, so the words end before it.
    assert _reason(vault, _winch("A quay winch.\n"), line.format("Four hands")).endswith(
        "): At the Harbour Winch the work of the whole north quay starts at six in the morning.\u2026"
    )
    # Nobody corrected this one, so the line is what it was.
    assert _reason(vault, _winch("A quay winch.\n"), line.format("Six hands")).endswith("in the morning. Six hands work there.")


def _noted(*rows: tuple[str, str] | tuple[str, str, bool]) -> tuple[page_preview.Correction, ...]:
    return tuple(page_preview.Correction.of(*row[:2], quotable=len(row) == 2) for row in rows)


#: The native engine holds the same cases of a quoted line (`native/read-engine/src/recall/work/links.rs`).
LINE = _noted(
    ("It lifts 400 kg.", "It lifts 250 kg."), ("Room 1.", "Room 1 and 2."), ("run by", "now run by", False),
    ("\u00d5u is open.", "\u00d5u is shut.", False), ("Six hands.", "No hands."), ("Six men.", "No hands."),
    ("One bell.", "No bell.", False), ("One horn.", "No bell.", False),
)


@pytest.mark.parametrize(("quoted", "room", "mark"), [
    ("- [fact] It  LIFTS 400 kg. ^load", 60, "Later correction: It lifts 250 kg."),
    ("A winch for the quay.", 60, ""),
    ("It lifts 250 kg.", 60, ""),
    ("It lifts 400 kgm.", 60, ""),
    ("It stands in room 1.", 60, "Later correction: Room 1 and 2."),
    ("It stands in room 12.", 60, ""),
    ("It stands in room 1 and 2.", 60, ""),
    ("Run by [[Quay Crew]].", 60, ONE),
    ("Now run by [[Dock Crew]].", 60, ""),
    ("Run by [[Quay Crew]]. The \u00d5u is open.", 60, "(2 corrected lines on this page)"),
    ("One bell. One horn.", 60, "(2 corrected lines on this page)"),
    ("Six hands. Six men.", 60, "Later correction: No hands."),
    ("It lifts 400 kg. It stands in room 1.", 60, "Later correction: Room 1 and 2.; It lifts 250 kg."),
    ("It lifts 400 kg. It stands in room 1.", 48, "Later correction: Room 1 and 2. (+1 more)"),
    ("It lifts 400 kg. It stands in room 1.", 38, "Later correction: Room 1\u2026 (+1 more)"),
    ("Run by us. It lifts 400 kg.", 60, "Later correction: It lifts 250 kg. (+1 more)"),
])
def test_a_quoted_line_owes_only_the_correction_of_what_it_states(quoted: str, room: int, mark: str) -> None:
    assert page_preview.notice(LINE, quoted, room, whole_page=False) == mark
    assert page_preview.notice(page_preview.from_row(page_preview.to_row(LINE)), quoted, room, whole_page=False) == mark


def test_a_notice_of_a_page_counts_the_corrections_that_it_does_not_quote() -> None:
    corrections = _noted((OLD, NEW), ("It is red.", "It is blue."))
    assert page_preview.notice(corrections, OLD, LIMIT) == f"Later correction: {NEW} (+1 more)"
    assert page_preview.notice(corrections, "It is red.", LIMIT) == "Later correction: It is blue. (+1 more)"
    assert page_preview.notice(corrections, f"{OLD} It is red.", LIMIT) == f"Later correction: It is blue.; {NEW}"
    assert page_preview.notice(corrections, "A winch.", LIMIT) == page_preview.MORE_LINES.format(2)
    assert page_preview.notice(corrections, f"{NEW} It is blue.", LIMIT) == ""
    assert page_preview.notice((), OLD, LIMIT) == page_preview.notice(corrections, "", LIMIT) == ""
    # The reader sees only the first words, so what starts behind them is counted like any other line.
    assert page_preview.notice(corrections, f"{OLD} It is red.", LIMIT, seen=len(OLD)) == f"Later correction: {NEW} (+1 more)"
    assert page_preview.notice(corrections, f"A winch. {OLD}", LIMIT, seen=8) == page_preview.MORE_LINES.format(2)
    assert page_preview.notice(corrections, f"A winch. {NEW}", LIMIT, seen=8) == page_preview.MORE_LINES.format(2)


def test_a_lede_that_is_served_whole_or_not_at_all_goes_only_when_it_states_the_corrected_claim() -> None:
    corrections = _noted((OLD, NEW))
    noted = f"{OLD} Later correction: {NEW}"
    assert context_pack._noted_lede(OLD, corrections, len(noted), whole=True) == noted
    assert context_pack._noted_lede(OLD, corrections, len(noted) - 1, whole=True) == ""
    assert context_pack._noted_lede("A quay winch.", corrections, 20, whole=True) == "A quay winch."
    assert context_pack._noted_lede("A quay winch.", corrections, 80, whole=True) == f"A quay winch. {ONE}"
    assert context_pack._noted_lede("A quay winch.", corrections, 12, whole=True) == ""


WEIGHED = _noted(("It lifts 400 kg.", "It lifts 250 kg after the frame test."))


#: The name of the link in the last two cases is "Old North Quay Winch".
@pytest.mark.parametrize(("text", "said", "limit", "shown"), [
    ("It lifts 400 kg.", "", 80, "It lifts 400 kg. Later correction: It lifts 250 kg after the frame test."),
    ("It lifts 400 kg.", "", 68, "It lifts 400 kg. Later correction: It lifts 250 kg after the frame\u2026"),
    ("The winch has one drum. It lifts 400 kg.", "", 84, "The winch has one drum. It\u2026 Later correction: It lifts 250 kg after the frame test."),
    ("It is red. It lifts 400 kg.", "", 84, "It is red. It lifts 400 kg. Later correction: It lifts 250 kg after the frame test."),
    ("On the quay it", "On the quay it lifts 400 kg.", 80, "On the quay it Later correction: It lifts 250 kg after the frame test."),
    ("\u00d5htul it lifts 400 kg.", "", 78, "\u00d5htul it lifts 400 kg. Later correction: It lifts 250 kg after the frame test."),
    ("It has one drum.", "It has one drum. It lifts 400 kg.", 90, ""),
    ("One hand runs it from the north quay, and it lifts 400 kg.", "", 84, "One hand runs it from the north quay, and\u2026"),
    ("It is red.", "", 80, ""),
    ("It lifts 400 kg.", "", 0, ""),
    ("The Old North Quay Winch is red, and it lifts 400 kg.", "The [[w]] is red, and it lifts 400 kg.", 84, "The Old North Quay Winch is red, and\u2026"),
    ("The Old North Quay Winch: it lifts 400 kg.", "The [[w]]: it lifts 400 kg.", 86, "The Old North Quay Winch: it\u2026 Later correction: It lifts 250 kg after the frame test."),
])
def test_words_and_notice_share_the_room(text: str, said: str, limit: int, shown: str) -> None:
    """The native engine holds the same cases (`native/read-engine/src/recall/work/links.rs`)."""
    name = "Old North Quay Winch"
    unnamed = text.replace(name, page_preview.UNNAMED * len(name))
    assert page_preview.noted(text, WEIGHED, limit, said=said, unnamed=unnamed, whole_page=False) == shown
    assert len(shown) <= limit
