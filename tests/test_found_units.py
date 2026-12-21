"""A recall finds text on an unrelated page, with its source and the limits of the search."""

import asyncio
import time
from pathlib import Path

import pytest
from fastmcp import Client
from test_activate_context_maps import _activate
from test_activate_context_surface import _surface_server
from test_context_catalogue import _page, _write
from test_context_task_context import _activate_within
from test_governance_egress import _external
from test_standing_rules import _ready, _recall_over_mcp
from test_working_set_withheld_twins import _withhold

from evermatter import (
    context_refs,
    epistemic_graph,
    file_watcher,
    found_units,
    graph_sync,
    lexstore,
    recall_summary,
    request_budget,
    session_units,
    unit_corrections,
    unit_ranking,
    working_set,
)
from evermatter.governance import egress, principal

REPAIRER = "Vessa Durn expects the cracked kiln collar to seal under a spring clamp."
WORKSHOP = "Fallowmere Workshop keeps the kiln collar on the narrow test bench."
PART = "The Ravelpin collar needs a loose fit until the kiln reaches temperature."
MATERIAL = "Use green alumina felt in the kiln collar, even on a short firing."
PLAN = "The Sundering Trial starts with an empty kiln and an overnight hold."
TURN = "Which green alumina felt goes in the kiln collar?"


@pytest.fixture(autouse=True)
def maps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")


