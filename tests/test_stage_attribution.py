"""Stage attribution of a continuity case: where each planted page stopped, read from the product's own stores.

The pure half feeds the reader plain facts and traces, as a paid run's would be, and checks that a stage is never
credited or blamed wrongly. The vault half plants pages through the arm's writers, builds the indexes, serves one real
``recall_context`` and reads the stages back, so a store read in the wrong path form (the lexical store answers None for
any path that is not from the vault root) fails here and not in a paid run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import continuity, stage_attribution
from membench.outcome.isolation import REPO_ROOT, fresh_vault

# The vault half plants and indexes real pages in subprocesses: slower than the default test bound.
pytestmark = pytest.mark.timeout(300)

PAGE = {
    "name": "photo",
    "kind": "page",
    "path": "Knowledge Base/Sources/Photo/p.png.md",
    "ref": "evermatter://memory/abc",
}
ROW = {"name": "row", "kind": "row", "path": None, "ref": None, "record_id": "rec-1"}


def _facts(**stages) -> dict:
    return {"captured": True, "indexed": True, "eligible": True, "blocks": {}, **stages}


def _report(gold: dict, facts: dict, **kwargs) -> dict:
    kwargs = {"calls": [], "served": [], "integrated": None} | kwargs
    return stage_attribution.attribute([gold], {gold["name"]: facts}, **kwargs)[gold["name"]]


def test_a_page_that_is_indexed_but_never_eligible_stops_at_indexed() -> None:
    """The 19 Dec mechanism: a page the store holds that the task lane cannot lead with must not read as surfaced."""
    report = _report(PAGE, _facts(eligible=False))
    assert (report["furthest"], report["first_missing"]) == ("indexed", "eligible")


def test_a_stage_that_could_not_be_read_is_unread_and_not_a_miss() -> None:
    """A store that was down must not turn into 'the product missed it'."""
    report = _report(PAGE, _facts(indexed=None), calls=None, served=None)
    assert report["furthest"] == "captured"
    assert report["first_missing"] is None
    assert {"indexed", "surfaced", "expanded"} <= set(report["unread"])


def test_a_records_row_skips_the_page_stages_and_still_reaches_surfaced() -> None:
    facts = {
        "captured": True,
        "indexed": "not_applicable",
        "eligible": "not_applicable",
        "blocks": {"s1": ["slice_refs"]},
    }
    report = _report(ROW, facts, served=["s1"])
    assert list(report["stages"]) == ["captured", "surfaced", "expanded", "integrated"]
    assert report["furthest"] == "surfaced"


def test_only_the_sessions_own_recalls_count_as_surfacing() -> None:
    """A served-context record from another session that named the page must not credit this session's recall."""
    facts = _facts(blocks={"theirs": ["slice_refs"], "mine": []})
    assert _report(PAGE, facts, served=["mine"])["stages"]["surfaced"] is False
    report = _report(PAGE, facts, served=["theirs"])
    assert report["stages"]["surfaced"] is True
    assert report["surfaced_by_recall"] == {"theirs": ["slice_refs"]}


def test_a_served_record_that_could_not_be_read_leaves_surfaced_unread() -> None:
    """A recall whose record is unreadable must not read as 'recall missed the page'."""
    facts = _facts(blocks={"mine": None})
    report = _report(PAGE, facts, served=["mine"], replies=None)
    assert report["stages"]["surfaced"] is None
    assert "surfaced" in report["unread"]
    assert (
        _report(
            PAGE, _facts(blocks={"mine": None, "other": ["slice_refs"]}), served=["mine", "other"]
        )["stages"]["surfaced"]
        is True
    )


