"""The `recurring_outcomes` family: rows recording the same failure again.

A Records manifest declares one `recurrence` binding; rows that link the same
qualifying page form a group, and a group with at least `threshold` open rows
is a finding. The vocabulary is batch incidents: a `related_notes` link to a
`failure` diagnosis, an `occurred_on` date and a `status` enum. Nothing here
knows what an incident is — the binding is authored, not domain-specific.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from evermatter import audit as audit_module
from evermatter import due_state as due_state_module
from evermatter import memory_refs
from evermatter import review_state as review_state_module
from evermatter import structured_collections as collections

FAMILY = "recurring_outcomes"

INCIDENTS_ID = "7c1d2e34-9a4f-4b55-8c61-2d3e4f5a6b7c"
INCIDENTS_PATH = "Knowledge Base/Records/Incidents/_collection.md"

DIAGNOSIS_A = "Knowledge Base/Notes/diagnosis-a.md"
DIAGNOSIS_B = "Knowledge Base/Notes/diagnosis-b.md"
DIAGNOSIS_C = "Knowledge Base/Notes/diagnosis-c.md"


def incident_manifest(
    *,
    settle: str = "row",
    settled: str = "[resolved]",
    threshold: int | None = 3,
    group_field: str = "related_notes",
    outcome: str = "status",
    occurred: str = "occurred_on",
    project: str | None = None,
    profile: str = "records",
    bound: bool = True,
) -> str:
    """The incident collection manifest; `threshold=None` omits the key."""
    threshold_line = f"  threshold: {threshold}\n" if threshold is not None else ""
    claims = ""
    if project is not None:
        claims = f"""claims:
  match:
    project: [{project}]
"""
    recurrence = (
        f"""recurrence:
  group:
    field: {group_field}
    target: {{type: [failure]}}
  occurred: {occurred}
  outcome: {outcome}
  settled: {settled}
  settle: {settle}
{threshold_line}"""
        if bound
        else ""
    )
    return f"""---
type: collection
exomem_id: {INCIDENTS_ID}
title: Incidents
semantic_profile: {profile}
collection_version: 1
schema_version: 1
lifecycle: active
{claims}storage:
  strategy: markdown-items
  source: Incidents
  format_version: 1
item_schema:
  natural_key: [occurred_on, summary]
  fields:
    occurred_on:
      type: date
      required: true
    summary:
      type: string
      required: true
    status:
      type: enum
      enum: [open, failed, resolved, succeeded]
    related_notes:
      type: array
      items:
        type: link
{recurrence}---

