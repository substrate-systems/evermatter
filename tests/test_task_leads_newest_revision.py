"""Recall leads to the newest state of a capability, never to a revision that the vault has replaced."""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from _vault_backend import _BACKEND, initialize_backend, prepare_vault
from _vault_backend import coordinator_url as coordinator_url
from test_activate_context_maps import _activate
from test_context_catalogue import INSIGHTS, _built, _write
from test_context_views import OWNER
from test_governance_egress import _external
from test_vault_store_migration import _lease_environment
from test_working_set_index import _seed_structure
from test_working_set_withheld_twins import _withhold

from evermatter import (
    access,
    commands,
    context_task,
    find,
    lexstore,
    lifecycle_statuses,
    read_door,
    recall_summary,
    working_set,
)
from evermatter.governance import principal

EP = "Knowledge Base/Sources/Episodes"


def _name(day: str, order: str, group: str, digest: str, slug: str) -> str:
    return f"{day}-{slug}-{group}-{order}-{digest}"


def _episode(
    vault: Path, name: str, *, title: str, key: str, when: str, summary: str, body: str, successor: str | None = None,
) -> str:
    retired = f"status: superseded\nsuperseded_by:\n  - \"[[Sources/Episodes/{successor}]]\"\n" if successor else ""
    path = f"{EP}/{name}.md"
    _write(vault, path, (
        f"---\ntype: source\nsource_type: episode\ntitle: {title}\ncaptured: {when}\n"
        f"summary: {summary}\nepisode: {key}\nclient: codex\n{retired}---\n\n# {title}\n\n{body}\n"
    ))
    return path


def _thread(
    vault: Path, *, slug: str, title: str, group: str, key: str, day: str, revisions: int,
    working: tuple[str, str], settled: tuple[str, str],
) -> tuple[list[str], str]:
    """A session thread of `revisions` revisions: every one but the last replaced by the next."""
    names = [
        _name(day, f"{day.replace('-', '')}t{hour:02d}0000000000", group, f"{hour:08x}", slug)
        for hour in range(1, revisions + 1)
    ]
    retired = [
        _episode(vault, name, title=title, key=key, when=f"{day}T{hour:02d}:00:00Z",
                 summary=working[0], body=working[1], successor=names[hour])
        for hour, name in enumerate(names[:-1], 1)
    ]
    live = _episode(vault, names[-1], title=title, key=key, when=f"{day}T{revisions:02d}:00:00Z",
                    summary=settled[0], body=settled[1])
    return retired, live


def _connector(vault: Path, revisions: int = 20) -> tuple[list[str], str]:
    return _thread(
        vault, slug="larkfield-harbourline-connector", title="Larkfield Harbourline connector",
        group="ep0123456789ab", key="ep-0123456789ab0123456789ab01234567", day="2026-03-02", revisions=revisions,
        working=("Harbourline connector work in progress.",
                 "Larkfield Harbourline connector: Harbourline connector checks run, the connector is pending."),
        settled=("Harbourline connector delivered; only the live pilot remains.",
                 "Delivered and released. Only the live pilot remains, and it waits for the customer's access. "
                 + "The review, the release notes and the follow-up list are closed. " * 12),
    )


def _ready(vault: Path) -> None:
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    find.shared_resolver(vault)


def _leads(packet: dict) -> list[str]:
    return [item["source_ref"] for item in packet["task_context"]["candidates"]]


def _note(vault: Path, name: str, body: str, *, extra: str = "") -> str:
    return _write(vault, f"{INSIGHTS}/{name}.md", f"---\ntype: insight\n{extra}---\n\n# {name}\n\n{body}\n")


def _dense_reading_prefers(monkeypatch: pytest.MonkeyPatch, favoured: list[str]) -> None:
    """A dense reading that ranks `favoured` first, as one does when a thread's working revisions share its words."""
    def reading(_root, _text, allowed, limit, *, reading=None):
        return [path for path in favoured if path in allowed][:limit], "ready"

    monkeypatch.setattr(working_set, "_resident_vector_paths", reading)


