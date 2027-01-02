from __future__ import annotations

import datetime as dt
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import (
    audit,
    due_state,
    mutation_terminal,
    record_formats,
    record_governance,
    records,
    semantic_writes,
)
from evermatter import (
    structured_collections as collections,
)
from evermatter.collection_claims import RoutingTarget, route_turn

MANIFEST_PATH = "Knowledge Base/Records/Accounts/_collection.md"
#: What the account ledger declares. `_write_observation` and the Evidence saved here satisfy it.
OBSERVED = "  match:\n    tags: [subscriptions, account-subscriptions]\n"
ACCOUNT_CLAIMS = f"claims:\n  terms: [account, subscriptions]\n{OBSERVED}"
#: The facets and the proof that a save stores for `_write_observation`.
FACETS = {"type": ["insight"], "category": ["account"], "tags": ["account", "subscriptions"]}
PREDICATES = ["tags:subscription"]


def _manifest(*, claims: str = "", lifecycle: str = "active") -> str:
    return f"""---
type: collection
exomem_id: 11111111-1111-4111-8111-111111111111
title: Account status ledger
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: {lifecycle}
storage:
  strategy: markdown-items
  source: Entries
  format_version: 1
item_schema:
  natural_key: [account, effective_on]
  fields:
    account:
      type: string
      required: true
    effective_on:
      type: date
      required: true
    status:
      type: enum
      enum: [active, cancelled, refunded]
    provider:
      type: string
    note:
      type: string
    tags:
      type: array
      items:
        type: string
    sources:
      type: array
      items:
        type: link
{claims}---

Observed account state.
"""


def _write_manifest(tmp_path: Path, *, claims: str = "", lifecycle: str = "active") -> Path:
    path = tmp_path / MANIFEST_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_manifest(claims=claims, lifecycle=lifecycle), encoding="utf-8")
    (path.parent / "Entries").mkdir()
    return path


def test_manifest_revision_refreshes_routing_before_projection_ttl(tmp_path: Path) -> None:
    path = _write_manifest(tmp_path, claims="claims:\n  terms: [account state]\n")
    (tmp_path / "Knowledge Base/log.md").write_text("# Activity\n", encoding="utf-8")
    due_state.reconcile(tmp_path)
    assert due_state.routing_targets(tmp_path)[0].title == "Account status ledger"
    manifest = collections.load_manifest(tmp_path, path)
    snapshot = record_formats.load_adapter(tmp_path, manifest).read()

    result = records.revise_collection(
        tmp_path,
        manifest.path,
        manifest_text=path.read_text(encoding="utf-8").replace(
            "title: Account status ledger", "title: Revised status ledger"
        ),
        why="clarify the collection title",
        **records.lifecycle_guards(manifest, snapshot),
    )

    assert result["outcome"] == "committed"
    targets = due_state.routing_targets(tmp_path)
    assert len(targets) == 1
    assert targets[0].title == "Revised status ledger"


def test_declared_claims_round_trip_through_manifest_inspection_and_describe(
    tmp_path: Path,
) -> None:
    path = _write_manifest(
        tmp_path,
        claims=(
            "claims:\n"
            "  tags: [Accounts, recurring-state]\n"
            "  terms: [Provider Alpha]\n"
            "  entity_types: [service-account]\n"
            "  evidence_kinds: [receipt]\n"
        ),
    )

    manifest = collections.load_manifest(tmp_path, path)
    inspected = record_governance.inspect_collection(tmp_path, manifest)
    described = collections.manifest_authoring_contract()

    expected = {
        "tags": ["Accounts", "recurring-state"],
        "terms": ["Provider Alpha"],
        "entity_types": ["service-account"],
        "evidence_kinds": ["receipt"],
    }
    assert {name: list(values) for name, values in manifest.claims.items()} == expected
    assert inspected["contract"]["claims"] == expected
    claims_schema = described["json_schema"]["properties"]["claims"]
    assert claims_schema["additionalProperties"] is False
    assert {
        name: claims_schema["properties"][name]
        for name in ("tags", "terms", "entity_types", "evidence_kinds")
    } == {
        name: {
            "type": "array",
            "maxItems": 24,
            "items": {"type": "string"},
        }
        for name in ("tags", "terms", "entity_types", "evidence_kinds")
    }
    assert set(claims_schema["properties"]) == {
        "tags",
        "terms",
        "entity_types",
        "evidence_kinds",
        "match",
    }
    assert described["claims"]["maximum_items_per_list"] == 24


@pytest.mark.parametrize(
    ("claims", "list_name", "offending"),
    [
        (
            "claims:\n  terms: ["
            + ", ".join(f"term-{index}" for index in range(25))
            + "]\n",
            "terms",
            "term-24",
        ),
        ("claims:\n  evidence_kinds: [receipt, 7]\n", "evidence_kinds", "7"),
    ],
)
def test_malformed_claims_name_the_list_and_offending_entry(
    tmp_path: Path, claims: str, list_name: str, offending: str
) -> None:
    path = _write_manifest(tmp_path, claims=claims)

    with pytest.raises(collections.CollectionError) as raised:
        collections.load_manifest(tmp_path, path)

    assert raised.value.code == "INVALID_COLLECTION_CLAIMS"
    assert list_name in raised.value.reason
    assert offending in raised.value.reason


def test_manifest_without_claims_keeps_the_existing_shape(tmp_path: Path) -> None:
    path = _write_manifest(tmp_path)

    manifest = collections.load_manifest(tmp_path, path)
    inspected = record_governance.inspect_collection(tmp_path, manifest)

    assert manifest.claims is None
    assert "claims" not in inspected["contract"]


def test_effective_claims_unions_declared_and_recurring_derived_values(tmp_path: Path) -> None:
    path = _write_manifest(
        tmp_path,
        claims="claims:\n  terms: [Account State]\n  evidence_kinds: [billing receipt]\n",
    )
    manifest = collections.load_manifest(tmp_path, path)
    observed = {
        "status": {"active": 2, "cancelled": 2},
        "provider": {"Provider Alpha": 3, "Provider Beta": 1},
        "note": {f"unique note {index}": 1 for index in range(13)},
        "tags": {"subscriptions": 2, "other": 4, "snapshot": 3},
    }

    # Compared in folded form: "subscriptions" and "subscription" are one
    # term; "billing" and "cancelled" keep their -ing/-ed (see vocabulary_fold).
    assert record_governance.effective_claims(manifest, observed) == frozenset(
        {
            "account",
            "state",
            "billing",
            "receipt",
            "active",
            "cancelled",
            "provider",
            "alpha",
            "subscription",
        }
    )


def test_effective_claims_never_use_clipped_or_incomplete_display_summaries(
    tmp_path: Path,
) -> None:
    path = _write_manifest(tmp_path)
    manifest = collections.load_manifest(tmp_path, path)
    display_summary = {
        "provider": {
            "values": [
                {"value": "A" * 120, "count": 2, "value_truncated": True},
                {"value": "Provider Alpha", "count": 2, "value_truncated": False},
            ],
            "truncated": True,
        }
    }

    assert record_governance.effective_claims(manifest, display_summary) == frozenset()


def test_routing_target_requires_two_terms_and_active_lifecycle(tmp_path: Path) -> None:
    active = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims="claims:\n  terms: [subscriptions, accounts]\n"),
    )
    inactive_path = tmp_path / "Knowledge Base/Records/Inactive/_collection.md"
    inactive_path.parent.mkdir(parents=True)
    inactive_path.write_text(
        _manifest(
            claims="claims:\n  terms: [subscriptions, accounts]\n", lifecycle="archived"
        ).replace("source: Entries", "source: Knowledge Base/Records/Inactive/Entries"),
        encoding="utf-8",
    )
    inactive = collections.load_manifest(tmp_path, inactive_path)

    assert record_governance.is_routing_target(active, frozenset({"subscriptions", "accounts"}))
    assert not record_governance.is_routing_target(active, frozenset({"subscriptions"}))
    assert not record_governance.is_routing_target(
        inactive, frozenset({"subscriptions", "accounts"})
    )


def _target(
    collection: str,
    claims: set[str],
    *,
    match: dict[str, frozenset[str]] | None = None,
) -> RoutingTarget:
    return RoutingTarget(
        collection=collection,
        title=collection.rsplit("/", 2)[-2],
        claims=frozenset(claims),
        natural_key=("account", "effective_on"),
        match=match or {},
    )


def test_turn_route_returns_only_a_strict_winner_with_bounded_sorted_terms() -> None:
    winner = _target(
        "Knowledge Base/Records/Accounts/_collection.md",
        {"accounts", "subscriptions", "billing", "provider", "active", "monthly", "renewal"},
    )
    runner_up = _target(
        "Knowledge Base/Records/Payments/_collection.md", {"billing", "provider"}
    )

    advisory = route_turn(
        ["renewal", "provider", "billing", "monthly", "accounts", "active", "subscriptions"],
        [runner_up, winner],
    )

    assert advisory == {
        "collection": winner.collection,
        "title": "Accounts",
        "matched_terms": ["account", "active", "billing", "monthly", "provider", "renewal"],
        "natural_key": ["account", "effective_on"],
        "strength": "moderate",
    }


