"""Read today's retrospective evidence and a single-page decision without guessing what the author meant."""

import pytest
from test_unit_subjects import NOTE, EpistemicGraphIndex, _publish, _serve, _write


def test_intervals_do_not_outvote_refutations_or_replace_missing_dates(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    _write(root, NOTE, "type: insight", """# Harbour

## Claim
- id: ferry
- as_of: 2026-03-01
- until: 2026-05-01
- observed_at: 2026-05-10
- verdict: refuted
- relations: depends_on: [[Landing]]

The ferry runs.

## Claim
- id: lost
- as_of: 2026-03-01

The west berth is open.

## Claim
- id: corrected
- relations: supersedes: [[Harbour#lost]]

The report had the wrong berth.

## Claim
- id: uncertain
- as_of: 2026-01-01
- until: 2026-04-30
- until_precision: month

There was a morning departure.""")
    _write(root, "Knowledge Base/Notes/landing.md", "type: insight", "# Landing")
    _publish(EpistemicGraphIndex(root))

    def at(day):
        response = call("read_page", {"page": "Harbour", "valid_at": day})
        assert response.get("status") == "available", response
        assert response["valid_at"] == day
        return response["units"]

    first, mistake, correction, coarse = at("2026-04-12")
    assert first["interval"] == "applicable" and first["verdict"] == "refuted"
    assert first["observed_at"] == "2026-05-10"
    [link] = first["relationships"]
    assert link["interval"] == "applicable" and link["until"] == "2026-05-01"
    assert mistake["lifecycle"] == "superseded" and mistake["interval"] == "indeterminate"
    assert correction["interval"] == coarse["interval"] == "indeterminate"
    assert at("2026-05-01")[0]["interval"] == at("2026-03-01")[0]["interval"] == "applicable"
    assert at("2026-05-02")[0]["interval"] == at("2026-05-02")[-1]["interval"] == "outside"


def test_choice_links_do_not_supply_a_reason_or_turn_a_question_into_a_choice(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    _write(root, NOTE, "type: insight", """# Harbour

## Open question
- id: route
- category: question
- relations: considers: [[North]]

Which crossing?

## Decision
- id: pick
- as_of: 2026-06-01
- context: 2026-05-31
- relations: resolves: [[Harbour#route]], considers: [[North]], cites: [[Log]], depends_on: [[Harbour#limit]]

Use the northern crossing.

## Claim
- id: limit
- category: constraint
- as_of: 2026-03-01

The limit is two trips.

## Claim
- id: next
- category: constraint
- as_of: 2026-07-01
- relations: supersedes: [[Harbour#limit]]

The limit is three trips.""")
    _write(root, "Knowledge Base/Notes/north.md", "type: insight", "# North")
    _write(root, "Knowledge Base/Notes/log.md", "type: insight\npublished: 2025-01-01\ncaptured: 2026-04-19", "# Log")
    _write(root, "Knowledge Base/Notes/south.md", "type: insight", """# South

## Claim
- id: other
- relations: considered_by: [[Harbour#route]]

Take the southern route.""")
    _publish(EpistemicGraphIndex(root))
    result = call("read_page", {"page": "Harbour", "part": "trajectory"})
    assert result.get("status") == "available", result
    question, choice = result["steps"]
    assert "decision_text" not in question and len(question["alternatives"]) == 2
    assert question["outcomes"][0]["unit_ref"] == choice["unit_ref"]
    assert choice["decision_text"] == "Use the northern crossing."
    assert "reason" not in choice and choice["context"] == "2026-05-31"
    [source] = choice["evidence"]
    assert source["published"] == "2025-01-01" and source["captured"] == "2026-04-19"
    [constraint] = choice["dependencies"]
    assert constraint["successors"][0]["text"] == "The limit is three trips."
    assert constraint["successors"][0]["as_of"] == "2026-07-01"
    first = call("read_page", {"page": "Harbour", "part": "trajectory", "options": {"relationship_limit": 1}})
    second = call("read_page", {
        "page": "Harbour", "part": "trajectory",
        "options": {"relationship_limit": 1, "relationship_after": first["next_after"]},
    })
    assert [step["unit_ref"] for step in first["steps"] + second["steps"]] == [
        question["unit_ref"], choice["unit_ref"],
    ]
    assert "next_after" not in second


@pytest.mark.parametrize("extra", [{"part": "trajectory"}, {"part": "units"}, {"known_at": "2026-04-02"}])
def test_date_questions_are_separate_reads(tmp_path, monkeypatch, extra):
    _, call = _serve(tmp_path, monkeypatch)
    result = call("read_page", {"page": "Harbour", "valid_at": "2026-04-01", **extra})
    assert "INVALID_VIEW_READ_OPTIONS" in str(result), result


def test_a_hidden_outcome_and_the_unexamined_tail_cannot_settle_a_choice(tmp_path, monkeypatch):
    from dataclasses import replace

    from evermatter import context_views, temporal_read
    from evermatter.governance.principal import library_scope

    root, _ = _serve(tmp_path, monkeypatch)
    links = []
    for index in range(52):
        name = f"Option {index}"
        _write(root, f"Knowledge Base/Notes/{name}.md", "type: insight", f"# {name}")
        links.append(f"considers: [[{name}]]")
    hidden = "Knowledge Base/Notes/Private.md"
    _write(root, hidden, "type: insight", """# Private

## Decision
- id: closure
- relations: resolves: [[Harbour#crossing]]

Choose the boat.""")
    _write(root, NOTE, "type: insight", """# Harbour

## Open question
- id: crossing
- category: question
- relations: """ + ", ".join(links) + """

Which crossing?""")
    _publish(EpistemicGraphIndex(root))

    with library_scope():
        owner = context_views.CallerView.current(root)
        caller = replace(owner, visible=lambda path: path != hidden)
        monkeypatch.setattr(context_views.CallerView, "current", lambda *_a, **_kw: caller)
        result = temporal_read.read_page(root, path=NOTE, valid_at=None, limit=1, after=None)
        assert result["status"] == "incomplete", result
        [step] = result["steps"]
        assert len(step["alternatives"]) == 50
        assert step["outcomes"] == [] and "next_after" not in result
        assert hidden not in str(result) and "Choose the boat." not in str(result)


def test_a_dependency_with_many_replacements_bounds_both_the_references_and_their_text(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    _write(root, NOTE, "type: insight", """# Harbour

## Decision
- id: ferry
- relations: depends_on: [[Timetable#capacity]]

Take the ferry.""")
    updates = "".join(
        f"\n\n## Claim\n- id: limit-{n}\n- relations: supersedes: [[Timetable#capacity]]\n\nDock {n} has room."
        for n in range(52)
    )
    _write(root, "Knowledge Base/Notes/timetable.md", "type: insight", """# Timetable

## Claim
- id: capacity
- category: constraint

Dock capacity is limited.""" + updates)
    _publish(EpistemicGraphIndex(root))

    result = call("read_page", {"page": "Harbour", "part": "trajectory"})
    assert result["status"] == "incomplete" and "superseded_by truncated" in result["reasons"]
    [constraint] = result["steps"][0]["dependencies"]
    assert len(constraint["successors"]) == 50
    assert [row["unit_ref"] for row in constraint["successors"]] == constraint["superseded_by"]


def test_cli_and_rest_separate_current_validity_from_unavailable_file_history(tmp_path, monkeypatch, capsys):
    import json

    from test_cli_core_ops import _run
    from test_rest_api import _client

    root, _ = _serve(tmp_path, monkeypatch)
    _write(root, NOTE, "type: insight", """# Harbour

## Decision
- id: ferry
- as_of: 2026-03-01
- observed_at: 2026-04-01
- observed_at_precision: month

Use the ferry because it carries bicycles.""")
    _publish(EpistemicGraphIndex(root))
    client = _client(root, monkeypatch, EVERMATTER_REST_API_KEY="fixture")
    capsys.readouterr()
    for flag, value in (("valid_at", "2026-04-01"), ("known_at", "2026-04-01"), ("trajectory", True)):
        args = ["read_memory", NOTE, "--" + flag.replace("_", "-"), "--json"]
        if isinstance(value, str):
            args.insert(-1, value)
        code, out, err = _run(args, capsys)
        assert code == 0, (out, err)
        result = json.loads(out.strip().splitlines()[-1])["data"]
        response = client.post(
            "/api/read_memory", json={"path": NOTE, flag: value}, headers={"Authorization": "Bearer fixture"},
        )
        assert response.status_code == 200 and result == response.json()["data"], response.text
        if flag == "known_at":
            assert result["status"] == "unavailable"
        elif flag == "trajectory":
            assert result["steps"][0]["decision_text"] == "Use the ferry because it carries bicycles."
        else:
            assert result["units"][0]["observed_at_precision"] == "month"


def test_a_day_that_has_not_begun_anywhere_is_refused_on_both_clocks(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from evermatter import temporal

    root, call = _serve(tmp_path, monkeypatch)
    page = "# Harbour\n\n## Claim\n- id: ferry\n- as_of: 2026-03-01\n\nThe ferry runs."
    _write(root, NOTE, "type: insight", page)
    _publish(EpistemicGraphIndex(root))
    # 11:00 UTC is already the next day at UTC+14, where a caller's local today may be.
    monkeypatch.setattr(temporal, "now", lambda: datetime(2026, 12, 20, 11, 0, tzinfo=UTC))
    [unit] = call("read_page", {"page": "Harbour", "valid_at": "2026-12-21"})["units"]
    assert unit["interval"] == "applicable"
    future = ({"valid_at": "2026-12-22"}, {"known_at": "2026-12-22"}, {"known_at": "2026-12-20T11:00:01Z"})
    for options in future:
        refusal = str(call("read_page", {"page": "Harbour", **options}))
        assert "INVALID_SEMANTIC_DATE" in refusal or "INVALID_KNOWN_AT" in refusal, refusal


def test_unreadable_units_and_unresolved_alternatives_stay_visible(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    _write(root, NOTE, "type: insight", """# Harbour

## Claim
- id: ferry
- as_of: 2026-03-01

The ferry runs.

## Claim
- id: broken
- as_of: 2026-02-30

The berth opened.

## Constraint
- id: limit
- as_of: 2026-03-01

The limit is two trips.

## Record
- category: fact
- as_of: 2026-03-01

The quay reopened.

## Open question
- id: route
- category: question
- relations: considers: [[Ghost Route]]

Which crossing?

## Decision
- id: pick
- relations: considers: [[Ghost Route]], considers: [[North]], considers: [[South#History]]

Use the northern crossing.""")
    _write(root, "Knowledge Base/Notes/north.md", "type: insight", "# North")
    # A bad date on a linked page is not a unit this read selects, so it must not mark the answer partial.
    south = "# South\n\n## History\n\nThe old ferry.\n\n## Claim\n- id: bad\n- as_of: 2026-02-30\n\nA berth."
    _write(root, "Knowledge Base/Notes/south.md", "type: insight", south)
    _publish(EpistemicGraphIndex(root))

    dated = call("read_page", {"page": "Harbour", "valid_at": "2026-04-01"})
    assert dated["status"] == "incomplete" and dated["next_action"], dated
    assert any("authoring errors" in reason for reason in dated["reasons"])
    assert any(reason.endswith(f"on {NOTE}; part=units lists them") for reason in dated["reasons"])
    intervals = {unit["text"]: unit["interval"] for unit in dated["units"]}
    # A dated fact from add_observation is written as a Record, the kind with the dated_default trait.
    assert intervals["The ferry runs."] == intervals["The limit is two trips."] == "applicable"
    assert intervals["The quay reopened."] == "applicable"
    assert intervals["Which crossing?"] == intervals["Use the northern crossing."] == "not_an_assertion"

    trajectory = call("read_page", {"page": "Harbour", "part": "trajectory"})
    assert not any("south.md" in reason for reason in trajectory.get("reasons", ())), trajectory
    steps = trajectory["steps"]
    question, choice = steps
    assert question["alternatives"] == [{"relation": "considers", "target": "unresolved"}]
    assert "Ghost Route" not in str(steps)
    landed = {link.get("path", link.get("target")): link for link in choice["alternatives"]}
    assert set(landed) == {"unresolved", "Knowledge Base/Notes/north.md", "Knowledge Base/Notes/south.md"}
    assert "fragment_resolution" not in landed["Knowledge Base/Notes/north.md"]
    assert landed["Knowledge Base/Notes/south.md"]["fragment_resolution"] == "not_unit"


def test_an_owner_gets_not_found_for_a_typo_and_a_reason_for_a_real_gap(tmp_path, monkeypatch):
    root, call = _serve(tmp_path, monkeypatch)
    _write(root, NOTE, "type: insight", "# Harbour\n\n## Claim\n- id: ferry\n\nThe ferry runs.")
    _publish(EpistemicGraphIndex(root))
    assert "NOT_FOUND" in str(call("read_page", {"page": "Harbor"}))
    for options in ({"valid_at": "2026-04-01"}, {"part": "trajectory"}, {"known_at": "2026-04-01"}):
        assert "NOT_FOUND" in str(call("read_page", {"page": "Harbor", **options})), options
    gap = call("read_page", {"page": "Harbour", "known_at": "2026-04-01"})
    assert gap["status"] == "unavailable" and gap["diagnostics"]["reason"] == "no_store_history"
    assert "part=history" in gap["next_action"]