Observed incidents.
"""


def _note_id(name: str) -> str:
    """A stable uuid-shaped identity derived from the page name."""
    return f"{hashlib.md5(name.encode()).hexdigest()[:8]}-{hashlib.md5(name.encode()).hexdigest()[8:12]}-4{hashlib.md5(name.encode()).hexdigest()[13:16]}-8{hashlib.md5(name.encode()).hexdigest()[17:20]}-{hashlib.md5(name.encode()).hexdigest()[20:32]}"


def _note_ref(name: str) -> str:
    """The ref a row link to the page resolves to: a new reference, in the emitted spelling."""
    return memory_refs.memory_ref(_note_id(name))


def _note(vault_root: Path, name: str, *, page_type: str = "failure", extra: str = "") -> str:
    """A diagnosis page with an identity; returns its vault-relative path."""
    path = Path("Knowledge Base") / "Notes" / f"{name}.md"
    target = vault_root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "---\n"
        f"type: {page_type}\n"
        f"title: {name}\n"
        f"exomem_id: {_note_id(name)}\n"
        f"{extra}"
        "---\n\n"
        f"# {name}\n",
        encoding="utf-8",
    )
    return path.as_posix()


def seed_vault(vault_root: Path, *, manifest: str | None = None) -> None:
    from evermatter import records

    kb = vault_root / "Knowledge Base"
    kb.mkdir(parents=True, exist_ok=True)
    (kb / "log.md").write_text("# Log\n", encoding="utf-8")
    records.create_collection(
        vault_root, INCIDENTS_PATH, manifest or incident_manifest(), why="log incidents"
    )


def file_incident(
    vault_root: Path,
    summary: str,
    *,
    occurred_on: str = "2026-09-01",
    status: str = "open",
    links: tuple[str, ...] = (),
) -> dict:
    from evermatter import records

    item: dict = {"occurred_on": occurred_on, "summary": summary, "status": status}
    if links:
        item["related_notes"] = list(links)
    return records.append_record(
        vault_root, INCIDENTS_PATH, item=item, why=f"record {summary}"
    )


def _update_row(vault_root: Path, key: str, changes: dict) -> dict:
    from evermatter import record_formats, records
    from evermatter import structured_collections as collections

    manifest = collections.load_manifest(vault_root, vault_root / INCIDENTS_PATH)
    snapshot = record_formats.load_adapter(vault_root, manifest).read()
    item = next(record for record in snapshot.records if record.identity.key == key)
    return records.update_record(
        vault_root,
        INCIDENTS_PATH,
        item_key=key,
        changes=changes,
        expected_container_hash=snapshot.snapshot,
        expected_item_version=item.source.hash,
        why="correct the recorded incident",
    )


def _findings(vault_root: Path) -> list:
    return audit_module.audit(vault_root, categories=[FAMILY]).findings


def _report(vault_root: Path):
    return audit_module.audit(vault_root, categories=[FAMILY])


def _projection(vault_root: Path) -> dict:
    return (due_state_module.load(vault_root) or {}).get("categories", {}).get(FAMILY, {})


def _open_group(vault_root: Path, page: str, n: int, *, status: str = "open", month: str = "2026-09") -> list[dict]:
    """Append `n` open incidents linking `page`, dated sequentially."""
    return [
        file_incident(
            vault_root,
            f"incident {index} of {Path(page).stem}",
            occurred_on=f"{month}-{index:02d}",
            status=status,
            links=(page,),
        )
        for index in range(1, n + 1)
    ]


# --- the family -----------------------------------------------------------------


def test_the_family_is_registered_in_every_category_surface() -> None:
    from evermatter import attention as attention_module

    assert FAMILY in audit_module.ALL_CATEGORIES
    assert FAMILY in attention_module.DEFAULT_ATTENTION_CATEGORIES
    assert FAMILY in due_state_module.PROJECTION_CATEGORIES
    assert FAMILY in due_state_module.DELTA_CATEGORIES
    assert FAMILY in review_state_module.registered_families()


def test_three_open_incidents_raise_one_finding(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 3)

    findings = _findings(tmp_path)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.category == FAMILY
    assert finding.severity == "info"
    assert finding.path == page
    meta = finding.meta or {}
    assert meta["open_count"] == 3
    assert meta["first_open"] == "2026-09-01"
    assert meta["last_open"] == "2026-09-03"
    assert meta["records_collection"] == INCIDENTS_PATH
    assert meta["binding"]["settle"] == "row"
    assert meta["settled_count"] == 0


def test_a_row_linking_two_group_pages_counts_in_both(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page_a = _note(tmp_path, "diagnosis-a")
    page_b = _note(tmp_path, "diagnosis-b")
    for index in range(1, 4):
        file_incident(
            tmp_path, f"incident {index}", occurred_on=f"2026-09-0{index}",
            links=(page_a, page_b),
        )

    findings = _findings(tmp_path)

    assert {finding.path for finding in findings} == {page_a, page_b}
    assert all((finding.meta or {})["open_count"] == 3 for finding in findings)


def test_the_manifest_without_a_binding_is_silent(tmp_path: Path) -> None:
    seed_vault(tmp_path, manifest=incident_manifest(bound=False))
    _note(tmp_path, "diagnosis-a")
    file_incident(tmp_path, "incident 1")

    report = _report(tmp_path)
    assert report.findings == []
    assert (report.metadata or {}).get(FAMILY) in (None, {})


# --- invalid bindings ------------------------------------------------------------

@pytest.mark.parametrize(
    ("patch", "reason"),
    [
        (("field: related_notes", "field: no_such_field"), "undeclared_field"),
        (("field: related_notes", "field: summary"), "wrong_field_type"),
        (("settled: [resolved]", "settled: [invented]"), "undeclared_settled_value"),
        (("settle: row", "settle: window"), "unsupported_settle"),
        (("threshold: 3", "threshold: 1"), "invalid_threshold"),
        (("occurred: occurred_on", "occurred: summary"), "wrong_field_type"),
    ],
)
def test_an_invalid_binding_is_unevaluated_not_guessed(
    tmp_path: Path, patch: tuple[str, str], reason: str
) -> None:
    manifest = incident_manifest().replace(*patch)
    seed_vault(tmp_path, manifest=manifest)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 3)

    report = _report(tmp_path)

    assert report.findings == []
    unevaluated = (report.metadata or {})[FAMILY]["unevaluated"]
    assert [entry["collection"] for entry in unevaluated] == [INCIDENTS_PATH]
    assert unevaluated[0]["reason"] == reason
    # The worklist and the review pass read the family's coverage, not its metadata.
    assert report.metadata["coverage"][FAMILY] == "unknown"


def test_a_binding_on_a_non_records_profile_is_unevaluated(tmp_path: Path) -> None:
    from evermatter import records

    kb = tmp_path / "Knowledge Base"
    kb.mkdir(parents=True, exist_ok=True)
    (kb / "log.md").write_text("# Log\n", encoding="utf-8")
    records.create_collection(
        tmp_path,
        "Knowledge Base/Planning/Attempts/_collection.md",
        incident_manifest(profile="planning"),
        why="plan attempts",
    )

    report = _report(tmp_path)

    assert report.findings == []
    unevaluated = (report.metadata or {})[FAMILY]["unevaluated"]
    assert unevaluated[0]["reason"] == "unsupported_profile"


# --- row mode --------------------------------------------------------------------


def test_a_status_edited_to_settled_lowers_the_count(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    receipts = _open_group(tmp_path, page, 3)
    assert len(_findings(tmp_path)) == 1

    _update_row(tmp_path, receipts[0]["item_key"], {"status": "resolved"})

    assert _findings(tmp_path) == []


def test_a_late_dated_settled_row_does_not_hide_earlier_open_rows(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 4)
    file_incident(tmp_path, "late fix", occurred_on="2026-10-01", status="resolved", links=(page,))

    findings = _findings(tmp_path)

    assert len(findings) == 1
    meta = findings[0].meta or {}
    assert meta["open_count"] == 4
    assert meta["settled_count"] == 1
    assert meta["latest_settled"] == "2026-10-01"


# --- streak mode -----------------------------------------------------------------


def test_fifteen_same_day_failures_raise_one_finding(tmp_path: Path) -> None:
    seed_vault(tmp_path, manifest=incident_manifest(settle="streak", settled="[succeeded]"))
    page = _note(tmp_path, "diagnosis-a")
    for index in range(1, 16):
        file_incident(
            tmp_path, f"attempt {index}", occurred_on="2026-09-15",
            status="failed", links=(page,),
        )

    findings = _findings(tmp_path)

    assert len(findings) == 1
    assert (findings[0].meta or {})["open_count"] == 15


def test_a_same_day_settled_row_closes_the_streak(tmp_path: Path) -> None:
    """Same-date failures order before the settled row (the one ordering rule)."""
    seed_vault(tmp_path, manifest=incident_manifest(settle="streak", settled="[succeeded]"))
    page = _note(tmp_path, "diagnosis-a")
    for index in range(1, 4):
        file_incident(
            tmp_path, f"attempt {index}", occurred_on="2026-09-15",
            status="failed", links=(page,),
        )
    file_incident(
        tmp_path, "attempt 4", occurred_on="2026-09-15", status="succeeded", links=(page,)
    )

    assert _findings(tmp_path) == []


def test_a_success_closes_earlier_attempts(tmp_path: Path) -> None:
    seed_vault(tmp_path, manifest=incident_manifest(settle="streak", settled="[succeeded]"))
    page = _note(tmp_path, "diagnosis-a")
    for index in range(1, 16):
        file_incident(
            tmp_path, f"attempt {index}", occurred_on="2026-09-15",
            status="failed", links=(page,),
        )
    file_incident(
        tmp_path, "the fix", occurred_on="2026-09-16", status="succeeded", links=(page,)
    )

    assert _findings(tmp_path) == []


def test_failures_after_a_success_are_a_regression(tmp_path: Path) -> None:
    seed_vault(tmp_path, manifest=incident_manifest(settle="streak", settled="[succeeded]"))
    page = _note(tmp_path, "diagnosis-a")
    file_incident(tmp_path, "the fix", occurred_on="2026-09-10", status="succeeded", links=(page,))
    for index in range(1, 4):
        file_incident(
            tmp_path, f"attempt {index}", occurred_on=f"2026-09-1{index}",
            status="failed", links=(page,),
        )

    findings = _findings(tmp_path)

    assert len(findings) == 1
    meta = findings[0].meta or {}
    assert meta["regressed"] is True
    assert meta["latest_settled"] == "2026-09-10"
    assert meta["open_count"] == 3


# --- the finding's shape ----------------------------------------------------------


def test_a_finding_lists_the_first_eight_rows_with_the_total(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 10)

    finding = _findings(tmp_path)[0]
    meta = finding.meta or {}

    assert len(meta["open_rows"]) == 8
    assert meta["open_total"] == 10
    assert meta["first_open"] == "2026-09-01"
    assert meta["last_open"] == "2026-09-10"
    assert meta["group"].startswith(memory_refs.REF_PREFIX)
    assert meta["group_title"] == "diagnosis-a"


def test_read_order_does_not_change_the_result(tmp_path: Path) -> None:
    """The composer sorts by the one ordering rule; the input order is irrelevant."""

    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 4)
    finding = _findings(tmp_path)[0]
    component = dict(finding.component or {})
    rows = list(component["rows"])
    reversed_rows = list(reversed(rows))

    again = audit_module.recurrence_component(component, reversed_rows)

    assert again is not None
    assert again.meta == finding.meta
    assert again.detail == finding.detail


def test_a_dismissed_finding_resurfaces_on_a_new_open_row(tmp_path: Path) -> None:
    from evermatter.commands import op_triage_memory

    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 3)
    due_state_module.reconcile(tmp_path)
    first = due_state_module.served_entries(tmp_path)
    assert [row["category"] for row in first] == [FAMILY]
    op_triage_memory(
        tmp_path,
        ref=first[0]["ref"],
        action="dismiss",
        why="handled: already tracked elsewhere",
        expected_fingerprint=first[0]["fingerprint"],
    )
    assert due_state_module.served_entries(tmp_path) == []

    file_incident(tmp_path, "incident 4", occurred_on="2026-09-04", links=(page,))
    due_state_module.reconcile(tmp_path)

    resurfaced = due_state_module.served_entries(tmp_path)
    assert [row["category"] for row in resurfaced] == [FAMILY]
    assert resurfaced[0]["fingerprint"] != first[0]["fingerprint"]
    store = review_state_module.ReviewStateStore(tmp_path)
    assert store.load()["records"], "the earlier dismissal record must stand"


def test_the_family_can_be_quieted_through_the_existing_surface(tmp_path: Path) -> None:
    from evermatter.commands import op_triage_memory

    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 3)
    due_state_module.reconcile(tmp_path)
    assert due_state_module.served_entries(tmp_path)

    op_triage_memory(
        tmp_path,
        ref=review_state_module.family_ref(FAMILY),
        action="quiet",
        why="too_frequent: not this quarter",
    )

    assert due_state_module.served_entries(tmp_path) == []
    assert len(_findings(tmp_path)) == 1, "quiet hides the carrier, not the measurement"


# --- unlinked rows ----------------------------------------------------------------


def test_unlinked_rows_are_counted_not_carried(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 3)
    file_incident(tmp_path, "orphan 1", occurred_on="2026-09-20")
    file_incident(tmp_path, "orphan 2", occurred_on="2026-09-21")

    report = _report(tmp_path)
    unlinked = (report.metadata or {})[FAMILY]["unlinked"]

    assert len(unlinked) == 1
    assert unlinked[0]["collection"] == INCIDENTS_PATH
    assert unlinked[0]["count"] == 2
    assert unlinked[0]["latest"].startswith(collections.RECORD_REF_PREFIX)
    due_state_module.reconcile(tmp_path)
    entries = [
        row for row in due_state_module.served_entries(tmp_path)
        if row["category"] == FAMILY
    ]
    assert all("unlinked" not in row for row in entries)


def test_a_broken_link_raises_the_unlinked_count(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 3)
    assert len(_findings(tmp_path)) == 1

    (tmp_path / page).unlink()

    report = _report(tmp_path)
    assert report.findings == []
    unlinked = (report.metadata or {})[FAMILY]["unlinked"]
    assert unlinked[0]["count"] == 3


# --- the write-time delta -----------------------------------------------------------


def test_the_delta_after_an_append_equals_a_full_reconcile(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 2)
    due_state_module.reconcile(tmp_path)
    assert _projection(tmp_path) == {}

    file_incident(tmp_path, "incident 3", occurred_on="2026-09-03", links=(page,))

    delta = _projection(tmp_path)
    assert len(delta) == 1
    due_state_module.reconcile(tmp_path)
    assert _projection(tmp_path) == delta


def test_a_row_that_moves_groups_updates_both_and_no_other(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page_a = _note(tmp_path, "diagnosis-a")
    page_b = _note(tmp_path, "diagnosis-b")
    page_c = _note(tmp_path, "diagnosis-c")
    _open_group(tmp_path, page_a, 3)
    _open_group(tmp_path, page_b, 2)
    _open_group(tmp_path, page_c, 3)
    moved = file_incident(tmp_path, "the mover", occurred_on="2026-09-20", links=(page_a,))
    due_state_module.reconcile(tmp_path)
    before_c = json.dumps(
        {page: entries for page, entries in _projection(tmp_path).items() if page == page_c},
        sort_keys=True,
    )
    assert len(_projection(tmp_path)) == 2, "A and C have findings; B is below threshold"

    _update_row(tmp_path, moved["item_key"], {"related_notes": [page_b]})

    delta = _projection(tmp_path)
    # B now holds three open rows -> finding; A drops to three without the mover.
    assert set(delta) == {page_a, page_b, page_c}
    after_c = json.dumps(
        {page: entries for page, entries in delta.items() if page == page_c},
        sort_keys=True,
    )
    assert after_c == before_c, "a group the row never touched stays byte-identical"
    due_state_module.reconcile(tmp_path)
    assert _projection(tmp_path) == delta, "the delta equals a full reconcile"


def test_an_in_place_settle_delta_equals_reconcile(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    receipts = _open_group(tmp_path, page, 3)
    due_state_module.reconcile(tmp_path)
    assert len(_projection(tmp_path)) == 1

    _update_row(tmp_path, receipts[0]["item_key"], {"status": "resolved"})

    assert _projection(tmp_path) == {}
    due_state_module.reconcile(tmp_path)
    assert _projection(tmp_path) == {}


def test_a_removed_link_delta_equals_reconcile(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    receipts = _open_group(tmp_path, page, 3)
    due_state_module.reconcile(tmp_path)

    _update_row(tmp_path, receipts[0]["item_key"], {"related_notes": []})

    delta = _projection(tmp_path)
    assert delta == {}, "three open minus the unlinked one leaves two -- below threshold"
    due_state_module.reconcile(tmp_path)
    assert _projection(tmp_path) == delta
    report = _report(tmp_path)
    assert (report.metadata or {})[FAMILY]["unlinked"][0]["count"] == 1


def test_a_log_row_held_under_its_former_bulk_path_moves_groups_as_one_row(tmp_path: Path) -> None:
    """Defect: a row that an earlier bulk write had recorded under `Log.md#<key>` counted twice after its next write."""
    seed_vault(tmp_path)
    page_a, page_b = _note(tmp_path, "diagnosis-a"), _note(tmp_path, "diagnosis-b")
    _open_group(tmp_path, page_a, 2)
    _open_group(tmp_path, page_b, 1)
    due_state_module.reconcile(tmp_path)
    manifest = collections.load_manifest(tmp_path, tmp_path / INCIDENTS_PATH)
    log, key = "Knowledge Base/Records/Incidents/Log.md", "22222222-2222-4222-8222-222222222229"
    row = {"occurred_on": "2026-09-20", "summary": "the mover", "status": "open"}
    due_state_module.apply_record_write_delta(
        tmp_path, manifest, path=f"{log}#{key}", key=key, values={**row, "related_notes": [page_a]})
    assert set(_projection(tmp_path)) == {page_a}

    due_state_module.apply_record_write_delta(
        tmp_path, manifest, path=log, key=key, values={**row, "related_notes": [page_b]},
        previous={**row, "related_notes": [page_a]})

    rows = due_state_module.load(tmp_path)["recurrence"][INCIDENTS_PATH]["rows"]
    assert _projection(tmp_path) == {}
    assert [entry["path"] for entry in rows if entry["key"] == key] == [log]


def test_a_stale_index_leaves_the_family_untouched(tmp_path: Path) -> None:
    """An index older than the manifest cannot apply a delta; reconcile heals it."""
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 3)
    due_state_module.reconcile(tmp_path)
    stale = json.dumps(_projection(tmp_path), sort_keys=True)
    assert _projection(tmp_path), "the finding is projected"

    manifest = tmp_path / INCIDENTS_PATH
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "title: Incidents", "title: Field incidents"
        ),
        encoding="utf-8",
    )
    file_incident(tmp_path, "incident 4", occurred_on="2026-09-04", links=(page,))

    assert json.dumps(_projection(tmp_path), sort_keys=True) == stale

    due_state_module.reconcile(tmp_path)
    healed = _projection(tmp_path)
    assert healed, "reconcile re-reads under the manifest in hand"
    entry = next(
        row
        for bucket in healed.values()
        for row in due_state_module._unbucket(bucket)  # noqa: SLF001
    )
    assert len(entry["component"]["rows"]) == 4, "the index is rebuilt, not guessed"


# --- the write advisory -------------------------------------------------------------


def test_appending_an_open_incident_names_its_position_and_previous_row(
    tmp_path: Path,
) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 4)
    due_state_module.reconcile(tmp_path)

    receipt = file_incident(tmp_path, "incident 5", occurred_on="2026-09-05", links=(page,))

    advisory = receipt.get("recurrence")
    assert advisory is not None
    assert advisory["kind"] == "joined_group"
    assert advisory["position"] == 5
    assert advisory["group_path"] == page
    assert advisory["previous"] is not None
    assert "open row 5" in advisory["detail"]
    assert receipt["outcome"] == "committed"
    assert receipt["operation"] == "append"
    assert receipt["affected_paths"], "the mutation receipt keeps its own keys"


def test_appending_an_unlinked_incident_names_the_largest_groups(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page_a = _note(tmp_path, "diagnosis-a")
    page_b = _note(tmp_path, "diagnosis-b")
    _open_group(tmp_path, page_a, 4)
    _open_group(tmp_path, page_b, 3)
    due_state_module.reconcile(tmp_path)

    receipt = file_incident(tmp_path, "orphan", occurred_on="2026-09-30")

    advisory = receipt.get("recurrence")
    assert advisory is not None
    assert advisory["kind"] == "no_group"
    assert "links no page" in advisory["detail"]
    names = [row["title"] for row in advisory["largest_groups"]]
    assert names == ["diagnosis-a", "diagnosis-b"], "ordered by open count"
    assert receipt["outcome"] == "committed"


def test_the_unlinked_advisory_names_no_groups_when_none_exist(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    due_state_module.reconcile(tmp_path)

    receipt = file_incident(tmp_path, "orphan", occurred_on="2026-09-30")

    advisory = receipt.get("recurrence")
    assert advisory is not None
    assert advisory["kind"] == "no_group"
    assert advisory["largest_groups"] == []


# --- disclosure ----------------------------------------------------------------------


def _write_release_rules(vault: Path, *, hidden: str | list[str]) -> None:
    if isinstance(hidden, str):
        hidden = [hidden]
    hidden_paths = ", ".join(f'"{path}"' for path in hidden)
    root = vault / "Knowledge Base" / "_Governance"
    (root / "scopes").mkdir(parents=True, exist_ok=True)
    (root / "rules").mkdir(parents=True, exist_ok=True)
    (root / "scopes" / "open.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Open\n"
        'paths: ["**"]\n',
        encoding="utf-8",
    )
    (root / "rules" / "open.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\nceiling: 6\n',
        encoding="utf-8",
    )
    (root / "scopes" / "blocked.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC5\nname: blocked\n"
        f"paths: [{hidden_paths}]\n",
        encoding="utf-8",
    )
    (root / "rules" / "blocked.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC6\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FC5"]\naudience: external\nceiling: 0\n',
        encoding="utf-8",
    )


def _external(vault_root: Path):
    from evermatter.governance.principal import RequestPrincipal, request_scope

    return request_scope(RequestPrincipal(audience_id="external", surface="mcp"))


def test_withheld_rows_recompose_the_finding_from_survivors(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    receipts = _open_group(tmp_path, page, 5)
    full = _findings(tmp_path)[0]
    hidden = [
        Path(receipts[index]["affected_paths"][0])
        .relative_to("Knowledge Base")
        .as_posix()
        for index in (0, 1)
    ]
    _write_release_rules(tmp_path, hidden=hidden)

    with _external(tmp_path):
        findings = _findings(tmp_path)

    assert len(findings) == 1
    meta = findings[0].meta or {}
    assert meta["open_count"] == 3
    assert len(meta["open_rows"]) == 3
    withheld_paths = {
        receipts[0]["affected_paths"][0], receipts[1]["affected_paths"][0]
    }
    assert not withheld_paths.intersection(findings[0].paths or [])
    # Recomposed, not the stored one: the fingerprint is of the three survivors.
    assert meta["signal_version"] != (full.meta or {})["signal_version"]
    assert len(meta["signal_version"]) == 16


def test_a_withheld_group_page_drops_the_finding(tmp_path: Path) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 3)
    _write_release_rules(tmp_path, hidden=Path(page).relative_to("Knowledge Base").as_posix())

    with _external(tmp_path):
        assert _findings(tmp_path) == []


# --- the recall packet block ---------------------------------------------------------

def _caller(*, projects: bool = True, visible=None):
    from evermatter.context_views import CallerView

    return CallerView(visible, None, "recurrence-test", False, projects)


def _packet(
    *,
    anchors: tuple[dict, ...] = (),
    candidates: tuple[dict, ...] = (),
    used: int = 0,
    limit: int = 4000,
) -> dict:
    return {
        "anchors": list(anchors),
        "task_context": {"candidates": list(candidates)},
        "budget": {"limit_chars": limit, "used_chars": used},
    }


def _recurrence_block(vault_root: Path, caller, packet):
    from evermatter import context_views

    return context_views._recurrence_block(vault_root, caller, packet)  # noqa: SLF001


def _seed_recall_vault(vault_root: Path, *, project: str | None = None) -> dict[str, str]:
    seed_vault(vault_root, manifest=incident_manifest(project=project))
    pages = {
        "a": _note(vault_root, "diagnosis-a", extra=f"project: {project}\n" if project else ""),
        "b": _note(vault_root, "diagnosis-b"),
    }
    _open_group(vault_root, pages["a"], 4)
    _open_group(vault_root, pages["b"], 3)
    due_state_module.reconcile(vault_root)
    return pages


def test_the_recall_block_qualifies_a_served_group_page(tmp_path: Path) -> None:
    pages = _seed_recall_vault(tmp_path)
    packet = _packet(anchors=({"path": pages["a"], "ref": _note_ref("diagnosis-a")},))

    block = _recurrence_block(tmp_path, _caller(), packet)

    assert block is not None
    items = block[0]["items"]
    assert [item["ref"] for item in items] == [_note_ref("diagnosis-a")]
    assert items[0]["open_count"] == 4
    assert items[0]["rows"], "the two latest open row refs are carried"


def test_the_recall_block_qualifies_on_a_served_pages_project(tmp_path: Path) -> None:
    _seed_recall_vault(tmp_path, project="example-product")
    lead = _note(
        tmp_path, "work-order-7", page_type="note", extra="project: example-product\n"
    )
    packet = _packet(candidates=({"source_ref": lead},))

    block = _recurrence_block(tmp_path, _caller(projects=True), packet)

    assert block is not None
    assert [item["ref"] for item in block[0]["items"]] == [
        _note_ref("diagnosis-a"),
        _note_ref("diagnosis-b"),
    ]


def test_the_recall_block_needs_no_project_anchor_when_the_turn_names_none(
    tmp_path: Path,
) -> None:
    """A turn that names no project still qualifies through a served page's project."""
    _seed_recall_vault(tmp_path, project="example-product")
    lead = _note(
        tmp_path, "work-order-8", page_type="note", extra="project: example-product\n"
    )
    packet = _packet(candidates=({"source_ref": lead},))
    block = _recurrence_block(tmp_path, _caller(projects=True), packet)
    assert block is not None and block[0]["items"]


