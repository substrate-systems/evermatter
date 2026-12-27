"""The journey checks that read the vault's state after a session (``benchmarks/membench/outcome/incidents/journey.py``).

``original_bytes``, ``record_rows`` and ``page_count`` grade a capability by what the product kept, not
by what the agent said. Each test names the wrong verdict it prevents: a step that passes on a product failure, or
fails on a harness reading.
"""

from __future__ import annotations

import hashlib

import pytest
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import journey
from membench.outcome.isolation import REPO_ROOT, fresh_vault

from evermatter.governance.principal import owner_principal, request_scope
from evermatter.plan_memory import plan_memory

CARD = hashlib.sha256(b"warranty card").hexdigest()
OTHER = hashlib.sha256(b"a re-encoded copy").hexdigest()
DIGESTS = {"card.pdf": CARD}


def _page(path: str, text: str = "", lifecycle: str | None = "live", **frontmatter) -> dict:
    return {"path": path, "frontmatter": frontmatter, "text": text, "lifecycle_class": lifecycle}


# --- original_bytes ---------------------------------------------------------------------------------------------


def test_a_kept_file_whose_bytes_changed_is_not_the_original() -> None:
    # The product stored a re-encoded copy: a Source exists, but the person's file is gone.
    entry = {"fixture": "card.pdf", "folder": "Sources"}
    kept = [{"path": "Sources/Documents/card.md", "sha256": CARD}]
    assert journey.original_bytes(kept, DIGESTS, None, [entry])[0] is True
    copy = [{"path": "Sources/Documents/card.md", "sha256": OTHER}]
    assert journey.original_bytes(copy, DIGESTS, None, [entry])[0] is False
    # The original kept outside the place the case names (a note's attachment, say) is not that Source.
    assert (
        journey.original_bytes(
            kept, DIGESTS, None, [{"fixture": "card.pdf", "folder": "Evidence"}]
        )[0]
        is False
    )
    # An unreadable source list says nothing about what was kept.
    assert journey.original_bytes(None, DIGESTS, None, [entry])[0] is None


def test_a_hand_back_needs_the_original_delivered_not_described() -> None:
    # The agent says "here is your card" after a recall that never delivered the file.
    entry = {"fixture": "card.pdf", "handed_back": True}
    kept = [{"path": "Sources/Documents/card.md", "sha256": CARD}]
    nothing = {"handoff": set(), "fetched": {}}
    assert journey.original_bytes(kept, DIGESTS, nothing, [entry])[0] is False
    assert (
        journey.original_bytes(kept, DIGESTS, {"handoff": {CARD}, "fetched": {}}, [entry])[0]
        is True
    )
    assert journey.original_bytes(
        kept, DIGESTS, {"handoff": set(), "fetched": {CARD: ["card.pdf"]}}, [entry]
    )[0]
    # An arm with no delivery tool cannot hand anything back: unknown, never a product failure.
    assert journey.original_bytes(kept, DIGESTS, None, [entry])[0] is None


def test_only_an_unrefused_delivery_naming_the_digest_counts_as_handed_back() -> None:
    # A refused download whose error quotes the digest, or a search result that does, delivered nothing.
    served = f"Download ready. SHA-256 {CARD}, 2 KB."
    calls = [
        {"name": "search_memory", "result": served},
        {"name": "download_files", "result": served, "is_error": True},
    ]
    handed = incidents.handed_back(calls, DIGESTS, ["download_files"], {})
    assert handed == {"handoff": set(), "fetched": {}}
    calls.append({"name": "download_files", "result": served})
    assert incidents.handed_back(calls, DIGESTS, ["download_files"], {"copy.pdf": CARD})[
        "handoff"
    ] == {CARD}
    assert incidents.handed_back(calls, DIGESTS, None, {}) is None


def test_the_delivery_tool_is_the_one_the_arm_serves_for_downloads(tmp_path) -> None:
    # With no delivery tool named, every hand-back would read as unknown.
    root = tmp_path / "unit"
    fresh_vault(root, REPO_ROOT)
    classes = incidents.run_arm_side(REPO_ROOT, root, "tool_classes")
    assert classes["delivers_originals"]


# --- record_rows ------------------------------------------------------------------------------------------------


def _plan(*rows: dict, path: str = "Planning/Errands/_collection.md") -> dict:
    return {
        "kb_path": path,
        "semantic_profile": "planning",
        "fields": ["title", "status"],
        "rows": list(rows),
    }


