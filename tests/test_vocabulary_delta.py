"""The vocabulary delta: who is told about new vocabulary, once, and what they never learn.

Every case drives the real registry writer and the real activation and mutation
paths; only the caller's session identity is chosen by the test.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_connector_boundary import (
    configured_boundary as configured_boundary,  # noqa: F401, PLC0414
)
from test_managed_collections_migration import (
    coordinator_url as coordinator_url,  # noqa: F401, PLC0414
)
from test_private_vocabulary_instances import SCOPE, private_instances  # noqa: F401
from test_recent_promotions import _as
from test_vault_store_migration import migrate_apply
from test_vault_store_migration import vault as store_vault  # noqa: F401
from test_vocabulary_registries import _served

from evermatter import (
    command_surface,
    commands,
    read_door,
    read_door_shadow,
    read_engine_recall_day,
    registry_history,
    request_budget,
    vocabulary_delta,
)
from evermatter import due_state as due_state_module
from evermatter.governance.principal import library_scope


@pytest.fixture(autouse=True)
def _clean_state():
    due_state_module.reset_emission_state()
    yield
    due_state_module.reset_emission_state()


def _promote(call, key: str) -> None:
    inspected = call("schema_memory", {"subject": "relations", "operation": "inspect"})
    saved = call("schema_memory", {
        "subject": "relations", "operation": "save", "expected_hash": inspected["content_hash"],
        "proposal": {"upsert": {key: {"parent": "relates_to", "description": f"Synthetic relation {key}."}}},
        "why": "Register a synthetic relation.", "response_detail": "full",
    })
    assert saved["diagnostics"]["operational"]["status"] == "committed", saved


def _keys(block: dict | None) -> list[str]:
    return [entry["key"] for entry in (block or {}).get("entries", [])]


def _write(call, name: str, **extra) -> dict:
    """One ordinary committed write: a distinct entity page."""
    return call("connect_memory", {
        "operation": "create-entity", "entity_type": "concept", "name": name,
        "summary": f"A synthetic concept named {name}.", **extra,
    })


def test_an_empty_history_root_is_probed_once_and_new_history_is_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    _as(monkeypatch, "reader")
    request = {"turn": "which relations exist in this vault?"}
    history = registry_history.history_dir(vault, "")
    assert not history.exists()
    probes = []
    original_lstat = Path.lstat

    def lstat(path, *args, **kwargs):
        if path == history or path.parent == history:
            probes.append(path)
        return original_lstat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", lstat)
        packet = call("recall_context", request)
    assert "vocabulary_delta" not in packet
    assert probes == [history]

    _as(monkeypatch, "writer")
    _promote(call, "vault.hosts")
    _as(monkeypatch, "reader")
    assert _keys(call("recall_context", request).get("vocabulary_delta")) == ["vault.hosts"]


def test_another_session_is_told_once_at_the_activation_door_and_a_new_promotion_tells_it_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    _as(monkeypatch, "session-a")
    _promote(call, "vault.hosts")

    _as(monkeypatch, "session-b")
    activation = call("recall_context", {"turn": "which relations exist in this vault?"})
    assert _keys(activation.get("vocabulary_delta")) == ["vault.hosts"]
    entry = activation["vocabulary_delta"]["entries"][0]
    assert entry == {
        "registry": "relations", "key": "vault.hosts", "label": "vault.hosts",
        "description": "Synthetic relation vault.hosts.", "parent": "relates_to",
    }
    assert "vocabulary_delta" not in call("recall_context", {"turn": "which relations exist in this vault?"})
    assert "vocabulary_delta" not in _write(call, "Tidal Ledger")

    _as(monkeypatch, "session-a")
    _promote(call, "vault.runs")

    # A write reply never carries it, so the next activation still owes the new entry alone.
    _as(monkeypatch, "session-b")
    assert "vocabulary_delta" not in _write(call, "Harbour Reconciliation")
    again = call("recall_context", {"turn": "which relations exist in this vault?"})
    assert _keys(again.get("vocabulary_delta")) == ["vault.runs"]
    assert "vocabulary_delta" not in call("recall_context", {"turn": "which relations exist in this vault?"})


def test_an_expired_activation_leaves_the_notice_for_the_next_call(tmp_path, monkeypatch) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    _as(monkeypatch, "session-a")
    _promote(call, "vault.hosts")
    _as(monkeypatch, "session-b")
    packet = {"budget": {"limit_chars": 2000, "used_chars": 0}}
    with library_scope(), request_budget.bound_to(0) as budget:
        vocabulary_delta.for_packet(vault, packet)
    assert "activation.vocabulary_delta" in budget.skipped
    assert "vocabulary_delta" not in packet
    assert packet["budget"]["used_chars"] == 0
    again = call("recall_context", {"turn": "which relations exist in this vault?"})
    assert _keys(again["vocabulary_delta"]) == ["vault.hosts"]


def test_a_late_vocabulary_notice_cannot_rewind_the_delivery_cursor(tmp_path, monkeypatch) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    _as(monkeypatch, "session-a")
    _promote(call, "vault.hosts")
    _as(monkeypatch, "session-b")
    older = {"budget": {"limit_chars": 2000, "used_chars": 0}}
    releases = []
    with library_scope():
        vocabulary_delta.for_packet(vault, older, after_release=releases)
    assert _keys(older["vocabulary_delta"]) == ["vault.hosts"]

    _as(monkeypatch, "session-a")
    _promote(call, "vault.runs")
    _as(monkeypatch, "session-b")
    first = call("recall_context", {"turn": "which relations exist in this vault?"})
    assert set(_keys(first["vocabulary_delta"])) == {"vault.hosts", "vault.runs"}
    with library_scope():
        (release_older,) = releases
        release_older(older)

    assert "vocabulary_delta" not in older
    assert older["budget"]["used_chars"] == 0
    assert "vocabulary_delta" not in call("recall_context", {"turn": "which relations exist in this vault?"})


def test_a_write_reply_neither_carries_nor_spends_the_delta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    _as(monkeypatch, "session-a")
    _promote(call, "vault.hosts")

    _as(monkeypatch, "session-b")
    assert "vocabulary_delta" not in _write(call, "Legacy Ledger", response_detail="legacy")
    assert "vocabulary_delta" not in _write(call, "Compact Ledger")
    activation = call("recall_context", {"turn": "which relations exist in this vault?"})
    assert _keys(activation.get("vocabulary_delta")) == ["vault.hosts"]


def test_the_delta_is_cut_to_five_entries_and_counted_inside_limit_chars(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from test_recent_promotions import _save_relation

    _as(monkeypatch, "session-a")
    for number in range(7):
        _save_relation(vault, f"vault.rel{number}", parent="relates_to")

    _as(monkeypatch, "session-b")
    cramped = {"budget": {"limit_chars": 1000, "used_chars": 990}}
    with library_scope():
        vocabulary_delta.for_packet(vault, cramped)
        assert "vocabulary_delta" not in cramped, "a block that does not fit is omitted whole"
        assert cramped["budget"]["used_chars"] == 990

        packet = {"budget": {"limit_chars": 4000, "used_chars": 1000}}
        vocabulary_delta.for_packet(vault, packet)

    block = packet["vocabulary_delta"]
    assert _keys(block) == [f"vault.rel{number}" for number in (6, 5, 4, 3, 2)], "newest first, five at most"
    assert block["more"] == 2
    assert vocabulary_delta.size(block) <= vocabulary_delta.MAX_CHARS
    assert packet["budget"]["used_chars"] == 1000 + vocabulary_delta.size(block)
    assert packet["budget"]["used_chars"] <= packet["budget"]["limit_chars"]

    # The cramped packet delivered nothing, so the entries stayed owed to the same conversation.
    _as(monkeypatch, "session-c")
    with library_scope():
        late = {"budget": {"limit_chars": 1000, "used_chars": 990}}
        vocabulary_delta.for_packet(vault, late)
        roomy = {"budget": {"limit_chars": 4000, "used_chars": 0}}
        vocabulary_delta.for_packet(vault, roomy)
    assert "vocabulary_delta" not in late
    assert _keys(roomy["vocabulary_delta"]) == _keys(block)


def test_the_delta_in_a_real_activation_updates_the_serialized_length(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from test_recent_promotions import _save_relation

    _as(monkeypatch, "session-a")
    _save_relation(vault, "vault.hosts", parent="relates_to")

    _as(monkeypatch, "session-b")
    with library_scope():
        packet = commands.op_activate_context(vault, "which relations exist in this vault?")

    assert _keys(packet["vocabulary_delta"]) == ["vault.hosts"]
    budget = packet["budget"]
    assert budget["used_chars"] <= budget["limit_chars"]
    without_field = {**packet, "budget": {key: value for key, value in budget.items() if key != "serialized_chars"}}
    from evermatter import context_views

    assert budget["serialized_chars"] == context_views.serialized_chars(without_field)



def test_optional_vocabulary_keeps_the_required_move_inside_the_public_budget(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from test_recent_promotions import _save_relation

    _as(monkeypatch, "session-a")
    for key in ("vault.a", "vault.b"):
        _save_relation(vault, key, parent="relates_to")
    _as(monkeypatch, "session-b")
    # The bounded compiler leaves room for the required move; later vocabulary must share that ceiling.
    packet = {
        "abstained": False, "map": {"generation": "sample-map", "block": "x" * 3680},
        "stance": {"items": [{"review_due": "2026-01-01"}]},
        "budget": {"limit_chars": 4000, "used_chars": 3680},
    }
    monkeypatch.setattr(commands, "_op_activate_context_body", lambda *args, **kwargs: packet)
    with library_scope():
        result = commands.op_activate_context(vault, "Check the current operating rule.", max_chars=4000)

    assert result["next_action"]["state"] == "review_due"
    assert len(result["vocabulary_delta"]["entries"]) == 1
    assert result["budget"]["used_chars"] == (
        3680 + len(result["next_action"]["say"]) + vocabulary_delta.size(result["vocabulary_delta"])
    )
    assert result["budget"]["used_chars"] <= result["budget"]["limit_chars"] == 4000


def test_the_hook_door_is_one_conversation_by_the_session_it_sends(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The REST and CLI doors carry no transport session; the hook's own `session` argument stands in for it."""
    from test_recent_promotions import _save_relation

    _as(monkeypatch, "session-a")
    _save_relation(vault, "vault.hosts", parent="relates_to")

    _as(monkeypatch, None)
    turn = "which relations exist in this vault?"
    with library_scope():
        first = commands.op_activate_context(vault, turn, session="hook-conversation")
        again = commands.op_activate_context(vault, turn, session="hook-conversation")
        other = commands.op_activate_context(vault, turn, session="another-conversation")
        anonymous = commands.op_activate_context(vault, turn)

    assert _keys(first.get("vocabulary_delta")) == ["vault.hosts"]
    assert "vocabulary_delta" not in again
    assert _keys(other.get("vocabulary_delta")) == ["vault.hosts"]
    assert "vocabulary_delta" not in anonymous, "a call that names no conversation cannot be told once"