def test_the_project_rule_is_suppressed_for_a_caller_without_admission(
    tmp_path: Path,
) -> None:
    _seed_recall_vault(tmp_path, project="example-product")
    lead = _note(
        tmp_path, "work-order-9", page_type="note", extra="project: example-product\n"
    )
    packet = _packet(candidates=({"source_ref": lead},))

    assert _recurrence_block(tmp_path, _caller(projects=False), packet) is None


def test_the_recall_block_caps_at_two_and_orders_by_open_count(tmp_path: Path) -> None:
    pages = _seed_recall_vault(tmp_path)
    page_c = _note(tmp_path, "diagnosis-c")
    _open_group(tmp_path, page_c, 2)
    file_incident(tmp_path, "incident extra", occurred_on="2026-09-15", links=(page_c,))
    due_state_module.reconcile(tmp_path)
    packet = _packet(
        anchors=tuple({"path": page} for page in (pages["a"], pages["b"], page_c))
    )

    block = _recurrence_block(tmp_path, _caller(), packet)

    assert block is not None
    items = block[0]["items"]
    assert len(items) == 2
    assert [item["open_count"] for item in items] == [4, 3]


def test_a_pointer_that_overflows_the_budget_leaves_its_ref(tmp_path: Path) -> None:
    pages = _seed_recall_vault(tmp_path)
    packet = _packet(
        anchors=({"path": pages["a"]},),
        used=0,
        limit=60,
    )

    block = _recurrence_block(tmp_path, _caller(), packet)

    assert block is not None
    assert block[0]["items"] == []
    assert block[0]["overflow_refs"] == [_note_ref("diagnosis-a")]