def test_turn_route_stays_silent_on_a_tie_or_miss() -> None:
    left = _target("Knowledge Base/Records/Left/_collection.md", {"billing", "accounts"})
    right = _target("Knowledge Base/Records/Right/_collection.md", {"billing", "accounts"})

    assert route_turn(["billing", "accounts"], [left, right]) is None
    assert route_turn(["billing"], [left]) is None


def _generic_overlap_corpus() -> tuple[RoutingTarget, RoutingTarget, RoutingTarget, RoutingTarget]:
    metrics = _target(
        "Knowledge Base/Records/Metrics/_collection.md",
        {"capture", "release", "review", "dashboard"},
    )
    standups = _target(
        "Knowledge Base/Records/Standups/_collection.md", {"capture", "release"}
    )
    retros = _target("Knowledge Base/Records/Retros/_collection.md", {"review", "capture"})
    okrs = _target("Knowledge Base/Records/OKRs/_collection.md", {"release", "review"})
    return metrics, standups, retros, okrs


def test_turn_route_stays_silent_on_generic_term_overlap_alone() -> None:
    """"capture", "release" and "review" are each declared by most of these
    invented collections, so their corpus-wide document frequency is high --
    a strict raw-count winner on those terms alone still gets no suggestion."""
    metrics, standups, retros, okrs = _generic_overlap_corpus()

    assert route_turn(["capture", "release", "review"], [metrics, standups, retros, okrs]) is None


def test_turn_route_still_fires_on_a_collection_distinctive_term() -> None:
    """The same generic overlap, plus one term ("dashboard") only Metrics
    declares, gives a real subject signal and still routes."""
    metrics, standups, retros, okrs = _generic_overlap_corpus()

    advisory = route_turn(
        ["capture", "release", "review", "dashboard"],
        [metrics, standups, retros, okrs],
    )

    assert advisory == {
        "collection": metrics.collection,
        "title": "Metrics",
        "matched_terms": ["capture", "dashboard", "release", "review"],
        "natural_key": ["account", "effective_on"],
        "strength": "moderate",
    }


@pytest.mark.parametrize("population", [3, 5])
def test_turn_route_rejects_majority_terms_in_an_odd_population(population: int) -> None:
    winner = _target("Knowledge Base/Records/Ledger/_collection.md", {"cloud", "project"})
    others = [
        _target(f"Knowledge Base/Records/Other{index}/_collection.md", {term})
        for index, term in enumerate(["cloud", "project"] * (population // 2))
    ]

    assert route_turn(["cloud", "project"], [winner, *others]) is None


@pytest.mark.parametrize("population", [1, 2, 4])
def test_turn_route_preserves_singleton_and_half_population_claims(population: int) -> None:
    winner = _target("Knowledge Base/Records/Ledger/_collection.md", {"cloud", "project"})
    others = [
        _target(f"Knowledge Base/Records/Other{index}/_collection.md", claims)
        for index, claims in enumerate(
            [{"cloud"}, {"project"}, {"unrelated"}][: population - 1]
        )
    ]

    assert route_turn(["cloud", "project"], [winner, *others])["collection"] == winner.collection


def test_claim_routing_normalizes_nfkc_for_authored_and_declared_terms(
    tmp_path: Path,
) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(
            tmp_path,
            claims="claims:\n  terms: [ｓｔｕｄｉｏ, ｂｕｌｌｅｔｉｎ]\n",
        ),
    )
    claims = record_governance.effective_claims(manifest, None)
    derived = record_governance.effective_claims(
        manifest, {"provider": {"Ｐｒｏｖｉｄｅｒ Alpha": 2}}
    )
    target = _target(
        "Knowledge Base/Records/Studio/_collection.md",
        {"studio", "bulletin"},
    )

    assert claims == frozenset({"studio", "bulletin"})
    assert {"provider", "alpha"} <= derived
    assert route_turn(["ＳＴＵＤＩＯ", "ＢＵＬＬＥＴＩＮ"], [target]) == {
        "collection": target.collection,
        "title": "Studio",
        "matched_terms": ["bulletin", "studio"],
        "natural_key": ["account", "effective_on"],
        "strength": "moderate",
    }


def _write_item(
    tmp_path: Path,
    *,
    record_id: str,
    account: str,
    effective_on: str,
    status: str,
    provider: str,
    tags: list[str],
    sources: list[str] | None = None,
) -> str:
    relative = f"Knowledge Base/Records/Accounts/Entries/{record_id}.md"
    path = tmp_path / relative
    path.write_text(
        "---\n"
        "type: record\n"
        "collection_id: 11111111-1111-4111-8111-111111111111\n"
        f"record_id: {record_id}\n"
        "schema_version: 1\n"
        f"account: {account}\n"
        f"effective_on: {effective_on}\n"
        f"status: {status}\n"
        f"provider: {provider}\n"
        f"tags: [{', '.join(tags)}]\n"
        f"sources: [{', '.join(sources or [])}]\n"
        "---\n\nObserved state.\n",
        encoding="utf-8",
    )
    return relative


def test_claims_projection_reconcile_equals_bounded_record_folds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims="claims:\n  terms: [account state]\n"),
    )
    _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222221",
        account="account-alpha",
        effective_on="2026-09-01",
        status="active",
        provider="Provider Alpha",
        tags=["subscriptions"],
    )
    _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222222",
        account="account-beta",
        effective_on="2026-09-02",
        status="active",
        provider="Provider Alpha",
        tags=["subscriptions"],
    )
    due_state.reconcile(tmp_path)
    baseline = due_state.routing_targets(tmp_path)[0]
    assert {"active", "provider", "alpha", "subscription"} <= baseline.claims

    first_path = _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222223",
        account="account-gamma",
        effective_on="2026-09-03",
        status="cancelled",
        provider="Provider Beta",
        tags=["licences"],
    )
    second_path = _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222224",
        account="account-delta",
        effective_on="2026-09-04",
        status="cancelled",
        provider="Provider Beta",
        tags=["licences"],
    )

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("record delta rescanned or rediscovered a collection")

    monkeypatch.setattr("evermatter.record_formats.load_adapter", forbidden)
    monkeypatch.setattr("evermatter.structured_collections.discover_collections", forbidden)
    monkeypatch.setattr("evermatter.structured_collections.discover_collections_with_errors", forbidden)
    due_state.apply_record_write_delta(
        tmp_path,
        manifest,
        path=first_path,
        key="22222222-2222-4222-8222-222222222223",
        values={
            "account": "account-gamma",
            "effective_on": "2026-09-03",
            "status": "cancelled",
            "provider": "Provider Beta",
            "tags": ["licences"],
        },
    )
    assert "cancelled" not in due_state.routing_targets(tmp_path)[0].claims
    due_state.apply_record_write_delta(
        tmp_path,
        manifest,
        path=second_path,
        key="22222222-2222-4222-8222-222222222224",
        values={
            "account": "account-delta",
            "effective_on": "2026-09-04",
            "status": "cancelled",
            "provider": "Provider Beta",
            "tags": ["licences"],
        },
    )
    folded = due_state.routing_targets(tmp_path)[0]
    assert {"cancelled", "provider", "beta", "licence"} <= folded.claims

    monkeypatch.undo()
    reconciled = due_state.reconcile(tmp_path)
    rebuilt = due_state.routing_targets(tmp_path, payload=reconciled)[0]
    assert folded == rebuilt


def test_routing_targets_filter_the_manifest_before_disclosing_claims(tmp_path: Path) -> None:
    _write_manifest(tmp_path, claims="claims:\n  terms: [private account]\n")
    payload = due_state.reconcile(tmp_path)

    assert due_state.routing_targets(tmp_path, payload=payload)
    assert due_state.routing_targets(
        tmp_path, payload=payload, authorize_path=lambda path: path != MANIFEST_PATH
    ) == []


def test_mutating_visible_claim_rows_cannot_change_later_reads_or_page_deltas(tmp_path: Path) -> None:
    _write_manifest(tmp_path, claims="claims:\n  terms: [account, subscriptions]\n")
    _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222222",
        account="account-alpha",
        effective_on="2026-09-03",
        status="active",
        provider="Provider Alpha",
        tags=["subscriptions"],
    )
    path, _ = _write_observation(tmp_path)
    due_state.reconcile(tmp_path)
    expected = due_state.load(tmp_path)["claims"][MANIFEST_PATH]["items"]
    rows = due_state.visible_claim_items(tmp_path, MANIFEST_PATH)
    rows[0]["values"]["account"] = "changed by the caller"
    rows[0]["values"]["tags"].append("changed by the caller")

    assert due_state.visible_claim_items(tmp_path, MANIFEST_PATH) == expected
    due_state.apply_write_delta(tmp_path, path)
    assert due_state.load(tmp_path)["claims"][MANIFEST_PATH]["items"] == expected