def test_a_named_capability_leads_to_its_newest_revision_and_no_replaced_one(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_structure(vault)
    retired, live = _connector(vault)
    _ready(vault)
    _dense_reading_prefers(monkeypatch, retired)

    packet = _activate(vault, turn="Does Larkfield have a Harbourline connector? What is its state?")

    leads = _leads(packet)
    assert live in leads, leads
    assert not set(leads) & set(retired), leads


def test_without_the_dense_reading_the_keyword_lane_alone_still_leads_to_the_newest_revision(vault: Path) -> None:
    # The suite runs without embeddings, so the dense reading is off and the keyword lane ranks alone.
    _seed_structure(vault)
    retired, live = _connector(vault)
    _ready(vault)

    packet = _activate(vault, turn="Does Larkfield have a Harbourline connector? What is its state?")

    leads = _leads(packet)
    assert live in leads, leads
    assert not set(leads) & set(retired), leads


def test_a_cancelled_subscription_leads_to_the_revision_that_records_the_cancellation(vault: Path) -> None:
    _seed_structure(vault)
    retired, live = _thread(
        vault, slug="tallowmere-streaming-subscription", title="Tallowmere streaming subscription",
        group="ep89abcdef0123", key="ep-89abcdef012389abcdef0123456789ab", day="2026-05-11", revisions=12,
        working=("Cancellation of the Tallowmere streaming subscription requested.",
                 "Tallowmere streaming subscription: cancellation requested, the subscription still bills monthly."),
        settled=("Tallowmere streaming subscription cancelled.",
                 "The provider confirmed the cancellation and refunded the last month. Nothing bills any more."),
    )
    _ready(vault)

    packet = _activate(vault, turn="Did we cancel the Tallowmere streaming subscription? Where does it stand?")

    leads = _leads(packet)
    assert live in leads, leads
    assert not set(leads) & set(retired), leads


def _replaced_decision(vault: Path) -> tuple[str, str]:
    """A compiled decision note and the note that replaced it."""
    newer = _note(
        vault, "Brindlewick pricing decision 2026",
        "Brindlewick pricing decision: the yearly plan costs the same as ten months; the monthly plan stays.",
        extra="status: active\n",
    )
    older = _note(
        vault, "Brindlewick pricing decision",
        "Brindlewick pricing decision: the yearly plan costs the same as eleven months; the monthly plan ends.",
        extra="status: superseded\nsuperseded_by:\n  - \"[[Notes/Insights/Brindlewick pricing decision 2026]]\"\n",
    )
    return older, newer


def _lead(packet: dict, path: str) -> dict:
    return next(item for item in packet["task_context"]["candidates"] if item["source_ref"] == path)


def test_a_replaced_note_served_as_a_lead_says_so_and_names_its_successor_in_full_and_compact_replies(
    vault: Path,
) -> None:
    _seed_structure(vault)
    older, newer = _replaced_decision(vault)
    _ready(vault)

    packet = _activate(vault, turn="What is the Brindlewick pricing decision?")

    replaced, current = _lead(packet, older), _lead(packet, newer)
    assert replaced["current"] is False
    assert replaced["successor_ref"] == newer
    assert json.dumps(newer) in replaced["reason"]
    assert "current" not in current and "successor_ref" not in current
    assert current["reason"] == "Retrieval lead; read the source and its current state before using it."
    compact = {item["read_ref"]: item for item in recall_summary.project(packet)["task_context"]["candidates"]}
    assert compact[older]["current"] is False
    assert compact[older]["successor_ref"] == newer
    assert "current" not in compact[newer]


def test_a_successor_whose_file_is_not_written_yet_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coordinator_url,  # noqa: F811
) -> None:
    """Catches a look at the disk for the new page: a served store holds it before the projector writes its file."""
    for key, value in _lease_environment(tmp_path, coordinator_url).items():
        monkeypatch.setenv(key, value)
    token, vault = _BACKEND.set("store"), tmp_path / "vault"
    try:
        initialize_backend(vault)
        _seed_structure(vault)
        older, newer = _replaced_decision(vault)
        prepare_vault(vault)
        _ready(vault)
        (vault / newer).unlink()

        packet = _activate(vault, turn="What is the Brindlewick pricing decision?")
    finally:
        _BACKEND.reset(token)

    replaced = _lead(packet, older)
    assert replaced["current"] is False
    assert replaced["successor_ref"] == newer