def test_the_recall_block_is_absent_when_nothing_qualifies(tmp_path: Path) -> None:
    _seed_recall_vault(tmp_path)
    other = _note(tmp_path, "work-order-10", page_type="note")
    packet = _packet(anchors=({"path": other},))

    assert _recurrence_block(tmp_path, _caller(), packet) is None


def test_the_recall_block_leaves_the_rest_of_the_packet_alone(tmp_path: Path) -> None:
    pages = _seed_recall_vault(tmp_path)
    packet = _packet(anchors=({"path": pages["a"]},))
    before = json.dumps(packet["task_context"], sort_keys=True)

    block = _recurrence_block(tmp_path, _caller(), packet)

    assert block is not None
    assert json.dumps(packet["task_context"], sort_keys=True) == before
    assert len(packet["anchors"]) == 1


# --- review fixes ----------------------------------------------------------------


def _evict_resolver(vault_root: Path) -> None:
    """Drop the resident page resolver so the next read sees none."""
    from evermatter import find as find_module

    find_module._evict_resolver(Path(vault_root))  # noqa: SLF001


def test_a_title_link_groups_under_a_resolver_the_full_pass_may_build(
    tmp_path: Path,
) -> None:
    """A reconcile/audit builds the resolver it needs: a stem-spelled link still groups."""
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    for index in range(1, 4):
        file_incident(
            tmp_path, f"incident {index}", occurred_on=f"2026-09-0{index}",
            links=("diagnosis-a",),  # stem spelling: only the resolver can decide it
        )
    _evict_resolver(tmp_path)

    findings = _findings(tmp_path)

    assert len(findings) == 1
    assert findings[0].path == page