def test_incomplete_claims_census_keeps_declared_terms_but_suppresses_derived(
    tmp_path: Path,
) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(
            tmp_path, claims="claims:\n  terms: [account, subscriptions]\n"
        ),
    )
    payload = {
        "claims": {
            manifest.path: {
                "collection_id": str(manifest.collection_id),
                "title": manifest.title,
                "manifest_hash": manifest.manifest_version.hash,
                "complete": False,
                "items": [
                    {
                        "path": f"Knowledge Base/Records/Accounts/Entries/{index}.md",
                        "key": str(index),
                        "values": {"provider": "Provider Alpha"},
                    }
                    for index in range(2)
                ],
            }
        }
    }

    target = due_state.routing_targets(tmp_path, payload=payload)[0]

    assert {"account", "subscription"} <= target.claims
    assert "provider" not in target.claims
    assert "alpha" not in target.claims


def test_one_item_cannot_establish_recurrence_with_duplicate_tag_aliases(
    tmp_path: Path,
) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims="claims:\n  terms: [account, state]\n"),
    )
    payload = {
        "claims": {
            manifest.path: {
                "collection_id": str(manifest.collection_id),
                "title": manifest.title,
                "manifest_hash": manifest.manifest_version.hash,
                "complete": True,
                "items": [
                    {
                        "path": "Knowledge Base/Records/Accounts/Entries/one.md",
                        "key": "one",
                        "values": {
                            "tags": [
                                "studio-licence",
                                "studio-licence",
                                "Studio Licence",
                            ]
                        },
                    }
                ],
            }
        }
    }

    target = due_state.routing_targets(tmp_path, payload=payload)[0]

    assert "studio" not in target.claims
    assert "licence" not in target.claims


@pytest.mark.parametrize("providers, claimed", [(12, True), (13, False)])
def test_a_text_field_with_more_values_than_a_vocabulary_claims_none_of_them(
    tmp_path: Path, providers: int, claimed: bool
) -> None:
    """Counting stops early for free text. Stopped a value too soon, free text would read as a short vocabulary
    and its words would route pages here, and a vocabulary of just the allowed size would lose a claim."""
    manifest = collections.load_manifest(tmp_path, _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS))
    names = [f"provider{chr(ord('a') + index // 2) * 3}" for index in range(2 * providers)]
    payload = {
        "claims": {
            manifest.path: {
                "manifest_hash": manifest.manifest_version.hash,
                "complete": True,
                "items": [
                    {"path": f"Knowledge Base/Records/Accounts/Entries/{index}.md", "values": {"provider": name}}
                    for index, name in enumerate(names)
                ],
            }
        }
    }

    target = due_state.routing_targets(tmp_path, payload=payload)[0]

    assert (set(names) <= target.claims) is claimed
    assert target.claims.isdisjoint(names) is not claimed


def test_compiled_page_routing_uses_title_page_tags_and_unit_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _target(
        "Knowledge Base/Records/Accounts/_collection.md",
        {"subscriptions", "account", "alpha"},
        match={"tags": frozenset({"subscription"})},
    )
    state = SimpleNamespace(
        title="Account update",
        frontmatter={"tags": ["subscriptions"]},
        document=SimpleNamespace(
            units=(SimpleNamespace(tags=("account-alpha", "billing")),)
        ),
    )
    monkeypatch.setattr(due_state, "routing_targets", lambda *_args, **_kwargs: [target])

    advisory = semantic_writes._records_routing(tmp_path, state)

    assert advisory is not None
    assert advisory["collection"] == target.collection
    assert advisory["matched_terms"] == ["account", "alpha", "subscription"]


def test_routing_analysis_failure_is_absent_and_never_becomes_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = SimpleNamespace(title="Account update", frontmatter={}, document=None)

    def raising(*args: object, **kwargs: object) -> None:
        raise RuntimeError("routing unavailable")

    monkeypatch.setattr(due_state, "routing_targets", raising)

    assert semantic_writes._records_routing(tmp_path, state) is None


def test_mutation_terminal_projects_one_valid_records_routing_without_changing_terminal() -> None:
    raw = {
        "path": "Knowledge Base/Notes/Insights/account-update.md",
        "warnings": [],
        "records_routing": {
            "collection": MANIFEST_PATH,
            "title": "Account status ledger",
            "matched_terms": ["account", "subscriptions"],
            "natural_key": ["account", "effective_on"],
            "strength": "strong",
        },
    }
    terminal = mutation_terminal.committed_terminal(
        raw,
        request_id="33333333-3333-4333-8333-333333333333",
        receipt_id="receipt-claims",
        idempotency_key="claims-key",
    )

    compact = mutation_terminal.project_terminal(terminal)
    operational = mutation_terminal.project_terminal(terminal, "full")["diagnostics"]["operational"]

    assert compact["records_routing"] == raw["records_routing"]
    assert compact["path"] == raw["path"]
    assert operational["state"] == "committed"
    assert operational["mutated"] is True
    assert operational["warnings_count"] == 0


@pytest.mark.parametrize(
    "invalid",
    [
        {"collection": MANIFEST_PATH, "title": "Ledger"},
        {
            "collection": MANIFEST_PATH,
            "title": "Ledger",
            "matched_terms": [f"term-{index}" for index in range(7)],
            "natural_key": ["account"],
            "strength": "strong",
        },
        {
            "collection": "Knowledge Base/Records/Hidden/item.md",
            "title": "Ledger",
            "matched_terms": ["account", "subscriptions"],
            "natural_key": ["account"],
            "strength": "numeric",
        },
        {
            "collection": MANIFEST_PATH,
            "title": "Ledger",
            "matched_terms": ["account", "subscriptions"],
            "natural_key": ["account"],
            "strength": ["strong"],
        },
    ],
)
def test_mutation_terminal_drops_malformed_records_routing(invalid: dict[str, object]) -> None:
    terminal = mutation_terminal.committed_terminal(
        {"path": "Knowledge Base/Notes/Insights/account-update.md", "records_routing": invalid},
        request_id="33333333-3333-4333-8333-333333333333",
        receipt_id=None,
        idempotency_key=None,
    )

    assert "records_routing" not in mutation_terminal.project_terminal(terminal)


def test_evidence_preserve_routes_sidecar_title_tags_and_description_after_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import commands

    seen: list[str] = []
    seen_facets: list[object] = []

    def route(_root: Path, terms: list[str], facets: object = None) -> dict[str, object]:
        seen.extend(terms)
        seen_facets.append(facets)
        return {
            "collection": MANIFEST_PATH,
            "title": "Warranty ledger",
            "matched_terms": ["receipt", "warranty"],
            "natural_key": ["item", "purchased_on"],
            "strength": "moderate",
        }

    # A folder without any page counts as not connected, and takes no save.
    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base/index.md").write_text("# Knowledge Base\n", encoding="utf-8")
    monkeypatch.setattr(semantic_writes, "_records_routing_from_terms", route)

    result = commands.op_preserve(
        tmp_path,
        scope="Home Warranty",
        category="Receipts",
        filename="vacuum.txt",
        content="raw receipt",
        description="Receipt for the vacuum warranty",
    )

    assert result["records_routing"]["collection"] == MANIFEST_PATH
    assert seen == [
        "Evidence: vacuum.txt",
        "evidence",
        "home-warranty",
        "receipts",
        "Receipt for the vacuum warranty",
    ]
    # The sidecar's own facets, so `claims.match` decides it as the recompute will.
    assert seen_facets == [
        {"type": ["source"], "tags": ["evidence", "home-warranty", "receipts"]}
    ]
    assert (tmp_path / result["sidecar_path"]).exists()


@pytest.mark.parametrize("disposition", ["quiet", "off"])
def test_observation_disposition_suppresses_compiled_and_evidence_routing_delivery(
    tmp_path: Path, disposition: str
) -> None:
    from evermatter import commands, review_state

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base/log.md").write_text("# Activity\n", encoding="utf-8")
    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    due_state.reconcile(tmp_path)
    review_state.ReviewStateStore(tmp_path).set_disposition(
        "unreflected_observations",
        disposition,
        why="intentional: routing is understood",
    )

    compiled = commands.op_note(
        tmp_path,
        content=(
            "## Observations\n\n"
            "- [account] Subscription state changed #subscriptions ^quiet-route\n"
        ),
        note_type="insight",
        title="Account subscription update",
        sources=[],
        tags=["account", "subscriptions"],
        status="active",
    )
    evidence = commands.op_preserve_evidence(
        tmp_path,
        scope="Account subscriptions",
        category="Receipts",
        filename="quiet-account.txt",
        content="Account subscription state changed.",
        description="Account subscription receipt",
    )

    assert "records_routing" not in compiled
    assert "records_routing" not in evidence
    tracked = due_state.load(tmp_path)["categories"]["unreflected_observations"]
    assert compiled["path"] in tracked
    assert evidence["sidecar_path"] in tracked


