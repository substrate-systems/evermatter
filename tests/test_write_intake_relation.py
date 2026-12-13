"""A kept relation decision applies only to the suggestion and source bytes it bound."""

from __future__ import annotations

import json
import shutil
import sqlite3

import pytest
from conftest import FIXTURE_VAULT, initialize_vault_state_offline
from test_relation_queue_commands import _first_item, _group_hash, _offered, _seed, _write_page
from test_write_intake import _send
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_intake_redeem import _redeem
from test_write_no_loss import _command, _mcp, _mcp_call

from evermatter import commands, epistemic_graph, find, relation_queue, request_budget, write_intake
from evermatter.cli_ops import OpError


@pytest.fixture
def relation_vault(tmp_path, monkeypatch):
    """Use the two graph endpoints so the keep-time read need not scan unrelated fixture pages."""
    root = tmp_path / "vault"
    schema = "Knowledge Base/_Schema"
    shutil.copytree(FIXTURE_VAULT / schema, root / schema)
    initialize_vault_state_offline(root, source="relation proof fixture")
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    _seed(root)
    return root


def _edit_only_source_bytes(vault, source):
    text = source.read_text(encoding="utf-8").replace("type: insight", "type: 'insight'")
    source.write_text(text, encoding="utf-8")
    find.clear_cache()
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    return text


@pytest.mark.parametrize("changed", [False, True])
def test_a_wire_refused_relation_binds_before_reply_and_redeems_only_on_that_version(relation_vault, monkeypatch, changed):
    """The typed refusal precedes the writer binder. A later redeem must still use the kept page version."""
    vault = relation_vault
    item = _first_item(vault)
    source = vault / item["from"]
    original_hash = _group_hash(vault, "acorn.md")
    mcp = _mcp(monkeypatch)
    refused = _mcp_call(mcp, "decide_review_item", {
        "review_item": item["id"], "decision": "accept", "relation": _offered(item), "why": 17,
    })
    refused = refused.get("result", refused)
    assert "error" in refused, refused
    assert refused["error"]["code"] == "INVALID_ARGUMENT"
    ref = refused["error"]["kept"]["ref"]
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        (binding,) = conn.execute("SELECT resolved_guard FROM intake").fetchone()
    assert binding is not None, "the early refusal kept no source version"
    assert json.loads(binding) == {
        "ref": item["ref"], "path": item["from"], "expected_fingerprint": item["fingerprint"],
        "expected_hash": original_hash,
    }

    if changed:
        current = _edit_only_source_bytes(vault, source)
        # Equivalent YAML changes the file hash but leaves the relation evidence and candidate ID unchanged.
        assert _first_item(vault)["id"] == item["id"]
        assert _group_hash(vault, "acorn.md") != original_hash
    result = _mcp_call(mcp, "manage_memory", _redeem(ref, {"why": "Record the supported connection"}))

    if changed:
        error = result["error"]
        assert error["code"] == "KEPT_SAVE_TARGET_CHANGED" and "retry" not in error
        assert error["kept"]["ref"] == ref
        assert source.read_text(encoding="utf-8") == current
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            assert conn.execute("SELECT state, attempt_count, resolved_guard FROM intake").fetchall() == [
                ("kept", 1, binding),
            ]
    else:
        assert result["redeemed"] == {"ref": ref, "state": "applied"}
        assert source.read_text(encoding="utf-8").count("## Relations") == 1


def test_a_refused_relation_without_a_completed_proof_cannot_redeem(relation_vault, monkeypatch):
    """An expired keep-time queue read cannot adopt the source bytes seen at redeem time."""
    vault = relation_vault
    item = _first_item(vault)
    source = vault / item["from"]
    mcp = _mcp(monkeypatch)
    proof_checks = []

    def expire_proof(*args, **kwargs):
        check = request_budget.store_read_checkpoint()
        proof_checks.append(check)
        assert check is not None
        check.budget.deadline = 0.0
        request_budget.checkpoint()

    with monkeypatch.context() as elapsed:
        elapsed.setattr(relation_queue, "build_queue", expire_proof)
        refused = _mcp_call(mcp, "decide_review_item", {
            "review_item": item["id"], "decision": "accept", "relation": _offered(item), "why": 17,
        })

    error = refused.get("result", refused)["error"]
    assert error["code"] == "INVALID_ARGUMENT"
    assert len(proof_checks) == 1 and proof_checks[0] is not None
    ref = error["kept"]["ref"]
    current = _edit_only_source_bytes(vault, source)
    result = _mcp_call(mcp, "manage_memory", _redeem(ref, {"why": "Record the supported connection"}))

    assert result["error"]["code"] == "KEPT_SAVE_TARGET_UNVERIFIED"
    assert result["error"]["kept"]["ref"] == ref
    assert source.read_text(encoding="utf-8") == current