def test_a_title_link_with_no_resident_resolver_leaves_the_delta_untouched(
    tmp_path: Path,
) -> None:
    """The write delta never builds; an undecidable link keeps the family stale."""
    seed_vault(tmp_path)
    _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, "Knowledge Base/Notes/diagnosis-a.md", 3)
    due_state_module.reconcile(tmp_path)
    stale = json.dumps(_projection(tmp_path), sort_keys=True)
    _evict_resolver(tmp_path)

    file_incident(tmp_path, "incident 4", occurred_on="2026-09-04", links=("diagnosis-a",))

    assert json.dumps(_projection(tmp_path), sort_keys=True) == stale
    due_state_module.reconcile(tmp_path)
    entry = next(
        row
        for bucket in _projection(tmp_path).values()
        for row in due_state_module._unbucket(bucket)  # noqa: SLF001
    )
    assert len(entry["component"]["rows"]) == 4, "reconcile heals under a built resolver"


def test_a_path_linked_row_delta_applies_without_a_resident_resolver(
    tmp_path: Path,
) -> None:
    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 3)
    due_state_module.reconcile(tmp_path)
    _evict_resolver(tmp_path)

    file_incident(tmp_path, "incident 4", occurred_on="2026-09-04", links=(page,))

    delta = _projection(tmp_path)
    assert delta != {}, "a path spelling needs no resolver, so the delta applies"
    due_state_module.reconcile(tmp_path)
    assert _projection(tmp_path) == delta