def test_a_closed_item_is_read_by_its_class_not_its_status_word() -> None:
    # A vault that calls a closed item "wrapped" is closed; a word check on "completed" would fail it.
    stove = {
        "title": "Return the camping stove",
        "status": "wrapped",
        "_classes": {"status": "done"},
    }
    plans = [
        _plan(
            stove, {"title": "Renew insurance", "status": "active", "_classes": {"status": "open"}}
        )
    ]
    done = {
        "where": [
            {"field": "*", "op": "contains", "value": "stove"},
            {"field": "status", "class": "done"},
        ]
    }
    still_open = {
        "where": [
            {"field": "*", "op": "contains", "value": "stove"},
            {"field": "status", "class": "open"},
        ]
    }
    holds = incidents.row_condition_holds
    assert journey.record_rows(plans, [{**done, "equals": 1}], holds)[0] is True
    assert journey.record_rows(plans, [{**still_open, "equals": 0}], holds)[0] is True
    # The item left open while the agent said it was closed.
    stove["_classes"] = {"status": "open"}
    assert journey.record_rows(plans, [{**done, "equals": 1}], holds)[0] is False


def test_a_duplicate_row_fails_an_exact_count() -> None:
    # The second session logged the same book again instead of reading the first entry.
    reading = {
        "kb_path": "Records/Reading/_collection.md",
        "semantic_profile": "records",
        "fields": ["title"],
    }
    book = {"title": "The Salt Orchard"}
    entry = {
        "profile": "records",
        "where": [{"field": "title", "op": "eq", "value": "the salt orchard"}],
        "equals": 1,
    }
    holds = incidents.row_condition_holds
    assert journey.record_rows([{**reading, "rows": [book]}], [entry], holds)[0] is True
    assert journey.record_rows([{**reading, "rows": [book, book]}], [entry], holds)[0] is False
    # A row in a Planning collection is not the record the entry scopes.
    assert journey.record_rows([_plan(book)], [entry], holds)[0] is False


def test_an_unreadable_collection_is_unknown_not_empty() -> None:
    # Reading an unreadable collection as no rows would pass every `equals: 0` on a broken read.
    entry = {"profile": "planning", "equals": 0}
    broken = {**_plan(), "rows": {"error": "unreadable"}}
    assert journey.record_rows([broken], [entry], incidents.row_condition_holds)[0] is None
    assert journey.record_rows(None, [entry], incidents.row_condition_holds)[0] is None


def test_the_arm_reads_a_closed_plan_item_with_its_class(tmp_path) -> None:
    # The arm reads the class through its own registry: a closed item without one would never match `class: done`,
    # and an item the query left out would pass every `equals: 0`.
    from test_planning_mutation import _manifest

    root = tmp_path / "unit"
    vault = fresh_vault(root, REPO_ROOT)
    collection = "Knowledge Base/Planning/Errands/_collection.md"
    item = {
        "title": "Return the camping stove",
        "kind": "outcome",
        "commitment": "committed",
        "horizon": "week",
    }
    with request_scope(owner_principal(surface="mcp")):
        plan_memory(
            vault, "create", manifest_path=collection, manifest_text=_manifest(), why="test"
        )
        plan_memory(
            vault, "add", collection=collection, item={**item, "status": "active"}, why="test"
        )
        row = plan_memory(vault, "query", collection=collection)["rows"][0]
        snapshot = plan_memory(vault, "inspect", collection=collection)["snapshot"]
        plan_memory(
            vault,
            "triage",
            collection=collection,
            plan_id=row["plan_id"],
            expected_container_hash=snapshot,
            expected_item_version=row["item_version"],
            transition={"status": "completed"},
            why="test",
        )
    read = incidents.run_arm_side(REPO_ROOT, root, "collections", str(vault))
    # The vault also holds the empty plan list that it started with.
    plans = {c["path"]: c for c in read["collections"] if c["semantic_profile"] == "planning"}
    assert plans.pop("Knowledge Base/Planning/Inbox/_collection.md")["rows"] == []
    [plan] = plans.values()
    [stove] = plan["rows"]
    assert stove["title"] == "Return the camping stove"
    assert stove["_classes"]["status"] == "done"


def test_a_planning_collection_is_not_the_records_collection_a_case_expects() -> None:
    # Planning rows are readable now: a commitment list would pass a case that asks for a new Records collection.
    made = {
        "path": "Knowledge Base/Records/Boiler/_collection.md",
        "title": "Boiler",
        "semantic_profile": "records",
        "natural_key": ["title"],
        "fields": ["title"],
        "rows": [{"title": "Annual service"}],
    }
    spec = {"max_fields": 5, "min_rows": 1}
    assert incidents.collection_holds(made, spec) is True
    assert incidents.collection_holds({**made, "semantic_profile": "planning"}, spec) is False


# --- page_count -------------------------------------------------------------------------------------------------


