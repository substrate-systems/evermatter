"""Default audit progress uses the real serving door and review worker."""

import asyncio
import datetime as dt
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from fastmcp.exceptions import ToolError

from evermatter import (
    access,
    audit,
    audit_counts,
    commands,
    foreground_priority,
    private_state,
    review_pass,
    server,
    serving_vault,
    state_paths,
)
from evermatter.collection_store import connection
from evermatter.governance import egress, principal, raw_protection
from evermatter.server_runtime import LocalRuntimeActivation


@pytest.fixture
def serving_audit(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "600")
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_GAP_FACTOR", "0.001")
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: False)
    mcp = server.build_server(require_auth=False)
    runtime = LocalRuntimeActivation(vault, deferred=True)
    runtime.serves_upload_sessions = True
    runtime._start_review_pass(vault)

    def call(**arguments):
        result = asyncio.run(mcp.call_tool(
            "inspect_memory",
            {"operation": "maintenance.audit", "arguments": arguments},
            run_middleware=True,
        ))
        return result.structured_content

    try:
        yield call, runtime.review_pass
    finally:
        review_pass.stop(worker=runtime.review_pass)


def _read_counts(call):
    return call(detail="counts")["audit_counts"]


def _wait_for_counts(call, expected):
    deadline = time.monotonic() + 8
    while True:
        progress = _read_counts(call)
        if progress["status"] == expected:
            return progress
        assert time.monotonic() < deadline, progress
        time.sleep(0.05)


def test_served_count_progress_coalesces_one_default_pass(vault, serving_audit, monkeypatch):
    from evermatter import sensed_model, sensing

    call, _ = serving_audit
    parse = audit._parse_all
    entered, finish = threading.Event(), threading.Event()
    parsed = []
    (vault / "Knowledge Base" / "Notes" / "closed.md").write_bytes(b"\xff")

    def slow_parse(*args, **kwargs):
        parsed.append(threading.current_thread().name)
        entered.set()
        assert finish.wait(5)
        return parse(*args, **kwargs)

    def no_model_work(*args, **kwargs):
        pytest.fail("the audit worker submitted a model job")

    monkeypatch.setenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", "1")
    monkeypatch.setattr(audit, "_parse_all", slow_parse)
    monkeypatch.setattr(sensing, "enabled", lambda: True)
    monkeypatch.setattr(sensed_model, "submit_scope", no_model_work)
    try:
        with foreground_priority.foreground():
            assert _read_counts(call)["status"] in ("queued", "running")
            assert not entered.is_set()
        assert entered.wait(5)
        for _ in range(3):
            assert _read_counts(call)["status"] == "running"
        selected = call(categories=["owner_identity"])["meta"]["coverage"]
        assert list(selected["checks"]) == ["owner_identity"]
        assert parsed == ["exomem-review-pass"]
    finally:
        finish.set()

    # The real checks ran, so this is the dated full pass; a check that is off has no count in it.
    history = _wait_for_counts(call, "completed")
    assert history["last_full_pass"] == history["latest_attempt"]
    assert history["latest_attempt"]["every_check_ran"] is True
    assert history["latest_attempt"]["counts"]["original_fixity"] is None
    assert history["latest_attempt"]["counts"]["tag_inconsistency"] is not None
    assert history["latest_attempt"]["counts"].keys() == set(audit.ALL_CATEGORIES)
    assert _read_counts(call) == history
    assert history["latest_attempt"]["unreadable_inputs"] == 1
    assert "could not read 1 " in call(detail="counts")["outcome"]
    assert parsed == ["exomem-review-pass"]