@pytest.mark.parametrize(("link", "found"), [("Tide fees 2026", False), (f"{INSIGHTS}/Tide fees 2026", True)])
def test_a_successor_that_only_the_missing_list_of_titles_would_find_leaves_a_mark(
    vault: Path, monkeypatch: pytest.MonkeyPatch, link: str, found: bool,
) -> None:
    """Without the mark the read door's shadow blames the engine for a successor that only it could name."""
    older, newer = f"{INSIGHTS}/Tide fees.md", f"{INSIGHTS}/Tide fees 2026.md"
    pages = {
        older: SimpleNamespace(rel_path=older, superseded_by=[f"[[{link}]]"], frontmatter={"status": "superseded"}),
        newer: SimpleNamespace(rel_path=newer, superseded_by=None, frontmatter={"status": "active"}),
    }
    monkeypatch.setattr(context_task, "_source", lambda _root, path, _caller: pages.get(path))
    monkeypatch.setattr(find, "borrow_query_resolver", lambda *_args, **_kwargs: None)
    marks: list[str] = []
    token = read_door._LEFT.set(marks)
    try:
        successor = context_task._current_successor(
            vault, older, SimpleNamespace(visible=lambda _path: True), basis=lifecycle_statuses.Basis(vault))
    finally:
        read_door._LEFT.reset(token)
    assert (successor, marks) == ((newer, []) if found else (None, [read_door.mark({"kind": read_door.COLD_LEADS})]))


def _filed_and_unfiled(vault: Path) -> None:
    """Two Larkfield notes on Harbourline, and a three-revision session thread on it that names no project."""
    _seed_structure(vault)
    _note(vault, "Harbourline competitor survey", "Harbourline competes with two hosted community products.",
          extra="status: active\nproject: larkfield\n")
    _note(vault, "Harbourline pricing tiers", "Harbourline sells three pricing tiers.",
          extra="status: active\nproject: larkfield\n")
    _connector(vault, revisions=3)
    _ready(vault)


def test_a_project_filtered_search_says_how_many_matches_belong_to_no_project(vault: Path) -> None:
    _filed_and_unfiled(vault)

    with principal.request_scope(OWNER):
        keyword = commands.op_ask_memory(vault, query="Harbourline", projects=["larkfield"], mode="keyword")
        hybrid = commands.op_ask_memory(vault, query="Harbourline", projects=["larkfield"])
        unfiltered = commands.op_ask_memory(vault, query="Harbourline", mode="keyword")
        listing = commands.op_ask_memory(vault, query="", projects=["larkfield"])

    assert len(keyword["hits"]) == 2
    assert keyword["notice"] == "3 more matches belong to no project; search without the project filter to see them."
    # The full search also reads meaning, which the keyword count cannot, so its count is a floor.
    assert hybrid["notice"].endswith(
        "At least 3 more matches belong to no project; search without the project filter to see them."
    )
    assert "belong to no project" not in (unfiltered.get("notice") or "")
    # A listing of the project's pages asks for no match that the filter could hide.
    assert "belong to no project" not in (listing.get("notice") or "")


