"""Look up a subject across notes through the same handler that serves an agent."""

from pathlib import Path

from test_command_surface_typed_refusals import _serve
from test_unit_correction_context import _publish

from evermatter import context_views, unit_subjects
from evermatter.epistemic_graph import EpistemicGraphIndex
from evermatter.governance.principal import library_scope

NOTE = "Knowledge Base/Notes/harbour.md"


def _write(root: Path, path: str, fields: str, body: str, *, status: str = "active") -> None:
    note = root / path
    note.parent.mkdir(exist_ok=True, parents=True)
    note.write_text(f"---\n{fields}\nstatus: {status}\n---\n\n{body}\n", encoding="utf-8")


def test_late_pages_names_and_aliases_concern_the_unit_that_mentions_them(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    graph = EpistemicGraphIndex(root)
    _write(root, NOTE, "type: insight", """# Harbour

## Observations

- [fact] [[Blue Port]] hired [[Lake Pilot]]. Lake Pilot starts today. ^first
- [fact] Lake Pilot returned. ^second
- [fact] [[Harbour Master]] called. Harbour Master left. ^third
- [fact] A sample `[[Blue Port]]` and an embed ![[Blue Port]]. ^example""")
    _publish(graph)

    def about(title):
        result = call("read_page", {"page": title, "part": "about"})["about"]
        assert result["status"] == "available", result
        return {unit["unit_ref"]: {origin["origin"] for origin in unit["origins"]}
                for unit in result["units"]}

    first, second, third, _ = [
        unit["unit_ref"] for unit in call("read_page", {"page": "Harbour", "part": "units"})["units"]
    ]
    _write(root, "Knowledge Base/Entities/Organizations/Blue Port.md", "type: entity\nentity_type: organization", "# Blue Port")
    _publish(graph)
    assert about("Blue Port") == {first: {"wikilink"}}

    for aliases in ("[]", "[Harbour Master]"):
        _write(root, "Knowledge Base/Entities/People/Lake Pilot.md",
               f"type: entity\nentity_type: person\naliases: {aliases}", "# Lake Pilot")
        _publish(graph)
        expected = {first: {"wikilink", "name_mention"}, second: {"name_mention"}}
        if aliases != "[]":
            expected[third] = {"name_mention", "wikilink"}
        assert about("Lake Pilot") == expected


def test_page_evidence_and_currency_include_a_successor_outside_the_window(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    _write(root, NOTE, "type: insight\nsources: ['[[Knowledge Base/Notes/ledger]]']", """# Harbour

## Claim
- id: earlier
- category: fact, constraint
- as_of: 2020-06-01
- as_of_precision: month
- until: 2020-08-31
- until_precision: month

[[South Jetty]] is closed.

## Claim
- id: later
- relations: supersedes: [[Harbour#earlier]]

The way is open.""")
    _write(root, "Knowledge Base/Notes/ledger.md", "type: insight", "# Ledger")
    _write(root, "Knowledge Base/Notes/jetty.md", "type: insight", "# South Jetty")
    _publish(EpistemicGraphIndex(root))
    old, new = call("read_page", {"page": "Harbour", "part": "units"})["units"]
    result = call("read_page", {"page": "South Jetty", "part": "about", "options": {"relationship_limit": 1}})
    assert result.get("about", {}).get("status") == "available", result
    [entry] = result["about"]["units"]
    assert entry["unit_ref"] == old["unit_ref"]
    assert entry["categories"] == ["fact", "constraint"]
    assert entry["as_of_precision"] == entry["until_precision"] == "month"
    assert entry["history"] and entry["lifecycle"] == "superseded"
    assert entry["superseded_by"] == [new["unit_ref"]]
    assert entry["sources"] == [{"path": "Knowledge Base/Notes/ledger.md", "grain": "page"}]
    exact = call("read_page", {"page": "Harbour", "options": {"unit_ref": old["unit_ref"]}})
    assert exact["unit"]["superseded_by"] == [new["unit_ref"]]


def test_an_alias_cannot_choose_between_namesakes(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    for name in ("Red Port", "Blue Port"):
        _write(root, f"Knowledge Base/Entities/Organizations/{name}.md",
               "type: entity\nentity_type: organization\naliases: [Port]", f"# {name}")
    _write(root, NOTE, "type: insight", "# Harbour\n\n- [fact] [[Port]] issues tickets.")
    _publish(EpistemicGraphIndex(root))
    for name in ("Red Port", "Blue Port"):
        assert not call("read_page", {"page": name, "part": "about"})["about"]["units"]

    with library_scope():
        read = unit_subjects.units_concerning(root, "Port", caller=context_views.CallerView.current(root))
    [entry] = read["units"]
    assert entry["unresolved"]


def test_an_exact_subject_survives_more_than_a_page_of_ambiguous_links(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    for name in ("Red Port", "Blue Port"):
        _write(root, f"Knowledge Base/Notes/{name}.md", "type: insight\naliases: [Mariner]", f"# {name}")
    # Different spellings share a lookup key but need separate resolution before a match is certain.
    variants = [
        "".join(letter.upper() if n & (1 << i) else letter for i, letter in enumerate("mariner"))
        for n in range(52)
    ]
    links = " ".join(f"[[{name}]]" for name in variants)
    _write(root, NOTE, "type: insight", f"# Harbour\n\n- [fact] {links} [[Blue Port]] issues tickets.")
    _publish(EpistemicGraphIndex(root))

    for name in ("Red Port", "Blue Port"):
        reply = call("read_page", {"page": name, "part": "about"})["about"]
        assert reply["status"] == "incomplete" and "origins truncated" in reply["reasons"]
        assert len(reply["units"]) == (1 if name == "Blue Port" else 0)


def test_about_pages_multiple_origins_by_unit_and_separates_citations(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    graph = EpistemicGraphIndex(root)
    _write(root, "Knowledge Base/Entities/People/Lookout.md",
           "type: entity\nentity_type: person\naliases: [Observer]", """# Lookout

- [fact] Lookout covers the day shift.""")
    _write(root, NOTE, "type: insight", """# Harbour

## Claim
- id: boat
- category: fact
- relations: refines: [[Lookout]]
- relations: derived_from: [[Signal]]

[[Observer]] and Lookout report a boat.

## Claim
- id: storm
- category: fact

Lookout reports a storm.""")
    _write(root, "Knowledge Base/Notes/signal.md", "type: insight", "# Signal")
    _publish(graph)

    def about(page, **options):
        reply = call("read_page", {"page": page, "part": "about", "options": options})
        assert "about" in reply, reply
        result = reply["about"]
        assert result["status"] == "available", result
        return result

    assert not about("Signal")["units"]
    entries = []
    options = {"relationship_limit": 1}
    while True:
        response = about("Lookout", **options)
        [entry] = response["units"]
        assert entry not in entries
        entries.append(entry)
        if "next_after" not in response:
            break
        options["relationship_after"] = response["next_after"]
    assert entries == about("Lookout")["units"]
    assert len(entries) == 3
    boat = next(row for row in entries if row["unit_ref"].endswith("#boat"))
    assert {item["origin"] for item in boat["origins"]} == {"relation:refines", "name_mention", "wikilink"}
    assert boat["sources"] == [{"path": "Knowledge Base/Notes/signal.md", "grain": "unit"}]


def test_empty_graph_and_a_truncated_alias_set_do_not_imply_complete_coverage(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    aliases = ", ".join(f"Port {i}" for i in range(16))
    _write(root, "Knowledge Base/Entities/Organizations/West.md",
           f"type: entity\nentity_type: organization\naliases: [{aliases}]", "# West")
    about = {"page": "West", "part": "about"}
    assert call("read_page", about)["about"]["status"] == "pending"
    _publish(EpistemicGraphIndex(root))
    result = call("read_page", about)["about"]
    assert result["status"] == "incomplete" and result["reasons"]


def test_a_released_view_receives_the_same_refusal_as_the_unit_listing(tmp_path, monkeypatch):
    from evermatter import observe_memory
    from evermatter.governance.principal import RequestPrincipal, request_scope

    root, _ = _serve(tmp_path, monkeypatch)
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp", resolved=True)):
        caller = context_views.CallerView.current(root)
        reply = unit_subjects.units_concerning(root, NOTE, caller=caller)
    assert reply == observe_memory.restricted_listing()


def test_hidden_matches_do_not_consume_a_page_or_turn_a_unit_source_into_page_evidence(tmp_path, monkeypatch):
    from dataclasses import replace

    root, _ = _serve(tmp_path, monkeypatch)
    title = "Knowledge Base/Notes/harbour-title.md"
    _write(root, title, "type: insight", "# Port map")
    hidden = "Knowledge Base/Notes/001.md"
    _write(root, hidden, "type: insight", "# Early\n\n- [fact] [[Port map]] changed.")
    secret = "Knowledge Base/Notes/signal.md"
    _write(root, secret, "type: insight", "# Signal")
    _write(root, "Knowledge Base/Notes/ledger.md", "type: insight", "# Ledger")
    _write(root, NOTE, "type: insight\nsources: ['[[Ledger]]']", """# Harbour

## Claim
- id: boat
- category: fact
- relations: derived_from: [[Signal]]

[[Port map]] shows a boat.""")
    _publish(EpistemicGraphIndex(root))

    with library_scope():
        owner = context_views.CallerView.current(root)
        caller = replace(owner, visible=lambda path: path not in {hidden, secret})
        reply = unit_subjects.units_concerning(root, "Port map", caller=caller, limit=1)
        assert reply["status"] == "available" and "next_after" not in reply
        [entry] = reply["units"]
        assert entry["parent"] == NOTE and entry["sources"] == []
        assert secret not in str(reply) and hidden not in str(reply)
        denied = replace(owner, visible=lambda path: path != title)
        assert unit_subjects.units_concerning(root, {"path": title}, caller=denied) == {"status": "unavailable"}


def test_external_edits_hold_subjects_pending_until_publication(tmp_path, monkeypatch):
    from evermatter import freshness

    root, call = _serve(tmp_path, monkeypatch)
    _write(root, NOTE, "type: insight", "# Harbour\n\n- [fact] [[Harbour]] opened.")
    _publish(EpistemicGraphIndex(root))
    args = {"page": "Harbour", "part": "about"}
    epoch = freshness.mark_external_pending(root, paths=[root / NOTE])
    try:
        with library_scope():
            caller = context_views.CallerView.current(root)
            reply = unit_subjects.units_concerning(root, {"path": NOTE}, caller=caller)
            assert reply["status"] == "pending", reply
    finally:
        freshness.clear_external_pending(root, through=epoch)
    assert call("read_page", args)["about"]["status"] == "available"


def test_qualified_currency_without_a_catalogue_never_defaults_to_current(tmp_path, monkeypatch):
    from evermatter import find

    root, call = _serve(tmp_path, monkeypatch)
    _write(root, NOTE, "type: insight", """# Harbour

## Claim
- id: earlier
- category: fact

[[Pier]] takes cargo.

## Claim
- id: now
- relations: supersedes: [[Harbour#earlier]]

All freight now goes by rail.""")
    _write(root, "Knowledge Base/Notes/pier.md", "type: insight", "# Pier")
    _publish(EpistemicGraphIndex(root))
    monkeypatch.setattr(find, "recall_resolver_snapshot_at_checkpoint", lambda *_a, **_kw: None)
    reply = call("read_page", {"page": "Pier", "part": "about"})["about"]
    assert reply["status"] == "unavailable" and reply["reasons"]
    [entry] = reply["units"]
    assert "history" not in entry and "lifecycle" not in entry

    _write(root, "Knowledge Base/Notes/watch.md", "type: insight", "# Watch\n\n- [fact] [[Pier]] is open.")
    _publish(EpistemicGraphIndex(root))
    mixed = call("read_page", {"page": "Pier", "part": "about"})["about"]
    assert mixed["status"] == "incomplete" and mixed["reasons"]
    assert [(u["parent"], u.get("history")) for u in mixed["units"]] == [
        (NOTE, None), ("Knowledge Base/Notes/watch.md", False),
    ]


def test_subject_history_tracks_the_page_class_and_the_recorded_precision(tmp_path, monkeypatch):
    from datetime import date

    from evermatter import working_set_currency

    root, call = _serve(tmp_path, monkeypatch)
    _write(root, "Knowledge Base/Notes/pier.md", "type: insight", "# Pier")
    _write(root, NOTE, "type: insight", """# Harbour

## Claim
- id: freight
- category: fact
- until: 2026-12-31
- until_precision: month
- check_by: 2026-11-02

[[Pier]] takes cargo.""")
    statuses = {"draft": ("pending", False), "planned": ("pending", False), "dropped": ("abandoned", False),
                "archived": ("retired", True), "active": ("superseded", True)}
    for label in statuses:
        pointer = "\nsuperseded_by: '[[Harbour]]'" if label == "active" else ""
        _write(root, f"Knowledge Base/Notes/{label}.md", f"type: insight{pointer}",
               f"# Watch {label}\n\n- [fact] [[Pier]] is open.", status=label)
    _write(root, "Knowledge Base/Notes/later.md", "type: insight",
           "# Routing\n\n## Claim\n- id: next\n- relations: supersedes: [[Harbour#freight]]\n\nUse the railway.")
    _publish(EpistemicGraphIndex(root))

    class Clock(date):
        @classmethod
        def today(cls):
            return cls.current

    monkeypatch.setattr(working_set_currency, "date", Clock)
    for day, history in ((date(2026, 11, 30), False), (date(2026, 12, 1), True)):
        Clock.current = day
        about = call("read_page", {"page": "Pier", "part": "about"})["about"]
        assert about["status"] == "available", about
        entries = {Path(item["parent"]).stem: item for item in about["units"]}
        old = entries.pop("harbour")
        assert (old["history"], old["superseded_by"]) == (history, [])
        assert old["review_date"] == (None if history else "2026-11-02")
        assert {k: (v["lifecycle"], v["history"]) for k, v in entries.items()} == statuses


def test_a_carrier_never_supplies_a_subject_or_appears_in_a_returned_unit(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    _write(root, "Knowledge Base/Notes/jetty.md", "type: insight", "# Jetty")
    _write(root, NOTE, "type: insight", """# Harbour

- [fact] The log opens. <!-- exomem-origin:v1 {"reason":"[[Jetty]]"} --> ^one
- [fact] [[Jetty]] closed. <!-- exomem-origin:v1 {"reason":"private evidence"} --> ^two
- [fact] [[Jetty]] reopened. ^three""")
    _publish(EpistemicGraphIndex(root))
    result = call("read_page", {"page": "Jetty", "part": "about"})["about"]
    assert result["status"] == "available", result
    assert [entry["text"] for entry in result["units"]] == ["[[Jetty]] reopened."]


def test_a_partial_source_list_never_claims_to_be_all_the_evidence(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    _write(root, "Knowledge Base/Notes/jetty.md", "type: insight", "# Jetty")
    sources = []
    for i in range(51):
        _write(root, f"Knowledge Base/Notes/Signal-{i}.md", "type: insight", f"# Signal {i}")
        sources.append(f"'[[Knowledge Base/Notes/Signal-{i}]]'")
    _write(root, NOTE, "type: insight\nsources: [" + ", ".join(sources) + "]",
           "# Harbour\n\n- [fact] [[Jetty]] is open.")
    _publish(EpistemicGraphIndex(root))
    reply = call("read_page", {"page": "Jetty", "part": "about"})["about"]
    assert reply["status"] == "incomplete" and "next_after" not in reply
    [entry] = reply["units"]
    assert len(entry["sources"]) == 50 and entry["incomplete"] == ["sources"]


def test_a_replacement_without_an_end_date_stays_undated_in_both_reads(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    rel = "Knowledge Base/Notes/Insights/watch.md"
    _write(root, "Knowledge Base/Notes/Insights/pier.md", "type: insight", "# Pier")
    _write(root, rel, "type: insight", """# Watch

## Record
- id: freight
- category: fact
- as_of: 2026-03-01

Freight uses [[Pier]].""")
    graph = EpistemicGraphIndex(root)
    _publish(graph)
    query = {"page": "Watch", "part": "units"}
    [before] = call("read_page", query)["units"]
    result = call("edit_note", {
        "note": "Watch", "action": "supersede_observation", "unit": before["id"],
        "text": "Freight left the pier. The next destination is unknown.", "category": "fact",
        "why": "The closure was confirmed without a date.",
    })
    assert "unit_ref" in result, result
    _publish(graph)
    old, new = call("read_page", query)["units"]
    [subject] = call("read_page", {"page": "Pier", "part": "about"})["about"]["units"]
    for entry in (old, subject):
        assert entry["unit_ref"] == before["unit_ref"] and entry["as_of"] == "2026-03-01"
        assert not entry.get("until") and not entry.get("until_precision")
    assert old["superseded_by"] == [new["id"]]
    assert subject["history"] and subject["superseded_by"] == [new["unit_ref"]]
