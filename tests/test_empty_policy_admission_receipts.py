"""Under an empty policy, a full release of an ordinary path to an unrestricted principal writes no receipt row.

OpenSpec skip-admission-receipts-under-an-empty-policy. Every case runs on a store-mode vault whose collection
store routes paths, so the older whole-vault skip never applies and the rule is the only thing that drops a row.
The owner requests also run on a variant with one tombstoned page, which sends every owner candidate through the
release walk's per-path decision (`_verdict`). The old behaviour is the same request with
`_receipt_row_skipped` and `_unrestricted_full_release` patched to False. `_receipt_ordinary_path` is never
patched: `_page_local_path` also reads it, and patching it would change which verdicts the catalogue publishes.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import httpx
import pytest
from test_collection_store_writer import manifest_path
from test_governance_egress import write_rule, write_scope
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, DIAGRAM, migrate_apply, vault  # noqa: F401
from test_vault_store_read_surface import READ_INVOCATIONS, answer, clear_reader_caches, comparable
from test_vault_store_readers import EXTERNAL, restrict_external

from evermatter import context_fit, lexstore, relation_census, request_budget, schema
from evermatter.collection_store import ownership, preview
from evermatter.governance import egress, lifecycle, page_admission, raw_protection
from evermatter.governance import policy as policy_module
from evermatter.governance.decisions import Decision
from evermatter.governance.policy import DISCLOSURE_MAX, DISCLOSURE_MIN
from evermatter.governance.principal import OWNER_AUDIENCE, effective_principal

#: The vault's ordinary paths: two Markdown pages and a binary, none RAW-marked, in a payload tree or in a layer.
ORDINARY = (ALPHA, BETA, DIAGRAM)
TURN = "What do we know about the lighthouse keeper and the tide table?"
#: One owner request per recorder family that the design names, through the registered command an MCP or REST
#: door dispatches. `activate_context` is the request this change targets.
REQUESTS = {
    "activate_context": {"turn": TURN, "max_chars": 8000},
    "ask_memory": {"query": "lighthouse tide", "rerank": False},
    "list_directory": {"path": "Knowledge Base/Notes", "recursive": True},
    "connect_memory:graph-context": {"operation": "graph-context", "path": ALPHA, "depth": 2},
    "schema_memory:census": {"operation": "census", "subject": "relations"},
}
#: Requests whose baseline records no owner full-release row on a plain store vault: the census reads every page
#: through the unowned-path shortcut, which records none. The tombstoned variant records through `_verdict`.
NO_BASELINE_ROW = {("schema_memory:census", False)}
PROVIDER = "fixture-provider"
#: A deleted page whose tombstone outlives the policy that governed its deletion.
RETIRED = "Knowledge Base/Notes/Retired.md"


@dataclass(frozen=True)
class Call:
    """One `_outcome_for_decision` call inside an emitting boundary, and whether it appended a row."""

    recorder: str
    path: str
    audience: str
    outcome: str
    level: int | None
    hashed: bool
    recorded: bool

    @property
    def owner_full_release(self) -> bool:
        return self.audience == OWNER_AUDIENCE and self.outcome == "released" and self.level == DISCLOSURE_MAX


@dataclass
class Run:
    calls: list[Call] = field(default_factory=list)
    #: `(path, bytes read)` for each read that `_receipt_bytes` made to hash a page for a receipt row.
    reads: list[tuple[str, int | None]] = field(default_factory=list)
    #: Each path that `page_admission.evidence` looked up; only Route 3 calls it.
    evidence: list[str] = field(default_factory=list)

    def ordinary(self) -> list[Call]:
        return [call for call in self.calls if call.path in ORDINARY]

    def ordinary_reads(self) -> list[tuple[str, int | None]]:
        return [read for read in self.reads if read[0] in ORDINARY]

    def ordinary_evidence(self) -> list[str]:
        return [path for path in self.evidence if path in ORDINARY]

    def decided(self) -> dict[tuple[str, str, str], set[tuple[str, int | None]]]:
        """The decisions that each recorder passed for each ordinary path and audience."""
        found: dict[tuple[str, str, str], set[tuple[str, int | None]]] = {}
        for call in self.ordinary():
            found.setdefault((call.recorder, call.path, call.audience), set()).add((call.outcome, call.level))
        return found


class Recording:
    def __init__(self) -> None:
        self.run = Run()

    def restart(self) -> Run:
        self.run = Run()
        return self.run


@pytest.fixture
def recording(monkeypatch) -> Recording:
    """Wrap the receipt recorder and its page read; the product code under them runs unchanged."""
    record = Recording()
    decide = egress._outcome_for_decision
    receipt_bytes = egress._receipt_bytes
    evidence = page_admission.evidence

    def observed(vault_root, rel_path, **kwargs):
        collector = egress._collector()
        before = None if collector is None or collector.sink else len(collector.outcomes)
        decide(vault_root, rel_path, **kwargs)
        if before is not None:
            decision = kwargs["decision"]
            record.run.calls.append(Call(
                recorder=sys._getframe(1).f_code.co_qualname, path=rel_path, audience=kwargs["audience"],
                outcome=kwargs["outcome"], level=None if decision is None else decision.level,
                hashed=kwargs.get("content_hash") is not None, recorded=len(collector.outcomes) > before,
            ))

    def read(vault_root, rel_path):
        raw = receipt_bytes(vault_root, rel_path)
        record.run.reads.append((rel_path, None if raw is None else len(raw)))
        return raw

    def looked_up(root, path):
        record.run.evidence.append(path)
        return evidence(root, path)

    monkeypatch.setattr(egress, "_outcome_for_decision", observed)
    monkeypatch.setattr(egress, "_receipt_bytes", read)
    monkeypatch.setattr(page_admission, "evidence", looked_up)
    return record


@pytest.fixture
def store_vault(vault, monkeypatch):  # noqa: F811
    """The migration fixture's vault in store mode, with an empty policy and no context-fit or method-fit placement."""
    monkeypatch.delenv(context_fit.CONTEXT_FIT_ENV, raising=False)
    monkeypatch.delenv(context_fit.METHOD_FIT_ENV, raising=False)
    # The census dates its cohort; one date keeps two runs of it comparable.
    monkeypatch.setattr(relation_census, "_cohort_now", lambda: datetime(2026, 1, 1, tzinfo=UTC))
    assert lexstore.await_repairs_idle(vault)
    assert migrate_apply(vault) == 0
    assert policy_module.load(vault).empty
    # The collection store routes paths, so the whole-vault skip is off and the patched baseline is today's code.
    assert not ownership.routes_no_path(vault)
    assert not egress.caller_restricted(vault, principal=effective_principal())
    return vault


