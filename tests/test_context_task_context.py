"""Task discovery reaches evidence and revisions outside an anchor's neighborhood."""

import copy
import logging
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_activate_context_maps import _activate, _without_response_id
from test_activation_log import _rows
from test_activation_log import activation_log as activation_log  # noqa: F401  (the pytest fixture)
from test_approved_procedure_serving import _approve
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)
from test_collection_store_writer import manifest_path
from test_command_path_spans import token as token  # noqa: F401 (the pytest fixture)
from test_context_catalogue import _built, _page, _source_schema, _write
from test_context_views import _cold, _second_vault
from test_governance_egress import _external, write_rule
from test_working_set_index import _seed_structure
from test_working_set_withheld_twins import _withhold

from evermatter import (
    call_spans,
    commands,
    context_catalogue,
    context_fit,
    context_task,
    find,
    freshness,
    lexstore,
    memory_refs,
    page_names,
    recall_summary,
    request_budget,
    working_set,
    working_set_index,
    working_set_runtime,
)
from evermatter.governance import principal
from evermatter.vault import WikilinkResolver
from evermatter.writer_lease import invoke_command


def test_public_reads_already_carry_methods_in_distinct_domains(vault: Path) -> None:
    """The public reader needs no new method document or domain-specific operation."""
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "read_memory")
    for name, content in (
        ("optical-inspection", "- [technique] Inspect optical alignment against the reference target ^alignment\n"),
        ("seed-comparison", "- [technique] Compare seed germination in equal soil volumes ^germination\n"),
    ):
        path = _page(vault, name, body=content)
        with principal.request_scope(principal.owner_principal(surface="library")):
            result = invoke_command(command, vault, path=path)
        assert content.strip() in str(result)


PROCEDURE_ID = "5d3b7a90-2c4e-4f61-8b0a-9e1d2c3b4a5f"


def _approve_procedure(vault: Path, rel: str) -> None:
    """The owner approves the page as it stands, so activation serves its method units as method items."""
    _approve(vault, rel, f"exomem://memory/{PROCEDURE_ID}")