def test_the_group_order_puts_a_dateless_group_last(tmp_path: Path) -> None:
    from evermatter import recurrence as recurrence_module

    dated = {"open_count": 3, "last_open": "2026-09-01", "path": "b.md"}
    dateless = {"open_count": 3, "last_open": None, "path": "a.md"}
    ranked = sorted([dateless, dated], key=recurrence_module.group_order)
    assert ranked == [dated, dateless], "a missing date sorts last at equal count"


def test_the_pointer_names_the_two_latest_open_rows(tmp_path: Path) -> None:
    """Ten open rows: the pointer names rows 9 and 10, not rows 7 and 8."""
    from evermatter import structured_collections as collections

    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    receipts = _open_group(tmp_path, page, 10)
    due_state_module.reconcile(tmp_path)
    packet = _packet(anchors=({"path": page},))

    block = _recurrence_block(tmp_path, _caller(), packet)

    assert block is not None
    pointer = block[0]["items"][0]
    assert pointer["rows"] == [
        collections.record_ref(INCIDENTS_ID, receipts[8]["item_key"]),
        collections.record_ref(INCIDENTS_ID, receipts[9]["item_key"]),
    ]


def test_each_pointer_leads_with_a_repeatable_line(tmp_path: Path) -> None:
    pages = _seed_recall_vault(tmp_path)
    packet = _packet(anchors=({"path": pages["a"]},))

    block = _recurrence_block(tmp_path, _caller(), packet)

    line = block[0]["items"][0]["line"]
    assert line == (
        "'diagnosis-a' has 4 open rows from 1 Sep to 4 Sep; "
        "read them before you start again."
    )


def test_a_regressed_group_line_names_the_settled_date() -> None:
    from evermatter import recurrence as recurrence_module

    group = {
        "title": "diagnosis-a",
        "open_count": 3,
        "first_open": "2026-09-11",
        "last_open": "2026-09-13",
        "regressed": True,
        "latest_settled": "2026-09-10",
    }
    assert recurrence_module.pointer_line(group) == (
        "'diagnosis-a' has 3 open rows from 11 Sep to 13 Sep; "
        "read them before you start again; "
        "it failed again after it was settled on 10 Sep."
    )


def test_a_full_budget_leaves_the_pointer_to_overflow_or_omission(
    tmp_path: Path,
) -> None:
    """No other lane loses an item: with the budget spent, the pointer degrades."""
    pages = _seed_recall_vault(tmp_path)
    task_context = {"candidates": [{"source_ref": "Knowledge Base/Notes/x.md"}]}
    packet = _packet(anchors=({"path": pages["a"]},), used=3900, limit=4000)
    packet["task_context"] = task_context

    block = _recurrence_block(tmp_path, _caller(), packet)

    assert block is not None
    assert block[0]["items"] == []
    assert (
        block[0]["overflow_refs"] == [_note_ref("diagnosis-a")]
        or block[0]["omitted"] == 1
    )
    # The lanes that ran before are byte-identical: nothing of theirs moved.
    assert packet["task_context"] is task_context
    assert packet["anchors"] == [{"path": pages["a"]}]


def test_the_recall_block_qualifies_when_the_bound_manifest_is_served(
    tmp_path: Path,
) -> None:
    """A packet may serve the collection manifest without any group page."""
    _seed_recall_vault(tmp_path)
    packet = _packet(candidates=({"source_ref": INCIDENTS_PATH},))

    block = _recurrence_block(tmp_path, _caller(projects=False), packet)

    assert block is not None
    assert [item["ref"] for item in block[0]["items"]] == [
        _note_ref("diagnosis-a"),
        _note_ref("diagnosis-b"),
    ]


def test_a_served_manifest_the_collection_does_not_bind_qualifies_nothing(
    tmp_path: Path,
) -> None:
    """Serving ANOTHER collection's manifest is not the bound collection's."""
    from evermatter import records

    _seed_recall_vault(tmp_path)
    other = "Knowledge Base/Records/Notes/_collection.md"
    records.create_collection(
        tmp_path,
        other,
        incident_manifest(bound=False).replace(
            "title: Incidents", "title: Reading notes"
        ).replace(INCIDENTS_ID, "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b"),
        why="log reading notes",
    )
    packet = _packet(candidates=({"source_ref": other},))

    assert _recurrence_block(tmp_path, _caller(projects=False), packet) is None


# --- review fixes, round 2 ---------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    ["{type: 5}", "{type: true}", "{type: {nested: x}}"],
)
def test_a_malformed_target_is_unevaluated_and_never_fails_the_pass(
    tmp_path: Path, target: str
) -> None:
    """One malformed binding reports itself; it cannot take down the audit,
    reconcile, or the valid bound collection beside it."""
    from evermatter import records

    seed_vault(tmp_path, manifest=incident_manifest().replace(
        "{type: [failure]}", target
    ))
    other = "Knowledge Base/Records/Faults/_collection.md"
    records.create_collection(
        tmp_path,
        other,
        incident_manifest().replace(
            "title: Incidents", "title: Faults"
        ).replace(INCIDENTS_ID, "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b"),
        why="log faults",
    )
    page = _note(tmp_path, "diagnosis-a")
    for index in range(1, 4):
        records.append_record(
            tmp_path, other,
            item={
                "occurred_on": f"2026-09-0{index}", "summary": f"fault {index}",
                "status": "open", "related_notes": [page],
            },
            why=f"record fault {index}",
        )

    report = _report(tmp_path)

    assert len(report.findings) == 1
    assert (report.findings[0].meta or {})["records_collection"] == other
    unevaluated = (report.metadata or {})[FAMILY]["unevaluated"]
    assert [entry["collection"] for entry in unevaluated] == [INCIDENTS_PATH]
    assert unevaluated[0]["reason"] == "invalid_target"
    # Reconcile completes and projects the valid collection's finding.
    due_state_module.reconcile(tmp_path)
    assert len(_projection(tmp_path)) == 1


def test_an_update_with_an_undecidable_link_carries_no_stale_advisory(
    tmp_path: Path,
) -> None:
    """The delta skipped, so the advisory must not repeat the row's OLD group."""
    seed_vault(tmp_path)
    page_a = _note(tmp_path, "diagnosis-a")
    page_b = _note(tmp_path, "diagnosis-b")
    _open_group(tmp_path, page_a, 3)
    _open_group(tmp_path, page_b, 3)
    moved = file_incident(tmp_path, "the mover", occurred_on="2026-09-20", links=(page_a,))
    due_state_module.reconcile(tmp_path)
    _evict_resolver(tmp_path)

    receipt = _update_row(
        tmp_path, moved["item_key"], {"related_notes": ["diagnosis-b"]}
    )

    assert "recurrence" not in receipt, (
        "the delta could not decide the title link, so no advisory may speak"
    )
    due_state_module.reconcile(tmp_path)

    # With the resolver resident the same update carries the new group.
    rebuilt = file_incident(tmp_path, "second mover", occurred_on="2026-09-21", links=(page_a,))
    _findings(tmp_path)  # a full pass rebuilds the resident resolver
    receipt = _update_row(
        tmp_path, rebuilt["item_key"], {"related_notes": ["diagnosis-b"]}
    )
    advisory = receipt.get("recurrence")
    assert advisory is not None
    assert advisory["kind"] == "joined_group"
    assert advisory["group_path"] == page_b
    # the first mover was healed into diagnosis-b by the reconcile: open row 5
    assert advisory["position"] == 5