def test_a_restricted_caller_learns_of_no_withheld_successor_head_or_count(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A restricted caller's leads come from its released corpus, which a vault prepares only with this setting on.
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    _seed_structure(vault)
    retired, live = _connector(vault, revisions=4)
    older, newer = _replaced_decision(vault)
    _note(vault, "Harbourline pricing tiers", "Harbourline sells three pricing tiers.",
          extra="status: active\nproject: larkfield\n")
    _withhold(vault, live, newer, ceiling=0)
    _ready(vault)

    packet = _activate(vault, _external(), turn="Does Larkfield have a Harbourline connector? What is its state?")
    decision = _activate(vault, _external(), turn="What is the Brindlewick pricing decision?")
    with principal.request_scope(_external()):
        search = commands.op_ask_memory(vault, query="Harbourline", projects=["larkfield"], mode="keyword")

    # The head this caller may not see never silences its thread: the newest revision it may see leads instead.
    assert retired[-1] in _leads(packet), _leads(packet)
    assert not set(_leads(packet)) & set(retired[:-1]), _leads(packet)
    replaced = _lead(decision, older)
    assert replaced["current"] is False
    assert "successor_ref" not in replaced
    for served in (packet, decision, search):
        assert Path(newer).stem not in json.dumps(served) and Path(live).stem not in json.dumps(served)
    assert search["notice"].endswith(
        "More matches may belong to no project; search without the project filter to see them."
    )
    assert not re.search(r"\d+ more match", search["notice"])


def test_a_restricted_caller_gets_no_mark_from_a_pointer_to_a_page_withheld_from_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The page's own status is active: only its pointer says it was replaced, and the pointer names a withheld page.
    # Any mark on the lead would tell this caller that a page it may not see exists.
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    _seed_structure(vault)
    withheld = _note(vault, "Quillmoor kiln schedule 2026", "Quillmoor kiln schedule: firing moves to Thursdays.",
                     extra="status: active\n")
    pointing = _note(
        vault, "Quillmoor kiln schedule", "Quillmoor kiln schedule: firing runs on Tuesdays.",
        extra="status: active\nsuperseded_by:\n  - \"[[Notes/Insights/Quillmoor kiln schedule 2026]]\"\n",
    )
    _withhold(vault, withheld, ceiling=0)
    _ready(vault)

    packet = _activate(vault, _external(), turn="What is the Quillmoor kiln schedule?")

    lead = _lead(packet, pointing)
    assert "current" not in lead and "successor_ref" not in lead, lead
    assert lead["reason"] == "Retrieval lead; read the source and its current state before using it."
    assert Path(withheld).stem not in json.dumps(packet)


def test_a_successor_that_the_access_rules_exclude_is_not_named_to_the_owner(vault: Path) -> None:
    """Catches the path of an excluded page, reached through the pointer of the page that it replaced."""
    _seed_structure(vault)
    older, newer = _replaced_decision(vault)
    rules = f"excluded:\n  - {newer.removeprefix('Knowledge Base/')}\n"
    (vault / "Knowledge Base" / access.ACCESS_FILENAME).write_text(rules, encoding="utf-8")
    _ready(vault)

    packet = _activate(vault, turn="What is the Brindlewick pricing decision?")

    replaced = _lead(packet, older)
    assert replaced["current"] is False and "successor_ref" not in replaced
    assert newer not in _leads(packet) and Path(newer).stem not in replaced["reason"]


def _rota_chain(vault: Path, links: int) -> list[str]:
    """A chain of compiled notes, each replaced by the next, `links` links long. Only the first two name Quillmoor."""
    names = [f"Rota revision {index:02d}" for index in range(links + 1)]
    names[:2] = ["Quillmoor rota first draft", "Quillmoor rota second draft"]
    paths = []
    for index, name in enumerate(names):
        last = index == links
        pointer = "" if last else f"superseded_by:\n  - \"[[Notes/Insights/{names[index + 1]}]]\"\n"
        body = f"{name}: the Quillmoor rota keeps the early shift." if index < 2 else f"{name}: shift list."
        paths.append(_note(vault, name, body, extra=f"status: {'active' if last else 'superseded'}\n{pointer}"))
    return paths


def test_a_successor_is_named_through_sixteen_links_and_not_through_seventeen(vault: Path) -> None:
    _seed_structure(vault)
    chain = _rota_chain(vault, links=17)
    _ready(vault)

    packet = _activate(vault, turn="What does the Quillmoor rota say?")

    # The second draft is sixteen links from the current page, the first draft seventeen.
    assert _lead(packet, chain[1])["successor_ref"] == chain[-1]
    first = _lead(packet, chain[0])
    assert first["current"] is False
    assert "successor_ref" not in first


def test_the_unfiled_match_count_does_not_read_as_a_search_in_the_query_log(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter import query_log

    _filed_and_unfiled(vault)
    logged: list[dict] = []
    monkeypatch.setattr(query_log, "_disabled", lambda: False)
    monkeypatch.setattr(query_log, "_append", lambda _path, record: logged.append(record))

    with principal.request_scope(OWNER):
        result = commands.op_ask_memory(vault, query="Harbourline", projects=["larkfield"], mode="keyword")

    assert "belong to no project" in result["notice"]
    searches = [record for record in logged if record.get("query") == "Harbourline"]
    assert len(searches) == 1, searches
    assert searches[0]["filters"]["projects"] == ["larkfield"]
