"""One terminal guard call asks a page's content floors once, and that never changes a verdict or a receipt.

`egress.one_guard_pass` keeps a `True` answer of `content_permits` for the rest of one guard call, where the answer
rests only on state that the request pins. Each floor that reads anything else says so with
`state_paths.note_live_read`, and an answer that met such a read is asked again. The differential cases run the same
vault, units and caller with the pass and without it, and require the same verdicts and receipts; the rest prove, floor
by floor, that a change of live state between two asks is honoured and that the pass is inert outside its scopes.
"""

from __future__ import annotations

import contextvars
import copy
import io
import json
from collections import Counter
from contextlib import nullcontext

import pytest
from test_document_containers import container_bytes
from test_governance_egress import EXTERNAL, SCOPE_ID, _reset_caches
from test_held_verdict_readability import MID_TEXT, _commit, build_store_skills_vault
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_skills_context import ALPHA, KB, MID, ZETA
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401

from evermatter import document_containers, preserve, state_paths
from evermatter import vault as vault_module
from evermatter.governance import connector_boundary, egress, lifecycle, raw_protection
from evermatter.governance.principal import (
    OWNER_AUDIENCE,
    ClientBinding,
    OriginSessionBinding,
    RequestPrincipal,
    ViewedPrincipal,
    request_scope,
)
from evermatter.vault_store import read, write

ISSUER = "https://memory.example.test"
OWNER = RequestPrincipal(audience_id=OWNER_AUDIENCE)
POLICY_RESTRICTED = RequestPrincipal(audience_id=EXTERNAL)
# A client that the host config names with no denied scope: the one caller here whom the connector ceiling frees.
UNFENCED = RequestPrincipal(
    audience_id=OWNER_AUDIENCE, client_binding=ClientBinding(ISSUER, "full"),
    origin_session=OriginSessionBinding("session", "generation", OWNER_AUDIENCE),
)


@pytest.fixture
def pass_vault(vault, monkeypatch):  # noqa: F811
    """A store-mode vault whose three skills and one container member the guard decides."""
    captured = []

    def capture_container():
        stored = preserve.preserve_stream(
            vault, scope="Examples", category="Documents", filename="bundle.asice",
            stream=io.BytesIO(container_bytes([("one.pdf", b"pdf")])), raw_protection=False,
        )
        captured.append(stored.document_container["payloads"][0] + ".md")

    build_store_skills_vault(vault, monkeypatch, before_migration=capture_container)
    return vault, captured[0]