def _write_observation(tmp_path: Path) -> tuple[str, str]:
    relative = "Knowledge Base/Notes/Insights/account-observation.md"
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    # The note is one written before the writer changed: it holds `exomem_id`. The ref that the
    # system serves for it is in the emitted scheme all the same.
    page_ref = "evermatter://memory/44444444-4444-4444-8444-444444444444"
    path.write_text(
        "---\n"
        "type: insight\n"
        "exomem_id: 44444444-4444-4444-8444-444444444444\n"
        "title: Account subscription changed\n"
        "created: 2026-09-01\n"
        "updated: 2026-09-01\n"
        "status: active\n"
        "tags: [account, subscriptions]\n"
        "sources: []\n"
        "---\n\n"
        "## Observations\n\n"
        "- [account] Subscription cancelled #subscriptions ^change\n",
        encoding="utf-8",
    )
    return relative, page_ref


def test_observation_delta_opens_pending_then_serves_after_exact_grace(
    tmp_path: Path,
) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS),
    )
    due_state.reconcile(tmp_path, today=dt.date(2026, 9, 1))
    path, page_ref = _write_observation(tmp_path)
    observed_at = dt.datetime(2026, 9, 1, 15, 30, tzinfo=dt.UTC)
    routing = {
        "collection": manifest.path,
        "title": manifest.title,
        "matched_terms": ["account", "subscriptions"],
        "natural_key": list(manifest.schema.natural_key),
        "strength": "strong",
        "matched_predicates": PREDICATES,
    }

    due_state.apply_observation_write_delta(
        tmp_path,
        path=path,
        observation_ref=page_ref,
        terms=["account", "subscriptions", "cancelled"],
        facets=FACETS,
        routing=routing,
        observed_at=observed_at,
    )

    projection = due_state.state_path(tmp_path)
    before = projection.stat()
    unchanged = due_state.apply_observation_write_delta(
        tmp_path,
        path=path,
        observation_ref=page_ref,
        terms=["account", "subscriptions", "cancelled"],
        facets=FACETS,
        routing=routing,
        observed_at=observed_at,
    )
    after = projection.stat()
    assert unchanged is None
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)

    stored = due_state.load(tmp_path)["categories"]["unreflected_observations"][path]
    assert stored["open"] == []
    assert stored["pending"][0]["due_at"] == "2026-09-02T15:30:00+00:00"
    assert due_state.served_entries(
        tmp_path, now=observed_at + dt.timedelta(hours=23, minutes=59)
    ) == []
    served = due_state.served_entries(
        tmp_path, now=observed_at + dt.timedelta(hours=24)
    )
    assert [row["category"] for row in served] == ["unreflected_observations"]
    component = stored["pending"][0]["component"]
    assert component["collection_id"] == str(manifest.collection_id)
    assert component["observation_ref"] == page_ref


def test_a_decision_about_a_whole_declaration_holds_across_releases(tmp_path: Path) -> None:
    """A change to the matched words or the proof brings back every entry that the owner dismissed."""
    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    path, _ = _write_observation(tmp_path)

    projection = due_state.reconcile(tmp_path, now=dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC))

    (entry,) = projection["categories"]["unreflected_observations"][path]["open"]
    # Both values come from the release before shared words stopped making suggestions.
    assert (entry["item_id"], entry["fingerprint"]) == (
        "9d0e74b78dbacc0402d6c5b9", "c92cdb00238ff9bd7aca835c"
    )


def test_unrouted_observation_removes_its_stale_bucket_then_leaves_state_untouched(
    tmp_path: Path,
) -> None:
    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    path, page_ref = _write_observation(tmp_path)
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)
    snapshot = due_state._load_shared(tmp_path)
    before = due_state.load(tmp_path)
    assert path in before["categories"]["unreflected_observations"]

    due_state.apply_observation_write_delta(
        tmp_path, path=path, observation_ref=page_ref, terms=[], routing=None, observed_at=now
    )

    assert path not in due_state.load(tmp_path)["categories"]["unreflected_observations"]
    assert snapshot == before
    projection = due_state.state_path(tmp_path)
    emission = due_state.emission_path(tmp_path)
    persisted = (projection.stat(), emission.stat())
    unchanged = due_state.apply_observation_write_delta(
        tmp_path, path=path, observation_ref=page_ref, terms=[], routing=None, observed_at=now
    )
    assert unchanged is None
    assert (projection.stat(), emission.stat()) == persisted


def test_observation_fingerprint_changes_when_matched_terms_grow() -> None:
    base = {
        "collection": MANIFEST_PATH,
        "collection_id": "11111111-1111-4111-8111-111111111111",
        "collection_title": "Account status ledger",
        "page_path": "Knowledge Base/Notes/Insights/account.md",
        "observation_ref": "exomem://memory/44444444-4444-4444-8444-444444444444",
        "terms": ["account", "subscriptions", "cancelled"],
        "observed_at": "2026-09-01T15:30:00+00:00",
    }
    first = audit.unreflected_observation_component(
        base, ["account", "subscriptions"]
    )
    second = audit.unreflected_observation_component(
        base, ["account", "cancelled", "subscriptions"]
    )

    assert first.meta["signal_version"] != second.meta["signal_version"]
    assert first.meta["review_partition"] == base["collection_id"]
    assert second.component["matched_terms"] == ["account", "cancelled", "subscriptions"]


# A record written before the emitted scheme changed cites the page as `exomem://...`; a newer
# one as `evermatter://...`. Either settles the observation.
@pytest.mark.parametrize(
    "settlement", ["link", "link_in_the_new_scheme", "natural_key", "nfkc_natural_key"]
)
def test_record_delta_settles_only_its_claimed_observation_family(
    tmp_path: Path, settlement: str
) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS),
    )
    path, page_ref = _write_observation(tmp_path)
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, today=now.date(), now=now)
    assert due_state.load(tmp_path)["categories"]["unreflected_observations"][path][
        "open"
    ]
    link = {
        "link": page_ref.replace("evermatter://", "exomem://"),
        "link_in_the_new_scheme": page_ref.replace("exomem://", "evermatter://"),
    }.get(settlement)
    account = {
        "link": "account-alpha",
        "link_in_the_new_scheme": "account-alpha",
        "natural_key": "account",
        "nfkc_natural_key": "ａｃｃｏｕｎｔ",
    }[settlement]
    values = {
        "account": account,
        "effective_on": "2026-09-03",
        "status": "active",
        "provider": "Provider Alpha",
        "tags": ["subscriptions"],
        "sources": [link] if link else [],
    }
    record_path = _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222229",
        account=account,
        effective_on="2026-09-03",
        status="active",
        provider="Provider Alpha",
        tags=["subscriptions"],
        sources=[link] if link else [],
    )

    due_state.apply_record_write_delta(
        tmp_path,
        manifest,
        path=record_path,
        key="22222222-2222-4222-8222-222222222229",
        values=values,
        today=now.date(),
    )

    internal = due_state.load(tmp_path)["categories"]["unreflected_observations"][
        path
    ]["open"][0]
    expected_support: dict[str, object] = (
        {"support": "link"}
        if link
        else {"support": "natural_key", "terms": ["account"]}
    )
    assert internal["component"]["reflecting_records"] == [
        {
            "path": record_path,
            "key": "22222222-2222-4222-8222-222222222229",
            **expected_support,
        }
    ]
    assert not [
        row
        for row in due_state.served_entries(tmp_path, now=now)
        if row["category"] == "unreflected_observations"
    ]


def test_a_retracted_record_no_longer_reflects_its_observation(tmp_path: Path) -> None:
    """Defect: the row left its collection, and the observation that only it logged stayed settled."""
    manifest = collections.load_manifest(tmp_path, _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS))
    path, page_ref = _write_observation(tmp_path)
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)
    before = due_state.load(tmp_path)
    row = {"path": "Knowledge Base/Records/Accounts/Entries/a.md", "key": "22222222-2222-4222-8222-222222222229"}
    values = {"account": "account-alpha", "effective_on": "2026-09-03", "status": "active",
              "provider": "Provider Alpha", "tags": ["subscriptions"], "sources": [page_ref]}

    def reflecting():
        entry = due_state.load(tmp_path)["categories"]["unreflected_observations"][path]["open"][0]
        return entry["component"].get("reflecting_records") or []

    due_state.apply_record_write_delta(tmp_path, manifest, **row, values=values, today=now.date())
    assert len(reflecting()) == 1
    due_state.apply_record_write_delta(tmp_path, manifest, **row, values=None, previous=values, today=now.date())

    assert reflecting() == []
    assert due_state.load(tmp_path)["claims"][str(manifest.path)] == before["claims"][str(manifest.path)]