def test_connector_finds_a_new_rule_without_a_restart(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A rule added after the first search becomes available in the same connector session."""
    note = _page(vault, "Garden fence", body="- [finding] The gate needs a new handle. ^gate\n")
    _write(vault, "Knowledge Base/_Schema/activation-conventions.yaml",
           "schema_version: 1\nbudgets:\n  standing_rules_max_chars: 0\n")
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    monkeypatch.setenv("EVERMATTER_DISABLE_RELEVANCE_CHECK", "1")
    _ready(vault)

    async def recall_after_write():
        mcp = _surface_server(monkeypatch)
        async with Client(mcp) as client:
            # With the watcher disabled, startup invalidates any projection built before it finishes.
            activation = mcp._evermatter_local_runtime_activation
            activation.start()
            await asyncio.to_thread(activation._thread.join, timeout=30)
            assert not activation._thread.is_alive()

            with principal.library_scope():
                file_watcher.FileWatcher(vault)._reconcile_once(seed=True)
                graph_sync.await_active_rebuild(vault)
                epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
            before = (await client.call_tool("recall_context", {"turn": TURN})).structured_content
            assert not any(item["text"] == MATERIAL for item in before["found"]["rules"])
            saved = (await client.call_tool("add_observation", {
                "note": note, "category": "constraint", "text": MATERIAL,
            })).structured_content
            assert saved["reach"][0]["state"] == "when_relevant"
            with principal.library_scope():
                graph_sync.await_active_rebuild(vault)
                lexstore.ensure_fresh(vault)
            reply = (await client.call_tool("recall_context", {"turn": TURN})).structured_content
            first = reply["found"]["rules"][0]
            assert first["text"] == MATERIAL
            assert first["ref"] == saved["unit_ref"]

    asyncio.run(recall_after_write())


@pytest.mark.parametrize("storage", ["subject", "unrelated", "entity"])
def test_recall_ranks_the_unit_text_regardless_of_its_page(
    vault: Path, monkeypatch: pytest.MonkeyPatch, storage: str,
) -> None:
    """The repairer, workshop, part, material and plan each find the corresponding unit through MCP."""
    _write(
        vault, "Knowledge Base/_Schema/semantic-language-registry.yaml",
        "schema_version: 1\ncategories:\n  workshop_note:\n"
        "    description: A workshop's provisional account.\nkinds: {}\n",
    )
    unit_text = (
        f"- [insight] {WORKSHOP} (2026-03-15) ^workshop\n\n"
        f"- [preference] {PART} (2026-03-15) ^part\n\n"
        f"- [constraint] {MATERIAL} (2026-03-15) ^material\n\n"
        f"- [workshop_note] {PLAN} (2026-03-15) ^plan\n\n"
        "## Belief\n- id: repairer\n- category: fact\n- credence_holder: Vessa Durn\n"
        f"- credence: likely\n- as_of: 2026-03-15\n\n{REPAIRER}\n"
    )
    if storage == "entity":
        title = "North orchard"
        path = _write(
            vault, f"Knowledge Base/Entities/Places/{title}.md",
            f"---\ntype: entity\nentity_type: place\nstatus: active\n---\n\n# {title}\n\n{unit_text}",
        )
    else:
        title = "Kiln collar" if storage == "subject" else "Garden fence"
        path = _page(vault, title, body=unit_text)
    # Keep the rank observable on the subject page, where other blocks could carry the same units.
    _write(
        vault, "Knowledge Base/_Schema/activation-conventions.yaml",
        "schema_version: 1\nbudgets:\n  positions_max_chars: 0\n  standing_rules_max_chars: 0\n",
    )
    _ready(vault)

    for query, section, anchor, answer in (
        ("What does Vessa Durn expect?", "units", "repairer", REPAIRER),
        ("Where does Fallowmere Workshop keep the collar?", "units", "workshop", WORKSHOP),
        ("How should the Ravelpin collar fit?", "units", "part", PART),
        (TURN, "rules", "material", MATERIAL),
        ("How does the Sundering Trial start?", "units", "plan", PLAN),
    ):
        reply = _recall_over_mcp(monkeypatch, query)

        block = reply["found"]
        assert block["search"] == "words"
        first = block[section][0]
        assert first["ref"].endswith(f"#{anchor}")
        assert first["text"] == answer
        assert (first["title"], first["date"]) == (title, "2026-03-15")
        assert first["page_ref"] == context_refs.vault_ref(path)


def test_stance_text_is_deduplicated_but_its_overflow_can_be_found(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A line that fits the stance stays out of found even while the caller holds it from an earlier turn."""
    _page(
        vault, "Evening inventory", "stance: true\n",
        body=f"- [constraint] Bring labels (2026-03-15) ^labels\n\n- [constraint] {MATERIAL} (2026-03-15) ^material\n",
    )
    _write(vault, "Knowledge Base/_Schema/activation-conventions.yaml", "schema_version: 1\nbudgets:\n  stance_max_chars: 130\n")
    _ready(vault)

    first = _activate(vault, turn=f"{TURN} Which labels?", max_chars=8000)
    second = _activate(vault, turn=f"{TURN} Which labels?", continuity=first["continuity"], max_chars=8000)

    assert first["stance"]["state"] == "partial"
    assert [item["text"] for item in first["stance"]["items"]] == ["Bring labels"]
    assert second["stance"]["state"] == "unchanged"
    for packet in (first, second):
        assert [item["text"] for item in packet["found"]["rules"] if "inventory" in item["title"]] == [MATERIAL]


def test_found_serves_a_position_discovery_missed_and_hides_a_replaced_unit(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    position = "I prefer a recessed Ravelpin collar after the kiln cools."
    _write(
        vault, "Knowledge Base/Entities/Places/North orchard.md",
        "---\ntype: entity\nentity_type: place\nstatus: active\n---\n\n# North orchard\n\n"
        "- [preference] I prefer a raised Ravelpin collar after the kiln cools (2026-03-10) ^raised\n\n"
        "## Claim\n- id: recessed\n- category: preference\n- as_of: 2026-03-15\n- relations: supersedes: [[#raised]]\n\n"
        f"{position}\n",
    )
    _ready(vault)
    exhausted = working_set.budget_exhausted
    monkeypatch.setattr(
        working_set, "budget_exhausted",
        lambda stage, *a, **k: stage == "working_set.task_context" or exhausted(stage, *a, **k),
    )

    reply = _recall_over_mcp(monkeypatch, "How should the Ravelpin collar sit after the kiln cools?")

    assert reply["task_context"]["candidates"] == []
    assert position not in [item["text"] for item in reply.get("positions", {}).get("items", ())]
    assert any(item["text"] == position for item in reply["found"]["units"])
    assert "#raised" not in str(reply["found"])


def test_a_recall_cut_before_its_leads_says_it_did_not_finish_beside_found_entries(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The found block has no score floor, so its entries must not turn a cut recall into an answer."""
    _page(vault, "Garden fence", body=f"- [constraint] {MATERIAL} (2026-03-15) ^material\n")
    _ready(vault)
    exhausted = working_set.budget_exhausted

    def starve_task_context(stage, *args, **kwargs):
        if stage != "working_set.task_context":
            return exhausted(stage, *args, **kwargs)
        # A stage that the deadline refuses records its skip, as `budget_exhausted` does.
        request_budget.current().note_skipped(stage)
        return True

    monkeypatch.setattr(working_set, "budget_exhausted", starve_task_context)

    packet, _ = _activate_within(vault, 50, turn=TURN, max_chars=8000)

    assert any(item["text"] == MATERIAL for item in packet["found"]["rules"])
    assert packet["user_summary"].startswith("Memory did not finish searching")
    assert packet["next_action"]["tool"] == "search_memory"


def _slow_replacement_walk(monkeypatch: pytest.MonkeyPatch, seconds: float) -> list[float]:
    """Each replacement walk spends `seconds` before it reads the graph, as a cold first read can."""
    walks: list[float] = []
    walk = epistemic_graph.GraphView.replaced_units

    def slow_walk(view, *args, **kwargs):
        walks.append(seconds)
        time.sleep(seconds)
        return walk(view, *args, **kwargs)

    monkeypatch.setattr(epistemic_graph.GraphView, "replaced_units", slow_walk)
    return walks


def test_a_replacement_walk_past_the_fixed_walk_limit_still_serves_found_within_its_window(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cold walk slower than the other blocks' fixed walk limit once cut found well inside found's own window."""
    _page(vault, "Garden fence", body=f"- [constraint] {MATERIAL} (2026-03-15) ^material\n")
    # Only found walks, so the rule it serves is not served by another block first.
    _write(
        vault, "Knowledge Base/_Schema/activation-conventions.yaml",
        "schema_version: 1\nbudgets:\n  positions_max_chars: 0\n  standing_rules_max_chars: 0\n",
    )
    _ready(vault)
    walk = 3 * unit_corrections.REPLACEMENT_SECONDS
    # A window far longer than the walk keeps the time spent before the walk out of the outcome.
    monkeypatch.setattr(request_budget, "found_seconds", lambda: 10 * walk)
    walks = _slow_replacement_walk(monkeypatch, walk)

    block = _recall_over_mcp(monkeypatch, TURN)["found"]

    assert walks
    assert block["search"] == "words"
    assert any(item["text"] == MATERIAL for item in block["rules"])


@pytest.mark.parametrize("failure", ["skip", "words_read_cut", "admission_cut", "replacement_walk_cut", "rank_fault"])
def test_search_failure_or_cut_leaves_the_map_and_distinguishes_the_cause(
    vault: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    _page(vault, "Garden fence", body=f"- [constraint] {MATERIAL} (2026-03-15) ^material\n")
    _ready(vault)
    if failure == "skip":
        exhausted = working_set.budget_exhausted
        monkeypatch.setattr(working_set, "budget_exhausted", lambda stage, **kw: stage == found_units.STAGE or exhausted(stage, **kw))
    elif failure == "words_read_cut":
        def stopped_read(*args):
            # A row read inside the query raises the deadline stop instead of returning it.
            raise lexstore.CatalogUnavailable(lexstore.CatalogReadiness(lexstore.DEADLINE_STATUS, False, "sqlite"))

        monkeypatch.setattr(lexstore.LexicalStore, "rank_reachable_units", stopped_read)
    elif failure == "admission_cut":
        admit = session_units.admit

        def stop_admission(*args, include_entities=False, **kwargs):
            if include_entities:
                raise request_budget.ReadBudgetExhausted()
            return admit(*args, **kwargs)

        monkeypatch.setattr(session_units, "admit", stop_admission)
    elif failure == "replacement_walk_cut":
        # A walk that outlasts found's whole window is a stop for lack of time, as the request deadline is.
        _slow_replacement_walk(monkeypatch, request_budget.found_seconds())
    else:
        def failed_rank(*args):
            raise RuntimeError("test rank failure")

        monkeypatch.setattr(unit_ranking, "rank", failed_rank)

    reply = _recall_over_mcp(monkeypatch, TURN)

    assert "map" in reply
    block = reply["found"]
    assert block["state"] == "unavailable"
    assert block["search"] == ("fault" if failure == "rank_fault" else "cut")
    assert block["rules"] == block["units"] == []
    assert "rules_omitted" not in block
    assert recall_summary._LIMIT_FOUND_SEARCH[block["search"]] in reply["limits"]  # noqa: SLF001


def test_governance_turns_search_off_for_owner_and_guest(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _page(vault, "Garden fence", body=f"- [constraint] {MATERIAL} (2026-03-15) ^material\n")
    _withhold(vault, path, ceiling=0)
    _ready(vault)

    def forbidden_rank(*args):
        pytest.fail("a request under a policy must never call the vault ranker")

    monkeypatch.setattr(unit_ranking, "rank", forbidden_rank)

    owner = _recall_over_mcp(monkeypatch, TURN)["found"]
    guest = _recall_over_mcp(monkeypatch, TURN, caller=_external())["found"]

    assert owner == guest
    assert owner["search"] == "off"
    assert owner["rules"] == owner["units"] == []
    assert "pending" not in owner
    assert "rules_omitted" not in owner


def test_terminal_guard_rechecks_an_unnamed_unit(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _page(vault, "Garden fence", body=f"- [constraint] {MATERIAL} (2026-03-15) ^material\n")
    _page(vault, "Sundial", body=f"- [fact] {PART} (2026-03-15) ^part\n")
    _write(vault, "Knowledge Base/_Schema/activation-conventions.yaml", "schema_version: 1\nbudgets:\n  found_rules_max_chars: 40\n")
    _ready(vault)
    classify = egress.classify_units
    compile_block = found_units.compile_block

    def refuse_counted_unit_after_compile(*args, **kwargs):
        block = compile_block(*args, **kwargs)
        assert block["rules"] == block["rules_overflow_refs"] == []
        assert block["rules_omitted"] >= 1
        assert any(item["text"] == PART for item in block["units"])

        def classify_now(root, units, **kwargs):
            verdicts = classify(root, units, **kwargs)
            return [
                egress.UNIT_WITHHELD_SILENTLY if unit["ref"].endswith("#material") else verdict
                for unit, verdict in zip(units, verdicts, strict=True)
            ]

        monkeypatch.setattr(egress, "classify_units", classify_now)
        return block

    monkeypatch.setattr(found_units, "compile_block", refuse_counted_unit_after_compile)

    block = _recall_over_mcp(monkeypatch, f"{TURN} How should the Ravelpin collar fit?")["found"]

    assert block["state"] == "unavailable"
    assert block["reason"] == "guard"
    assert "rules_omitted" not in block