def test_a_page_named_only_in_the_recall_reply_is_surfaced_though_no_record_block_holds_it() -> (
    None
):
    """The served-context record keeps no map items: a thread the reply listed in its map was in front of the actor."""
    facts = _facts(blocks={"s1": []}, identifiers=["evermatter://memory/abc"])
    named = _report(
        PAGE,
        facts,
        served=["s1"],
        replies=['{"map":{"items":[{"ref":"evermatter://memory/abc"}]}}'],
    )
    assert named["stages"]["surfaced"] is True
    assert named["named_in_reply"] is True
    assert named["surfaced_by_recall"] == {}
    silent = _report(
        PAGE,
        facts,
        served=["s1"],
        replies=['{"map":{"items":[{"ref":"evermatter://memory/xyz"}]}}'],
    )
    assert silent["stages"]["surfaced"] is False
    # Neither source read: unknown, never a miss.
    assert _report(PAGE, facts, served=None, replies=None)["stages"]["surfaced"] is None
    # One source unread does not turn the other one's no into a yes or into unknown.
    assert _report(PAGE, facts, served=None, replies=["nothing"])["stages"]["surfaced"] is False


def test_recall_replies_are_the_recall_results_of_the_trace_only() -> None:
    calls = [
        {"name": "mcp__exomem__recall_context", "result": "one"},
        {"name": "search_memory", "result": "two"},
        {"name": "recall_context", "result": None},
        {"name": "recall_context", "result": "three"},
    ]
    assert stage_attribution.recall_replies(calls) == ["one", "three"]


def test_a_page_served_without_being_eligible_is_reported_as_out_of_order() -> None:
    """Evidence of a later stage is kept when an earlier one was missed, so a wrong store read shows up in the report."""
    report = _report(PAGE, _facts(eligible=False, blocks={"s1": ["turn_slice"]}), served=["s1"])
    assert (report["furthest"], report["first_missing"], report["out_of_order"]) == (
        "indexed",
        "eligible",
        ["surfaced"],
    )


@pytest.mark.parametrize(
    ("call", "expanded"),
    [
        ({"name": "mcp__exomem__read_page", "input": {"path": "Sources/Photo/p.png.md"}}, True),
        ({"name": "read_page", "input": {"path": "evermatter://memory/abc"}}, True),
        (
            {
                "name": "search_memory",
                "input": {},
                "result": json.dumps({"hits": ["evermatter://memory/abc#unit-1"]}),
            },
            True,
        ),
        ({"name": "query_records", "input": {}, "result": "row rec-1 matched"}, True),
        ({"name": "read_page", "input": {"path": "Sources/Photo/other.png.md"}}, False),
        # A recall that served the page is the surfaced stage; only the actor's own read or search is an expansion.
        ({"name": "recall_context", "input": {}, "result": "evermatter://memory/abc"}, False),
    ],
)
def test_expanded_needs_the_actor_to_open_or_list_the_page(call: dict, expanded: bool) -> None:
    facts = _facts(
        identifiers=[
            "evermatter://memory/abc",
            "Knowledge Base/Sources/Photo/p.png.md",
            "Sources/Photo/p.png.md",
            "rec-1",
        ]
    )
    assert _report(PAGE, facts, calls=[call], served=["s1"])["stages"]["expanded"] is expanded


def test_the_served_ids_come_from_recall_results_only() -> None:
    calls = [
        {"name": "mcp__exomem__recall_context", "result": json.dumps({"served_context_id": "a1"})},
        {"name": "read_page", "result": json.dumps({"served_context_id": "not-a-recall"})},
        {"name": "recall_context", "result": "not json"},
        {"name": "recall_context", "result": json.dumps({"served_context_id": "b2"})},
    ]
    assert stage_attribution.served_ids(calls) == ["a1", "b2"]


def test_a_gold_entry_judged_by_its_own_field_is_integrated_by_that_field_alone() -> None:
    """One field per page: a case whose answer used the note but not the photo must not credit or blame both."""
    case = {
        "continuity": {
            "gold": [
                {"name": "photo", "step": "plate", "judged_by": "uses_photo"},
                {"name": "note", "step": "tolerance"},
            ]
        }
    }
    record = {
        "pages": {
            "plate": {"path": PAGE["path"], "ref": PAGE["ref"]},
            "tolerance": {"path": "Knowledge Base/Notes/n.md", "ref": "evermatter://memory/n"},
        }
    }

    def arm_side(command: str, *args: str, stdin: str, script) -> dict:
        return {page["name"]: _facts() for page in json.loads(stdin)["gold"]}

    report = continuity.attribute(
        case,
        record,
        arm_side,
        Path("unused"),
        calls=[],
        served=[],
        judged=False,
        answer="",
        verdict={"uses_photo": True},
    )["gold"]
    assert report["photo"]["stages"]["integrated"] is True
    assert report["note"]["stages"]["integrated"] is False