@pytest.mark.parametrize("then", ["an update", "a retraction", "a rebuild"])
def test_a_log_row_held_under_its_former_bulk_path_is_replaced_by_its_next_write(tmp_path: Path, then: str) -> None:
    """Defect: an earlier bulk write recorded a log's row under `Log.md#<key>`. A later write of the row names the log
    alone, so it left that entry beside its own."""
    manifest = collections.load_manifest(tmp_path, _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS))
    path, page_ref = _write_observation(tmp_path)
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)
    log, key = "Knowledge Base/Records/Accounts/Log.md", "22222222-2222-4222-8222-222222222229"
    values = {"account": "account-alpha", "effective_on": "2026-09-03", "status": "active",
              "provider": "Provider Alpha", "tags": ["subscriptions"], "sources": [page_ref]}
    other = {"path": f"{log}#another", "key": "another", "values": values}
    due_state.apply_record_write_delta(tmp_path, manifest, **other, today=now.date())
    due_state.apply_record_write_delta(tmp_path, manifest, path=f"{log}#{key}", key=key, values=values,
                                       today=now.date())

    def held():
        payload = due_state.load(tmp_path)
        entry = payload["categories"]["unreflected_observations"][path]["open"][0]
        return [sorted(row["path"] for row in rows) for rows in (
            payload["claims"][str(manifest.path)]["items"], entry["component"].get("reflecting_records") or [])]

    assert held() == [[f"{log}#{key}", other["path"]]] * 2
    if then == "a rebuild":
        due_state.reconcile(tmp_path, now=now)
        assert held() == [[], []]  # no row is in the collection itself
        return
    due_state.apply_record_write_delta(tmp_path, manifest, path=log, key=key, today=now.date(), previous=values,
                                       values=values if then == "an update" else None)

    assert held() == [([log] if then == "an update" else []) + [other["path"]]] * 2


def test_record_delta_does_not_settle_on_one_natural_key_token(
    tmp_path: Path,
) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS),
    )
    path, _page_ref = _write_observation(tmp_path)
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)

    due_state.apply_record_write_delta(
        tmp_path,
        manifest,
        path="Knowledge Base/Records/Accounts/Entries/unrelated.md",
        key="22222222-2222-4222-8222-222222222228",
        values={
            "account": "account-unrelated",
            "effective_on": "2026-09-03",
            "status": "active",
            "provider": "Provider Beta",
            "tags": [],
            "sources": [],
        },
        today=now.date(),
    )

    assert due_state.load(tmp_path)["categories"]["unreflected_observations"][path][
        "open"
    ]


def test_reconcile_uses_latest_observation_timestamp_for_lookback_and_grace(
    tmp_path: Path,
) -> None:
    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    path, _page_ref = _write_observation(tmp_path)
    page = tmp_path / path
    page.write_text(
        page.read_text(encoding="utf-8")
        .replace("created: 2026-09-01", "created: 2025-01-01")
        .replace("updated: 2026-09-01", "updated: 2026-09-12T11:00:00Z"),
        encoding="utf-8",
    )
    now = dt.datetime(2026, 9, 12, 12, tzinfo=dt.UTC)

    projection = due_state.reconcile(tmp_path, now=now)

    bucket = projection["categories"]["unreflected_observations"][path]
    assert bucket["open"] == []
    assert bucket["pending"][0]["due_at"] == "2026-09-13T11:00:00+00:00"


def test_attention_keeps_observations_quiet_until_exact_grace(
    tmp_path: Path,
) -> None:
    from evermatter import attention

    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    path, _page_ref = _write_observation(tmp_path)
    page = tmp_path / path
    page.write_text(
        page.read_text(encoding="utf-8")
        .replace("created: 2026-09-01", "created: 2026-09-12T11:00:00Z")
        .replace("updated: 2026-09-01", "updated: 2026-09-12T11:00:00Z"),
        encoding="utf-8",
    )

    pending = attention.attention(
        tmp_path,
        categories=["unreflected_observations"],
        now=dt.datetime(2026, 9, 13, 10, 59, tzinfo=dt.UTC),
        record_surfacing=False,
    )
    due = attention.attention(
        tmp_path,
        categories=["unreflected_observations"],
        now=dt.datetime(2026, 9, 13, 11, tzinfo=dt.UTC),
        record_surfacing=False,
    )

    assert pending.items == []
    assert [category for item in due.items for category in item.categories] == [
        "unreflected_observations"
    ]


def test_reconcile_retains_tracked_observation_beyond_discovery_horizon(
    tmp_path: Path,
) -> None:
    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    path, _page_ref = _write_observation(tmp_path)
    first_now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=first_now)

    later = due_state.reconcile(tmp_path, now=first_now + dt.timedelta(days=100))

    assert later["categories"]["unreflected_observations"][path]["open"]


def test_reconcile_heals_observation_after_linking_record_is_written(tmp_path: Path) -> None:
    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    path, page_ref = _write_observation(tmp_path)
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)

    before = due_state.reconcile(tmp_path, now=now)
    assert before["categories"]["unreflected_observations"][path]["open"]
    _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222229",
        account="account-alpha",
        effective_on="2026-09-03",
        status="active",
        provider="Provider Alpha",
        tags=["subscriptions"],
        sources=[page_ref],
    )

    after = due_state.reconcile(tmp_path, now=now)

    entries = after["categories"]["unreflected_observations"][path]["open"]
    assert entries[0]["component"]["reflecting_records"] == [
        {
            "path": (
                "Knowledge Base/Records/Accounts/Entries/"
                "22222222-2222-4222-8222-222222222229.md"
            ),
            "key": "22222222-2222-4222-8222-222222222229",
            "support": "link",
        }
    ]
    assert not [
        row
        for row in due_state.served_entries(tmp_path, now=now)
        if row["category"] == "unreflected_observations"
    ]


def test_observation_rewrite_preserves_link_reflection_without_records_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims=f"claims:\n  terms: [account, subscriptions, billing]\n{OBSERVED}"),
    )
    path, page_ref = _write_observation(tmp_path)
    _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222229",
        account="account-alpha",
        effective_on="2026-09-03",
        status="active",
        provider="Provider Alpha",
        tags=["subscriptions"],
        sources=[page_ref],
    )
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)

    monkeypatch.setattr(
        record_formats,
        "load_adapter",
        lambda *_args, **_kwargs: pytest.fail("observation delta rescanned Records"),
    )
    due_state.apply_observation_write_delta(
        tmp_path,
        path=path,
        observation_ref=page_ref,
        terms=["billing", "subscriptions"],
        facets=FACETS,
        routing={
            "collection": manifest.path,
            "matched_terms": ["billing", "subscriptions"],
            "matched_predicates": PREDICATES,
        },
        observed_at=now,
    )

    assert not [
        row
        for row in due_state.served_entries(
            tmp_path, now=now + dt.timedelta(hours=25)
        )
        if row["category"] == "unreflected_observations"
    ]


def test_observation_rewrite_revalidates_key_only_reflection_against_new_terms(
    tmp_path: Path,
) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims=f"claims:\n  terms: [account, subscriptions, billing]\n{OBSERVED}"),
    )
    path, page_ref = _write_observation(tmp_path)
    _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222229",
        account="account",
        effective_on="2026-09-03",
        status="active",
        provider="Provider Alpha",
        tags=["subscriptions"],
        sources=[],
    )
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)

    due_state.apply_observation_write_delta(
        tmp_path,
        path=path,
        observation_ref=page_ref,
        terms=["billing", "subscriptions"],
        facets=FACETS,
        routing={
            "collection": manifest.path,
            "matched_terms": ["billing", "subscriptions"],
            "matched_predicates": PREDICATES,
        },
        observed_at=now,
    )

    served = due_state.served_entries(
        tmp_path, now=now + dt.timedelta(hours=25)
    )
    assert [
        row["category"] for row in served
        if row["category"] == "unreflected_observations"
    ] == ["unreflected_observations"]


def test_private_reflecting_record_does_not_suppress_visible_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import egress

    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    observation_path, page_ref = _write_observation(tmp_path)
    record_path = _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222229",
        account="account-alpha",
        effective_on="2026-09-03",
        status="active",
        provider="Provider Alpha",
        tags=["subscriptions"],
        sources=[page_ref],
    )
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)
    assert not due_state.served_entries(tmp_path, now=now)

    def keep(path: str) -> bool:
        return path != record_path

    monkeypatch.setattr(
        egress, "release_walk_filter", lambda *_args, **_kwargs: keep
    )
    monkeypatch.setattr(audit, "_release_filter", lambda _root: keep)

    served = due_state.served_entries(tmp_path, now=now)
    scoped_audit = audit.audit(
        tmp_path, categories=["unreflected_observations"], now=now
    )
    coverage = due_state.collection_observation_coverage(
        tmp_path, MANIFEST_PATH, authorize_path=keep, now=now
    )
    assert [row["path"] for row in served] == [observation_path]
    assert [finding.path for finding in scoped_audit.findings] == [observation_path]
    assert coverage["unreflected"] == [page_ref]