def test_an_empty_turn_fetch_leaves_the_delta_to_the_first_recall_with_a_turn(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The start-of-turn hook fetches session context with an empty turn and may abandon that answer at its
    deadline. A delta attached to it would be recorded delivered and never reach the agent."""
    from test_recent_promotions import _save_relation

    _as(monkeypatch, "session-a")
    _save_relation(vault, "vault.hosts", parent="relates_to")

    _as(monkeypatch, None)
    with library_scope():
        fetched = commands.op_activate_context(vault, "", session="hook-conversation")
        recalled = commands.op_activate_context(vault, "which relations exist in this vault?", session="hook-conversation")

    assert "vocabulary_delta" not in fetched
    assert _keys(recalled.get("vocabulary_delta")) == ["vault.hosts"]


def test_bootstrap_new_and_the_delta_list_the_same_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two readers of one producer cannot drift: what bootstrap marks `new` is what the delta carries."""
    vault, call = _served(tmp_path, monkeypatch)
    _as(monkeypatch, "session-a")
    for key in ("vault.hosts", "vault.runs", "vault.audits"):
        _promote(call, key)

    bootstrap = call("bootstrap", {"section": "vocabulary"})["vocabulary"]["relations"]
    new = set(bootstrap["new"])
    _as(monkeypatch, "session-b")
    packet = {"budget": {"limit_chars": 4000, "used_chars": 0}}
    with library_scope():
        vocabulary_delta.for_packet(vault, packet)

    assert new == {"vault.hosts", "vault.runs", "vault.audits"}
    assert bootstrap["new_descriptions"]["vault.hosts"] == "Synthetic relation vault.hosts."
    assert set(_keys(packet["vocabulary_delta"])) == new


def test_a_restricted_session_learns_nothing_of_a_private_promotion(private_instances, vault, monkeypatch) -> None:  # noqa: F811
    from evermatter.governance.principal import request_scope

    def packet_for(principal, session: str) -> dict:
        _as(monkeypatch, session)
        packet = {"budget": {"limit_chars": 4000, "used_chars": 0}}
        with request_scope(principal):
            vocabulary_delta.for_packet(vault, packet)
        return packet

    def save_type(principal, *, scope, key: str) -> None:
        with request_scope(principal):
            inspected = commands.op_schema_memory(vault, "inspect", subject="entity-types", registry_scope=scope)
            saved = commands.op_schema_memory(
                vault, "save", subject="entity-types", registry_scope=scope,
                expected_hash=inspected["content_hash"], why="Add a synthetic entity type.",
                proposal={"upsert": {key: {
                    "label": key.title(), "guidance": "A synthetic place.", "parent": "concept",
                    "attributes": {"folder": key.title()},
                }}},
            )
            assert saved["valid"], saved

    full, limited = private_instances("full"), private_instances("limited")
    # The limited session is told about the public baseline first, so later changes are measured against it.
    save_type(full, scope=None, key="depot")
    assert _keys(packet_for(limited, "limited-session").get("vocabulary_delta")) == ["depot"]

    # A private promotion changes nothing the limited session can see: no block, no count, no ledger move.
    for number in range(6):
        save_type(full, scope=SCOPE, key=f"hidden{number}")
    assert "vocabulary_delta" not in packet_for(limited, "limited-session")

    # A public promotion made in the same stretch is told without any trace of the six private ones.
    save_type(full, scope=None, key="harbour")
    told = packet_for(limited, "limited-session")["vocabulary_delta"]
    assert told == {"entries": [{
        "registry": "entity-types", "key": "harbour", "label": "Harbour",
        "description": "A synthetic place.", "parent": "concept",
    }]}

    # The audience that may read the private instance does see it.
    seen = packet_for(full, "full-session")["vocabulary_delta"]
    assert _keys(seen) == ["harbour", "hidden5", "hidden4", "hidden3", "hidden2"]
    assert seen["more"] == 3


def test_a_caller_whose_history_is_withheld_is_never_served_rows_read_for_another(
    vault, monkeypatch
) -> None:
    """Rows are kept per admitted digest, but the history admission behind them follows the audience
    and the policy. Two callers admitted to the same registries can still differ on their
    history."""
    from test_governance_egress import EXTERNAL, write_rule, write_scope

    from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope

    owner, external = owner_principal(), RequestPrincipal(audience_id=EXTERNAL, surface="mcp")

    def packet_for(principal, session: str) -> dict:
        _as(monkeypatch, session)
        packet = {"budget": {"limit_chars": 4000, "used_chars": 0}}
        with request_scope(principal):
            vocabulary_delta.for_packet(vault, packet)
        return packet

    with request_scope(owner):
        inspected = commands.op_schema_memory(vault, "inspect", subject="relations")
        saved = commands.op_schema_memory(
            vault, "save", subject="relations", expected_hash=inspected["content_hash"],
            why="Register a synthetic relation.",
            proposal={
                "upsert": {
                    "vault.hosts": {"parent": "relates_to", "description": "Synthetic relation."}
                }
            },
        )
        assert saved["valid"], saved

    assert _keys(packet_for(external, "external-before").get("vocabulary_delta")) == ["vault.hosts"]

    # The policy now withholds the registry history from the external audience and nothing else.
    write_scope(vault, paths="Knowledge Base/_Schema/history/**", name="History")
    write_rule(vault, ceiling=0)

    assert _keys(packet_for(owner, "owner-session").get("vocabulary_delta")) == ["vault.hosts"]
    assert "vocabulary_delta" not in packet_for(external, "external-after")


def test_a_caller_whose_declared_purpose_withholds_the_history_is_not_served_rows_read_for_another(
    vault, monkeypatch
) -> None:
    """History admission also follows the purpose a caller declares. Two callers of one audience
    share the registries they are admitted to and can still differ on what their history shows."""
    from test_governance_egress import EXTERNAL, write_rule, write_scope

    from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope

    def packet_for(purpose: str | None, session: str) -> dict:
        _as(monkeypatch, session)
        packet = {"budget": {"limit_chars": 4000, "used_chars": 0}}
        with request_scope(RequestPrincipal(audience_id=EXTERNAL, surface="mcp", purpose=purpose)):
            vocabulary_delta.for_packet(vault, packet)
        return packet

    with request_scope(owner_principal()):
        inspected = commands.op_schema_memory(vault, "inspect", subject="relations")
        saved = commands.op_schema_memory(
            vault, "save", subject="relations", expected_hash=inspected["content_hash"],
            why="Register a synthetic relation.",
            proposal={
                "upsert": {
                    "vault.hosts": {"parent": "relates_to", "description": "Synthetic relation."}
                }
            },
        )
        assert saved["valid"], saved

    # The registry history is withheld from the external audience only under the marketing purpose.
    write_scope(vault, paths="Knowledge Base/_Schema/history/**", name="History")
    write_rule(vault, ceiling=0, extra="purpose: marketing\npurpose_condition: matches\n")

    assert "vocabulary_delta" not in packet_for("marketing", "marketing-first")
    assert _keys(packet_for(None, "no-purpose").get("vocabulary_delta")) == ["vault.hosts"]
    assert "vocabulary_delta" not in packet_for("marketing", "marketing-after")


def test_an_unchanged_vault_reads_no_registry_again_and_a_promotion_is_read_at_the_next_activation(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches the owner's admission pass loading every registry on every activation, and a kept pass hiding a save.

    The pass is kept under every input it reads, so an activation over an unchanged vault loads no registry, and
    a registry save moves the overlay's identity, so the next activation reads it and owes the new entry.
    """
    from test_recent_promotions import _save_relation

    from evermatter.vocabulary import registry

    loads: list[str] = []
    real_load = registry.load

    def counted_load(spec, *args, **kwargs):
        loads.append(spec.name)
        return real_load(spec, *args, **kwargs)

    monkeypatch.setattr(registry, "load", counted_load)

    def activate() -> list[str]:
        packet = {"budget": {"limit_chars": 4000, "used_chars": 0}}
        with library_scope():
            vocabulary_delta.for_packet(vault, packet)
        return _keys(packet.get("vocabulary_delta"))

    _as(monkeypatch, "session-a")
    _save_relation(vault, "vault.hosts", parent="relates_to")
    _as(monkeypatch, "session-b")
    assert activate() == ["vault.hosts"]

    loads.clear()
    assert activate() == []
    assert activate() == []
    assert loads == [], "an unchanged vault must not load its registries again"

    _as(monkeypatch, "session-a")
    _save_relation(vault, "vault.runs", parent="relates_to")
    _as(monkeypatch, "session-b")
    loads.clear()
    assert activate() == ["vault.runs"]
    assert "relations" in loads


def test_a_stored_commit_to_an_overlay_moves_the_kept_owner_pass(
    store_vault: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """Catches a kept owner pass that misses a stored overlay commit, which no file stat sees.

    In store mode the overlay's file is only a projection, here never written, so the key must move with the
    stored page itself, or the owner keeps the old vocabulary until the process restarts.
    """
    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.vault_store import write
    from evermatter.vocabulary import registry, registry_specs

    root = store_vault
    assert migrate_apply(root) == 0
    loads: list[str] = []
    real_load = registry.load

    def counted_load(spec, *args, **kwargs):
        loads.append(spec.name)
        return real_load(spec, *args, **kwargs)

    monkeypatch.setattr(registry, "load", counted_load)

    def activate() -> None:
        packet = {"budget": {"limit_chars": 4000, "used_chars": 0}}
        with library_scope():
            vocabulary_delta.for_packet(root, packet)

    _as(monkeypatch, "session-b")
    activate()
    assert "relations" in loads
    loads.clear()
    activate()
    activate()
    assert loads == [], "an unchanged stored vault must keep the owner's pass"

    overlay = registry_specs()["relations"].overlay(root).relative_to(root).as_posix()
    body = b"schema_version: 1\nextensions:\n  x.moors: {parent: relates_to, description: Ties a vessel to}\n"
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(root, handle), write.StoreChange(
            write.Origin.GOVERNED, "test", puts=(write.PagePut(overlay, body),),
        ))
    assert not (root / overlay).exists() or (root / overlay).read_bytes() != body, "the commit must not reach the file"
    loads.clear()
    activate()
    assert "relations" in loads, "a stored overlay commit must move the key"


def test_one_caller_s_name_for_its_conversation_reaches_no_other_caller_s_record(
    private_instances, vault, monkeypatch,  # noqa: F811
) -> None:
    """A caller chooses its own `session` value. The same value from a client with narrower access has its own record."""
    from evermatter.governance.principal import request_scope

    full, limited = private_instances("full"), private_instances("limited")
    with request_scope(full):
        inspected = commands.op_schema_memory(vault, "inspect", subject="entity-types")
        commands.op_schema_memory(
            vault, "save", subject="entity-types", expected_hash=inspected["content_hash"], why="Add a synthetic type.",
            proposal={"upsert": {"depot": {"label": "Depot", "guidance": "A synthetic place.", "parent": "concept",
                                           "attributes": {"folder": "Depot"}}}})
    _as(monkeypatch, "one-request")
    monkeypatch.setattr(command_surface, "mcp_session_is_per_call", lambda: True)

    def told(principal) -> list[str]:
        packet = {"budget": {"limit_chars": 4000, "used_chars": 0}}
        with request_scope(principal):
            vocabulary_delta.for_packet(vault, packet, session="the same value")
        return _keys(packet.get("vocabulary_delta"))

    assert told(full) == ["depot"] and told(full) == []
    assert told(limited) == ["depot"] and told(limited) == []


def test_a_claim_goes_back_under_the_key_it_was_made_with(vault, monkeypatch) -> None:
    """The door gives a claim back after the request, when the caller is no longer known and the day may be another."""
    from evermatter import due_state, read_door, read_door_recall

    who = {"conversation": "client:one@a day"}
    monkeypatch.setattr(due_state, "conversation_session", lambda session=None, **_: who["conversation"])
    attempt = read_door.Attempt(command="recall_context")
    claim = {"scope": "vocabulary", "value": "told", "previous": None}
    assert read_door_recall._won(attempt, claim, {"previous": None, "vault_root": vault, "session": None})
    who["conversation"] = None
    attempt.take_back()
    who["conversation"] = "client:one@a day"
    assert due_state.acknowledged("vocabulary", vault_root=vault) is None


def test_a_recall_that_had_no_time_for_the_words_answers_for_them_when_the_door_asks_again(tmp_path, monkeypatch):
    """Catches a right engine that counts as wrong, because the second read is silent on the words that the first one did
    not get to, and one whose missing or wrong words nobody ever finds."""
    vault, call = _served(tmp_path, monkeypatch)
    _as(monkeypatch, "session-a")
    _promote(call, "vault.hosts")
    _as(monkeypatch, "session-b")
    real, late = request_budget.skipped_at_deadline, [True]
    monkeypatch.setattr(request_budget, "skipped_at_deadline", lambda stage, **how: (
        True if late[0] and stage == vocabulary_delta.STAGE else real(stage, **how)))
    turn = "which relations exist in this vault?"

    def asked(again=b"", sample=None):
        marks = []
        held = [(var, var.set(value)) for var, value in (
            (read_door._LEFT, marks), (read_door._AGAIN, again),
            (read_door.VOCABULARY_REPLAY, None if sample is None else read_door.vocabulary_replay(json.dumps(sample).encode())))]
        try:
            # Room for both replies: one that was cut for the new words would differ in more than these.
            return call("recall_context", {"turn": turn, "max_chars": 8000}), marks
        finally:
            for var, token in held:
                var.reset(token)

    def judged(worker, engine, left, kept):
        sent = (json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": reply}}).encode() for reply in (worker, engine))
        # The engine is Python here, too, so only what the two leave of the vocabulary counts.
        left, kept = ([one for one in side if one.startswith(told) or one == unread] for side in (left, kept))
        return read_door_shadow.compare(*sent, (left, kept), recall=True)

    unread, told = read_door.mark({"kind": read_door.VOCABULARY_UNREAD}), ("claim:", "vocabulary_proposal:")
    first, left = asked()
    assert unread in left and "vocabulary_delta" not in first and read_door.vocabulary_basis(left) is None
    # The engine's shadow reads the ledger itself then, and the door hands on what it found there.
    attempt = read_door.Attempt(shadow=True, vocabulary=read_door.vocabulary_basis(left))
    token = read_door.ATTEMPT.set(attempt)
    try:
        with library_scope():
            assert read_engine_recall_day._vocabulary_delta(vault, {"turn": turn})["added"]
    finally:
        read_door.ATTEMPT.reset(token)
    assert attempt.vocabulary == (None, True)
    late[0] = False
    silent, said = asked(b"anew")
    assert "vocabulary_delta" not in silent and unread in said, "without the sample it says again that it did not read them"
    second, again = asked(b"anew", attempt.vocabulary)
    engine, kept = asked()
    assert _keys(second["vocabulary_delta"]) == _keys(engine["vocabulary_delta"]) == ["vault.hosts"], "neither second read told them"
    assert unread not in again and [one for one in again if one.startswith(told)] == [one for one in kept if one.startswith(told)]
    for worker, marks in ((first, left), (silent, said)):
        found = judged(worker, engine, marks, kept)
        assert found == read_door_shadow.Compared("worker_warming", ("$.reply.vocabulary_delta",)), found.classes
    assert judged(second, engine, again, kept).verdict == "same"
    without = {name: value for name, value in engine.items() if name != "vocabulary_delta"}
    other = {**engine, "vocabulary_delta": {**engine["vocabulary_delta"], "new": 2}}
    for wrong in (without, other):
        assert judged(second, wrong, again, kept).verdict == "differs"