def test_a_vault_with_no_readable_catalogue_reports_eligible_as_unread(tmp_path) -> None:
    """A catalogue that is missing or switched off reads as empty; that must be unknown, not 'the product missed it'."""
    vault = fresh_vault(tmp_path, REPO_ROOT)
    page = vault / "Knowledge Base" / "Notes" / "n.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntitle: n\n---\nbody\n", encoding="utf-8")
    spec = {
        "gold": [
            {
                "name": "n",
                "kind": "page",
                "path": "Knowledge Base/Notes/n.md",
                "ref": "evermatter://memory/n",
            }
        ],
        "served": [],
    }
    for arm_env in (None, {"EVERMATTER_DISABLE_WORKING_SET": "1"}):
        found = incidents.run_arm_side(
            REPO_ROOT,
            tmp_path,
            "facts",
            str(vault),
            stdin=json.dumps(spec),
            arm_env=arm_env,
            script=continuity.ARM,
        )
        assert found["n"]["captured"] is True
        assert found["n"]["eligible"] is None, arm_env


# --------------------------------------------------------------------------- #
# One real vault
# --------------------------------------------------------------------------- #

LIBRARY = {
    "plate.png": {"kind": "png", "text": "Photo - dinner plate\nSlow braise with buttery mash."}
}
TURN = "My stomach is unsettled after the braise and the cream dessert I had yesterday evening."
COLLECTION = {
    "id": "log",
    "op": "collection",
    "manifest_path": "Records/Meal log/_collection.md",
    "manifest": {
        "type": "collection",
        "exomem_id": "6e1b2c34-5d7f-4a89-b0c1-2d3e4f5a6b7c",
        "title": "Meal log",
        "semantic_profile": "records",
        "collection_version": 1,
        "schema_version": 1,
        "lifecycle": "active",
        "storage": {"strategy": "markdown-items", "source": "Entries", "format_version": 1},
        "item_schema": {
            "natural_key": ["eaten_on", "meal"],
            "fields": {
                "eaten_on": {"type": "date", "required": True},
                "meal": {"type": "string", "required": True},
                "notes": {"type": "string"},
            },
        },
    },
    "rows": [
        {"eaten_on": "{day-1}", "meal": "Slow braise", "notes": "creamy mash and a cream dessert"}
    ],
}
STEPS = [
    {
        "id": "photo",
        "op": "source",
        "title": "Photo: dinner plate on {day-1}",
        "source_kind": "photo",
        "domain": "food",
        "file": "plate.png",
        "age_hours": 20,
    },
    {
        "id": "note",
        "op": "note",
        "title": "Cream dessert after a slow braise sat badly",
        "note_type": "insight",
        "content": "## Observations\n- [tolerance] On {day-1}, a cream dessert after a slow braise left me heavy and uncomfortable #digestion",
        "age_hours": 19,
    },
    {
        "id": "episode",
        "op": "episode",
        "subject": "Coding session {day-1}: the export job",
        "summary": "Worked on the export job.",
        "worked_on": ["retry the failed batch"],
        "decided": ["run the job nightly"],
        "age_hours": 18,
    },
    COLLECTION,
]