@pytest.fixture(params=[False, True], ids=["plain", "tombstoned"])
def owner_vault(request, store_vault, monkeypatch):
    """The store vault, and the same vault with one tombstoned page.

    A tombstone makes `release_walk_filter` decide every owner candidate itself (`owned` is None), so the owner's
    rows come from `_verdict` instead of the unowned-path shortcut.
    """
    tombstoned = request.param
    if tombstoned:
        # An ungoverned delete writes no tombstone, so the marker is added where every reader computes the set.
        compute = lifecycle._compute_tombstoned_paths
        monkeypatch.setattr(lifecycle, "_compute_tombstoned_paths",
                            lambda root, **kwargs: compute(root, **kwargs) | {RETIRED})
        lifecycle._cached_tombstone_snapshot.cache_clear()
        assert RETIRED in lifecycle.tombstoned_paths(store_vault)
        assert not (store_vault / RETIRED).exists()
    yield store_vault, tombstoned
    lifecycle._cached_tombstone_snapshot.cache_clear()


@contextmanager
def without_the_rule(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(egress, "_receipt_row_skipped", lambda *args, **kwargs: False)
        patch.setattr(egress, "_unrestricted_full_release", lambda *args, **kwargs: False)
        yield


def cold(root) -> None:
    clear_reader_caches(root)
    egress.clear_decision_memo()


def request(root, recording: Recording, sample: str) -> tuple[object, Run]:
    run = recording.restart()
    value = answer(READ_INVOCATIONS[sample], root, REQUESTS[sample], schema.load_source_schema(root))
    assert "refusal" not in value, value
    return comparable(value, graph_root=root), run


def sizes(root) -> dict[str, int]:
    return {path: len((root / path).read_bytes()) for path in ORDINARY}


@pytest.mark.parametrize("sample", list(REQUESTS))
def test_an_owner_request_neither_reads_nor_records_an_ordinary_full_release(owner_vault, recording, monkeypatch, sample):
    """A cold and a warm owner request that rehash every ordinary page, or that change an answer or a verdict."""
    root, tombstoned = owner_vault
    cold(root)
    with without_the_rule(monkeypatch):
        baseline_answer, baseline = request(root, recording, sample)
    cold(root)
    rule_answer, rule = request(root, recording, sample)
    warm_answer, warm = request(root, recording, sample)

    # The answers carry the admitted set.
    assert rule_answer == baseline_answer
    assert warm_answer == baseline_answer
    # Only the decisions that both runs passed are compared.
    both = rule.decided().keys() & baseline.decided().keys()
    assert {key: rule.decided()[key] for key in both} == {key: baseline.decided()[key] for key in both}
    for run in (rule, warm):
        assert [call for call in run.ordinary() if call.recorded and call.owner_full_release] == []
        assert run.ordinary_reads() == []
        assert run.ordinary_evidence() == []
    # No request reaches Route 3 (`page_admission.evidence`), with or without the rule.
    assert baseline.ordinary_evidence() == []
    # Today each ordinary path that a recorder without a hash records is read once, in full, to hash it.
    unhashed = {call.path for call in baseline.ordinary() if call.recorded and not call.hashed}
    read = {path for path, _ in baseline.ordinary_reads()}
    assert read == unhashed
    whole = sizes(root)
    assert all(size == whole[path] for path, size in baseline.ordinary_reads())
    # Not vacuous: the baseline recorded an owner full release that `_receipt_bytes` hashed, so a baseline with no
    # such row fails here instead of passing the absence checks above.
    unhashed_rows = {call.path for call in baseline.ordinary()
                     if call.recorded and call.owner_full_release and not call.hashed}
    if (sample, tombstoned) in NO_BASELINE_ROW:
        assert not unhashed_rows, f"{sample}: the baseline now records a row, so it no longer belongs in NO_BASELINE_ROW"
    else:
        assert unhashed_rows and unhashed_rows <= read, f"{sample}: the baseline recorded no hashed owner full release"
    served = {path for path in ORDINARY if path in json.dumps(baseline_answer, default=str)}
    if sample == "activate_context":
        assert served & read, "the activation must read a page that it serves for its receipt today"


def decides_a_row(root, path, *, decision, outcome, principal) -> list[dict]:
    """The rows one direct decision appends in its own boundary. A hash is passed, so no page is read."""
    with egress.disclosure_boundary(root, "receipt_rule_probe") as collector:
        egress._outcome_for_decision(
            root, path, decision=decision, policy=policy_module.load(root),
            audience=OWNER_AUDIENCE if principal is None else principal.audience_id, outcome=outcome,
            principal=principal, content_hash="0" * 64, size=0,
        )
    return [outcome.value for outcome in collector.outcomes]


def test_a_row_that_a_rule_or_a_refusal_can_need_still_records(store_vault, recording, monkeypatch):
    """A layer, RAW, payload, bound-writer, restricted, unbound, withheld, authorized or unavailable row dropped."""
    owner = effective_principal()
    full = Decision(DISCLOSURE_MAX)
    layer = str(PurePosixPath(manifest_path("records")).parent / "Items" / "Original.md")
    assert ownership.relevant(layer)
    raw = f"Knowledge Base/Notes/{raw_protection.PREFIX}capture.md"
    payload = "Knowledge Base/Notes/bundle.asice.documents/member.md"
    kept = {
        "collection layer": (layer, full, "released", owner),
        "RAW-marked": (raw, full, "released", owner),
        "payload tree": (payload, full, "released", owner),
        "restricted principal": (ALPHA, full, "released", EXTERNAL),
        "no bound principal": (ALPHA, full, "released", None),
        "withheld": (ALPHA, Decision(DISCLOSURE_MIN), "withheld", owner),
        "release authorized": (ALPHA, full, "release_authorized", owner),
        "released below the full level": (ALPHA, Decision(DISCLOSURE_MAX - 1), "released", owner),
        "unavailable read": (ALPHA, None, "withheld", owner),
    }
    for name, (path, decision, outcome, principal) in kept.items():
        rows = decides_a_row(store_vault, path, decision=decision, outcome=outcome, principal=principal)
        with without_the_rule(monkeypatch):
            today = decides_a_row(store_vault, path, decision=decision, outcome=outcome, principal=principal)
        assert len(rows) == 1 and rows == today, name
    # A bound writer decides from its own operation; only its presence matters to the rule, so any object binds.
    with preview.offline_owner(store_vault, object(), production=False):
        assert len(decides_a_row(store_vault, BETA, decision=full, outcome="released", principal=owner)) == 1
    # The one row the rule drops, for contrast.
    assert decides_a_row(store_vault, BETA, decision=full, outcome="released", principal=owner) == []


@pytest.mark.parametrize("failure", [OSError("session store unreadable"), request_budget.ReadBudgetExhausted()],
                         ids=["os-error", "budget-exhausted"])
def test_a_failed_restriction_check_keeps_every_row_and_is_asked_once(store_vault, recording, monkeypatch, failure):
    """A failed check that drops rows, escapes the recorder, or is retried for every path."""
    owner = effective_principal()
    asked = []
    restricted = egress.caller_restricted

    # Only the memo passes `principal`; `emit_boundary_receipt` asks with none, and must keep working.
    def failing(vault_root, *, principal=None, purpose=None):
        if principal is not None:
            asked.append(principal)
            raise failure
        return restricted(vault_root, principal=principal, purpose=purpose)

    monkeypatch.setattr(egress, "caller_restricted", failing)
    paths = [f"Knowledge Base/Notes/page-{number}.md" for number in range(5)]
    with egress.disclosure_boundary(store_vault, "receipt_rule_probe") as collector:
        for path in paths:
            egress._outcome_for_decision(
                store_vault, path, decision=Decision(DISCLOSURE_MAX), policy=policy_module.load(store_vault),
                audience=owner.audience_id, outcome="released", principal=owner, content_hash="0" * 64, size=0,
            )
    assert [call.path for call in recording.run.calls if call.recorded] == paths
    assert asked == [owner]
    assert collector.restricted_by_principal == {owner: True}


def test_the_restriction_check_runs_once_per_principal(store_vault, recording, monkeypatch):
    """A restriction check, with its session read, repeated for every candidate path; or a check or a memo keyed by
    the audience, which would treat an owner-audience principal that holds a session as the plain owner."""
    owner = effective_principal()
    # The same audience as the owner, restricted: a session id with no verified context holds no RAW authority.
    session_owner = dataclasses.replace(owner, authorization_session_id="s")
    assert session_owner.audience_id == owner.audience_id and session_owner != owner
    asked = []
    restricted = egress.caller_restricted

    def counted(vault_root, *, principal=None, purpose=None):
        if principal is not None:
            asked.append(principal)
        return restricted(vault_root, principal=principal, purpose=purpose)

    monkeypatch.setattr(egress, "caller_restricted", counted)
    labels = {"owner": owner, "external": EXTERNAL, "session-owner": session_owner}
    with egress.disclosure_boundary(store_vault, "receipt_rule_probe") as collector:
        for label, who in labels.items():
            for number in range(10):
                # Distinct paths per principal: the dedup key holds no audience.
                egress._outcome_for_decision(
                    store_vault, f"Knowledge Base/Notes/{label}-{number}.md",
                    decision=Decision(DISCLOSURE_MAX), policy=policy_module.load(store_vault),
                    audience=who.audience_id, outcome="released", principal=who, content_hash="0" * 64, size=0,
                )
    assert len(asked) == len(labels) and all(who in asked for who in labels.values())
    assert collector.restricted_by_principal == {owner: False, EXTERNAL: True, session_owner: True}
    recorded = {call.path.rsplit("/", 1)[1].rsplit("-", 1)[0] for call in recording.run.calls if call.recorded}
    assert recorded == {"external", "session-owner"}


def test_a_request_that_only_skipped_rows_appends_no_receipt_and_survives_a_receipt_store_failure(
        store_vault, recording, monkeypatch):
    """An unrestricted owner's read of ordinary pages refused because the receipt store is down."""
    owner = effective_principal()

    def emits():
        with egress.disclosure_boundary(store_vault, "receipt_rule_probe") as collector:
            for path in ORDINARY:
                egress._outcome_for_decision(
                    store_vault, path, decision=Decision(DISCLOSURE_MAX), policy=policy_module.load(store_vault),
                    audience=owner.audience_id, outcome="released", principal=owner,
                )
            return egress.emit_boundary_receipt(collector)

    def down(*args, **kwargs):
        raise OSError("receipt store down")

    monkeypatch.setattr(egress.receipts, "append_event", down)
    assert emits() is False
    with without_the_rule(monkeypatch), pytest.raises(egress.ReceiptUnavailableError):
        emits()


def test_the_first_policy_file_brings_the_rows_back(store_vault):
    """A rule added to a vault that had none, whose next decision of an ordinary full release still drops its row."""
    owner = effective_principal()
    full = Decision(DISCLOSURE_MAX)
    assert decides_a_row(store_vault, BETA, decision=full, outcome="released", principal=owner) == []
    restrict_external(store_vault, 'tags: ["secret"]')
    assert not policy_module.load(store_vault).empty
    assert len(decides_a_row(store_vault, BETA, decision=full, outcome="released", principal=owner)) == 1


def api_config(directory: Path) -> Path:
    """A valid API placement, in the one schema that context-fit and method-fit configurations share."""
    config = directory / "deployment" / "placement.json"
    config.parent.mkdir()
    config.write_text(json.dumps({
        "placement": "api", "runtime": "openai", "endpoint": "https://provider.invalid/v1",
        "model": "fixture-model", "model_revision": "fixture-model", "runtime_version": "fixture-api",
        "timeout_seconds": 5.0, "max_input_chars": 32000, "max_output_tokens": 1000, "resource_allowance_gib": 1.0,
        "provider_audience": PROVIDER, "disclosure_authorized": True,
    }), encoding="utf-8")
    return config


def test_an_api_placement_keeps_a_row_for_every_page_sent_to_the_provider(store_vault, recording, monkeypatch, tmp_path):
    """A page sent to an external model with no receipt row: under an empty policy the provider's own decision of an
    ordinary candidate passes `content_ok` and records nothing, so only the owner's row records the page."""
    config = api_config(tmp_path)
    monkeypatch.setenv(context_fit.CONTEXT_FIT_ENV, str(config))
    assert context_fit.configured(store_vault).placement == "api"
    interpret = context_fit.interpret
    offered: list[list[str]] = []
    sent: list[int] = []

    def offering(root, **kwargs):
        offered.append([item["source_ref"] for item in kwargs["candidates"]])
        return interpret(root, **kwargs)

    # The one seam that leaves the process. It is reached only after every candidate was released to the provider.
    async def unavailable(_config, _template, data, _schema, _name, _timeout, _transport=None):
        sent.append(len(json.loads(data)["candidates"]))
        raise httpx.ConnectError("provider unavailable")

    monkeypatch.setattr(context_fit, "interpret", offering)
    monkeypatch.setattr(context_fit, "_complete", unavailable)

    def activation() -> tuple[object, Run, list[str]]:
        offered.clear()
        sent.clear()
        cold(store_vault)
        value, run = request(store_vault, recording, "activate_context")
        assert len(offered) == 1 and sent == [len(offered[0])], "the activation sent no candidate to the provider"
        return value, run, offered[0]

    with without_the_rule(monkeypatch):
        baseline_answer, baseline, baseline_pages = activation()
    rule_answer, rule, pages = activation()

    assert pages and pages == baseline_pages
    # An ordinary page reached the model, and the baseline recorded its owner full release: the skip has a row to lose.
    sent_ordinary = set(pages) & set(ORDINARY)
    assert sent_ordinary, pages
    assert {call.path for call in baseline.calls if call.owner_full_release and call.recorded} & sent_ordinary
    assert rule_answer == baseline_answer
    recorded = {call.path for call in rule.calls if call.recorded}
    assert [page for page in pages if page not in recorded] == []
    assert Counter(call for call in rule.calls if call.recorded) == Counter(
        call for call in baseline.calls if call.recorded)
    assert Counter(rule.reads) == Counter(baseline.reads)


@pytest.mark.parametrize(
    ("env", "judge", "inputs", "audience", "ceiling"),
    [
        (context_fit.CONTEXT_FIT_ENV, "interpret", "candidates", PROVIDER, egress.LEVEL_NONE),
        (context_fit.METHOD_FIT_ENV, "select_methods", "carriers", PROVIDER, egress.LEVEL_NONE),
        (context_fit.CONTEXT_FIT_ENV, "interpret", "candidates", OWNER_AUDIENCE, egress.LEVEL_EXCERPT),
    ],
    ids=["api-context-fit", "api-method-fit", "local-context-fit"],
)
def test_activation_rechecks_access_before_sending_to_a_model(
    store_vault, tmp_path, monkeypatch, env, judge, inputs, audience, ceiling,
):
    """Access can narrow after activation has prepared full pages for judgment."""
    config = api_config(tmp_path)
    if audience == OWNER_AUDIENCE:
        local = json.loads(config.read_text(encoding="utf-8"))
        local.update(placement="local", runtime="ollama", endpoint="http://127.0.0.1:11434")
        config.write_text(json.dumps(local), encoding="utf-8")
    monkeypatch.setenv(env, str(config))
    judge_sources = getattr(context_fit, judge)
    offered = []
    sent = []

    def prepare(root, **kwargs):
        offered.extend(kwargs[inputs])
        if tightened:
            write_scope(root, paths="**")
            write_rule(root, audience=audience, ceiling=ceiling)
        return judge_sources(root, **kwargs)

    async def transport(_config, _template, data, _schema, _name, _timeout, _transport=None):
        sent.append(json.loads(data))
        raise httpx.ConnectError("fixture provider unavailable")

    monkeypatch.setattr(context_fit, judge, prepare)
    monkeypatch.setattr(context_fit, "_complete", transport)

    def activate():
        cold(store_vault)
        value = answer(READ_INVOCATIONS["activate_context"], store_vault,
                       REQUESTS["activate_context"], schema.load_source_schema(store_vault))
        assert "refusal" not in value and not value["abstained"], value
        assert offered

    tightened = False
    activate()
    assert len(sent) == 1

    offered.clear()
    sent.clear()
    tightened = True
    activate()
    assert sent == []


@pytest.mark.parametrize("env", [context_fit.CONTEXT_FIT_ENV, context_fit.METHOD_FIT_ENV],
                         ids=["context-fit", "method-fit"])
def test_an_unreadable_placement_configuration_keeps_the_row(store_vault, tmp_path, monkeypatch, env):
    """A context-fit or method-fit configuration that cannot be read taken as no API placement, so a page an API
    placement may send to an external model loses its row."""
    monkeypatch.setenv(env, str(tmp_path / "deployment" / "missing.json"))
    owner = effective_principal()
    assert len(decides_a_row(store_vault, BETA, decision=Decision(DISCLOSURE_MAX), outcome="released",
                             principal=owner)) == 1


def test_a_method_fit_api_placement_keeps_the_row(store_vault, tmp_path, monkeypatch):
    """Only the method-fit configuration places judgment on an API model: the owner's full-release row records."""
    monkeypatch.setenv(context_fit.METHOD_FIT_ENV, str(api_config(tmp_path)))
    assert context_fit.configured(store_vault) is None
    assert context_fit.configured(store_vault, context_fit.METHOD_FIT_ENV).placement == "api"
    assert len(decides_a_row(store_vault, BETA, decision=Decision(DISCLOSURE_MAX), outcome="released",
                             principal=effective_principal())) == 1
