"""What the daily audit says of the rows that decide who may read a page, in a vault whose policy selects a class.

The store's own writer stands in for the core, as in `test_save_audit`. The names are invented.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import (
    DELTA,
    GAMMA,
    SIGMA,
    audited,
    commit,
    core_save,
    figures,
    room,  # noqa: F401
    spoil,
)
from test_save_audit_kept import clock, night  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401
from test_vault_store_readers import restrict_external

from evermatter import save_audit, save_audit_scopes
from evermatter.governance import policy
from evermatter.vault_store import derivation, rederive, scope_pass

pytestmark = pytest.mark.timeout(600)

FRAME = "Knowledge Base/Evidence/Video/harbour.mp4.frames/scene-001.jpg.md"
VIDEO = "Knowledge Base/Evidence/Video/harbour.mp4.md"


def page(title: str, text: str, more: str = "") -> bytes:
    return f"---\ntitle: {title}\ntype: note\n{more}---\n# {title}\n\n{text}\n".encode()


def passed(root: Path, writer) -> None:  # noqa: F811
    """Run the scope pass to its end, as the store's thread does."""
    retry = scope_pass.Retry()
    while scope_pass.settle(root, writer, retry) == rederive.ADVANCED:
        pass


@pytest.fixture
def governed(stored, writer):  # noqa: F811
    """A vault in store mode whose policy has a scope that selects a class."""
    restrict_external(stored, 'sensitivity: ["health"]')
    assert policy.load(stored).class_scope_ids and not policy.load(stored).blocked
    passed(stored, writer)
    return stored


def test_a_policy_that_selects_a_class_makes_no_page_different(governed, writer):  # noqa: F811
    """Catches an audit that derives without the policy, and so calls every page of such a vault different."""
    commit(writer, "a save of Python", GAMMA, page("Gamma log", "The tide table.", "sensitivity: [health]\n"))
    commit(writer, "a save of Python", SIGMA, page("Sigma log", "The rain table by [[Gamma log]]."))
    commit(writer, "a save of Python", VIDEO, page("Harbour film", "A boat.", "sensitivity: [health]\n"))
    commit(writer, "a save of Python", FRAME, page("Scene", "A mast.", "parent_media: Knowledge Base/Evidence/Video/harbour.mp4\n"))
    derivation.drain(governed, writer)
    passed(governed, writer)
    held = dict(rows(governed, "SELECT p.path, s.scope_ids FROM page_scope_set p JOIN scope_set s USING (scope_set_id)"))
    assert json.loads(held[GAMMA]) and json.loads(held[FRAME]) and not json.loads(held[SIGMA])
    made = audited(governed)
    print(json.dumps(made, indent=1))
    own = made["python"]["rows"]
    assert (made["state"], own["different"], own["classes"], own["unchecked"]) == (save_audit.NO_SAVES, 0, {}, {})
    assert own["checked"] >= 4 and made["scope_basis"] is None


@pytest.mark.parametrize(("statement", "found"), [
    pytest.param("UPDATE page_scope_set SET scope_set_id = (SELECT scope_set_id FROM scope_set WHERE scope_ids = '[]') WHERE path = ?",
                 "page_scope_set.scope_set_id:value", id="open to all"),
    pytest.param("DELETE FROM page_scope_set WHERE path = ?", "page_scope_set:missing", id="a lost row"),
    pytest.param("UPDATE page_scope_set SET epoch = 'another' WHERE path = ?", "page_scope_set.epoch:value", id="a wrong epoch"),
])
def test_a_spoiled_scope_row_of_the_core_is_reported(governed, writer, statement, found):  # noqa: F811
    """Catches an audit that leaves out who may read a page, and one that Python's own pages talk out of it."""
    core_save(governed, writer, "create_note", GAMMA, page("Gamma log", "The tide table.", "sensitivity: [health]\n"))
    core_save(governed, writer, "edit_note", DELTA, page("Delta log", "The wind table."))
    commit(writer, "a save of Python", SIGMA, page("Sigma log", "The rain table."))
    derivation.drain(governed, writer)
    passed(governed, writer)
    sound = audited(governed)
    assert (sound["state"], sound["commands"]["create_note"]["rows"]) == (save_audit.REQUESTS_UNJUDGED, figures(1))
    spoil(writer, (statement, (GAMMA,)))
    made = audited(governed)
    assert (made["state"], made["commands"]["create_note"]["rows"]["classes"]) == (save_audit.DIFFERENT, {found: 1})
    assert (made["commands"]["edit_note"]["rows"]["different"], made["python"]["rows"]["different"]) == (0, 0)