def _fence(tmp_path, monkeypatch) -> None:
    """Host configuration that denies the governed scope to every caller but the unfenced client."""
    config = tmp_path / "host-boundary.json"
    config.write_text(json.dumps({
        "version": 1, "default_denied_scope_ids": [SCOPE_ID], "capture_paths": [],
        "clients": [{"issuer": ISSUER, "client_id": "full", "denied_scope_ids": [], "writable_scope_ids": []}],
    }), encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_CONNECTOR_BOUNDARY_CONFIG", str(config))


def _tombstone(root) -> None:
    lifecycle.begin_deletion(root, source_rel=MID, trash_rel="Knowledge Base/_trash/mid.md")


def _guard(root, units, who, *, once: bool):
    """The verdicts and the receipt rows of one terminal guard pass over `units`, inside the request scopes a request holds."""
    with request_scope(who), read.request_snapshot(root), state_paths.resolution_scope(), \
            egress.disclosure_boundary(root, "guard_pass_probe") as collector:
        with egress.one_guard_pass(root) if once else nullcontext():
            verdicts = egress.classify_units(root, copy.deepcopy(units), principal=who)
    return verdicts, sorted(json.dumps(row.value, sort_keys=True, default=str) for row in collector.outcomes)


def _both(root, units, who, monkeypatch) -> tuple[tuple, tuple, Counter, Counter]:
    """The same guard pass without the floor pass and with it, and how often each page's floors were evaluated."""
    asked: Counter = Counter()
    counted = egress._content_permits

    def count(vault_root, path, *args, **kwargs):
        asked[path] += 1
        return counted(vault_root, path, *args, **kwargs)

    monkeypatch.setattr(egress, "_content_permits", count)
    _reset_caches()
    plain = _guard(root, units, who, once=False)
    asked_plain = Counter(asked)
    asked.clear()
    _reset_caches()
    once = _guard(root, units, who, once=True)
    return plain, once, asked_plain, Counter(asked)


def _units(*paths: str) -> list[dict]:
    return [{"provenance": {"path": path}} for path in paths]


CALLERS = {"owner": OWNER, "policy-restricted": POLICY_RESTRICTED}


@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize("change", ["unchanged", "tombstoned", "edited"])
def test_the_guard_decides_the_same_with_the_pass_as_without_it(pass_vault, monkeypatch, caller, change):
    """A stored, claim-free page is asked once; every verdict and receipt row is what two asks give.

    The vault withholds the governed page from the policy-restricted caller and not from the owner.
    """
    root, member = pass_vault
    if change == "tombstoned":
        _tombstone(root)
    if change == "edited":
        _commit(root, puts=(write.PagePut(MID, MID_TEXT.encode()),))
    units = _units(ALPHA, MID, ZETA, member)

    plain, once, asked_plain, asked_once = _both(root, units, CALLERS[caller], monkeypatch)

    assert once == plain
    # A stored, claim-free skill page is asked once and not twice (a tombstoned one is never asked), and the container
    # member, whose parents live on disk, is asked as often as ever.
    for skill in (ALPHA, MID, ZETA):
        assert (asked_plain[skill], asked_once[skill]) == ((0, 0) if change == "tombstoned" and skill == MID else (2, 1)), skill
    assert asked_once[member] == asked_plain[member] > 0


def test_a_caller_the_connector_ceiling_fences_is_asked_every_time(pass_vault, tmp_path, monkeypatch):
    """A fenced caller's membership check reads the live policy, so none of its answers is kept."""
    root, member = pass_vault
    _fence(tmp_path, monkeypatch)
    units = _units(ALPHA, MID, ZETA, member)

    plain, once, asked_plain, asked_once = _both(root, units, OWNER, monkeypatch)

    assert not connector_boundary.unrestricted(root, OWNER)
    assert once == plain
    assert asked_once == asked_plain


def test_a_floor_passed_for_one_caller_is_not_passed_for_another(pass_vault, tmp_path, monkeypatch):
    """Inside one pass the unfenced client is admitted to the governed page, and the fenced caller beside it is not."""
    root, _ = pass_vault
    _fence(tmp_path, monkeypatch)

    with request_scope(OWNER), read.request_snapshot(root), state_paths.resolution_scope(), egress.one_guard_pass(root):
        assert connector_boundary.unrestricted(root, UNFENCED) and not connector_boundary.unrestricted(root, OWNER)
        assert egress.content_permits(root, MID, UNFENCED)
        assert egress.content_permits(root, MID, UNFENCED)
        assert not egress.content_permits(root, MID, OWNER)
        assert not egress.content_permits(root, MID, OWNER)


def test_a_pass_without_the_host_state_scope_keeps_nothing(pass_vault, monkeypatch):
    """The connector ceiling is pinned only inside the host-state scope; outside it a host edit can land between two asks."""
    root, _ = pass_vault
    floors: list[int] = []
    counted = egress._content_permits
    monkeypatch.setattr(egress, "_content_permits", lambda *a, **k: floors.append(1) or counted(*a, **k))

    with request_scope(OWNER), read.request_snapshot(root), egress.one_guard_pass(root):
        assert egress.content_permits(root, ALPHA, OWNER) and egress.content_permits(root, ALPHA, OWNER)

    assert len(floors) == 2


def test_a_floor_that_met_an_unavailable_read_is_asked_again_and_reports_it_again(pass_vault, monkeypatch):
    """A refusal that a retry could lift is never kept, and a caller's unavailable report is never swallowed by the pass."""
    root, _ = pass_vault
    reports: list[int] = []

    def permitted_after_an_unavailable_read(vault_root, path, who, *, on_unavailable=None, **kwargs):
        on_unavailable()
        return True

    monkeypatch.setattr(egress, "_content_permits", permitted_after_an_unavailable_read)
    with request_scope(OWNER), read.request_snapshot(root), state_paths.resolution_scope(), egress.one_guard_pass(root):
        for _ in range(2):
            assert egress.content_permits(root, ALPHA, OWNER, on_unavailable=lambda: reports.append(1))

    assert reports == [1, 1]


def _floors_asked(monkeypatch) -> Counter:
    """How often `_content_permits` runs for each path from here on."""
    asked: Counter = Counter()
    counted = egress._content_permits

    def count(vault_root, path, *args, **kwargs):
        asked[path] += 1
        return counted(vault_root, path, *args, **kwargs)

    monkeypatch.setattr(egress, "_content_permits", count)
    return asked


def _two_asks(root, path, *, once: bool) -> tuple[bool, bool]:
    with request_scope(OWNER), read.request_snapshot(root), state_paths.resolution_scope(), \
            egress.one_guard_pass(root) if once else nullcontext():
        return egress.content_permits(root, path, OWNER), egress.content_permits(root, path, OWNER)


@pytest.mark.parametrize("kind", ["pack-state", "raw-marked"])
def test_an_authority_that_lapses_between_two_asks_withholds_the_second(pass_vault, monkeypatch, kind):
    """The whole-corpus and RAW floors read the live authorization session, which expires and is revoked mid-call."""
    root, _ = pass_vault
    page = f"{KB}/_Packs/installed/probe.md" if kind == "pack-state" else f"{KB}/Notes/{raw_protection.PREFIX}probe.md"
    _commit(root, puts=(write.PagePut(page, b"---\ntitle: probe\n---\n\nbody\n"),))

    def asks(*, once: bool) -> tuple[bool, bool]:
        answers = iter([True])
        if kind == "pack-state":
            monkeypatch.setattr(egress, "unrestricted_content_access", lambda *_: next(answers, False))
        else:
            monkeypatch.setattr(raw_protection, "_authority", lambda *_, **__: (next(answers, False), None))
        return _two_asks(root, page, once=once)

    assert asks(once=False) == (True, False)
    assert asks(once=True) == (True, False)


@pytest.mark.parametrize("scope", ["host state", "store request"])
def test_a_fresh_scope_opened_inside_the_pass_is_never_answered_from_it(pass_vault, monkeypatch, scope):
    """A terminal filter reads host configuration afresh in a scope of its own; what the outer scopes kept says nothing there."""
    root, _ = pass_vault
    answers = iter([True])
    monkeypatch.setattr(egress, "_content_permits", lambda *_, **__: next(answers, False))

    def ask_in_a_fresh_scope() -> bool:
        with state_paths.outside_resolution_scope(), state_paths.resolution_scope():
            return egress.content_permits(root, ALPHA, OWNER)

    def ask_in_a_fresh_store_request() -> bool:
        def fresh() -> bool:
            read.leave_request_scope()
            with read.request_snapshot(root):
                return egress.content_permits(root, ALPHA, OWNER)

        return contextvars.copy_context().run(fresh)

    with request_scope(OWNER), read.request_snapshot(root), state_paths.resolution_scope(), egress.one_guard_pass(root):
        assert egress.content_permits(root, ALPHA, OWNER)
        assert egress.content_permits(root, ALPHA, OWNER)  # kept: the pinned scopes are still the ones in force
        assert not (ask_in_a_fresh_scope() if scope == "host state" else ask_in_a_fresh_store_request())


def test_a_connector_read_that_falls_back_to_the_live_host_state_keeps_nothing(pass_vault, monkeypatch):
    """When the pinned host-state read fails, the connector reads the host configuration live; that answer has no pin."""
    root, _ = pass_vault
    asked = _floors_asked(monkeypatch)

    def failing(*_args):
        raise OSError("host configuration unreadable")

    monkeypatch.setattr(connector_boundary, "_current_snapshot", failing)
    assert _two_asks(root, ALPHA, once=True) == (True, True)

    assert asked[ALPHA] == 2


def test_a_page_the_store_does_not_own_is_asked_every_time(pass_vault, monkeypatch):
    """A file outside the store has only its stat to prove it makes no container claim, and a stat is not a pin."""
    root, _ = pass_vault
    page = "Inbox/note.md"
    (root / "Inbox").mkdir()
    (root / page).write_text("---\ntitle: note\n---\n\nbody\n", encoding="utf-8")
    assert not read.serves(root, page)
    monkeypatch.setattr(vault_module, "GENERATION_RACY_WINDOW_NS", -1)  # a page just written is otherwise too new to remember
    document_containers.parent_binding_for_path(root, page)
    assert document_containers._remembered_unclaimed(root, page)  # the proof that each ask below reaches first
    asked = _floors_asked(monkeypatch)

    assert _two_asks(root, page, once=True) == (True, True)

    assert asked[page] == 2


@pytest.mark.parametrize("floor", ["registry file", "held report evidence", "connector read view"])
def test_a_floor_that_reads_the_live_world_says_so(pass_vault, floor):
    """The floors whose live read no scenario above reaches still mark the ask that read."""
    root, _ = pass_vault
    reads = {
        "registry file": lambda: egress._registry_bytes_permitted(root, f"{KB}/Notes/probe.yaml", OWNER),
        "held report evidence": lambda: egress._held_fast_evidence(root, ALPHA),
        "connector read view": lambda: connector_boundary.ceiling(root, ViewedPrincipal(OWNER_AUDIENCE, view="any")),
    }
    with state_paths.counting_live_reads() as outer:
        state_paths.note_live_read()
        with egress.held_report_evidence({ALPHA: object()}), egress.exact_report_paths(frozenset({ALPHA})):
            try:
                with state_paths.counting_live_reads() as inner:
                    reads[floor]()
            except connector_boundary.BoundaryUnavailable:
                pass  # the view names no scope here; the mark comes before the refusal

    assert inner[0] == 1
    assert outer[0] == 2


def test_a_refusal_is_never_kept_as_a_permit(pass_vault, monkeypatch):
    """A refused page stays refused on every ask; only a `True` that rested on pinned state is kept."""
    root, _ = pass_vault
    monkeypatch.setattr(egress, "_content_permits", lambda *_, **__: False)

    assert _two_asks(root, ALPHA, once=True) == (False, False)