def test_inspecting_one_collection_asks_about_no_observation_of_another(tmp_path: Path) -> None:
    """Two collections, each with an open observation. Inspecting one looked up the review refs
    of every observation in the vault, and asked the authorizer about each of their pages, so
    one collection's inspection grew with every other collection's observations."""
    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    _, page_ref = _write_observation(tmp_path)
    other_manifest = "Knowledge Base/Records/Vehicles/_collection.md"
    (tmp_path / other_manifest).parent.mkdir(parents=True)
    (tmp_path / other_manifest).write_text(
        _manifest(claims="claims:\n  terms: [vehicle, servicing]\n  match:\n    tags: [servicing]\n")
        .replace("11111111-1111-4111-8111-111111111111", "55555555-5555-4555-8555-555555555555")
        .replace("Account status ledger", "Vehicle service ledger"),
        encoding="utf-8",
    )
    (tmp_path / other_manifest).parent.joinpath("Entries").mkdir()
    other_observation = "Knowledge Base/Notes/Insights/vehicle-observation.md"
    (tmp_path / other_observation).write_text(
        "---\n"
        "type: insight\n"
        "exomem_id: 66666666-6666-4666-8666-666666666666\n"
        "title: Vehicle servicing booked\n"
        "created: 2026-09-01\n"
        "updated: 2026-09-01\n"
        "status: active\n"
        "tags: [vehicle, servicing]\n"
        "sources: []\n"
        "---\n\n"
        "## Observations\n\n"
        "- [vehicle] Servicing booked #servicing ^booking\n",
        encoding="utf-8",
    )
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)
    other_ref = "evermatter://memory/66666666-6666-4666-8666-666666666666"
    assert due_state.collection_observation_coverage(
        tmp_path, other_manifest, authorize_path=lambda _path: True, now=now
    )["unreflected"] == [other_ref], "the other collection must hold an observation for this check to mean anything"
    asked: list[str] = []

    def authorize(path: str) -> bool:
        asked.append(path)
        return True

    coverage = due_state.collection_observation_coverage(tmp_path, MANIFEST_PATH, authorize_path=authorize, now=now)

    assert coverage["unreflected"] == [page_ref]
    assert other_observation not in asked, "inspecting one collection asked about another collection's observation"


@pytest.mark.parametrize("support", ["natural_key", "link"])
def test_scoped_serving_revalidates_reflection_against_visible_derived_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, support: str
) -> None:
    from evermatter.governance import egress

    _write_manifest(tmp_path, claims=f"claims:\n  terms: [billing, subscriptions]\n{OBSERVED}")
    observation_path, page_ref = _write_observation(tmp_path)
    observation = tmp_path / observation_path
    observation.write_text(
        observation.read_text(encoding="utf-8")
        .replace(
            "tags: [account, subscriptions]",
            "tags: [account, subscriptions, billing]",
        )
        .replace("#subscriptions ^change", "#subscriptions #billing ^change"),
        encoding="utf-8",
    )
    visible_record = _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222227",
        account="account",
        effective_on="2026-09-02",
        status="active",
        provider="Provider Alpha",
        tags=["billing", "subscriptions"],
        sources=[page_ref] if support == "link" else [],
    )
    hidden_record = _write_item(
        tmp_path,
        record_id="22222222-2222-4222-8222-222222222228",
        account="account",
        effective_on="2026-09-03",
        status="active",
        provider="Provider Beta",
        tags=["billing", "subscriptions"],
        sources=[],
    )
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)

    def keep(path: str) -> bool:
        return path != hidden_record

    monkeypatch.setattr(
        egress, "release_walk_filter", lambda *_args, **_kwargs: keep
    )
    monkeypatch.setattr(audit, "_release_filter", lambda _root: keep)

    served = [
        row
        for row in due_state.served_entries(tmp_path, now=now)
        if row["category"] == "unreflected_observations"
    ]
    scoped = audit.audit(
        tmp_path, categories=["unreflected_observations"], now=now
    ).findings

    assert (len(served), len(scoped)) == (
        (1, 1) if support == "natural_key" else (0, 0)
    )
    assert visible_record != hidden_record


def test_observation_family_membership_controls_write_time_maintenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS),
    )
    path, page_ref = _write_observation(tmp_path)
    due_state.reconcile(tmp_path, now=dt.datetime(2026, 9, 1, 12, tzinfo=dt.UTC))
    monkeypatch.setattr(
        due_state,
        "STRUCTURED_DELTA_CATEGORIES",
        tuple(
            category
            for category in due_state.STRUCTURED_DELTA_CATEGORIES
            if category != "unreflected_observations"
        ),
    )

    assert (
        due_state.apply_observation_write_delta(
            tmp_path,
            path=path,
            observation_ref=page_ref,
            terms=["account", "subscriptions"],
            routing={
                "collection": manifest.path,
                "title": manifest.title,
                "matched_terms": ["account", "subscriptions"],
                "natural_key": list(manifest.schema.natural_key),
                "strength": "moderate",
            },
            observed_at=dt.datetime(2026, 9, 1, 12, tzinfo=dt.UTC),
        )
        is None
    )


def _candidate_rows() -> list[dict[str, object]]:
    return [
        {
            "page": f"Knowledge Base/Notes/Insights/studio-{index}.md",
            "unit_ref": f"exomem://memory/55555555-5555-4555-8555-55555555555{index}#event",
            "terms": ["studio-licence", "provider-alpha", "workspace-beta"],
            "date": day,
            "text": text,
        }
        for index, (day, text) in enumerate(
            [
                (dt.date(2026, 8, 1), "Purchased a licence for $120"),
                (dt.date(2026, 8, 8), "Renewed the licence"),
                (dt.date(2026, 8, 15), "Cancelled the licence"),
                (dt.date(2026, 8, 22), "Refunded $40"),
            ],
            start=1,
        )
    ]


def test_collection_candidate_detector_is_deterministic_and_bounded() -> None:
    from evermatter import collection_candidate

    rows = _candidate_rows()
    first = collection_candidate.detect(rows)
    second = collection_candidate.detect(list(reversed(rows)))

    assert first == second
    studio = next(item for item in first if item.term == "studio-licence")
    assert studio.strength == "moderate"
    assert studio.domain_terms == (
        "studio-licence",
        "provider-alpha",
        "workspace-beta",
    )
    assert len(studio.evidence_units) == 4
    assert len(studio.domain_terms) <= collection_candidate.MAX_DOMAIN_TERMS
    assert len(studio.evidence_units) <= collection_candidate.MAX_EVIDENCE_UNITS


@pytest.mark.parametrize("mutation", ["single_page", "same_day", "no_state"])
def test_collection_candidate_detector_keeps_threshold_twins_quiet(mutation: str) -> None:
    from evermatter import collection_candidate

    rows = _candidate_rows()
    if mutation == "single_page":
        rows = [{**row, "page": "Knowledge Base/Notes/Insights/one.md"} for row in rows]
    elif mutation == "same_day":
        rows = [{**row, "date": dt.date(2026, 8, 1)} for row in rows]
    else:
        rows = [{**row, "text": "A durable contextual note"} for row in rows]

    assert collection_candidate.detect(rows) == []


def test_collection_candidate_detector_excludes_already_claimed_term() -> None:
    from evermatter import collection_candidate

    findings = collection_candidate.detect(
        _candidate_rows(), covered_terms={"studio-licence"}
    )

    assert all(item.term != "studio-licence" for item in findings)


def _write_candidate_pages(tmp_path: Path, *, domain: str = "studio-licence") -> None:
    notes = tmp_path / "Knowledge Base/Notes/Insights"
    notes.mkdir(parents=True, exist_ok=True)
    studio = domain == "studio-licence"
    stem = "studio" if studio else domain
    identities = "#provider-alpha #workspace-beta" if studio else f"#{domain}-vendor #{domain}-site"
    digit = "5" if studio else "6"
    for index, row in enumerate(_candidate_rows(), start=1):
        (notes / f"{stem}-{index}.md").write_text(
            "---\n"
            "type: insight\n"
            f"exomem_id: 55555555-5555-4555-8555-5555555555{digit}{index}\n"
            f"title: {stem.replace('-', ' ').capitalize()} event {index}\n"
            f"created: {row['date'].isoformat()}\n"
            f"updated: {row['date'].isoformat()}\n"
            "status: active\n"
            f"tags: [{domain}]\n"
            "sources: []\n"
            "---\n\n"
            "## Observations\n\n"
            f"- [purchase] {row['text']} #{domain} {identities} ^event\n",
            encoding="utf-8",
        )


def test_candidate_audit_projects_subject_metadata_and_resolves_by_claims(
    tmp_path: Path,
) -> None:
    _write_candidate_pages(tmp_path)

    report = audit.audit(tmp_path, categories=["collection_candidate"])
    # Terms carried by exactly the same units are one domain and one finding.
    (studio,) = [
        finding
        for finding in report.findings
        if "studio-licence" in finding.meta["domain_terms"]
    ]
    term = studio.meta["review_partition"]
    assert set(studio.meta["domain_terms"]) == {
        "studio-licence",
        "provider-alpha",
        "workspace-beta",
    }
    assert len(studio.meta["evidence_units"]) == 4
    projection = due_state.reconcile(tmp_path)
    entries = [
        entry
        for bucket in projection["categories"]["collection_candidate"].values()
        for entry in bucket["open"]
    ]
    projected = next(entry for entry in entries if entry["component"]["term"] == term)
    assert projected["meta"]["domain_terms"] == studio.meta["domain_terms"]
    assert projected["component"]["evidence_units"] == studio.meta["evidence_units"]

    _write_manifest(tmp_path, claims="claims:\n  terms: [studio licence]\n")

    healed = due_state.reconcile(tmp_path)
    assert not [
        entry
        for bucket in healed["categories"]["collection_candidate"].values()
        for entry in bucket["open"]
    ]