def test_a_dead_group_leaves_the_index_and_the_advisory_ranking(
    tmp_path: Path,
) -> None:
    """group_info entries no row references are dropped: dead groups never rank."""
    seed_vault(tmp_path)
    page_a = _note(tmp_path, "diagnosis-a")
    page_b = _note(tmp_path, "diagnosis-b")
    _open_group(tmp_path, page_a, 3)
    b_rows = _open_group(tmp_path, page_b, 3)
    due_state_module.reconcile(tmp_path)
    assert set(
        (due_state_module.load(tmp_path) or {})["recurrence"][INCIDENTS_PATH]["groups"]
    ) == {page_a, page_b}

    for receipt in b_rows:
        _update_row(tmp_path, receipt["item_key"], {"related_notes": [page_a]})

    index = (due_state_module.load(tmp_path) or {})["recurrence"][INCIDENTS_PATH]
    assert set(index["groups"]) == {page_a}, "diagnosis-b is dead and pruned"
    assert "unlinked" not in index, "the index holds no counter nothing reads"

    receipt = file_incident(tmp_path, "orphan", occurred_on="2026-09-30")
    advisory = receipt.get("recurrence")
    assert advisory is not None
    assert [row["title"] for row in advisory["largest_groups"]] == ["diagnosis-a"]


def test_the_pointer_line_says_on_for_a_single_date() -> None:
    from evermatter import recurrence as recurrence_module

    group = {
        "title": "diagnosis-a",
        "open_count": 3,
        "first_open": "2026-09-05",
        "last_open": "2026-09-05",
    }
    assert recurrence_module.pointer_line(group) == (
        "'diagnosis-a' has 3 open rows on 5 Sep; read them before you start again."
    )


@contextmanager
def _served_incident_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A running service whose store keeps the bound incident collection; yields `(root, append)`.

    `append(summary, occurred_on, links)` files one open incident through the real route and returns
    its receipt.
    """
    from test_collection_store_s1_gate import _until, coordinator
    from test_collection_store_service import ON, OPERATOR, Service, call, offline_create

    from evermatter import state_migration, writer_lease
    from evermatter.collection_store import capability, custody

    root = tmp_path / "vault"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv(OPERATOR, raising=False)
    monkeypatch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
    (root / "Knowledge Base/_Schema").mkdir(parents=True)
    (root / "Knowledge Base/_Schema/SKILL.md").write_text("# Schema\n")
    (root / "Knowledge Base/log.md").write_text("# Activity\n")
    state_migration.require_vault_state_ready(root)
    for name, value in {
        "EVERMATTER_VAULT_PATH": str(root),
        "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_URL": "http://127.0.0.1",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "gate",
        "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": "lease",
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "lease-service"),
        "EVERMATTER_WRITER_LEASE_PREFERRED": "1",
    }.items():
        monkeypatch.setenv(name, value)
    (tmp_path / "c.md").write_text(
        incident_manifest().replace(
            "strategy: markdown-items\n  source: Incidents\n",
            "strategy: sqlite\n  source: Summary\n",
        )
    )
    monkeypatch.setattr(capability, "RELEASED", ON)

    def append(summary: str, occurred_on: str, links: tuple[str, ...]) -> dict:
        item: dict = {
            "occurred_on": occurred_on, "summary": summary, "status": "open"
        }
        if links:
            item["related_notes"] = list(links)
        receipt = call(
            root, "record_memory", action="append", collection=INCIDENTS_ID,
            item=item, why=f"record {summary}",
        )
        assert receipt["outcome"] == "committed", receipt
        return receipt

    with coordinator(tmp_path / "coordinator.sqlite"):
        assert (
            offline_create(root, tmp_path / "c.md", INCIDENTS_PATH, why="incidents") == 0
        )
        service = Service(root, writer_lease.start_server_lifecycle())
        try:
            _until(
                lambda: service.manager.status().get("collection_store", {}).get("status")
                == "admitted"
            )
            yield root, append
        finally:
            service.stop()


def test_the_family_runs_on_a_store_backed_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sqlite rows have no frontmatter file: the advisory computes facts from the
    write's committed values, reconcile reads the store, and the view serves it."""
    from evermatter.collection_store import runtime
    from evermatter.governance.principal import owner_principal, request_scope

    owner = owner_principal(surface="mcp")

    with _served_incident_store(tmp_path, monkeypatch) as (root, append):
        page = _note(root, "diagnosis-a")
        for index in range(1, 4):
            append(f"incident {index}", f"2026-09-0{index}", (page,))

        server = runtime._server(root)  # noqa: SLF001 -- run inside the binding

        def in_owner_scope(work):
            def wrapped():
                with request_scope(owner):
                    return work()

            return server.call(wrapped, wake_maintenance=False)

        in_owner_scope(lambda: due_state_module.reconcile(root))
        findings = in_owner_scope(lambda: _findings(root))
        assert [finding.category for finding in findings] == [FAMILY]

        receipt = append("incident 4", "2026-09-04", (page,))
        advisory = receipt.get("recurrence")
        assert advisory is not None, "a store row's receipt carries the advisory"
        assert advisory["kind"] == "joined_group"
        assert advisory["group_path"] == page
        assert advisory["position"] == 4

        view = in_owner_scope(lambda: due_state_module.recurrence_view(root))
        assert [group["collection"] for group in view] == [INCIDENTS_PATH]
        assert view[0]["open_count"] == 4