def test_a_night_without_the_policy_is_incomplete_and_the_next_one_judges_its_pages(governed, writer, clock):  # noqa: F811
    """Catches an audit that calls pages equal whose readers it could not judge, or that forgets them, and one that blames
    the core for a policy that did not read. The other rows of such a page are judged all the same."""
    core_save(governed, writer, "create_note", GAMMA, page("Gamma log", "The tide table.", "sensitivity: [health]\n"))
    core_save(governed, writer, "edit_note", DELTA, page("Delta log", "The wind table."))
    derivation.drain(governed, writer)
    passed(governed, writer)
    spoil(writer, ("DELETE FROM page_scope_set WHERE path = ?", (GAMMA,)), ("UPDATE pages SET title = 'Other' WHERE path = ?", (DELTA,)))
    scope = policy.governance_root(governed) / "scopes" / "secret.yaml"
    sound = scope.read_text("utf-8")
    scope.write_text("governance_version: 1\nid: not-an-id\n", "utf-8")
    policy.forget(governed)
    assert policy.load(governed).blocked
    made = night(governed)
    assert (made["scope_basis"], made["carried"]) == (save_audit_scopes.MISSING, {"pages": 2})
    assert made["commands"]["create_note"]["rows"] == figures(0, unchecked={"scope_basis_missing": 1})
    assert made["commands"]["edit_note"]["rows"]["classes"] == {"pages.title:value": 1}
    assert made["commands"]["edit_note"]["rows"]["unjudged"] == {"scope_basis_missing": 1}
    scope.write_text(sound, "utf-8")
    passed(governed, writer)
    made = night(governed)
    assert (made["scope_basis"], made["carried"]) == (None, {})
    assert made["commands"]["create_note"]["rows"]["classes"] == {"page_scope_set:missing": 1}


@pytest.mark.parametrize("reason", [save_audit_scopes.MISSING, save_audit_scopes.MOVED])
def test_an_audit_that_could_not_judge_the_readers_says_so_by_name(governed, writer, clock, monkeypatch, reason):  # noqa: F811
    """Catches a policy that changed while the store was copied, and one that did not read then: neither night is a sound one."""
    core_save(governed, writer, "create_note", GAMMA, page("Gamma log", "The tide table."))
    derivation.drain(governed, writer)
    passed(governed, writer)
    first = save_audit_scopes.observed(governed)
    seen = iter([first, None if reason == save_audit_scopes.MISSING else type(first)(first.policy, "a later epoch")])
    with monkeypatch.context() as during:
        during.setattr(save_audit_scopes, "observed", lambda root: next(seen))
        made = night(governed)
    assert (made["state"], made["scope_basis"], made["stopped"]) == (save_audit.INCOMPLETE, reason, None)
    said = save_audit.status(governed)
    assert "did not judge who may read the pages" in said["summary"] and reason in said["summary"] and not said["differences"]
    assert night(governed)["state"] == save_audit.EQUAL


def test_a_row_that_waits_for_the_pass_after_a_policy_change_is_no_fault(governed, writer, clock):  # noqa: F811
    """Catches an audit that calls every page different on the night after the owner changed the policy."""
    core_save(governed, writer, "create_note", GAMMA, page("Gamma log", "The tide table.", "sensitivity: [health]\n"))
    derivation.drain(governed, writer)
    passed(governed, writer)
    scope = policy.governance_root(governed) / "scopes" / "secret.yaml"
    scope.write_text(scope.read_text("utf-8").replace("health", "identity"), "utf-8")
    made = night(governed)
    assert made["commands"]["create_note"]["rows"] == figures(0, unchecked={"scope_set_waits": 1})
    assert (made["python"] or {}).get("rows", {}).get("different", 0) == 0 and made["carried"] == {"pages": 1}
    passed(governed, writer)
    made = night(governed)
    assert (made["state"], made["commands"]["create_note"]["rows"], made["carried"]) == (save_audit.EQUAL, figures(1), {})


def test_no_page_of_python_excuses_the_core_for_who_may_read_a_page(governed, writer, clock):  # noqa: F811
    """Catches a core that opens a page to all, beside a page of Python's that a fault opened as well."""
    core_save(governed, writer, "create_note", GAMMA, page("Gamma log", "The tide table.", "sensitivity: [health]\n"))
    commit(writer, "a save of Python", SIGMA, page("Sigma log", "The rain table.", "sensitivity: [health]\n"))
    derivation.drain(governed, writer)
    passed(governed, writer)
    spoil(writer, ("DELETE FROM page_scope_set WHERE path IN (?, ?)", (GAMMA, SIGMA)))
    made = night(governed)
    assert made["python"]["rows"]["classes"] == made["commands"]["create_note"]["rows"]["classes"] == {"page_scope_set:missing": 1}
    said = save_audit.status(governed)
    assert not said["differences"]["create_note"]["python_too"] and "back to Python" in said["summary"]


def test_the_time_for_deriving_ends_the_night_and_the_rest_goes_first_the_next(governed, writer, clock, monkeypatch):  # noqa: F811
    """Catches a slow machine whose nights read as broken off, or whose pages past the time are never judged."""
    core_save(governed, writer, "create_note", GAMMA, page("Gamma log", "The tide table."))
    derivation.drain(governed, writer)
    passed(governed, writer)
    with monkeypatch.context() as slow:
        slow.setattr(save_audit, "DERIVE_SECONDS", 0.0)
        made = night(governed)
    assert (made["state"], made["stopped"], made["carried"]) == (save_audit.REQUESTS_UNJUDGED, None, {"pages": 1})
    assert made["commands"]["create_note"]["rows"] == figures(0, unchecked={"over_time": 1})
    assert "did not reach 1" in save_audit.status(governed)["summary"]
    made = night(governed)
    assert (made["state"], made["commands"]["create_note"]["rows"], made["carried"]) == (save_audit.EQUAL, figures(1), {})