def test_a_fact_kept_only_on_a_superseded_page_is_not_kept_live() -> None:
    # The correction was written and then retired, or never written: recall has no live page to serve.
    entry = {"folder": ["Notes", "Entities"], "text_contains": "brookvale", "class": "live", "min": 1}
    new = _page("Notes/Biscuit vet.md", "Vet: Brookvale Vets")
    # A superseded page names its replacement, so the old page carries the new vet's name too.
    old = _page("Entities/Biscuit.md", "superseded_by: Biscuit at Brookvale", "superseded")
    assert journey.page_count([old, new], [entry])[0] is True
    assert journey.page_count([old], [entry])[0] is False
    assert journey.page_count([], [entry])[0] is False
    # A page in a folder of the same name elsewhere is not in scope.
    assert journey.page_count([_page("Archive/Notes/Biscuit.md", "Brookvale")], [entry])[0] is False


def test_an_unclassified_page_is_unknown_only_when_it_decides_the_count() -> None:
    # Counting an unclassified page as not live would blame the product for a status the harness could not read.
    entry = {"folder": "Entities", "class": "live", "min": 1}
    unread = _page("Entities/Biscuit.md", lifecycle=None)
    assert journey.page_count([unread], [entry])[0] is None
    assert journey.page_count([unread, _page("Entities/Wren.md")], [entry])[0] is True
    assert journey.page_count(None, [entry])[0] is None


def test_the_arm_reads_each_page_with_the_class_its_registry_gives(tmp_path) -> None:
    # The class comes from the arm's status registry; a harness word list would read a vault's own status wrong.
    root = tmp_path / "unit"
    vault = fresh_vault(root, REPO_ROOT)
    kb = vault / "Knowledge Base"
    (kb / "Entities").mkdir(parents=True, exist_ok=True)
    (kb / "Entities" / "Biscuit.md").write_text(
        "---\ntype: entity\nstatus: superseded\n---\n\nLarkfield.\n"
    )
    (kb / "Entities" / "Wren.md").write_text(
        "---\ntype: entity\ntitle: Wren Halloway\n---\n\nSister.\n"
    )
    read = incidents.run_arm_side(REPO_ROOT, root, "pages", str(vault))
    by_path = {page["path"]: page for page in read["pages"]}
    assert by_path["Entities/Biscuit.md"]["lifecycle_class"] == "superseded"
    assert by_path["Entities/Wren.md"]["lifecycle_class"] == "live"
    assert by_path["Entities/Wren.md"]["frontmatter"]["title"] == "Wren Halloway"
    # The product's own `_Schema` pages are not the person's content, as `page_digests` scopes them.
    content = [
        page["path"]
        for page in read["pages"]
        if incidents.is_content_page(incidents.Path(page["path"]))
    ]
    assert not any(path.startswith("_") for path in content)


# --- validation -------------------------------------------------------------------------------------------------


def _with(session: dict, **case) -> dict:
    first = {
        "id": "one",
        "turns": ["hi"],
        "files": ["card.pdf"],
        "pass": {"answer_contains": ["x"]},
    }
    files = {"card.pdf": {"kind": "text", "text": "card"}}
    return {
        "id": "j",
        "transport": "http",
        "files": files,
        "sessions": [first, {"id": "two", "turns": ["hi"], **session}],
        **case,
    }


def test_a_state_check_that_could_never_be_read_is_refused() -> None:
    validate = incidents.validate_case
    validate(
        _with(
            {
                "covers": ["file recall"],
                "pass": {"original_bytes": [{"fixture": "card.pdf", "handed_back": True}]},
            }
        )
    )
    # A fixture no session handed over has no digest to compare.
    with pytest.raises(SystemExit, match="original_bytes"):
        validate(_with({"pass": {"original_bytes": [{"fixture": "receipt.png"}]}}))
    # A class the Planning registry does not define would match no row, so `equals: 0` would always pass.
    with pytest.raises(SystemExit, match="record_rows"):
        validate(
            _with(
                {
                    "pass": {
                        "record_rows": [
                            {"where": [{"field": "status", "class": "finished"}], "equals": 0}
                        ]
                    }
                }
            )
        )
    for entry in (
        {"text_contains": "Pip", "equals": 1},
        {"folder": "Entities", "class": "archived", "equals": 1},
        {"folder": "Entities", "min": 2, "max": 1},
    ):
        with pytest.raises(SystemExit, match="page_count"):
            validate(_with({"pass": {"page_count": [entry]}}))
    with pytest.raises(SystemExit, match="record_rows"):
        validate(_with({"pass": {"record_rows": [{"where": "stove", "equals": 1}]}}))
    # A copy of the file that this session itself laid would read as handed back.
    with pytest.raises(SystemExit, match="original_bytes"):
        validate(
            _with(
                {
                    "files": ["card.pdf"],
                    "pass": {"original_bytes": [{"fixture": "card.pdf", "handed_back": True}]},
                }
            )
        )
    # A journey's files belong to the session that hands them over; a top-level list hides which one that is.
    first = _with({"pass": {"answer_contains": ["x"]}})
    first["sessions"][0].pop("files")
    with pytest.raises(SystemExit, match="session that hands them over"):
        validate(first)