@pytest.fixture(scope="module")
def stages(tmp_path_factory) -> dict:
    """One vault planted through the arm, indexed and recalled once; the reader's stages for each planted page."""
    pytest.importorskip("PIL")  # the media extra draws the photograph fixture
    root = tmp_path_factory.mktemp("stages")
    vault = fresh_vault(root, REPO_ROOT)
    work = root / "work"
    work.mkdir()
    from membench.outcome.incidents.fixtures import build_files

    build_files(LIBRARY, work)
    arm_side = lambda *args, **kwargs: incidents.run_arm_side(REPO_ROOT, root, *args, **kwargs)  # noqa: E731
    case = {
        "id": "stage-reader-probe",
        "transport": "http",
        "files": LIBRARY,
        "continuity": {
            "prior": STEPS,
            "gold": [
                {"name": "photo", "step": "photo"},
                {"name": "note", "step": "note"},
                {"name": "episode", "step": "episode"},
                {
                    "name": "row",
                    "row": {
                        "collection": COLLECTION["manifest_path"],
                        "where": {"meal": "Slow braise"},
                    },
                },
            ],
        },
    }
    continuity.validate(case)
    record = continuity.plant(case, arm_side, vault, work)
    arm_side("build_indexes", str(vault))
    reply = arm_side(
        "read",
        str(vault),
        "recall_context",
        stdin=json.dumps({"turn": TURN, "response_detail": "full"}),
    )["text"]
    served = stage_attribution.served_ids([{"name": "recall_context", "result": reply}])
    # A gold that the vault never held: its stages must all be misses, whatever the others show.
    report = continuity.attribute(
        case,
        record,
        arm_side,
        vault,
        calls=None,
        served=served,
        judged=None,
        answer=None,
        replies=[reply],
    )
    absent = {
        "name": "never-planted",
        "kind": "page",
        "path": "Knowledge Base/Notes/Insights/never-planted.md",
        "ref": "evermatter://memory/none",
    }
    absent_facts = arm_side(
        "facts",
        str(vault),
        stdin=json.dumps({"gold": [absent], "served": served}),
        script=continuity.ARM,
    )
    return {
        "report": report["gold"],
        "served": served,
        "reply": reply,
        "record": record,
        "absent": absent_facts["never-planted"],
    }


def test_every_planted_page_is_captured_and_indexed(stages) -> None:
    """The lexical store names pages from the vault root: a reader that asked it for any other form would read 'not indexed'."""
    for name in ("photo", "note", "episode"):
        assert stages["report"][name]["stages"]["captured"] is True, name
        assert stages["report"][name]["stages"]["indexed"] is True, name


def test_a_page_the_vault_never_held_reaches_no_stage(stages) -> None:
    assert (
        stages["absent"]["captured"],
        stages["absent"]["indexed"],
        stages["absent"]["eligible"],
    ) == (False, False, False)


def test_a_notes_and_an_episodes_are_catalogue_leads_and_a_photograph_source_is_not(stages) -> None:
    """The 19 Dec mechanism, read from the catalogue. When Sources become leads, the photograph line is the one to change."""
    assert stages["report"]["note"]["stages"]["eligible"] is True
    assert stages["report"]["episode"]["stages"]["eligible"] is True
    assert stages["report"]["photo"]["stages"]["eligible"] is False
    assert stages["report"]["photo"]["first_missing"] == "eligible"


def test_surfaced_agrees_with_the_reply_the_actor_would_read(stages) -> None:
    """Independent oracle: a page surfaced iff its memory ref is in the recall reply text itself, not only in the stored record."""
    assert stages["served"], "the recall served no served-context record"
    seen = []
    for name in ("photo", "note", "episode"):
        ref = stages["record"]["pages"][name]["ref"]
        assert stages["report"][name]["stages"]["surfaced"] is (ref in stages["reply"]), name
        seen.append(ref in stages["reply"])
    # Without a page that the reply names, the agreement above would hold for a reader that never says yes.
    assert any(seen), "the recall named none of the planted pages, so this check proves nothing"


def test_a_records_row_has_no_page_stages_and_is_captured(stages) -> None:
    row = stages["report"]["row"]
    assert list(row["stages"])[:2] == ["captured", "surfaced"]
    assert row["stages"]["captured"] is True