def test_a_write_delta_saves_the_projection_without_rewriting_its_candidates(
    tmp_path: Path,
) -> None:
    # Candidates were 97% of a large vault's projection, and every write delta that
    # saved the projection rewrote and fsynced them although only reconcile changes them.
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS),
    )
    _write_candidate_pages(tmp_path)
    path, page_ref = _write_observation(tmp_path)
    reconciled = due_state.reconcile(tmp_path, today=dt.date(2026, 9, 1))
    assert reconciled["categories"]["collection_candidate"]
    candidates = due_state.side_path(tmp_path)
    main = due_state.state_path(tmp_path)
    side_before, main_before = candidates.stat(), main.stat()

    due_state.apply_observation_write_delta(
        tmp_path,
        path=path,
        observation_ref=page_ref,
        terms=["account", "subscriptions", "cancelled"],
        routing={
            "collection": manifest.path,
            "title": manifest.title,
            "matched_terms": ["account", "subscriptions"],
            "natural_key": list(manifest.schema.natural_key),
            "strength": "moderate",
        },
        observed_at=dt.datetime(2026, 9, 1, 15, 30, tzinfo=dt.UTC),
    )

    assert main.stat().st_ino != main_before.st_ino
    side_after = candidates.stat()
    assert (side_after.st_ino, side_after.st_mtime_ns) == (
        side_before.st_ino,
        side_before.st_mtime_ns,
    )
    due_state.reset_serve_cache()
    reread = due_state.load(tmp_path)["categories"]
    assert reread["collection_candidate"] == reconciled["categories"]["collection_candidate"]
    assert reread["unreflected_observations"][path]["pending"]


def test_a_projection_whose_candidates_file_is_missing_is_rebuilt_not_read_as_empty(
    tmp_path: Path,
) -> None:
    _write_candidate_pages(tmp_path)
    assert due_state.reconcile(tmp_path)["categories"]["collection_candidate"]

    due_state.side_path(tmp_path).unlink()
    due_state.reset_serve_cache()

    assert due_state.load(tmp_path) is None


def test_candidate_is_opt_in_for_attention_but_registered_for_due_state(tmp_path: Path) -> None:
    from evermatter import attention, review_state

    _write_candidate_pages(tmp_path)

    assert "collection_candidate" not in {
        category
        for item in attention.attention(tmp_path, record_surfacing=False).items
        for category in item.categories
    }
    explicit = attention.attention(
        tmp_path, categories=["collection_candidate"], record_surfacing=False
    )
    assert any("collection_candidate" in item.categories for item in explicit.items)
    assert "collection_candidate" in review_state.registered_families()
    assert "collection_candidate" in due_state.PROJECTION_CATEGORIES
    assert "collection_candidate" not in due_state.DELTA_CATEGORIES


def test_candidate_serve_recomposes_when_representative_page_is_withheld(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import egress

    _write_candidate_pages(tmp_path)
    due_state.reconcile(tmp_path)
    hidden = "Knowledge Base/Notes/Insights/studio-1.md"
    monkeypatch.setattr(
        egress,
        "release_walk_filter",
        lambda *_args, **_kwargs: lambda path: path != hidden,
    )

    filtered = [
        row
        for row in due_state.served_entries(tmp_path)
        if row["category"] == "collection_candidate"
    ]

    monkeypatch.undo()
    (tmp_path / hidden).unlink()
    due_state.reconcile(tmp_path)
    absent = [
        row
        for row in due_state.served_entries(tmp_path)
        if row["category"] == "collection_candidate"
    ]
    assert filtered == absent
    assert filtered
    assert all(row["path"] != hidden for row in filtered)


def test_carrier_reuses_projection_and_routing_within_each_audience_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance import egress

    _write_candidate_pages(tmp_path)
    _write_candidate_pages(tmp_path, domain="garden-lease")
    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    _write_observation(tmp_path)
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)
    original_load = due_state.load
    original_targets = due_state.routing_targets
    calls = {"load": 0, "routing": 0}

    def load(*args, **kwargs):
        calls["load"] += 1
        return original_load(*args, **kwargs)

    def targets(*args, **kwargs):
        calls["routing"] += 1
        return original_targets(*args, **kwargs)

    monkeypatch.setattr(due_state, "load", load)
    monkeypatch.setattr(due_state, "routing_targets", targets)
    visible = due_state.served_entries(tmp_path, now=now)
    assert sum(row["category"] == "collection_candidate" for row in visible) >= 2
    assert any(row["category"] == "unreflected_observations" for row in visible)
    # One audience read parses the projection at most once.
    assert calls["load"] <= 1 and calls["routing"] == 1

    monkeypatch.setattr(
        egress,
        "release_walk_filter",
        lambda *_args, **_kwargs: lambda path: path != MANIFEST_PATH,
    )
    calls.update(load=0, routing=0)
    withheld = due_state.served_entries(tmp_path, now=now)
    assert not any(row["category"] == "unreflected_observations" for row in withheld)
    # The projection file is unchanged, so the rebuild reuses its parse.
    assert calls == {"load": 0, "routing": 1}


def test_a_serve_leaves_the_shared_projection_as_the_file_says(tmp_path: Path) -> None:
    # Every read shares one parse per projection file. A serve that changed it
    # would change every later answer until the file is next rewritten.
    _write_candidate_pages(tmp_path)
    _write_candidate_pages(tmp_path, domain="garden-lease")
    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    _write_observation(tmp_path)
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)
    served = due_state.served_entries(tmp_path, now=now)
    assert len({row["path"] for row in served}) > 1
    due_state.served_entries(tmp_path, now=now, paths=frozenset({served[0]["path"]}), recover=False)
    later = now + dt.timedelta(days=1)
    from_shared = due_state.served_entries(tmp_path, now=later)

    due_state.reset_serve_cache()
    assert from_shared == due_state.served_entries(tmp_path, now=later)


def test_collection_coverage_reports_unreflected_and_inventory_count(tmp_path: Path) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS),
    )
    _write_observation(tmp_path)
    due_state.reconcile(tmp_path, now=dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC))

    inspected = record_governance.inspect_collection(tmp_path, manifest)
    inventory = record_governance.inventory_collections(tmp_path)

    assert inspected["coverage"] == {
        "committed": 0,
        "held": 0,
        "unreadable": 0,
        "held_refs": [],
        "unreflected": 1,
        "unreflected_refs": [
            "evermatter://memory/44444444-4444-4444-8444-444444444444"
        ],
        "pending": 0,
        "pending_refs": [],
        "state": "partial",
    }
    row = inventory["collections"][0]
    assert row["unreflected"] == 1


def test_coverage_still_routes_an_observation_with_a_scalar_tag(tmp_path: Path) -> None:
    _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    path, ref = _write_observation(tmp_path)
    now = dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)
    due_state.reconcile(tmp_path, now=now)
    projection = due_state.load(tmp_path)
    (entry,) = projection["categories"]["unreflected_observations"][path]["open"]
    # A scalar tag still matches its declaration even though the batch expects a list.
    entry["component"]["facets"]["tags"] = "subscriptions"
    due_state.save(tmp_path, projection)

    coverage = due_state.collection_observation_coverage(
        tmp_path, MANIFEST_PATH, authorize_path=lambda _: True, now=now
    )
    assert coverage["unreflected"] == [ref]


def test_collection_coverage_lists_recent_observation_as_pending(tmp_path: Path) -> None:
    from evermatter import temporal

    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS),
    )
    path, page_ref = _write_observation(tmp_path)
    stamp = temporal.stamp(temporal.now())
    page = tmp_path / path
    page.write_text(
        page.read_text(encoding="utf-8")
        .replace("created: 2026-09-01", f"created: {stamp}")
        .replace("updated: 2026-09-01", f"updated: {stamp}"),
        encoding="utf-8",
    )
    due_state.reconcile(tmp_path)

    coverage = record_governance.inspect_collection(tmp_path, manifest)["coverage"]

    assert coverage["unreflected"] == 0
    assert coverage["pending"] == 1
    assert coverage["pending_refs"] == [page_ref]
    assert coverage["state"] == "complete"