def test_the_alarm_runs_on_the_route_a_service_call_takes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The audit and the reconcile command run off the store thread, so nothing binds a store
    writer for them. The alarm still finds the group, also after the store released its writer
    when idle, and a later append joins it."""
    import time

    from test_collection_store_service import call

    from evermatter.collection_store import runtime

    with _served_incident_store(tmp_path, monkeypatch) as (root, append):
        page = _note(root, "diagnosis-a")
        for index in range(1, 4):
            append(f"incident {index}", f"2026-09-0{index}", (page,))

        report = call(root, "maintain_memory", mode="audit", categories=[FAMILY])
        assert [finding["category"] for finding in report["findings"]] == [FAMILY], report
        assert FAMILY not in (report.get("metadata") or {}), "the collection was evaluated"

        manager = runtime._server(root).manager  # noqa: SLF001 -- the release an idle store makes
        assert manager._release_collection_store(manager._fencing_token, deadline=time.monotonic() + 5)
        assert not runtime.writer_admitted(root)
        report = call(root, "maintain_memory", mode="audit", categories=[FAMILY])
        assert [finding["category"] for finding in report["findings"]] == [FAMILY], report

        call(root, "maintain_memory", mode="reconcile", dry_run=False)

        claims = (due_state_module.load(root) or {}).get("claims", {}).get(INCIDENTS_PATH, {})
        assert claims.get("complete") is True and len(claims["items"]) == 3, "the claims census read the rows"
        advisory = append("incident 4", "2026-09-04", (page,)).get("recurrence")
        assert advisory is not None, "the reconcile wrote the collection's recurrence index row"
        assert advisory["kind"] == "joined_group"
        assert advisory["group_path"] == page
        assert advisory["position"] == 4


def test_a_store_collection_the_alarm_cannot_read_is_unevaluated_never_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store that cannot answer must read as unknown: a clean audit would hide a recurring failure."""
    from test_collection_store_service import call

    from evermatter.collection_store import connection, runtime

    served = runtime.StoreServer.read_beside

    def refusing_after(allowed: int):
        """Refuse every slice of the pass after the first `allowed`; other readers keep their store."""
        taken: list[object] = []

        def read_beside(self, work, **kwargs):
            if kwargs.get("queue") is not True:
                return served(self, work, **kwargs)
            taken.append(work)
            if len(taken) > allowed:
                raise connection.busy("the store is busy")
            return served(self, work, **kwargs)

        return read_beside

    def audit() -> dict:
        return call(root, "maintain_memory", mode="audit", categories=[FAMILY])

    with _served_incident_store(tmp_path, monkeypatch) as (root, append):
        page = _note(root, "diagnosis-a")
        for index in range(1, 4):
            append(f"incident {index}", f"2026-09-0{index}", (page,))

        # No slice is served, so the sweep cannot list the collection.
        monkeypatch.setattr(runtime.StoreServer, "read_beside", refusing_after(0))
        report = audit()
        assert report["findings"] == []
        entry = report["metadata"][FAMILY]["unevaluated"][0]
        assert (entry["collection"], entry["reason"]) == (INCIDENTS_PATH, "unreadable_manifest")

        # The sweep is served, then the collection's rows are not.
        monkeypatch.setattr(runtime.StoreServer, "read_beside", refusing_after(1))
        report = audit()
        assert report["findings"] == []
        entry = report["metadata"][FAMILY]["unevaluated"][0]
        assert (entry["collection"], entry["reason"]) == (INCIDENTS_PATH, "unreadable_rows")

        # A store that answers evaluates it.
        monkeypatch.setattr(runtime.StoreServer, "read_beside", served)
        report = audit()
        assert [finding["category"] for finding in report["findings"]] == [FAMILY]
        assert "unevaluated" not in (report.get("metadata") or {}).get(FAMILY, {})


# --- review fixes, round 3 ---------------------------------------------------------


def test_an_unlinked_row_with_an_undecidable_link_gets_no_false_no_group_claim(
    tmp_path: Path,
) -> None:
    """No resolver: the link cannot be decided, and 'links no page' is false."""
    seed_vault(tmp_path)
    page_a = _note(tmp_path, "diagnosis-a")
    page_b = _note(tmp_path, "diagnosis-b")
    _open_group(tmp_path, page_a, 3)
    _open_group(tmp_path, page_b, 3)
    orphan = file_incident(tmp_path, "the orphan", occurred_on="2026-09-20")
    due_state_module.reconcile(tmp_path)
    _evict_resolver(tmp_path)

    receipt = _update_row(
        tmp_path, orphan["item_key"], {"related_notes": ["diagnosis-b"]}
    )

    assert "recurrence" not in receipt, (
        "the link is undecidable here, so neither claim may be made"
    )
    due_state_module.reconcile(tmp_path)  # a full pass decides it: group b

    second = file_incident(tmp_path, "second orphan", occurred_on="2026-09-21")
    due_state_module.reconcile(tmp_path)
    _findings(tmp_path)  # keep the resolver resident for the write that follows
    receipt = _update_row(
        tmp_path, second["item_key"], {"related_notes": ["diagnosis-b"]}
    )
    advisory = receipt.get("recurrence")
    assert advisory is not None
    assert advisory["kind"] == "joined_group"
    assert advisory["group_path"] == page_b
    # diagnosis-b: three seeded rows, the healed orphan, then this row
    assert advisory["position"] == 5


def test_a_quiet_family_carries_no_write_advisory(tmp_path: Path) -> None:
    """The disposition the carrier serves through is the advisory's too."""
    from evermatter.commands import op_triage_memory

    seed_vault(tmp_path)
    page = _note(tmp_path, "diagnosis-a")
    _open_group(tmp_path, page, 3)
    due_state_module.reconcile(tmp_path)
    op_triage_memory(
        tmp_path,
        ref=review_state_module.family_ref(FAMILY),
        action="quiet",
        why="too_frequent: not this quarter",
    )

    receipt = file_incident(
        tmp_path, "incident 4", occurred_on="2026-09-04", links=(page,)
    )

    assert "recurrence" not in receipt


def test_the_advisory_never_names_a_group_page_the_writer_cannot_read(
    tmp_path: Path,
) -> None:
    seed_vault(tmp_path)
    page_a = _note(tmp_path, "diagnosis-a")
    page_b = _note(tmp_path, "diagnosis-b")
    _open_group(tmp_path, page_a, 3)
    _open_group(tmp_path, page_b, 3)
    orphan = file_incident(tmp_path, "the orphan", occurred_on="2026-09-20")
    joined = file_incident(
        tmp_path, "the joiner", occurred_on="2026-09-21", links=(page_a,)
    )
    due_state_module.reconcile(tmp_path)
    _write_release_rules(
        tmp_path, hidden=Path(page_a).relative_to("Knowledge Base").as_posix()
    )
    from evermatter import structured_collections as collections

    manifest = collections.load_manifest(tmp_path, tmp_path / INCIDENTS_PATH)
    advisory = due_state_module.recurrence_advisory

    with _external(tmp_path):
        orphan_advice = advisory(
            tmp_path, manifest,
            path=orphan["affected_paths"][0], key=orphan["item_key"],
            values={"occurred_on": "2026-09-20", "summary": "the orphan", "status": "open"},
        )
        assert orphan_advice is not None
        assert orphan_advice["kind"] == "no_group"
        assert "diagnosis-a" not in orphan_advice["detail"]
        assert "diagnosis-b" in orphan_advice["detail"]
        assert all(
            group["path"] != page_a for group in orphan_advice["largest_groups"]
        )
        assert (
            advisory(
                tmp_path, manifest,
                path=joined["affected_paths"][0], key=joined["item_key"],
                values={
                    "occurred_on": "2026-09-21", "summary": "the joiner",
                    "status": "open", "related_notes": [page_a],
                },
            )
            is None
        ), "a joined group this writer cannot read gives no advisory"