def test_served_complete_count_survives_stop_and_authority_change(vault, serving_audit, monkeypatch):
    call, thread = serving_audit
    counts = dict.fromkeys(audit.ALL_CATEGORIES, 0)
    counts["broken_wikilink"] = 2

    def measured(*args, **kwargs):
        # Supply known counts from the producers. This test exercises retention, not the checks.
        return audit.AuditReport([], {}, {"coverage": {
            "complete": True,
            "checks": {name: {"status": "interrupted" if count is None else "complete", "count": count}
                       for name, count in counts.items()},
        }})

    monkeypatch.setattr(audit, "audit", measured)
    complete = _wait_for_counts(call, "completed")
    assert complete["latest_attempt"] == complete["last_full_pass"]
    assert complete["last_full_pass"]["counts"] == counts
    assert complete["last_full_pass"]["started_at"] <= complete["last_full_pass"]["finished_at"]
    review_pass.stop(worker=thread)

    after_stop = _read_counts(call)
    assert after_stop == dict(complete, status="unavailable")
    restarted = review_pass.start(vault)
    try:
        assert _read_counts(call) == complete
        # MCP refuses an unbound guest before dispatch. The command independently
        # denies a bound restricted caller before reading any retained counts.
        guest = principal.most_restrictive_principal(surface="mcp")
        with monkeypatch.context() as transport:
            transport.setattr(principal, "resolve_mcp_principal", lambda: guest)
            with pytest.raises(ToolError, match="authorization session is unavailable"):
                call(detail="counts")
        with principal.request_scope(guest):
            restricted = commands.op_audit(vault, detail="counts")
        assert restricted["available"] is False
        assert "audit_counts" not in restricted

        # The owner loses aggregate authority after the state has entered the response.
        filter_result = egress._postfilter
        allowed = True
        monkeypatch.setattr(raw_protection, "_authority", lambda *args, **kwargs: (allowed, None))

        def filter_then_revoke(*args, **kwargs):
            nonlocal allowed
            result = filter_result(*args, **kwargs)
            allowed = False
            return result

        with monkeypatch.context() as revoked:
            revoked.setattr(egress, "_postfilter", filter_then_revoke)
            refused = call(detail="counts")
        assert refused["available"] is False
        assert "audit_counts" not in refused
        allowed = True

        path = state_paths.vault_state_dir(vault) / audit_counts.FILENAME
        expired = json.loads(path.read_text(encoding="utf-8"))
        started = dt.datetime.now(dt.UTC) - dt.timedelta(hours=2)
        for key in ("latest_attempt", "last_full_pass"):
            expired[key]["started_at"] = started.isoformat()
            expired[key]["finished_at"] = (started + dt.timedelta(seconds=1)).isoformat()
        path.write_text(json.dumps(expired), encoding="utf-8")
        counts["original_fixity"] = None
        partial = _wait_for_counts(call, "partial")
        assert partial["latest_attempt"]["counts"]["original_fixity"] is None
        assert partial["last_full_pass"] == expired["last_full_pass"]

        wrong_vault = json.loads(path.read_text(encoding="utf-8"))
        wrong_vault["vault"] = "other-vault"
        path.write_text(json.dumps(wrong_vault), encoding="utf-8")
        review_pass.stop(worker=restarted)
        assert _read_counts(call) == {"status": "unavailable", "last_full_pass": None, "latest_attempt": None}
    finally:
        review_pass.stop(worker=restarted)


def test_complete_foreground_default_audit_reaches_worker_after_release(serving_audit, monkeypatch):
    call, _ = serving_audit
    defaults = []

    def measured(*args, **kwargs):
        if kwargs.get("categories") is not None:
            return actual(*args, **kwargs)
        defaults.append(kwargs.get("enrich_sensing", True))
        return audit.AuditReport([], {}, {"coverage": {
            "complete": True,
            "checks": dict.fromkeys(audit.ALL_CATEGORIES, {"status": "complete", "count": 0}),
        }})

    actual = audit.audit
    monkeypatch.setattr(audit, "audit", measured)
    assert call(categories=["tag_inconsistency"])["meta"]["coverage"]["complete"]
    assert call()["presentation"]["actionable_count"] == 0
    assert _wait_for_counts(call, "completed")["last_full_pass"]["counts"]["tag_inconsistency"] == 0
    assert defaults == [True]


def test_stopped_worker_cannot_publish_staged_audit_counts(vault, serving_audit, monkeypatch):
    call, thread = serving_audit
    staged, finish = threading.Event(), threading.Event()
    stage_record = private_state.stage_record

    @contextmanager
    def wait_before_publish(*args, **kwargs):
        with stage_record(*args, **kwargs) as path:
            staged.set()
            assert finish.wait(5)
            yield path

    monkeypatch.setattr(private_state, "stage_record", wait_before_publish)
    try:
        _read_counts(call)
        assert staged.wait(8)
        review_pass.stop(timeout=0, worker=thread)
    finally:
        finish.set()
        thread.join(5)
    assert not thread.is_alive()
    assert _read_counts(call) == {"status": "unavailable", "latest_attempt": None, "last_full_pass": None}
    assert not (state_paths.vault_state_dir(vault) / audit_counts.FILENAME).exists()