def test_a_listing_whose_page_comparison_runs_out_of_time_answers_and_names_what_it_did_not_measure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the listing compared every collection with pages and checked no deadline, so a slow comparison
    ran far past the read's deadline and the read then failed as timed out. It now stops in time and names the
    collections it did not compare, whose counts stay null rather than 0."""
    import time

    from evermatter import request_budget

    first = _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS)
    second = tmp_path / "Knowledge Base/Records/Renewals/_collection.md"
    second.parent.mkdir(parents=True)
    second.write_text(
        first.read_text(encoding="utf-8")
        .replace("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222")
        .replace("Account status ledger", "Renewal ledger"),
        encoding="utf-8",
    )
    (second.parent / "Entries").mkdir()
    # A collection that declares no `claims.match` is never compared, so running out of time says nothing of it.
    undeclared = tmp_path / "Knowledge Base/Records/Visits/_collection.md"
    undeclared.parent.mkdir(parents=True)
    undeclared.write_text(
        _manifest()
        .replace("11111111-1111-4111-8111-111111111111", "33333333-3333-4333-8333-333333333333")
        .replace("Account status ledger", "Visit ledger"),
        encoding="utf-8",
    )
    (undeclared.parent / "Entries").mkdir()
    _write_observation(tmp_path)
    due_state.reconcile(tmp_path, now=dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC))
    real = due_state._observation_coverage

    def slow(*args, **kwargs):
        time.sleep(1.5)
        return real(*args, **kwargs)

    monkeypatch.setattr(due_state, "_observation_coverage", slow)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=2.0))
    started = time.monotonic()
    try:
        inventory = record_governance.inventory_collections(tmp_path)
    finally:
        request_budget.reset_current(token)

    assert time.monotonic() - started < 2.0
    unknown = [row["collection_id"] for row in inventory["collections"] if row["unreflected"] is None]
    unmeasured = [identity for identity in unknown if identity != "33333333-3333-4333-8333-333333333333"]
    assert (len(unmeasured), len(unknown), len(inventory["collections"])) == (1, 2, 3)
    assert inventory["coverage_not_measured"]["collection_ids"] == unmeasured
    assert "ran out of time" in inventory["coverage_not_measured"]["next_action"]


def test_stale_claims_projection_makes_coverage_unknown(tmp_path: Path) -> None:
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(tmp_path, claims=ACCOUNT_CLAIMS),
    )
    _write_observation(tmp_path)
    due_state.reconcile(tmp_path, now=dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC))
    manifest_file = tmp_path / manifest.path
    manifest_file.write_text(
        manifest_file.read_text(encoding="utf-8").replace(
            "Account status ledger", "Renamed account status ledger"
        ),
        encoding="utf-8",
    )

    coverage = record_governance.inspect_collection(
        tmp_path, collections.load_manifest(tmp_path, manifest_file)
    )["coverage"]

    assert (coverage["state"], coverage["reason"]) == ("unknown", "incomplete")
    assert coverage["unreflected"] is None and coverage["pending"] is None
    (row,) = record_governance.inventory_collections(tmp_path)["collections"]
    assert row["unreflected"] is None


def test_a_collection_without_a_declaration_never_reports_a_count(tmp_path: Path) -> None:
    """No page is compared with it, and it read as complete, with 0 pages waiting."""
    manifest = collections.load_manifest(
        tmp_path, _write_manifest(tmp_path, claims="claims:\n  terms: [account, subscriptions]\n")
    )
    _write_observation(tmp_path)
    due_state.reconcile(tmp_path, now=dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC))

    def coverage() -> dict[str, object]:
        (row,) = record_governance.inventory_collections(tmp_path)["collections"]
        assert row["unreflected"] is None
        return record_governance.inspect_collection(tmp_path, manifest)["coverage"]

    undeclared = coverage()
    assert (undeclared["state"], undeclared["reason"]) == ("unknown", "no_declaration")
    assert undeclared["unreflected"] is None and undeclared["pending"] is None
    # The answer names the step that ends this state.
    assert "claims.match" in undeclared["next_action"]

    # A held candidate blocks the collection, and the counts stay unknown.
    with pytest.raises(collections.CollectionError):
        records.append_record(tmp_path, manifest.path, item={"unlisted": "x"}, why="an unfit row")
    blocked = coverage()
    assert blocked["state"] == "blocked" and blocked["held"] == 1
    assert blocked["unreflected"] is None and blocked["pending"] is None


def test_describe_state_ledger_example_is_valid_and_teaches_backfill(tmp_path: Path) -> None:
    described = collections.manifest_authoring_contract()
    example = described["examples"]["state_ledger"]
    path = tmp_path / example["manifest_path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    # An example is create input with no fixed id; create writes the id it assigns.
    path.write_text(collections.assign_missing_id(example["manifest_text"])[0], encoding="utf-8")

    manifest = collections.load_manifest(tmp_path, path)

    assert manifest.schema.natural_key == ("identity", "effective_on")
    assert manifest.schema.fields["status"].enum
    assert manifest.schema.fields["observed_precision"].enum == (
        "exact",
        "approximate",
        "inferred",
    )
    assert manifest.schema.fields["sources"].items.type == "link"
    assert "never recorded as exact" in example["backfill_rule"]
    assert "cite the unit or artifact" in example["backfill_rule"]


def test_bootstrap_teaches_routing_candidates_and_collection_confirmation(
    tmp_path: Path,
) -> None:
    from evermatter import commands, envelope

    post_write = commands.op_bootstrap(tmp_path, profile="compact", section="all")["authoring_contract"][
        "post_write"
    ]
    routing = post_write["records_routing"] + " " + post_write["records_routing_handling"]
    candidate = post_write["collection_candidate"]

    assert "served capture disposition" in routing
    assert "held candidate" in routing
    assert "advisory alone" in routing
    assert "describe" in candidate and "validate" in candidate
    assert "one" in candidate and "confirmation" in candidate
    assert "exactly dated" in candidate and "sources" in candidate
    # Collection creation splits: out of bounds or in Planning stays confirm-required, a bounded one is capture.
    # Added fields are capture as well; renaming, retyping or removing a field stays confirm-required.
    confirm_required = " ".join(envelope.CONFIRM_REQUIRED.split())
    assert "out-of-bounds or Planning collection creation" in confirm_required.split(". ")[0]
    assert "bounded collection creation and added fields follow proactive_capture" in confirm_required
    assert "refused" not in envelope.FOUNDER_GATE
    with pytest.raises(ValueError, match="STANDING_DELEGATION_REFUSED"):
        envelope.set_disposition("restructure_execution", "silent")


def test_mcp_facing_collection_claims_journey(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import commands

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base/log.md").write_text("# Activity\n", encoding="utf-8")
    manifest = collections.load_manifest(
        tmp_path,
        _write_manifest(
            tmp_path, claims=ACCOUNT_CLAIMS
        ),
    )
    due_state.reconcile(tmp_path)

    preserved = commands.op_preserve_evidence(
        tmp_path,
        scope="Account subscriptions",
        category="Receipts",
        filename="account-alpha.txt",
        content="Account Alpha subscription was cancelled.",
        description="Account subscription cancellation receipt",
    )
    assert preserved["records_routing"]["collection"] == manifest.path
    inspected = commands.op_record_memory(
        tmp_path, action="inspect", collection=manifest.path
    )
    assert inspected["coverage"]["pending"] == 1

    future = dt.datetime.now(dt.UTC) + dt.timedelta(hours=25)
    original_served = due_state.served
    monkeypatch.setattr(
        due_state,
        "served",
        lambda root, **kwargs: due_state.block(
            due_state.served_entries(root, now=future, **kwargs)
        ),
    )
    due_block = commands.op_bootstrap(tmp_path, section="all")["due_state"]
    assert due_block["categories"]["unreflected_observations"] == 1
    monkeypatch.setattr(due_state, "served", original_served)

    appended = commands.op_record_memory(
        tmp_path,
        action="append",
        collection=manifest.path,
        item={
            "account": "account-alpha",
            "effective_on": dt.date.today().isoformat(),
            "status": "cancelled",
            "provider": "Provider Alpha",
            "tags": ["subscriptions"],
            "sources": [preserved["path"]],
        },
        why="record the observed cancellation",
    )
    assert appended["operation"] == "append"
    reflected = commands.op_record_memory(
        tmp_path, action="inspect", collection=manifest.path
    )["coverage"]
    assert reflected["unreflected"] == 0
    assert reflected["pending"] == 0
    assert reflected["state"] == "complete"
    due_state.reconcile(tmp_path)
    assert commands.op_record_memory(
        tmp_path, action="inspect", collection=manifest.path
    )["coverage"]["unreflected"] == 0

    _write_candidate_pages(tmp_path)
    due_state.reconcile(tmp_path)
    candidate_block = commands.op_bootstrap(tmp_path, section="all")["due_state"]
    assert candidate_block["categories"]["collection_candidate"] >= 1

    candidate_path = "Knowledge Base/Records/Studio Licences/_collection.md"
    candidate_manifest = (
        _manifest(claims="claims:\n  terms: [studio licence]\n")
        .replace(
            "11111111-1111-4111-8111-111111111111",
            "66666666-6666-4666-8666-666666666666",
        )
        .replace("Account status ledger", "Studio licence ledger")
    )
    commands.op_record_memory(
        tmp_path,
        action="create",
        manifest_path=candidate_path,
        manifest_text=candidate_manifest,
        why="create the confirmed studio licence ledger",
    )
    due_state.reconcile(tmp_path)
    resolved = commands.op_bootstrap(tmp_path, section="all").get("due_state") or {
        "categories": {}
    }
    assert "collection_candidate" not in resolved["categories"]