def test_a_relation_refused_after_binding_keeps_the_hash_the_writer_used(vault, managers, monkeypatch):
    """The source changes between binding and the first write. Keeping the refusal must not rebind its hash."""
    _seed(vault)
    item = _first_item(vault)
    source = vault / item["from"]
    original_hash = _group_hash(vault, "acorn.md")
    manager, _holder = managers
    mutation_guard = manager.mutation_guard

    def change_then_guard(*args, **kwargs):
        _edit_only_source_bytes(vault, source)
        return mutation_guard(*args, **kwargs)

    with monkeypatch.context() as change:
        change.setattr(manager, "mutation_guard", change_then_guard)
        with pytest.raises((ValueError, OpError), match="STALE_EDIT") as refused:
            _send(_command("connect_memory"), vault, {
                "operation": "accept-relation", "item_id": item["id"], "requested_relation": _offered(item),
                "why": "Record the supported connection",
            })
    ref = refused.value.kept["ref"]
    current = source.read_text(encoding="utf-8")
    assert _group_hash(vault, "acorn.md") != original_hash
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        (binding,) = conn.execute("SELECT resolved_guard FROM intake").fetchone()

    result = _mcp_call(_mcp(monkeypatch), "manage_memory", _redeem(ref, {}))

    assert result["error"]["code"] == "KEPT_SAVE_TARGET_CHANGED"
    assert "retry" not in result["error"]
    assert source.read_text(encoding="utf-8") == current
    assert json.loads(binding)["expected_hash"] == original_hash


def test_a_same_relation_redeem_refuses_a_replacement_hash(vault, monkeypatch):
    """An override cannot replace even the explicit hash of the same review candidate."""
    _seed(vault)
    item = _first_item(vault)
    source = vault / item["from"]
    original = source.read_bytes()
    with pytest.raises((ValueError, OpError), match="INVALID_ACCEPT") as refused:
        _send(_command("connect_memory"), vault, {
            "operation": "accept-relation", "ref": item["ref"], "path": item["from"],
            "expected_fingerprint": item["fingerprint"], "expected_hash": _group_hash(vault, "acorn.md"),
            "requested_relation": _offered(item), "why": " ",
        })
    ref = refused.value.kept["ref"]
    result = _mcp_call(_mcp(monkeypatch), "manage_memory", _redeem(ref, {
        "why": "Record the supported connection", "expected_hash": "a" * 64,
    }))

    assert result["error"]["code"] == "KEPT_SAVE_TARGET_CHANGED" and "retry" not in result["error"]
    assert source.read_bytes() == original
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT state, attempt_count FROM intake").fetchall() == [("kept", 1)]


def test_a_different_proven_review_item_is_a_separate_acceptance(vault, monkeypatch):
    """Accepting another suggestion must leave the original kept row and source untouched."""
    _seed(vault)
    other_source = _write_page(vault, "cedar", "See [[Knowledge Base/Notes/Insights/birch]].")
    find.clear_cache()
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    original_item = _first_item(vault)
    queue = commands.op_review_memory(vault, mode="relation-queue")
    other_item = next(item for group in queue["groups"] for item in group["items"]
                      if item["from"].endswith("cedar.md"))
    original_source = vault / original_item["from"]
    original = original_source.read_bytes()
    with pytest.raises((ValueError, OpError), match="INVALID_ACCEPT") as refused:
        _send(_command("connect_memory"), vault, {
            "operation": "accept-relation", "item_id": original_item["id"],
            "requested_relation": _offered(original_item), "why": " ",
        })
    ref = refused.value.kept["ref"]
    result = _mcp_call(_mcp(monkeypatch), "manage_memory", _redeem(ref, {
        "item_id": other_item["id"], "requested_relation": _offered(other_item),
        "why": "Record the other supported connection",
    }))

    result = result.get("result", result)
    assert result.get("redeemed") == {"ref": ref, "state": "kept"}, result
    assert original_source.read_bytes() == original
    assert "## Relations" in other_source.read_text(encoding="utf-8")
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT state, attempt_count FROM intake").fetchall() == [("kept", 1)]