def test_counts_from_a_replaced_store_are_not_released(vault, serving_audit, tmp_path, monkeypatch):
    call, thread = serving_audit
    store = connection.store_path(vault)
    with connection.open_writer(store, lease_check=lambda: True):
        pass
    old_id = serving_vault.vault_id(vault)
    assert old_id is not None
    replacement = tmp_path / "replacement.sqlite"
    with connection.open_writer(replacement, lease_check=lambda: True):
        pass
    monkeypatch.setattr(audit, "audit", lambda *args, **kwargs: audit.AuditReport([], {}, {"coverage": {
        "complete": True,
        "checks": dict.fromkeys(audit.ALL_CATEGORIES, {"status": "complete", "count": 7}),
    }}))

    assert _wait_for_counts(call, "completed")["last_full_pass"]["counts"]["broken_wikilink"] == 7
    review_pass.stop(worker=thread)
    replacement.replace(store)
    assert _read_counts(call) == {"status": "unavailable", "last_full_pass": None, "latest_attempt": None}


def test_counts_from_before_a_change_of_the_access_rules_are_not_released(vault, serving_audit, monkeypatch):
    call, thread = serving_audit
    monkeypatch.setattr(audit, "audit", lambda *args, **kwargs: audit.AuditReport([], {}, {"coverage": {
        "complete": True,
        "checks": dict.fromkeys(audit.ALL_CATEGORIES, {"status": "complete", "count": 7}),
    }}))

    assert _wait_for_counts(call, "completed")["last_full_pass"]["counts"]["broken_wikilink"] == 7
    review_pass.stop(worker=thread)
    rules = access.access_config_path(vault)
    rules.parent.mkdir(parents=True, exist_ok=True)
    rules.write_text("excluded:\n  - Notes/Shut\n", encoding="utf-8")
    assert _read_counts(call) == {"status": "unavailable", "last_full_pass": None, "latest_attempt": None}


@pytest.mark.parametrize("rules", ["access", "governance"])
def test_counts_of_a_pass_are_dropped_when_a_rule_changed_and_was_put_back(vault, rules):
    folder = access.access_config_path(vault).parent
    path = folder / "_access.yaml" if rules == "access" else folder / "_Governance" / "rules" / "one.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    bindings = []
    for written, text in enumerate(("excluded: []\n", "excluded: [Notes/Shut]\n", "excluded: []\n"), start=1):
        path.write_text(text, encoding="utf-8")
        os.utime(path, ns=(written * 10**9, written * 10**9))  # so that a coarse file clock cannot give two alike
        bindings.append(audit_counts.vault_binding(vault))
        assert bindings[-1] is not None and bindings[-1] == audit_counts.vault_binding(vault)
    assert len(set(bindings)) == 3


def test_counts_of_a_pass_are_dropped_when_a_rules_folder_went_away_and_came_back(vault):
    kb = access.access_config_path(vault).parent
    rule = kb / "_Governance" / "rules" / "one.yaml"
    rule.parent.mkdir(parents=True, exist_ok=True)
    rule.write_text("excluded: []\n", encoding="utf-8")
    before = audit_counts.vault_binding(vault)
    assert before is not None and before == audit_counts.vault_binding(vault)

    time.sleep(0.05)  # only the folder's own change time tells the move, and no call can set it
    rule.parent.rename(kb / "Aside")
    away = audit_counts.vault_binding(vault)
    (kb / "Aside").rename(rule.parent)
    assert len({before, away, audit_counts.vault_binding(vault)}) == 3


def test_audit_poll_and_foreground_handoff_finish_while_counts_rename_waits(serving_audit, monkeypatch):
    call, _ = serving_audit
    rename = review_pass.os.replace
    publishing, finish = threading.Event(), threading.Event()

    def wait_on_counts(source, destination, *args, **kwargs):
        if str(destination).endswith(audit_counts.FILENAME):
            publishing.set()
            assert finish.wait(8)
        return rename(source, destination, *args, **kwargs)

    monkeypatch.setattr(review_pass.os, "replace", wait_on_counts)
    monkeypatch.setattr(audit, "audit", lambda *args, **kwargs: audit.AuditReport([], {}, {"coverage": {
        "complete": True,
        "checks": dict.fromkeys(audit.ALL_CATEGORIES, {"status": "complete", "count": 0}),
    }}))

    _read_counts(call)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            assert publishing.wait(5)
            assert pool.submit(_read_counts, call).result(timeout=2)["status"] == "running"
            assert pool.submit(call).result(timeout=2)["presentation"]["actionable_count"] == 0
        finally:
            finish.set()