def test_task_discovery_does_not_require_an_anchor(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh client finds an ordinary note and a reusable method without an anchor."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setattr(context_catalogue, "_managed", lambda: True)
    note = _page(vault, "alignment-visit", body="Optical alignment workshop: the calibration appointment remains undecided.\n")
    method = _page(vault, "reference-comparison", f"exomem_id: {PROCEDURE_ID}\n", body="- [technique] Inspect optical alignment against the reference target ^alignment\n\nExclude handheld field checks.\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    turn = "Inspect the optical alignment before the workshop"
    unapproved = _activate(vault, turn=turn, max_chars=8000)["task_context"]
    # Retrieval finds the method page as a lead. Only the owner's approval makes its unit a method item.
    assert {note, method} <= {item["source_ref"] for item in unapproved["candidates"]}
    assert unapproved["methods"]["items"] == []
    _approve_procedure(vault, method)
    packet = _activate(vault, turn=turn, max_chars=8000)
    block = packet["task_context"]
    assert block["state"] in ("ready", "partial")
    assert {note, method} <= {item["source_ref"] for item in block["candidates"]}
    projected = next(item for item in block["methods"]["items"] if item["source_ref"] == method)
    assert projected["applicability"] == "read_required"
    # An approved method is read by the page's stable ref, never its path.
    assert projected["read_ref"] == memory_refs.memory_ref(PROCEDURE_ID)
    assert projected["approval"] == "approved"
    assert projected["source_version"]
    assert "anchors" not in packet
    token = working_set_runtime.decode_continuity(packet["continuity"])
    assert token["refs"] == []
    assert {item["source_ref"] for item in token["method_versions"]} == {method}

    # Another client changes an exclusion outside the selected unit. The held map stays current.
    page = vault / method
    page.write_text(page.read_text().replace("Exclude handheld field checks.", "Exclude all optical alignment checks."))
    freshness.on_files_changed(vault, [page])
    refreshed = _activate(vault, turn="Compare seed germination", continuity=packet["continuity"], max_chars=8000)
    assert refreshed["map"].get("unchanged") is True
    assert refreshed["task_context"]["methods"]["reset"] is True
    assert refreshed["task_context"]["methods"]["items"] == []


@pytest.mark.parametrize("withheld", [False, True])
def test_recall_leads_carry_page_currency_without_dates(
    vault: Path, monkeypatch: pytest.MonkeyPatch, withheld: bool,
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    target = _page(vault, "Calibration report", f"exomem_id: {PROCEDURE_ID}\n")
    body = "Inspect the optical alignment before the workshop.\n"
    superseded = _page(vault, "alignment-first", f'superseded_by: "[[{target}]]"\n', body=body)
    live = _page(vault, "alignment-current", body=body)
    archived = _write(
        vault, live.replace("alignment-current", "alignment-archive"),
        f"---\ntype: insight\nstatus: archived\nupdated: 2024-01-03\n---\n\n# Archived inspection\n\n{body}",
    )
    if withheld:
        _withhold(vault, target, ceiling=0)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    packet = _activate(vault, _external(), turn=body.strip(), max_chars=8000)
    assert not packet.get("abstained"), packet.get("abstention")
    for reply in (packet, recall_summary.project(packet, "full"), recall_summary.project(packet, "compact")):
        leads = {item["read_ref"]: item for item in reply["task_context"]["candidates"]}
        assert (leads[live]["status"], leads[live]["history"]) == ("active", False)
        assert (leads[archived]["status"], leads[archived]["history"]) == ("archived", True)
        old = leads[superseded]
        assert (old["status"], old["history"]) == ("superseded", True)
        assert all("date" not in lead and "updated" not in lead and "as_of" not in lead for lead in leads.values())
        if withheld:
            assert "successor" not in old
            assert not any(value in str(reply) for value in (target, "Calibration report", PROCEDURE_ID))
        else:
            assert old["successor"] == {"ref": memory_refs.memory_ref(PROCEDURE_ID), "title": "Calibration report"}


def test_method_fill_wait_keeps_the_earlier_lead_at_the_deadline(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setattr(context_catalogue, "_managed", lambda: True)
    note = _page(vault, "alignment-visit", body="The optical alignment workshop is still open.\n")
    _page(
        vault, "reference-comparison",
        body="- [technique] Inspect optical alignment against the reference target ^alignment\n",
    )
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    turn = "Inspect the optical alignment before the workshop"
    _activate(vault, turn=turn, max_chars=8000)
    method_budget_seconds = 2.0
    lock = threading.Lock()
    lock.acquire()
    fill = lexstore._bounded_fill
    search = working_set.search_method_units
    store = lexstore.get_store(vault)
    waiter = threading.get_ident()
    elapsed: list[float] = []
    waiting_for_fill = False
    reached_fill = False

    @contextmanager
    def held_fill(owned, connection):
        nonlocal reached_fill
        if waiting_for_fill and threading.get_ident() == waiter:
            reached_fill = True
            owned = lock
        with fill(owned, connection):
            yield

    def cold_methods(*args, **kwargs):
        nonlocal waiting_for_fill
        started = time.monotonic()
        child = request_budget.current()
        assert child is not None
        child.deadline = started + method_budget_seconds
        with store._term_frequency_cache_lock:
            store._catalogue_row_states.clear()
            store._admitted_statistics.clear()
        owner = threading.Timer(9, lock.release)
        owner.start()
        waiting_for_fill = True
        try:
            return search(*args, **kwargs)
        finally:
            waiting_for_fill = False
            elapsed.append(time.monotonic() - started)
            owner.cancel()
            owner.join()

    monkeypatch.setattr(lexstore, "_bounded_fill", held_fill)
    monkeypatch.setattr(working_set, "search_method_units", cold_methods)
    budget = request_budget.RequestBudget(seconds=120)
    token = request_budget.set_current(budget)
    try:
        packet = _activate(vault, turn=turn, max_chars=8000)
    finally:
        request_budget.reset_current(token)

    assert reached_fill
    assert elapsed[0] < method_budget_seconds + request_budget.DELIVERY_RESERVE_SECONDS
    assert "working_set.task_context_methods" in budget.truncated
    assert note in {item["source_ref"] for item in packet["task_context"]["candidates"]}


def test_a_public_method_edit_invalidates_an_unchanged_unit_across_clients(
    vault: Path, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    """An independently authored exclusion changes while the selected procedure stays identical."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    procedure = "Compare total coating time and cleanup effort at the same exposure requirement. Record the evidence and prefer the lower combined time."
    old = "Do not use this method for food-contact surfaces."
    new = "Do not use this method for food-contact surfaces or any outdoor panel exposed to rain."
    method = _page(vault, "display-finishing", "exomem_id: 8902409d-2ee7-408f-8c39-4283125dc578\n", body=f"## Procedure\n\n{procedure}\n\n## Applicability\n\nThis method applies to temporary display panels.\n\n## Exclusions\n\n{old}\n")
    from test_lexstore import _seed_live_scopes

    _seed_live_scopes(vault)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _approve(vault, method, "exomem://memory/8902409d-2ee7-408f-8c39-4283125dc578")
    turn = "What method should I use to compare finishes for a temporary display that will stand in rain?"
    first = _activate(vault, turn=turn, max_chars=8000, client="fixture-a")
    before = next(item for item in first["task_context"]["methods"]["items"] if item["source_ref"] == method)
    cold_methods = next(
        span for span in call_spans.pop_call_spans(token)
        if span["name"] == "recall.working_set.task_context_methods"
    )
    assert cold_methods["fields"]["unit_parents_interpreted"] > 0
    assert cold_methods["fields"]["stats_rebuilt"] == 1
    _activate(vault, turn=turn, max_chars=8000, client="fixture-warm")
    warm_methods = next(
        span for span in call_spans.pop_call_spans(token)
        if span["name"] == "recall.working_set.task_context_methods"
    )
    assert warm_methods["fields"]["unit_parents_interpreted"] == 0
    assert warm_methods["fields"]["stats_rebuilt"] == 0
    with principal.request_scope(principal.owner_principal(surface="library")):
        from evermatter.vault import content_hash

        operation = {"kind": "replace_string", "old_string": old, "new_string": new,
                     "expected_hash": content_hash((vault / method).read_text())}
        preview = commands.op_edit_memory(vault, path=method, why="Revise the method exclusion", operation={**operation, "validate_only": True})["semantic"]
        editor = next(item for item in commands.PRODUCT_COMMANDS if item.name == "edit_memory")
        invoke_command(editor, vault, path=method, why="Revise the method exclusion", operation={
            **operation, "transition_token": preview["transition_token"],
            "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
            "relation_review_reason": "The changed exclusion adds no authored relation.",
        })
    assert procedure in (vault / method).read_text()
    # Separate MCP calls have separate bounded span sets.
    call_spans.pop_call_spans(token)
    refreshed = _activate(vault, turn=turn, max_chars=8000, continuity=first["continuity"], client="fixture-a")
    changed_methods = next(
        span for span in call_spans.pop_call_spans(token)
        if span["name"] == "recall.working_set.task_context_methods"
    )
    assert changed_methods["fields"]["unit_parents_interpreted"] == 1
    assert changed_methods["fields"]["stats_rebuilt"] == 1
    fresh = _activate(vault, turn=turn, max_chars=8000, client="fixture-b")
    assert refreshed["task_context"]["methods"]["reset"] is True
    after = next(item for item in fresh["task_context"]["methods"]["items"] if item["source_ref"] == method)
    assert after["source_version"] != before["source_version"]
    assert after["ref"] == before["ref"]
    assert after["applicability"] == "read_required" and after["read_ref"] == method
    reader = next(item for item in commands.PRODUCT_COMMANDS if item.name == "read_memory")
    with principal.request_scope(principal.owner_principal(surface="library")):
        source = invoke_command(reader, vault, path=after["read_ref"])
    assert new in str(source)


def test_legacy_and_malformed_method_hints_preserve_map_continuity() -> None:
    """An optional hint cannot invalidate an independently valid older map token."""
    options = dict(identity="map", roles_hash="roles", conventions_hash="conventions", generation=0, refs=[], roles=[], map_generation="map")
    legacy = working_set_runtime.decode_continuity(working_set_runtime.encode_continuity(**options))
    malformed = working_set_runtime.decode_continuity(working_set_runtime.encode_continuity(**options, method_versions=[{"ref": "x"}]))
    assert legacy["map_generation"] == malformed["map_generation"] == "map"
    assert malformed.get("method_versions", []) == []


def test_method_continuation_overflow_resets_before_evicting_held_dependencies() -> None:
    """A token that cannot retain every dependency never silently certifies held methods."""
    from evermatter import context_task

    held = [{"ref": f"method-{index}", "source_ref": "a" * 300, "source_version": "v"} for index in range(32)]
    packet = {
        "task_context": context_task.empty(), "map": {"description": "Map.", "items": []},
        "budget": {"limit_chars": 500, "used_chars": 0},
    }
    token = context_task.continuity_token(packet, held=held, identity="map", roles_hash="r", conventions_hash="c", generation=0, refs=[], roles=[], map_generation="map")
    assert len(token) <= working_set_runtime.CONTINUITY_MAX_CHARS
    assert packet["task_context"]["methods"]["reset"] is True
    assert working_set_runtime.decode_continuity(token).get("method_versions", []) == []


def test_a_withheld_method_and_a_missing_method_reset_identically(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Revalidation must not reveal a method after its caller loses access."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    twin = _second_vault(tmp_path)
    hidden = _page(vault, "hidden-method", body="- [technique] Inspect optical alignment ^alignment\n")
    for root in (vault, twin):
        _page(root, "visible-reference", body="Seed germination reference.\n")
        _withhold(root, hidden, ceiling=0)
        _built(root).close()
        lexstore.ensure_fresh(root)
    token = working_set_runtime.encode_continuity(
        identity="old", roles_hash="r", conventions_hash="c", generation=0, refs=[], roles=[], map_generation="old",
        method_versions=[{"ref": hidden + "#alignment", "source_ref": hidden, "source_version": "old"}],
    )
    with_hidden = _activate(vault, _external(), turn="Seed germination", continuity=token, max_chars=8000)
    absent = _activate(twin, _external(), turn="Seed germination", continuity=token, max_chars=8000)
    assert _without_response_id(with_hidden) == _without_response_id(absent)
    assert with_hidden["task_context"]["methods"]["reset"] is True
    assert hidden not in str(with_hidden)


def test_a_forged_task_block_cannot_borrow_a_larger_packet_allowance(vault: Path) -> None:
    """Final egress restores actual compiler fields and binds them to the packet cap."""
    from evermatter import context_task, context_views

    with principal.request_scope(principal.owner_principal(surface="library")), principal.invocation_scope():
        caller = context_views.CallerView.current(vault)
        original = context_task.pin(vault, caller, context_task.empty(), limit=8000)
        forged = {**original, "candidates": [{"source_ref": "invented", "reason": "Invented fact"}]}
        assert context_task.guarded(vault, caller, forged, limit=8000) == original
        smaller = context_task.guarded(vault, caller, forged, limit=500)
    assert smaller["state"] == "unavailable" and smaller["candidates"] == []


def test_method_reset_advice_fits_the_smallest_crowded_packet(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Invalidating a held method must not push a full map past the minimum public cap."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _seed_structure(vault)
    _built(vault).close()
    token = working_set_runtime.encode_continuity(
        identity="old", roles_hash="r", conventions_hash="c", generation=0, refs=[], roles=[], map_generation="old",
        method_versions=[{"ref": "missing", "source_ref": "Knowledge Base/Notes/missing.md", "source_version": "old"}],
    )
    packet = _activate(vault, turn="", continuity=token, max_chars=500)
    assert packet["task_context"]["methods"]["reset"] is True
    assert packet["budget"]["used_chars"] <= 500


def test_method_projection_survives_older_role_overrides(vault: Path) -> None:
    """An overlay that predates projection retains the shipped method shape."""
    from evermatter import context_roles

    inherited = context_roles.load_roles(vault, proposal={"schema_version": 1, "roles": {"methods": {"add_categories": ["finding"]}}})
    assert inherited.roles["methods"].projection == "method"
    explicit = context_roles.load_roles(vault, proposal={"schema_version": 1, "roles": {"methods": {"projection": ""}}})
    assert explicit.roles["methods"].projection == ""


def test_a_competing_anchor_does_not_hide_a_note_or_episode(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An independent note and episode remain readable beside an unrelated resolved subject."""
    from evermatter import episode_memory

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "on")
    note = _page(vault, "gauge-service", body="Bring the handheld gauge and its old case to the depot service desk for a calibration quote. No repair is approved.\n")
    _page(vault, "Storage bins", folder="Knowledge Base/Products", body="Compare storage bins by internal dimensions.\n")
    with principal.request_scope(principal.owner_principal(surface="library")):
        episode = episode_memory.record(
            vault, _source_schema(vault), episode="ep-" + "ac" * 16, subject="Workshop follow-up",
            summary="The gauge quote remains unresolved. Bring the gauge and its old case on the next depot visit; do not treat a quote as a repair order.",
            open=["The gauge quote remains unresolved."],
        )
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    packet = _activate(vault, turn="I will stop at the depot tomorrow to look at storage bins. Is there anything else I should prepare?", max_chars=8000)
    refs = {item["source_ref"] for item in packet["task_context"]["candidates"]}
    assert note in refs
    assert episode["source"]["path"] in str(packet)
    assert packet["turn_slice"]["items"]


def test_collection_discovery_returns_the_manifest_without_querying_rows(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Activation routes through claims and metadata, leaving exact facts to bounded queries."""
    from evermatter import record_governance

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _seed_structure(vault)
    manifest = "Knowledge Base/Records/Depot Stock/_collection.md"
    _write(vault, "Knowledge Base/Records/Depot Stock/Items/raw-row.md", "Raw row content must not enter activation.\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)

    def forbid_rows(*args, **kwargs):
        raise AssertionError("activation must not enumerate a relevant collection")

    monkeypatch.setattr(record_governance, "query_collection", forbid_rows)
    packet = _activate(vault, turn="Where can I query depot stock observations?", max_chars=8000)
    assert manifest in str(packet)
    assert "raw-row" not in str(packet)



def test_current_methods_follow_admitted_unit_currency_before_reuse(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A live page must not offer replaced or expired methods, even with matching carried source bytes."""
    from evermatter import semantic_index

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    path = _page(vault, "alignment-methods", f"exomem_id: {PROCEDURE_ID}\n", body=(
        "## Procedure\n- id: before\n\nInspect optical alignment with the earlier target.\n"
        "## Procedure\n- id: current\n- relations: supersedes: [[#before]]\n\nInspect optical alignment with the current target.\n"
        "## Procedure\n- id: expired\n- until: 2020-01-01\n\nInspect optical alignment with the expired target.\n"
        "## Procedure\n- id: review\n- check_by: 2020-01-01\n\nInspect optical alignment and check the source first.\n"
    ))
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _approve_procedure(vault, path)
    first = _activate(vault, turn="Inspect optical alignment", max_chars=8000)
    methods = [item for item in first["task_context"]["methods"]["items"] if item["source_ref"] == path]
    assert {item["ref"].rpartition("#")[2] for item in methods} == {"current", "review"}
    assert all(item["read_ref"] == memory_refs.memory_ref(PROCEDURE_ID) for item in methods)
    assert all(item["applicability"] == "read_required" for item in methods)
    with principal.request_scope(principal.owner_principal(surface="library")):
        document = semantic_index.selected_parent_index_state(vault, path).document
    expired = next(unit.unit_ref for unit in document.units if unit.anchor == "expired")
    token = working_set_runtime.encode_continuity(
        identity="old", roles_hash="r", conventions_hash="c", generation=0, refs=[], roles=[], map_generation="old",
        method_versions=[{"ref": expired, "source_ref": path, "source_version": methods[0]["source_version"]}],
    )
    unrelated = _activate(vault, turn="", continuity=token, max_chars=8000)
    assert unrelated["task_context"]["methods"]["reset"] is True
    assert unrelated["task_context"]["methods"]["items"] == []


def test_withheld_unit_cannot_retire_an_admitted_method(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller must receive method currency computed after its unit release decisions."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    hidden = _page(vault, "private-reference", body="Restricted inspection reference.\n")
    path = _page(vault, "alignment-methods", f"exomem_id: {PROCEDURE_ID}\n", body=(
        "## Procedure\n- id: before\n\nInspect optical alignment with the earlier target.\n"
        "## Procedure\n- id: replacement\n- relations: supersedes: [[#before]]\n\n"
        f"Inspect optical alignment with [[{hidden}]].\n"
    ))
    _withhold(vault, hidden, ceiling=0)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _approve_procedure(vault, path)
    owner = _activate(vault, turn="Inspect optical alignment", max_chars=8000)
    guest = _activate(vault, _external(), turn="Inspect optical alignment", max_chars=8000)
    def identities(packet):
        return {item["ref"].rpartition("#")[2] for item in packet["task_context"]["methods"]["items"] if item["source_ref"] == path}
    assert identities(owner) == {"replacement"}
    assert identities(guest) == {"before"}
    assert hidden not in str(guest["task_context"])


def test_unavailable_method_currency_preserves_admitted_read_routes(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed method stage must leave discovered source routes usable with an honest partial state."""
    from evermatter import working_set_currency

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    path = _page(vault, "alignment-methods", body="- [technique] Inspect optical alignment with the reference target ^target\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    def unavailable(*args, **kwargs):
        raise working_set_currency.CurrencyUnavailable("fixture current-unit evidence unavailable")
    monkeypatch.setattr(working_set_currency, "annotate", unavailable)
    packet = _activate(vault, turn="Inspect optical alignment", max_chars=8000)
    task = packet["task_context"]
    assert packet["abstained"] is False and "map" in packet
    assert path in {item["read_ref"] for item in task["candidates"]}
    assert task["state"] == "partial" and task["methods"]["items"] == []
    assert {"role": "task_context", "reason": "lane_failed"} in task["missing"]


@pytest.mark.parametrize("caller", [_external(), principal.owner_principal(surface="library")], ids=["external", "owner"])
def test_released_corpus_discovery_is_unavailable_by_default(vault: Path, monkeypatch: pytest.MonkeyPatch, caller) -> None:
    """Without the raw fast path, a request gets an unavailable task context and an unchanged map by default."""
    monkeypatch.delenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", raising=False)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    path = _page(vault, "alignment-reference", body="- [technique] Inspect optical alignment against a reference target ^target\n")
    # A file release policy removes the raw fast path for every caller, the owner included.
    _withhold(vault, _page(vault, "restricted-target", body="Confidential reference material.\n"), ceiling=0)
    write_rule(vault, ceiling=0, audience=caller.audience_id)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    packet = _activate(vault, caller, turn="Inspect optical alignment", max_chars=8000)
    task = packet["task_context"]
    assert packet["abstained"] is False and packet["map"]["items"]
    assert task["state"] == "unavailable"
    assert task["candidates"] == [] and task["methods"]["items"] == []
    assert path not in str(task)

    # The service restarts to apply the setting; drop the packet cache that a restart would drop.
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    working_set_runtime.reset_caches_for_tests(packets_only=True)
    served = _activate(vault, caller, turn="Inspect optical alignment", max_chars=8000)
    assert path in {item["source_ref"] for item in served["task_context"]["candidates"]}


@pytest.mark.parametrize("caller", [_external(), principal.owner_principal(surface="library")], ids=["external", "owner"])
def test_withheld_units_cannot_create_restricted_task_routes(vault: Path, monkeypatch: pytest.MonkeyPatch, caller) -> None:
    """A mixed page stays discoverable for its visible unit without matching its withheld unit."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    hidden = _page(vault, "restricted-target", body="Confidential reference material.\n")
    visible = "- [technique] Inspect optical alignment against a reference target ^visible\n"
    withheld = f"- [technique] Evaluate germination using [[{hidden}]] ^hidden\n"
    path = _page(vault, "measurement-reference", body=visible + "\n" + withheld)
    _withhold(vault, hidden, ceiling=0)
    write_rule(vault, ceiling=0, audience=caller.audience_id)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    before = _activate(vault, caller, turn="Evaluate germination", max_chars=8000)
    allowed = _activate(vault, caller, turn="Inspect optical alignment", max_chars=8000)
    assert path in str(allowed["task_context"])
    (vault / path).write_text((vault / path).read_text().replace("\n" + withheld, ""))
    freshness.on_files_changed(vault, [vault / path])
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    after = _activate(vault, caller, turn="Evaluate germination", max_chars=8000)
    assert before["task_context"] == after["task_context"]


def test_restricted_task_admission_precedes_candidate_limits(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Withheld matches must not consume a raw top-k window ahead of a permitted source."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    hidden = _page(vault, "restricted-target", body="Confidential reference material.\n")
    for index in range(13):
        _page(vault, f"measurement-reference-{index}", body=(
            "- [technique] Inspect optical alignment ^visible\n\n"
            f"- [technique] Evaluate germination germination germination using [[{hidden}]] ^hidden\n"
        ))
    permitted = _page(vault, "public-observation", body="Evaluate germination in the current observation record.\n")
    _withhold(vault, hidden, ceiling=0)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    packet = _activate(vault, _external(), turn="Evaluate germination", max_chars=8000)
    refs = {item["source_ref"] for item in packet["task_context"]["candidates"]}
    assert permitted in refs
    assert not any("measurement-reference-" in ref for ref in refs)


@pytest.mark.parametrize("caller", [_external(), principal.owner_principal(surface="library")], ids=["external", "owner"])
def test_excerpt_only_sources_do_not_expose_task_hashes_or_metadata(vault: Path, monkeypatch: pytest.MonkeyPatch, caller) -> None:
    """An excerpt permission keeps canonical pull routes without exposing whole-source versions or metadata."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    import hashlib
    import json

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    path = _page(vault, "measurement-reference", "title: Restricted metadata label\n",
                 body="- [technique] Inspect optical alignment ^visible\n\n" + "Neutral observation. " * 60)
    _withhold(vault, path, ceiling=5)
    write_rule(vault, ceiling=5, audience=caller.audience_id)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    raw_hash = hashlib.sha256((vault / path).read_bytes()).hexdigest()
    reader = next(command for command in commands.PRODUCT_COMMANDS if command.name == "read_memory")
    with principal.request_scope(caller):
        canonical = invoke_command(reader, vault, path=path)
    assert canonical["release_level"] == 5 and canonical["body"]
    assert "content_hash" not in canonical and raw_hash not in json.dumps(canonical)
    packet = _activate(vault, caller, turn="Inspect optical alignment", max_chars=8000)
    assert packet["abstained"] is False and "map" in packet
    assert packet["task_context"]["state"] in ("partial", "unavailable")
    assert path not in {item["source_ref"] for item in packet["task_context"]["candidates"]}
    assert packet["task_context"]["methods"]["items"] == []
    assert raw_hash not in json.dumps(packet)
    assert "Restricted metadata label" not in json.dumps(packet["task_context"])


def test_restricted_method_version_covers_visible_exclusions_outside_the_unit(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A released-source version must retain operative prose outside the selected method unit."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    hidden = _page(vault, "restricted-target", body="Confidential reference material.\n")
    path = _page(vault, "alignment-method", f"exomem_id: {PROCEDURE_ID}\n", body="- [technique] Inspect optical alignment ^visible\n\nExclude handheld field checks.\n")
    _withhold(vault, hidden, ceiling=0)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _approve_procedure(vault, path)
    first = _activate(vault, _external(), turn="Inspect optical alignment", max_chars=8000)
    before = next(item for item in first["task_context"]["methods"]["items"] if item["source_ref"] == path)
    (vault / path).write_text((vault / path).read_text().replace("Exclude handheld field checks.", "Exclude workshop and handheld checks."))
    freshness.on_files_changed(vault, [vault / path])
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    # An edit makes the approval stale, which a restricted reader sees as unapproved, so the owner approves again.
    _approve_procedure(vault, path)
    unrelated = _activate(vault, _external(), turn="Evaluate seed germination", continuity=first["continuity"], max_chars=8000)
    fresh = _activate(vault, _external(), turn="Inspect optical alignment", max_chars=8000)
    after = next(item for item in fresh["task_context"]["methods"]["items"] if item["source_ref"] == path)
    assert unrelated["task_context"]["methods"]["reset"] is True
    assert before["ref"] == after["ref"] and before["source_version"] != after["source_version"]


def test_restricted_graph_omission_keeps_visible_recall_without_origin_leaks(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A withheld unit's graph edge cannot admit a source that the released text did not match."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    hidden = _page(vault, "restricted-target", body="Confidential reference material.\n")
    neighbour = _page(vault, "secondary-reference", body="A separate measurement note.\n")
    path = _page(vault, "alignment-method", body=(
        "- [technique] Inspect optical alignment ^visible\n\n"
        f"- [technique] Evaluate germination using [[{hidden}]] and [[{neighbour}]] ^hidden\n"
    ))
    _withhold(vault, hidden, ceiling=0)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    packet = _activate(vault, _external(), turn="Inspect optical alignment", max_chars=8000)
    task = packet["task_context"]
    assert path in str(task)
    assert neighbour not in {item["source_ref"] for item in task["candidates"]}
    # The links lane is the omitted one: a restricted lead names no link target, withheld or not.
    assert all("links" not in item for item in task["candidates"])
    assert task["state"] == "partial"
    assert {"role": "task_context", "reason": "lane_failed"} in task["missing"]


def test_incomplete_restricted_corpus_never_serves_a_prepared_prefix(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A preparation deadline must preserve the map without ranking a biased source prefix."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    import contextlib
    import time

    from evermatter import request_budget, runtime_resources

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    hidden = _page(vault, "restricted-target", body="Confidential reference material.\n")
    _page(vault, "a-matching-reference", body="Inspect optical alignment with the target.\n")
    _page(vault, "z-matching-reference", body="Inspect optical alignment with the alternate target.\n")
    _withhold(vault, hidden, ceiling=0)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    budget = request_budget.RequestBudget(seconds=60)
    original = runtime_resources.semantic_preparation
    prepared = []
    @contextlib.contextmanager
    def expires(root, path, **kwargs):
        with original(root, path, **kwargs) as source:
            prepared.append(path)
            if path.name == "z-matching-reference.md":
                # The activation runs on its own budget beneath this one; expire the one it reads.
                request_budget.current().deadline = time.monotonic()
            yield source
    monkeypatch.setattr(runtime_resources, "semantic_preparation", expires)
    token = request_budget.set_current(budget)
    try:
        packet = _activate(vault, _external(), turn="Inspect optical alignment", max_chars=8000)
    finally:
        request_budget.reset_current(token)
    assert {path.name for path in prepared} >= {"a-matching-reference.md", "z-matching-reference.md"}
    assert packet["abstained"] is False and "map" in packet
    # The deadline, not a fault, cut discovery short, and the block says so instead of reading unavailable.
    assert packet["task_context"]["state"] == "partial"
    assert {"role": "task_context", "reason": "budget"} in packet["task_context"]["missing"]
    assert packet["task_context"]["candidates"] == []
    assert packet["budget"]["used_chars"] <= packet["budget"]["limit_chars"]


def test_restricted_corpus_capacity_cannot_rank_a_prepared_prefix(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Aggregate capacity exhaustion must not turn the first prepared matching source into an answer."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    from evermatter import context_task, working_set

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    hidden = _page(vault, "restricted-target", body="Confidential reference material.\n")
    first = _page(vault, "a-budget-reference", body="Inspect optical alignment with the target.\n")
    last = _page(vault, "z-budget-reference", body="Calibration observation. " * 5000 + "\nInspect optical alignment.\n")
    _withhold(vault, hidden, ceiling=0)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    monkeypatch.setattr(working_set, "TASK_CORPUS_MAX_BYTES", 1024 * 1024)
    original = context_task.project_source
    prepared = []
    def record(root, path, caller, **kwargs):
        source = original(root, path, caller, **kwargs)
        if source is not None:
            prepared.append(path)
        return source
    monkeypatch.setattr(context_task, "project_source", record)
    packet = _activate(vault, _external(), turn="Inspect optical alignment", max_chars=8000)
    assert first in prepared and last in prepared
    assert packet["abstained"] is False and "map" in packet
    assert packet["task_context"]["state"] in ("partial", "unavailable")
    assert packet["task_context"]["candidates"] == []


def test_owner_keeps_task_discovery_on_an_enrolled_store_while_a_store_page_waits_for_its_own_decision(
    service, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """The owner keeps task discovery on an enrolled store, and a store outage withholds the store's own page."""
    from evermatter import context_task, context_views
    from evermatter.collection_store import runtime
    from evermatter.governance import egress

    root = service.root
    monkeypatch.delenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", raising=False)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    # The turn slice drops a candidate it already carries; with it off, the task context shows discovery itself.
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    ordinary = _page(root, "gauge-calibration", body="Bring the handheld gauge to the depot service desk for a calibration quote.\n")
    _built(root).close()
    lexstore.ensure_fresh(root)
    turn = "Where is the calibration quote for the handheld gauge from the depot service desk?"
    owner = principal.owner_principal(surface="library")

    def discovered() -> tuple[str, set[str]]:
        task = _activate(root, owner, turn=turn, max_chars=8000)["task_context"]
        return task["state"], {item["source_ref"] for item in task["candidates"]}

    def store_page_projected() -> bool:
        # A store page reaches the raw path through `project_source`, which held methods and the terminal guard call.
        with principal.request_scope(owner):
            return context_task.project_source(root, manifest_path(), context_views.CallerView.current(root)) is not None

    state, served = discovered()
    assert state == "ready" and ordinary in served
    assert store_page_projected()

    with monkeypatch.context() as outage:
        outage.setattr(runtime, "_server", lambda _root: None)
        egress.clear_decision_memo()
        working_set_runtime.reset_caches_for_tests(packets_only=True)
        state, served = discovered()
        assert state == "ready" and ordinary in served
        assert not store_page_projected()


def test_a_slow_method_search_leaves_time_to_serve_the_leads_already_found(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cold method search once ran to the request deadline, so no found lead was projected and task context was dropped."""
    import time

    from evermatter import request_budget

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    # The turn slice drops a lead it already carries; with it off, the task context shows discovery itself.
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    lead = _page(vault, "alignment-visit", body="Inspect the optical alignment before the workshop.\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    searched = []

    def runs_to_its_deadline(self, *args, **kwargs):
        searched.append(True)
        # Stands in for a cold catalogue query that only the request budget stops.
        while request_budget.current().remaining() > 0:
            time.sleep(0.05)
        return lexstore.CatalogQueryResult(None, lexstore.CatalogReadiness(lexstore.DEADLINE_STATUS, False, "sqlite"))

    monkeypatch.setattr(type(lexstore.get_store(vault)), "search_semantic_units_result", runs_to_its_deadline)
    budget = request_budget.RequestBudget(seconds=8.0)
    token = request_budget.set_current(budget)
    try:
        packet = _activate(vault, turn="Inspect the optical alignment before the workshop", max_chars=8000)
    finally:
        request_budget.reset_current(token)
    task = packet["task_context"]
    assert searched
    assert lead in {item["source_ref"] for item in task["candidates"]}
    assert task["state"] == "partial"
    assert {"role": "task_context", "reason": "budget"} in task["missing"]


def _clock_at(monkeypatch: pytest.MonkeyPatch, start: float = 1000.0) -> list[float]:
    """Replace the request budget's clock with one the test advances, so a starved host takes no real time."""
    from types import SimpleNamespace

    from evermatter import request_budget

    clock = [start]
    monkeypatch.setattr(request_budget, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    return clock


def _activate_within(vault: Path, seconds: float, **kwargs):
    """One activation under a request budget of `seconds`, with the budget it left for the caller to read."""
    from evermatter import request_budget

    budget = request_budget.RequestBudget(seconds=seconds)
    token = request_budget.set_current(budget)
    try:
        return _activate(vault, **kwargs), budget
    finally:
        request_budget.reset_current(token)


def test_a_deadline_during_projection_serves_the_leads_already_projected(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A starved host once ran past the deadline here or dropped every lead; the leads read before it must still be served."""
    from evermatter import context_task

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    successor = _page(vault, "Calibration report", f"exomem_id: {PROCEDURE_ID}\n")
    pages = {
        _page(
            vault,
            f"alignment-visit-{number}",
            f'superseded_by: "[[{successor}]]"\n',
            body="Inspect the optical alignment before the workshop.\n",
        )
        for number in range(3)
    }
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    turn = "Inspect the optical alignment before the workshop"
    unhurried, _ = _activate_within(vault, 50, turn=turn, max_chars=8000)
    assert pages <= {item["source_ref"] for item in unhurried["task_context"]["candidates"]}

    clock = _clock_at(monkeypatch)
    project = context_task.project_source
    projected: list[str] = []

    def starves_after_the_first_lead(root, source_ref, *args, **kwargs):
        if kwargs.get("expected_hash") is None:
            projected.append(source_ref)
            if len(projected) == 2:
                # The second source runs past the child deadline and must not discard the first.
                clock[0] += 49.5
        return project(root, source_ref, *args, **kwargs)

    monkeypatch.setattr(context_task, "project_source", starves_after_the_first_lead)
    packet, _ = _activate_within(vault, 50, turn=turn, max_chars=8000)
    task = packet["task_context"]
    assert len(projected) == 2
    assert [item["source_ref"] for item in task["candidates"]] == projected[:1]
    lead = task["candidates"][0]
    assert (lead["status"], lead["history"]) == ("superseded", True)
    assert lead["successor"] == {"ref": memory_refs.memory_ref(PROCEDURE_ID), "title": "Calibration report"}
    assert task["state"] == "partial"
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    assert not packet.get("abstained") and packet["map"]


@pytest.mark.parametrize("earlier_leads", [0, 1])
def test_a_candidate_store_wait_keeps_time_for_the_completion_guard(
    vault: Path, monkeypatch: pytest.MonkeyPatch, earlier_leads: int,
) -> None:
    """A slow store wait must spend neither the guard's time nor an earlier lead."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    turn = "Inspect the optical alignment before the workshop"
    for number in range(2):
        _page(vault, f"alignment-visit-{number}", body=f"{turn}.\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)

    clock = _clock_at(monkeypatch)
    monkeypatch.setattr(context_task, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    project = context_task.project_source
    projected: list[str] = []

    class HeldStoreLock:
        def acquire(self, *, timeout: float) -> bool:
            clock[0] += timeout
            return False

        def __enter__(self) -> None:
            clock[0] += 9.0

        def __exit__(self, *_exc: object) -> None:
            pass

    def project_with_store_wait(root, source_ref, caller, **kwargs):
        if kwargs.get("expected_hash") is not None:
            return project(root, source_ref, caller, **kwargs)
        if len(projected) == earlier_leads:
            with request_budget.store_read_lock(HeldStoreLock()):
                return project(root, source_ref, caller, **kwargs)
        source = project(root, source_ref, caller, **kwargs)
        projected.append(source_ref)
        clock[0] += 0.25
        return source

    monkeypatch.setattr(context_task, "project_source", project_with_store_wait)
    packet, budget = _activate_within(vault, 7, turn=turn, max_chars=8000)
    task = packet["task_context"]

    assert len(projected) == earlier_leads
    assert [item["source_ref"] for item in task["candidates"]] == projected
    assert task["state"] == "partial"
    assert {item["reason"] for item in task["missing"]} == {"budget"}
    assert budget.truncated == [context_task.PROJECTION_STAGE]
    hold = (
        request_budget.ACTIVATION_STAGE_RESERVE_SECONDS
        + (earlier_leads + 1) * request_budget.GUARD_LIGHT_RECHECK_SECONDS
    )
    assert budget.remaining() == pytest.approx(hold)
    assert recall_summary._LIMIT_OUT_OF_TIME in packet["limits"]
    assert not packet.get("abstained") and packet["map"]


def test_a_slow_link_lookup_never_costs_the_leads_their_projection(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a loaded host the link lookup once spent the time projection needed, so every lead found was dropped."""
    from evermatter import request_budget, working_set

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    target = _page(vault, "calibration-report", body="Notes on a different subject entirely.\n")
    leads = {
        _page(
            vault, f"alignment-visit-{number}",
            body=f"Inspect the optical alignment before the workshop.\n\nSee [[{target.removesuffix('.md')}]].\n",
        )
        for number in range(2)
    }
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    turn = "Inspect the optical alignment before the workshop"

    clock = _clock_at(monkeypatch)
    read_links = working_set.read_connections

    def leaves_less_than_a_stage(*args, **kwargs):
        links = read_links(*args, **kwargs)
        # The graph read ran on a starved host until less than one stage's reserve was left.
        clock[0] += request_budget.current().remaining() - request_budget.ACTIVATION_STAGE_RESERVE_SECONDS / 2
        return links

    monkeypatch.setattr(working_set, "read_connections", leaves_less_than_a_stage)
    packet, _ = _activate_within(vault, 50, turn=turn, max_chars=8000)
    served = {item["source_ref"]: item for item in packet["task_context"]["candidates"]}
    assert leads <= set(served)
    assert all(served[lead]["links"][0]["title"] == "calibration-report" for lead in leads)
    assert not packet.get("abstained") and packet["map"]


def test_a_deadline_during_the_catalogue_scan_stops_the_scan_and_keeps_the_map(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A starved host once ran this scan to its end however late; it stops, and a half-read catalogue gives no lead."""
    from evermatter import request_budget

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    # One check per entry, so the scan has a middle to stop in.
    monkeypatch.setattr(request_budget, "CHECKPOINT_EVERY", 1)
    for number in range(3):
        _page(
            vault,
            f"alignment-visit-{number}",
            body="Inspect the optical alignment before the workshop.\n",
        )
    catalogue = _built(vault)
    total = len(catalogue.task_entries())
    catalogue.close()
    assert total > 3
    lexstore.ensure_fresh(vault)
    turn = "Inspect the optical alignment before the workshop"
    unhurried, _ = _activate_within(vault, 50, turn=turn, max_chars=8000)
    assert unhurried["task_context"]["candidates"]

    clock = _clock_at(monkeypatch)
    entries = context_catalogue.ContextCatalogue.task_entries
    pulled: list[int] = []

    def starves_in_the_third_entry(self):
        for position, entry in enumerate(entries(self)):
            pulled.append(position)
            if position == 2:
                clock[0] += 60.0
            yield entry

    monkeypatch.setattr(
        context_catalogue.ContextCatalogue, "task_entries", starves_in_the_third_entry
    )
    packet, budget = _activate_within(vault, 50, turn=turn, max_chars=8000)
    task = packet["task_context"]
    assert len(pulled) == 3
    assert task["state"] == "partial" and task["candidates"] == []
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    assert "working_set.task_context_entries" in budget.truncated
    assert not packet.get("abstained") and packet["map"]


def test_a_deadline_during_the_text_query_stops_it_short_of_the_deadline_and_serves_the_route_lead(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A starved host once let this query run on past the deadline; it stops early enough to project the lead already routed."""
    import sqlite3

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _seed_structure(vault)
    manifest = "Knowledge Base/Records/Depot Stock/_collection.md"
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    turn = "Where can I query depot stock observations?"
    unhurried, _ = _activate_within(vault, 50, turn=turn, max_chars=8000)
    assert manifest in {item["source_ref"] for item in unhurried["task_context"]["candidates"]}

    clock = _clock_at(monkeypatch)
    store_type = type(lexstore.get_store(vault))
    query = store_type._bm25_query
    outcomes: list[str] = []

    def stalls_past_the_query_share(self, conn, *args, **kwargs):
        # Only the task text query keeps raw material and leaves navigation out; no other lane asks for that pair.
        if kwargs.get("exclude_navigation") and not kwargs.get("exclude_raw_material"):
            # 46 s of the 50 s request: past what the query may spend, with the projection reserve still unspent.
            clock[0] += 46.0
            try:
                conn.execute(
                    "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 500000) "
                    "SELECT count(*) FROM n"
                ).fetchone()
            except sqlite3.OperationalError:
                outcomes.append("interrupted")
                raise
            outcomes.append("finished")
        return query(self, conn, *args, **kwargs)

    monkeypatch.setattr(store_type, "_bm25_query", stalls_past_the_query_share)
    packet, budget = _activate_within(vault, 50, turn=turn, max_chars=8000)
    task = packet["task_context"]
    assert outcomes == ["interrupted"]
    assert manifest in {item["source_ref"] for item in task["candidates"]}
    assert task["state"] == "partial"
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    assert "working_set.task_context_text" in budget.truncated
    assert not packet.get("abstained") and packet["map"]


def test_a_deadline_spent_by_the_turn_slice_marks_task_context_partial_and_keeps_the_map(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the turn slice on, a starved slice compile once left task context "unavailable" with no reason given."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    for number in range(3):
        _page(
            vault,
            f"alignment-visit-{number}",
            body="Inspect the optical alignment before the workshop.\n",
        )
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    turn = "Inspect the optical alignment before the workshop"
    unhurried, _ = _activate_within(vault, 50, turn=turn, max_chars=8000)
    assert unhurried["task_context"]["candidates"]

    clock = _clock_at(monkeypatch)
    compile_slice = commands._compile_guarded_activation

    def starved_slice(*args, **kwargs):
        compiled = compile_slice(*args, **kwargs)
        clock[0] += 60.0  # the host was starved for the CPU while the turn slice compiled
        return compiled

    monkeypatch.setattr(commands, "_compile_guarded_activation", starved_slice)
    packet, _ = _activate_within(vault, 50, turn=turn, max_chars=8000)
    task = packet["task_context"]
    assert not packet.get("abstained") and packet["map"]
    assert task["state"] == "partial"
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    assert task["candidates"] == []


def test_the_final_guard_stops_at_the_call_deadline_and_says_so(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a starved host the guard once rechecked leads long after the call's deadline, so the packet reached
    no client; it now withholds the task context it cannot recheck in time and names the stage."""
    from evermatter import context_task

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    for number in range(3):
        _page(
            vault,
            f"alignment-visit-{number}",
            body="Inspect the optical alignment before the workshop.\n",
        )
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    turn = "Inspect the optical alignment before the workshop"
    unhurried, _ = _activate_within(vault, 50, turn=turn, max_chars=8000)
    assert unhurried["task_context"]["candidates"]

    clock = _clock_at(monkeypatch)
    guard = context_task.guarded

    def starved_before_the_guard(*args, **kwargs):
        clock[0] += 60.0  # the host was starved for the CPU between discovery and the final guard
        return guard(*args, **kwargs)

    monkeypatch.setattr(context_task, "guarded", starved_before_the_guard)
    packet, budget = _activate_within(vault, 50, turn=turn, max_chars=8000)
    task = packet["task_context"]
    assert not packet.get("abstained") and packet["map"]
    assert task["state"] == "partial" and task["candidates"] == []
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    assert context_task.GUARD_STAGE in budget.truncated


def test_a_slow_retrieval_carry_leaves_task_discovery_its_reserve(
    vault: Path, monkeypatch: pytest.MonkeyPatch, activation_log: Path
) -> None:
    """The turn slice once ran to the activation's deadline inside its carry, so task discovery found the budget
    gone and the call returned the map alone."""
    from test_working_set_carry import CARRY_TURN, _seed_carry_pages, seed_ordinary_notes

    from evermatter import request_budget, working_set

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_BUDGET_SECONDS", "15")
    _seed_carry_pages(vault)
    seed_ordinary_notes(vault)
    _seed_structure(vault)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _cold()
    clock = _clock_at(monkeypatch)
    rare_terms = working_set_runtime.rare_turn_terms

    def runs_to_the_slice_deadline(*args, **kwargs):
        result = rare_terms(*args, **kwargs)
        # The carry's query ran until the deadline it was given, and the stage after it overran that by 1.5 s.
        clock[0] += request_budget.current().remaining() + 1.5
        return result

    with monkeypatch.context() as slow:
        slow.setattr(working_set_runtime, "rare_turn_terms", runs_to_the_slice_deadline)
        packet, budget = _activate_within(vault, 50, turn=CARRY_TURN, max_chars=8000)
    _cold()
    unhurried, _ = _activate_within(vault, 50, turn=CARRY_TURN, max_chars=8000)

    leads = {item["source_ref"] for item in packet["task_context"]["candidates"]}
    unhurried_leads = {item["source_ref"] for item in unhurried["task_context"]["candidates"]}
    assert not packet.get("abstained") and packet["map"] == unhurried["map"]
    assert packet["turn_slice"]["state"] == "skipped"
    assert working_set.CARRY_STAGE in budget.truncated
    assert unhurried_leads and unhurried_leads <= leads
    limited, _ = _rows(activation_log)
    assert limited["outcome"] == "served" and limited["activation_result"]["budget_limited"] is True


def test_a_caller_without_task_discovery_keeps_the_slice_time_that_discovery_would_reserve(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller whose task discovery is unavailable once lost its slice to a reserve kept for that discovery."""
    from test_working_set_carry import (
        CARRY_PAGE,
        CARRY_TURN,
        _seed_carry_pages,
        seed_ordinary_notes,
    )

    from evermatter import context_task

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    # Without the raw fast path and with released-corpus discovery off, task context is unavailable at once.
    monkeypatch.setattr(context_task, "full_source_access", lambda *args, **kwargs: False)
    _seed_carry_pages(vault)
    seed_ordinary_notes(vault)
    _seed_structure(vault)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _cold()
    clock = _clock_at(monkeypatch)
    rare_terms = working_set_runtime.rare_turn_terms

    def ends_45_seconds_in(*args, **kwargs):
        result = rare_terms(*args, **kwargs)
        # 4 s before the 50 s request's own deadline less the stage reserve, inside the old 5 s task reserve.
        clock[0] = 1045.0
        return result

    monkeypatch.setattr(working_set_runtime, "rare_turn_terms", ends_45_seconds_in)
    packet, _ = _activate_within(vault, 50, turn=CARRY_TURN, max_chars=8000)
    assert packet["task_context"]["state"] == "unavailable"
    assert packet["turn_slice"]["state"] == "ready"
    assert CARRY_PAGE in [item["ref"] for item in packet["turn_slice"]["items"]]


def test_an_activation_stops_at_its_own_deadline_inside_a_longer_request_budget(
    vault: Path, monkeypatch: pytest.MonkeyPatch, activation_log: Path
) -> None:
    """A request that allows 50 s gave its activation all of them; it now gets the configured seconds and the row says so."""
    import sqlite3

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_BUDGET_SECONDS", "2")
    _seed_structure(vault)
    manifest = "Knowledge Base/Records/Depot Stock/_collection.md"
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    turn = "Where can I query depot stock observations?"
    clock = _clock_at(monkeypatch)
    unhurried, _ = _activate_within(vault, 50, turn=turn, max_chars=8000)
    assert manifest in {item["source_ref"] for item in unhurried["task_context"]["candidates"]}

    store_type = type(lexstore.get_store(vault))
    query = store_type._bm25_query
    outcomes: list[str] = []

    def stalls_past_the_activation_deadline(self, conn, *args, **kwargs):
        # Only the task text query keeps raw material and leaves navigation out; no other lane asks for that pair.
        if kwargs.get("exclude_navigation") and not kwargs.get("exclude_raw_material"):
            # 3 s: past the activation's 2 s, 47 s short of what the request allows.
            clock[0] += 3.0
            try:
                conn.execute(
                    "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 500000) "
                    "SELECT count(*) FROM n"
                ).fetchone()
            except sqlite3.OperationalError:
                outcomes.append("interrupted")
                raise
            outcomes.append("finished")
        return query(self, conn, *args, **kwargs)

    monkeypatch.setattr(store_type, "_bm25_query", stalls_past_the_activation_deadline)
    packet, budget = _activate_within(vault, 50, turn=turn, max_chars=8000)
    task = packet["task_context"]
    assert outcomes == ["interrupted"]
    assert packet.get("abstained") is False and packet["map"]
    assert task["state"] == "partial"
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    assert packet["request_budget"]["seconds"] == 2.0
    assert budget.remaining() > 40.0
    assert "working_set.task_context_text" in budget.truncated
    served, limited = _rows(activation_log)
    assert served["activation_result"]["budget_limited"] is False
    assert limited["outcome"] == "served"
    assert limited["activation_result"] == {"abstained": False, "reason": None, "budget_limited": True}
    assert limited["budget"]["seconds"] == 2.0
    assert "working_set.task_context_text" in limited["budget"]["truncated"]


def test_the_short_activation_door_still_runs_the_method_search(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hook's doors bind a 6 s budget; a reserve sized for the 50 s MCP budget would skip methods on every turn."""
    from evermatter import request_budget

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _page(vault, "alignment-visit", body="Inspect the optical alignment before the workshop.\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    store_type = type(lexstore.get_store(vault))
    real = store_type.search_semantic_units_result
    searched = []

    def recorded(self, *args, **kwargs):
        searched.append(True)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(store_type, "search_semantic_units_result", recorded)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=request_budget.ACTIVATION_DOOR_BUDGET_SECONDS))
    try:
        packet = _activate(vault, turn="Inspect the optical alignment before the workshop", max_chars=8000)
    finally:
        request_budget.reset_current(token)
    assert searched
    assert {"role": "task_context", "reason": "budget"} not in packet["task_context"]["missing"]


# A collection manifest that declares a capture method serves that page when a turn routes to the collection.
DEPOT_MANIFEST = "Knowledge Base/Records/Depot Stock/_collection.md"
DEPOT_TURN = "Where can I query depot stock observations?"
STOCKTAKE_METHOD = "Knowledge Base/Notes/Insights/stocktake-recording-method.md"
STOCKTAKE_PAGE = (
    "---\ntype: insight\nstatus: active\n---\n\n# Stocktake recording method\n\n"
    "Count each shelf before the shipment arrives, then note the shelf number first.\n"
)


def _declare_capture_method(vault: Path, reference: str) -> None:
    """Seed the structure, then have the Depot Stock manifest declare `reference` as its capture method."""
    _seed_structure(vault)
    manifest = vault / DEPOT_MANIFEST
    text = manifest.read_text()
    declared = text.replace("claims:\n", f'capture:\n  method: "{reference}"\nclaims:\n', 1)
    assert declared != text
    manifest.write_text(declared)


def _methods_of(packet: dict, source_ref: str) -> list[dict]:
    return [item for item in packet["task_context"]["methods"]["items"] if item["source_ref"] == source_ref]


def _routed_to_depot_stock(packet: dict) -> bool:
    """Whether the turn slice carries the collection lead that the turn routed to."""
    return DEPOT_MANIFEST in {item["path"] for item in packet["turn_slice"]["items"]}


def _resident_resolver(vault: Path) -> None:
    """Hold the broad resolver as the long-lived server does, so a title reference can resolve on a turn."""
    find.evict_resolver_caches(vault)
    find.shared_resolver(vault)


def _resolver_builds(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """A record of every full vault build of the broad resolver from now on."""
    builds: list[bool] = []
    build = WikilinkResolver._build

    def counted(self, *args, **kwargs):
        builds.append(True)
        return build(self, *args, **kwargs)

    monkeypatch.setattr(WikilinkResolver, "_build", counted)
    return builds


def test_a_routed_collection_serves_its_declared_plain_page_as_a_read_required_method(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's method page reaches the turn that routes to the collection, though the turn never names it."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _declare_capture_method(vault, f'[[{STOCKTAKE_METHOD.removesuffix(".md")}]]')
    _write(vault, STOCKTAKE_METHOD, STOCKTAKE_PAGE)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _resident_resolver(vault)
    packet = _activate(vault, turn=DEPOT_TURN, max_chars=8000)
    assert _routed_to_depot_stock(packet)
    (method,) = _methods_of(packet, STOCKTAKE_METHOD)
    assert method["applicability"] == "read_required"
    assert method["read_ref"] == STOCKTAKE_METHOD
    assert method["source_version"]
    held = working_set_runtime.decode_continuity(packet["continuity"])["method_versions"]
    assert [item["source_ref"] for item in held] == [STOCKTAKE_METHOD]


def test_a_routed_collection_serves_a_declared_skill_page_as_a_skill(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    skill = "Knowledge Base/Skills/stocktake/SKILL.md"
    _declare_capture_method(vault, f"[[{skill}]]")
    _write(
        vault, skill,
        "---\nname: stocktake\ndescription: Count each shelf in a fixed order before logging a stock line.\n---\n\n# Stocktake\n\n"
        + "Count each shelf in a fixed order.\n",
    )
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    packet = _activate(vault, turn=DEPOT_TURN, max_chars=8000)
    (method,) = _methods_of(packet, skill)
    assert method["kind"] == "skill"
    assert method["name"] == "stocktake"
    assert method["description"] == "Count each shelf in a fixed order before logging a stock line."


def test_a_revised_capture_method_page_resets_the_methods_a_client_holds(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Revising the method delivers the new one at the next activation, and an untouched method keeps the held set."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _declare_capture_method(vault, "[[Stocktake recording method]]")
    _write(vault, STOCKTAKE_METHOD, STOCKTAKE_PAGE)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _resident_resolver(vault)
    first = _activate(vault, turn=DEPOT_TURN, max_chars=8000, client="fixture-a")
    (before,) = _methods_of(first, STOCKTAKE_METHOD)
    unchanged = _activate(vault, turn=DEPOT_TURN, max_chars=8000, continuity=first["continuity"], client="fixture-a")
    assert unchanged["task_context"]["methods"]["reset"] is False

    page = vault / STOCKTAKE_METHOD
    page.write_text(page.read_text().replace("shelf number first", "aisle letter first"))
    freshness.on_files_changed(vault, [page])
    _resident_resolver(vault)
    refreshed = _activate(vault, turn=DEPOT_TURN, max_chars=8000, continuity=first["continuity"], client="fixture-a")
    assert refreshed["task_context"]["methods"]["reset"] is True
    (after,) = _methods_of(refreshed, STOCKTAKE_METHOD)
    assert after["source_version"] != before["source_version"]
    assert after["ref"] == before["ref"]


@pytest.mark.parametrize("reference", ["[[Stocktake recording method]]", f"[[{STOCKTAKE_METHOD}]]"], ids=["title", "path"])
def test_a_withheld_capture_method_page_is_served_to_no_one_who_may_not_read_it(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reference: str
) -> None:
    """A withheld method page and a declaration that names no page leave the caller the same packet.

    A title resolves only to a page the caller may see; a path names the page whether or not it may be read,
    so the path form reaches the page's own release decision.
    """
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    twin = _second_vault(tmp_path)
    for root in (vault, twin):
        _declare_capture_method(root, reference)
    _write(vault, STOCKTAKE_METHOD, STOCKTAKE_PAGE)  # the twin declares the same page and has none
    _withhold(vault, STOCKTAKE_METHOD, ceiling=0)
    for root in (vault, twin):
        _built(root).close()
        lexstore.ensure_fresh(root)
        _resident_resolver(root)
    # The control: the owner, whom the rule does not bind, is served the page this vault holds.
    assert _methods_of(_activate(vault, turn=DEPOT_TURN, max_chars=8000), STOCKTAKE_METHOD)
    withheld = _activate(vault, _external(), turn=DEPOT_TURN, max_chars=8000)
    missing = _activate(twin, _external(), turn=DEPOT_TURN, max_chars=8000)
    assert _routed_to_depot_stock(withheld)
    assert _without_response_id(withheld) == _without_response_id(missing)
    assert "stocktake" not in str(withheld).lower()


def test_a_cold_resolver_reports_the_method_it_could_not_resolve_as_a_partial_result(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn that borrows a cold resolver says so, as it says any other lane it could not run."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _declare_capture_method(vault, "[[Stocktake recording method]]")
    _write(vault, STOCKTAKE_METHOD, STOCKTAKE_PAGE)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    find.evict_resolver_caches(vault)

    cold = _activate(vault, turn=DEPOT_TURN, max_chars=8000)

    assert cold["task_context"]["state"] == "partial"
    assert cold["task_context"]["missing"] == [{"role": "task_context", "reason": "lane_failed"}]
    _resident_resolver(vault)
    resident = _activate(vault, turn=DEPOT_TURN, max_chars=8000, client="fixture-b")
    assert resident["task_context"]["state"] == "ready"
    assert resident["task_context"]["missing"] == []


@pytest.mark.parametrize("form", ["title", "page-id"])
def test_a_declared_method_builds_no_resolver_on_a_cold_turn_and_is_served_once_it_is_resident(
    vault: Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """The broad resolver is a vault-sized build: a turn borrows it, and a cold cache costs that turn the method.

    A short page id reaches the resolver on its own step (a page that holds no id is found by its path hash),
    so it is a second route to the same build.
    """
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _write(vault, STOCKTAKE_METHOD, STOCKTAKE_PAGE)
    reference = "Stocktake recording method" if form == "title" else page_names.read_identity(vault, STOCKTAKE_METHOD).id
    _declare_capture_method(vault, f"[[{reference}]]")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    find.evict_resolver_caches(vault)
    builds = _resolver_builds(monkeypatch)

    cold = _activate(vault, turn=DEPOT_TURN, max_chars=8000)

    assert _routed_to_depot_stock(cold)
    assert builds == []
    assert _methods_of(cold, STOCKTAKE_METHOD) == []
    _resident_resolver(vault)
    builds.clear()
    resident = _activate(vault, turn=DEPOT_TURN, max_chars=8000, client="fixture-b")
    assert builds == []
    assert _methods_of(resident, STOCKTAKE_METHOD)


def test_a_path_declared_method_is_served_on_a_cold_resolver_without_building_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path names its page without any resolver, so a cold cache costs it nothing."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _declare_capture_method(vault, f"[[{STOCKTAKE_METHOD}]]")
    _write(vault, STOCKTAKE_METHOD, STOCKTAKE_PAGE)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    find.evict_resolver_caches(vault)
    builds = _resolver_builds(monkeypatch)

    packet = _activate(vault, turn=DEPOT_TURN, max_chars=8000)

    assert builds == []
    assert _methods_of(packet, STOCKTAKE_METHOD)


def test_a_transient_failure_on_the_declared_method_costs_the_method_and_never_the_turn(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The method is advisory: a source that changes while it is projected must not make the whole task context unavailable."""
    from evermatter import context_task

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _declare_capture_method(vault, "[[Stocktake recording method]]")
    _write(vault, STOCKTAKE_METHOD, STOCKTAKE_PAGE)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _resident_resolver(vault)
    project = context_task.project_source

    def changing(root, source_ref, *args, **kwargs):
        if source_ref == STOCKTAKE_METHOD:
            raise ValueError("semantic input changed during preparation")
        return project(root, source_ref, *args, **kwargs)

    monkeypatch.setattr(context_task, "project_source", changing)

    packet = _activate(vault, turn=DEPOT_TURN, max_chars=8000)

    assert packet["task_context"]["state"] != "unavailable"
    assert _routed_to_depot_stock(packet)
    assert _methods_of(packet, STOCKTAKE_METHOD) == []


def test_a_declared_method_page_that_the_turn_also_leads_to_is_served_once(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _declare_capture_method(vault, "[[Stocktake recording method]]")
    _write(
        vault, STOCKTAKE_METHOD,
        "---\ntype: insight\nstatus: active\n---\n\n# Stocktake recording method\n\n"
        "- [technique] Count each shelf before logging depot stock observations ^count\n",
    )
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _resident_resolver(vault)
    packet = _activate(vault, turn=DEPOT_TURN, max_chars=8000)
    assert STOCKTAKE_METHOD in {item["source_ref"] for item in packet["task_context"]["candidates"]}
    (method,) = _methods_of(packet, STOCKTAKE_METHOD)
    assert method["ref"].endswith("#count")


def test_a_manifest_read_the_deadline_cut_stops_discovery_as_a_budget_stop(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A routing read the request budget cut is a deadline, not a discovery failure: the block keeps the
    methods it revalidated and names the budget, as it does for a deadline anywhere else in discovery."""
    import inspect

    from evermatter import working_set_index

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _declare_capture_method(vault, "[[Stocktake recording method]]")
    _write(vault, STOCKTAKE_METHOD, STOCKTAKE_PAGE)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _resident_resolver(vault)
    first = _activate(vault, turn=DEPOT_TURN, max_chars=8000)
    assert _methods_of(first, STOCKTAKE_METHOD)

    records_manifests = working_set_index.records_manifests

    def cut_at_the_task_routing_read(*args, **kwargs):
        # `task_candidates` reaches the manifests through `working_set._routing_targets_or_none` alone.
        caller = inspect.currentframe().f_back
        routed_by = caller.f_back if caller is not None else None
        if (
            caller is not None and caller.f_code.co_name == "_routing_targets_or_none"
            and routed_by is not None and routed_by.f_code.co_name == "task_candidates"
        ):
            raise working_set_index.ManifestReadBudgetExhausted
        return records_manifests(*args, **kwargs)

    monkeypatch.setattr(working_set_index, "records_manifests", cut_at_the_task_routing_read)
    packet, _budget = _activate_within(
        vault, 50, turn=DEPOT_TURN, continuity=first["continuity"], max_chars=8000
    )

    task = packet["task_context"]
    assert not packet.get("abstained") and packet["map"]
    assert task["state"] == "partial"
    assert task["candidates"] == []
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    assert task["methods"]["reset"] is False
    assert "advice" not in task["methods"]


def test_a_manifest_cut_in_method_fit_carriers_keeps_the_skills_and_names_budget(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A deadline in the collection half of carrier discovery is not a failed judgment: the skill
    carriers already held still reach the judgment, the block names `budget`, and nothing warns."""
    caplog.set_level(logging.INFO)
    skill_path = "Knowledge Base/Skills/kiln-firing/SKILL.md"
    entry = SimpleNamespace(path=skill_path, skill="kiln-firing", lifecycle_class="live", skill_mode=None)
    catalogue = SimpleNamespace(
        pending=lambda: (),
        skill_ids=lambda: ["skill"],
        entries_by_id=lambda _ids: (entry,),
    )
    monkeypatch.setattr(context_fit, "configured", lambda *args, **kwargs: object())
    monkeypatch.setattr(context_task, "_skill_description", lambda _source: "Fire the kiln safely.")
    offered = []

    def select_methods(_root, *, carriers, **_kwargs):
        offered.extend(carriers)
        return [], {"state": "ready"}

    def cut(*args, **kwargs):
        raise working_set_index.ManifestReadBudgetExhausted("working_set.collection_manifests")

    monkeypatch.setattr(context_fit, "select_methods", select_methods)
    monkeypatch.setattr(working_set_index, "records_manifests", cut)
    block = {"missing": []}

    methods, state = context_task._selected_methods(
        vault,
        caller=SimpleNamespace(restricted=False),
        catalogue=catalogue,
        turn="How do I fire the kiln?",
        conversation=SimpleNamespace(),
        sources={},
        contract_chars=1000,
        index_token=(0, 1, 0),
        block=block,
    )

    assert methods == [] and state == {"state": "ready"}
    assert [carrier["path"] for carrier in offered] == [skill_path]
    assert block["missing"] == [{"role": "task_context", "reason": "budget"}]
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_a_full_access_projection_versions_the_exact_page_snapshot(vault: Path) -> None:
    """The cheap recheck compares the same snapshot hash that compile recorded for a full-access source."""
    import hashlib

    from evermatter import context_task, context_views
    from evermatter.governance import principal

    rel = _page(vault, "alignment-visit", body="Inspect the optical alignment before the workshop.\n")
    owner = principal.owner_principal(surface="library")
    with principal.request_scope(owner):
        caller = context_views.CallerView.current(vault, principal=owner)
        source = context_task.project_source(vault, rel, caller)

    digest = hashlib.sha256((vault / rel).read_bytes()).hexdigest()
    assert source is not None
    assert source.raw_hash == source.version == digest


def test_guard_reserve_counts_full_and_light_rechecks_and_clamps(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Method-backed and restricted sources cost a projection again; candidate-only ones cost the light recheck."""
    from types import SimpleNamespace

    from evermatter import context_task, request_budget
    from evermatter.governance import principal

    caller = SimpleNamespace(binding="caller", purpose=None)
    block = {
        "candidates": [{"source_ref": "a"}, {"source_ref": "b"}, {"source_ref": "c"}],
        "methods": {"items": [{"source_ref": "a"}]},
    }
    assert context_task.guard_reserve(vault, caller, {"candidates": [], "methods": {"items": []}}) == 0.0

    budget = request_budget.RequestBudget(seconds=10.0)
    token = request_budget.set_current(budget)
    try:
        with principal.invocation_scope():
            served = principal.invocation_served()
            assert served is not None
            served[("task_context_projection_cost", str(vault), caller.binding)] = 0.6
            monkeypatch.setattr(context_task, "full_source_access", lambda *args, **kwargs: True)
            assert context_task.guard_reserve(vault, caller, block) == pytest.approx(1.8)
            monkeypatch.setattr(context_task, "full_source_access", lambda *args, **kwargs: False)
            assert context_task.guard_reserve(vault, caller, block) == pytest.approx(2.5)
            served[("task_context_projection_cost", str(vault), caller.binding)] = 10.0
            assert context_task.guard_reserve(vault, caller, block) == pytest.approx(2.5)
    finally:
        request_budget.reset_current(token)


def test_projection_stops_when_the_next_lead_plus_the_guard_reserve_no_longer_fits(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The projection loop keeps the leads it already read instead of starting one the guard could not recheck."""
    from evermatter import context_task

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    pages = {
        _page(
            vault,
            f"alignment-visit-{number}",
            body="Inspect the optical alignment before the workshop.\n",
        )
        for number in range(3)
    }
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    turn = "Inspect the optical alignment before the workshop"
    unhurried, _ = _activate_within(vault, 50, turn=turn, max_chars=8000)
    assert pages <= {item["source_ref"] for item in unhurried["task_context"]["candidates"]}

    clock = _clock_at(monkeypatch)
    from types import SimpleNamespace

    monkeypatch.setattr(context_task, "time", SimpleNamespace(monotonic=lambda: clock[0]), raising=False)
    project = context_task.project_source

    def two_second_projection(root, source_ref, caller, **kwargs):
        source = project(root, source_ref, caller, **kwargs)
        if kwargs.get("expected_hash") is None:
            clock[0] += 2.0
        return source

    monkeypatch.setattr(context_task, "project_source", two_second_projection)
    packet, budget = _activate_within(vault, 7, turn=turn, max_chars=8000)
    task = packet["task_context"]

    assert len(task["candidates"]) == 2
    assert task["state"] == "partial"
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    # The reserve stop is this call's only cut, and it is a time cut, not a size cut: the reply must say time ran
    # out rather than tell the agent to ask again with a larger max_chars.
    assert budget.truncated == [context_task.PROJECTION_STAGE] and budget.skipped == []
    assert recall_summary._LIMIT_OUT_OF_TIME in packet["limits"]
    assert recall_summary._LIMIT_DID_NOT_FIT not in packet["limits"]


@pytest.mark.parametrize("method_backed, expected", [(False, 2), (True, 1)], ids=["light", "method_backed"])
def test_the_projection_loop_charges_the_measured_cost_of_method_backed_leads(
    vault: Path, monkeypatch: pytest.MonkeyPatch, method_backed: bool, expected: int
) -> None:
    """A method-backed lead is rechecked by the full projection, so its measured cost is part of the reserve."""
    from types import SimpleNamespace

    from evermatter import context_task, context_views

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    body = (
        "- [technique] Inspect the optical alignment before the workshop ^alignment\n"
        if method_backed else "Inspect the optical alignment before the workshop.\n"
    )
    pages = [_page(vault, f"alignment-method-{number}", body=body) for number in range(2)]
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    owner = principal.owner_principal(surface="library")
    with principal.request_scope(owner):
        caller = context_views.CallerView.current(vault, principal=owner)
        assert bool(context_task.project_source(vault, pages[0], caller).methods) is method_backed

    leads = [{"ref": path, "source_ref": path, "origins": ["turn"]} for path in pages]
    clock = _clock_at(monkeypatch)

    def discovered_after_discovery_spent_time(*args, **kwargs):
        clock[0] += 7.5
        return copy.deepcopy(leads), [], {}

    monkeypatch.setattr(working_set, "task_candidates", discovered_after_discovery_spent_time)
    monkeypatch.setattr(context_task, "time", SimpleNamespace(monotonic=lambda: clock[0]), raising=False)
    project = context_task.project_source

    def measured_projection(root, source_ref, caller, **kwargs):
        source = project(root, source_ref, caller, **kwargs)
        if kwargs.get("expected_hash") is None:
            # The next light projection fits its measured cost, even with less than a stage left after its hold.
            clock[0] += 0.6
        return source

    monkeypatch.setattr(context_task, "project_source", measured_projection)
    packet, _ = _activate_within(vault, 10, turn="Inspect the optical alignment", max_chars=8000)
    task = packet["task_context"]

    assert len(task["candidates"]) == expected
    if method_backed:
        assert task["state"] == "partial"
        assert {"role": "task_context", "reason": "budget"} in task["missing"]


def _compile_one_cached_lead(monkeypatch: pytest.MonkeyPatch, vault: Path, clock: list[float], declared_method: bool):
    """Compile one already-projected lead with every later lane stubbed, returning the block and captured details."""
    from types import SimpleNamespace

    from evermatter import context_fit, context_task

    path = "alignment-visit-0.md"
    source = context_task.SourceProjection(
        {"path": path, "frontmatter": {}, "body": "Inspect the optical alignment.\n"},
        "raw", "version", None, "Alignment", None,
    )

    def projected_by_revalidate(root, held, caller, sources):
        clock[0] += 0.4
        sources[path] = source
        return False, False

    def one_lead(*args, **kwargs):
        return [{"ref": path, "source_ref": path, "origins": ["turn"]}], [], {}

    def declare_methods(root, caller, leads, sources, methods_by_source):
        if declared_method:
            methods_by_source["declared-method.md"] = [{"source_ref": "declared-method.md", "ref": "method"}]
        return {}, False, False

    remembered = {}
    remember = context_task._remember_sources

    def capture_memory(*args, **kwargs):
        remembered.update(kwargs)
        return remember(*args, **kwargs)

    monkeypatch.setattr(context_task, "_revalidate", projected_by_revalidate)
    monkeypatch.setattr(context_task, "full_source_access", lambda *args, **kwargs: True)
    monkeypatch.setattr(working_set, "task_candidates", one_lead)
    monkeypatch.setattr(context_task, "_selected_methods", lambda *args, **kwargs: ([], []))
    monkeypatch.setattr(context_task, "_declared_methods", declare_methods)
    monkeypatch.setattr(
        context_fit, "interpret",
        lambda root, caller, candidates, turn, conversation, sources: (candidates, {}),
    )
    monkeypatch.setattr(context_task, "approvals", lambda *args, **kwargs: ({}, True))
    monkeypatch.setattr(working_set, "attach_task_links", lambda *args, **kwargs: [])
    monkeypatch.setattr(context_task, "_remember_sources", capture_memory)
    monkeypatch.setattr(context_task, "time", SimpleNamespace(monotonic=lambda: clock[0]), raising=False)

    caller = SimpleNamespace(binding="caller", purpose=None, restricted=False)
    conversation = SimpleNamespace(focus="")
    block = context_task.compile_context(
        vault, caller=caller, catalogue=None, turn="Inspect the optical alignment", conversation=conversation,
        snapshot=None, held=[], max_chars=8000,
    )
    return block, remembered


def test_the_revalidated_projection_cost_is_recorded_when_the_loop_hits_the_cache(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lead already projected while held methods were rechecked still contributes the measured cost."""
    block, remembered = _compile_one_cached_lead(monkeypatch, vault, _clock_at(monkeypatch), declared_method=False)

    assert [item["source_ref"] for item in block["candidates"]] == ["alignment-visit-0.md"]
    assert remembered["projection_cost"] == pytest.approx(0.4)


def test_a_declared_method_raises_the_completion_reserve_by_its_own_cost(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A method page discovered after the first hold still has its full guard recheck held back."""
    from contextlib import contextmanager

    from evermatter import context_task

    reserves: list[float] = []
    leaving = request_budget.leaving

    @contextmanager
    def capture_leaving(reserve):
        reserves.append(reserve)
        with leaving(reserve):
            yield

    monkeypatch.setattr(context_task.request_budget, "leaving", capture_leaving)
    clock = _clock_at(monkeypatch)
    budget = request_budget.RequestBudget(seconds=10, entry=clock[0])
    token = request_budget.set_current(budget)
    try:
        block, _remembered = _compile_one_cached_lead(monkeypatch, vault, clock, declared_method=True)
    finally:
        request_budget.reset_current(token)

    assert [item["source_ref"] for item in block["candidates"]] == ["alignment-visit-0.md"]
    assert reserves[:2] == [pytest.approx(1.1), pytest.approx(0.4)]
