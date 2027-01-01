"""Which vault served a call, and the operator's read-only mode (OpenSpec name-the-serving-vault).

An agent with two memory connectors can only tell the vaults apart by the `store` block that every
result carries, and can only move a refused write to the right vault through the refusal's primary.
These cases send calls the way an agent or a CLI writer sends them and read what comes back.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from test_package_skills import SCHEMA_ROOT, memory_connectors_block
from test_write_intake import _Hold, _remember_kwargs, _send, _wait_for_state
from test_write_intake import (
    _short_intake_wait as _short_intake_wait,  # noqa: F401 - the autouse fixture
)
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_no_loss import _mcp, _mcp_call

from evermatter import (
    agent_refusal,
    commands,
    media_jobs,
    serving_vault,
    write_intake,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import local_owner_principal, request_scope

PRIMARY_ID = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
PRIMARY = {"label": "Home notes", "address": "https://memory.example.org/mcp", "vault_id": PRIMARY_ID}
NOTHING_HELD = {"kept_saves": 0, "import_stages": 0, "projection_intents": 0, "running_imports": 0}


@pytest.fixture(autouse=True)
def _fresh_settings(monkeypatch: pytest.MonkeyPatch):
    """Each case sets its own operator settings; the module caches what it read for the process."""
    for name in serving_vault.SETTINGS:
        monkeypatch.delenv(name, raising=False)
    # No managed install unless a case makes one, so no machine's own `service.env` leaks in.
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", "/nonexistent/service.env")
    serving_vault.reset_for_tests()
    yield
    serving_vault.reset_for_tests()


def _read_only_with_primary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", "Archive")
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    monkeypatch.setenv("EVERMATTER_PRIMARY_VAULT_LABEL", PRIMARY["label"])
    monkeypatch.setenv("EVERMATTER_PRIMARY_VAULT_ADDRESS", PRIMARY["address"])
    monkeypatch.setenv("EVERMATTER_PRIMARY_VAULT_ID", PRIMARY_ID)


def _command(name: str):
    return next(c for c in commands.product_commands_for("mcp") if c.name == name)


def _invoke(vault: Path, name: str, arguments: dict):
    with request_scope(local_owner_principal(surface="mcp")):
        return writer_lease.invoke_command(_command(name), vault, **arguments)


def _intake_rows(vault: Path) -> list[tuple]:
    if not write_intake.store_path(vault).exists():
        return []
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        return conn.execute("SELECT state, command FROM intake ORDER BY seq").fetchall()


# --------------------------------------------------------------------------- the refusal


def test_a_read_only_vault_refuses_a_write_with_its_primary_and_changes_nothing(vault: Path, monkeypatch) -> None:
    """Defect this prevents: a write to the old vault of a move landed there, or the agent sent it anywhere."""
    _read_only_with_primary(monkeypatch)
    pages_before = sorted(path.relative_to(vault) for path in vault.rglob("*.md"))

    reply = _mcp_call(_mcp(monkeypatch), "create_note", {
        "title": "Field notes", "content": "# Field notes\n\nThe north meadow floods in spring.",
        "unlinked_reason": "synthetic",
    })

    error = reply["error"]
    assert error["code"] == "VAULT_READ_ONLY"
    assert error["primary"] == PRIMARY
    assert "retry" not in error
    assert error["message"].startswith("Nothing was saved: Archive is read-only.")
    assert f"store.vault_id {PRIMARY_ID}" in error["message"]
    assert reply["store"]["read_only"] is True and reply["store"]["label"] == "Archive"
    assert sorted(path.relative_to(vault) for path in vault.rglob("*.md")) == pages_before
    assert _intake_rows(vault) == []  # a refused covered save keeps no row


@pytest.mark.parametrize(
    ("code", "committed", "write", "carries"),
    [
        ("MUTATION_OUTCOME_UNKNOWN", None, True, True),
        ("VAULT_READ_ONLY", False, True, False),
        ("BATCH_CLEANUP_INCOMPLETE", True, True, False),
        ("NOT_FOUND", False, False, False),
    ],
    ids=["failed-write", "read-only-refusal", "saved-write", "failed-read"],
)
def test_rule_2_ends_every_failed_write_message(code: str, committed: bool | None, write: bool, carries: bool) -> None:
    """Defect this prevents: an agent whose save failed at one vault sent it through another memory connector."""
    refusal = {"code": code, "message": "The call did not complete.", "committed": committed}

    reply = agent_refusal.reply(
        refusal, None, command="create_note", called={}, parameters=(), write=write, full=False, envelope=refusal
    )

    assert reply["error"]["message"].endswith(serving_vault.FAILED_WRITE_RULE) is carries


#: The decision points that the skills' `## Memory connectors` block and each server carrier of the same rule both
#: word verbatim. The server words each rule for its own reader (the refusal names the primary's vault id, the
#: bootstrap rule stays compact for the core's byte ceiling), so a carrier cannot be the block's sentence itself.
SHARED_RULE_PHRASES = {
    "rule 1, the read-only refusal": (
        "call once", "store.vault_id", "store.read_only is absent or false", "Never guess by name.",
        "If none matches", "write nothing elsewhere",
    ),
    "rule 2, every other failed write": ("through another memory connector",),
    "rule 3, the bootstrap core": (
        "default connector first, even if", "read-only", "VAULT_READ_ONLY", "redirect", "store.vault_id values",
    ),
    "rule 3, the tools that create an item": (
        "writable connectors show different store.vault_id values", "ask which to use before writing",
    ),
}


def test_the_server_and_the_skills_state_the_same_routing_rules(monkeypatch) -> None:
    """Defect this prevents: an edit to the skills' routing rules, or to the server's, reaches one side only, so an
    agent with the skill and an agent with only the server's refusal and bootstrap route the same save differently."""
    _read_only_with_primary(monkeypatch)
    carriers = {
        "rule 1, the read-only refusal": serving_vault.refusal(None).message,
        "rule 2, every other failed write": serving_vault.FAILED_WRITE_RULE,
        "rule 3, the bootstrap core": serving_vault.WRITABLE_SERVERS_RULE,
        "rule 3, the tools that create an item": serving_vault.NEW_ITEM_RULE,
    }
    # The block marks names as code; the server's plain text does not.
    block = " ".join(memory_connectors_block(SCHEMA_ROOT / "SKILL.md").replace("`", "").split())

    for rule, phrases in SHARED_RULE_PHRASES.items():
        for phrase in phrases:
            assert phrase in block, f"the skills' block no longer says {phrase!r}; reword {rule} with it"
            assert phrase in carriers[rule], f"{rule} no longer says {phrase!r}; reword the skills' block with it"


def test_without_a_valid_primary_the_refusal_says_to_tell_the_person(vault: Path, monkeypatch, caplog) -> None:
    """An invalid address must not become a destination: the agent would send the write to an unknown server."""
    _read_only_with_primary(monkeypatch)
    monkeypatch.setenv("EVERMATTER_PRIMARY_VAULT_ADDRESS", "memory.example.org/mcp")

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"), pytest.raises(OpError) as refused:
        _invoke(vault, "remember", {"title": "Field notes", "content": "# Field notes\n\nA note."})

    assert refused.value.code == "VAULT_READ_ONLY"
    assert "primary" not in refused.value.details
    assert refused.value.message.endswith("Tell the person, and write nothing elsewhere.")
    assert "EVERMATTER_PRIMARY_VAULT_ADDRESS" in caplog.text


# Each form below only previews or plans a write. A passing preview of a write that the vault then refuses
# wastes the agent's work, so the mode refuses it too (D11). One case per registry adapter that branches.
@pytest.mark.parametrize(("name", "arguments"), [
    ("remember", {"title": "Field notes", "content": "# Field notes\n\nA note.", "validate_only": True}),
    ("edit_memory", {"path": "Knowledge Base/Notes/x.md", "why": "fix", "validate_only": True,
                     "operation": {"kind": "replace_string", "old_string": "a", "new_string": "b"}}),
    ("manage_memory_file", {"operation": "create", "validate_only": True}),
    ("maintain_memory", {"mode": "fix"}),
    ("maintain_memory", {"mode": "reconcile", "dry_run": True}),
    ("maintain_memory", {"mode": "tag-variants"}),
    ("record_memory", {"action": "import", "import_request": {"mode": "preview", "source_ref": "x"}}),
    ("maintain_memory", {"mode": "curation", "curation_action": "preview"}),
    ("schema_memory", {"operation": "preview"}),
    ("plan_memory", {"action": "validate"}),
    ("record_memory", {"action": "validate"}),
    ("observe_memory", {"operation": "validate"}),
    ("capture_source", {"title": "Article", "fetch_link": "https://example.org/a"}),
    ("adoption_studio", {"action": "file", "path": "_Imports/imp-a", "wait": False}),
    ("transfer_artifact", {"operation": "cancel"}),
])
def test_a_read_only_vault_refuses_each_preview_and_each_write_outside_the_writer(
    vault: Path, monkeypatch, name: str, arguments: dict
) -> None:
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")

    with pytest.raises(OpError) as refused:
        _invoke(vault, name, arguments)

    assert refused.value.code == "VAULT_READ_ONLY"


def test_a_refused_cancel_leaves_the_uploads_held_and_names_no_primary(vault: Path, monkeypatch) -> None:
    """The primary has no such upload id: a refusal that sent the cancel there would find nothing to cancel."""
    _read_only_with_primary(monkeypatch)

    with pytest.raises(OpError) as refused:
        _invoke(vault, "transfer_artifact", {"operation": "cancel"})

    assert refused.value.code == "VAULT_READ_ONLY"
    assert "primary" not in refused.value.details
    assert "stays held on this vault" in refused.value.message


@pytest.mark.parametrize(("name", "arguments"), [
    ("maintain_memory", {"mode": "audit"}),
    ("record_memory", {"action": "import", "import_request": {"mode": "status", "import_id": "imp-unknown"}}),
    ("read_memory", {"path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"}),
])
def test_a_read_only_vault_still_serves_the_read_counterparts(vault: Path, monkeypatch, name: str, arguments: dict) -> None:
    """Defect this prevents: the mode hid the findings and statuses that the person needs to finish a move."""
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")

    try:
        _invoke(vault, name, arguments)
    except OpError as error:  # the leaf may refuse an unknown import; the mode must not
        assert error.code not in serving_vault.READ_ONLY_CODES


def test_a_read_only_vault_serves_the_resolution_of_a_held_item(vault: Path, monkeypatch) -> None:
    """Defect this prevents: a held projection intent kept the drain open, and the mode refused the call that ends it."""
    from evermatter import held_operation
    from evermatter.vault_store import read

    _read_only_with_primary(monkeypatch)

    with pytest.raises(OpError) as answered:  # this vault is not in store mode, so the leaf answers, not the mode
        _invoke(vault, "maintain_memory", {
            "mode": held_operation.RESOLVE_MODE, "path": "Knowledge Base/Notes/x.md", "choice": "keep-store",
            "item_version": "v1", "why": "the person chose the stored page",
        })

    assert answered.value.code == read.NOT_ACTIVE


# --------------------------------------------------------------------------- the mode setting


def test_a_primary_that_names_this_vault_counts_as_unset(vault: Path, monkeypatch, caplog) -> None:
    """Rule 1 would send the refused write back to this read-only vault, and the agent would loop or give up."""
    _read_only_with_primary(monkeypatch)
    monkeypatch.setattr(serving_vault, "vault_id", lambda _root: PRIMARY_ID)

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"):
        refused = serving_vault.refusal(vault)

    assert "primary" not in refused.details
    assert refused.message.endswith("Tell the person, and write nothing elsewhere.")
    assert any("EVERMATTER_PRIMARY_VAULT_ID names this vault" in record.message for record in caplog.records)


def test_an_unknown_mode_value_serves_read_only_and_names_the_setting(vault: Path, monkeypatch, caplog) -> None:
    """A typo during a migration must not leave the old vault writable and split the writes."""
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "enabled")

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"):
        assert serving_vault.read_only(vault) is True

    assert "EVERMATTER_VAULT_READ_ONLY" in caplog.text


def _managed_install(tmp_path: Path, monkeypatch, vault: Path) -> Path:
    """A managed install whose default vault is `vault`; returns where its `service.env` lives."""
    manifest = tmp_path / "managed-install.json"
    manifest.write_text(json.dumps({"schema_version": 1, "vault_root": str(vault)}), encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_MANAGED_INSTALL_MANIFEST", str(manifest))
    service_env = tmp_path / "config" / "service.env"
    service_env.parent.mkdir()
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(service_env))
    return service_env


def test_a_cli_writer_on_the_default_vault_honours_the_services_mode(vault: Path, tmp_path: Path, monkeypatch) -> None:
    """Defect this prevents: a CLI write landed in a vault that the service refused writes for."""
    _managed_install(tmp_path, monkeypatch, vault).write_text("EVERMATTER_VAULT_READ_ONLY=1\n", encoding="utf-8")

    with pytest.raises(OpError) as refused:
        _invoke(vault, "remember", {"title": "Field notes", "content": "# Field notes\n\nA note."})

    assert refused.value.code == "VAULT_READ_ONLY"


def test_a_cli_summary_carries_a_label_that_only_the_service_file_sets(vault: Path, tmp_path: Path, monkeypatch) -> None:
    """Defect this prevents: a CLI or terminal summary named the store's default name while the service named the label."""
    from evermatter import product_invoke

    _managed_install(tmp_path, monkeypatch, vault).write_text("EVERMATTER_VAULT_LABEL=Home notes\n", encoding="utf-8")
    assert serving_vault.summary_suffix() != "(Home notes)"  # nothing is bound before the CLI entry path runs

    product_invoke.invoke_product("served_context", {}, vault_root=vault)

    assert serving_vault.summary_suffix() == "(Home notes)"


@pytest.mark.parametrize("broken", ["unreadable", "conflict"])
def test_a_service_file_that_cannot_say_the_mode_turns_it_on(
    vault: Path, tmp_path: Path, monkeypatch, caplog, broken: str
) -> None:
    """A writable vault that refuses one CLI write costs less than a read-only vault that takes one."""
    service_env = _managed_install(tmp_path, monkeypatch, vault)
    if broken == "unreadable":
        service_env.mkdir()  # exists, but reading it fails
    else:
        service_env.write_text("EVERMATTER_VAULT_READ_ONLY=0\nEXOMEM_VAULT_READ_ONLY=1\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"):
        assert serving_vault.read_only(vault) is True

    assert str(service_env) in caplog.text
    assert "EVERMATTER_VAULT_READ_ONLY=0" in caplog.text  # the warning names the setting that clears it
    if broken == "unreadable":
        # Both spellings hold on an unreadable file, so clearing one alone would leave the vault read-only.
        assert "EVERMATTER_VAULT_READ_ONLY=0 and EVERMATTER_CLOUD_READ_ONLY=0" in caplog.text


def test_a_cli_writer_on_another_vault_ignores_the_service_file(vault: Path, tmp_path: Path, monkeypatch, caplog) -> None:
    """The file describes the managed vault only: reading it for another vault would freeze a vault by mistake."""
    other = tmp_path / "other-vault"
    other.mkdir()
    _managed_install(tmp_path, monkeypatch, other).write_text("EVERMATTER_VAULT_READ_ONLY=1\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"):
        assert serving_vault.read_only(vault) is False

    assert "belongs to another vault" in caplog.text


@pytest.mark.parametrize("manifest_text", [None, "{not json", '{"schema_version": 1}'])
def test_a_cli_writer_keeps_the_services_mode_when_the_manifest_cannot_name_the_vault(
    vault: Path, tmp_path: Path, monkeypatch, caplog, manifest_text: str | None,
) -> None:
    """Defect this prevents: a missing or broken install manifest let a CLI write land in a vault the service froze."""
    service_env = _managed_install(tmp_path, monkeypatch, vault)
    service_env.write_text("EVERMATTER_VAULT_READ_ONLY=1\nEVERMATTER_VAULT_LABEL=Home notes\n", encoding="utf-8")
    manifest = tmp_path / "managed-install.json"
    if manifest_text is None:
        manifest.unlink()
    else:
        manifest.write_text(manifest_text, encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"), pytest.raises(OpError) as refused:
        _invoke(vault, "remember", {"title": "Field notes", "content": "# Field notes\n\nA note."})

    assert refused.value.code == "VAULT_READ_ONLY"
    # The warning says how to clear the hold, naming the setting that does it.
    assert str(service_env) in caplog.text and "vault_root" in caplog.text and "EVERMATTER_VAULT_READ_ONLY=0" in caplog.text
    assert serving_vault.label(vault) is None  # only the mode holds; the file's other settings stay unread


def test_a_mode_the_environment_turns_off_is_not_reported_as_held(vault: Path, tmp_path: Path, monkeypatch, caplog) -> None:
    """Defect this prevents: a warning said the file's mode held while this process's own setting kept it writable."""
    _managed_install(tmp_path, monkeypatch, vault).write_text("EVERMATTER_VAULT_READ_ONLY=1\n", encoding="utf-8")
    (tmp_path / "managed-install.json").unlink()
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "0")

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"):
        assert serving_vault.read_only(vault) is False

    assert "holds" not in caplog.text


def test_a_mode_setting_in_the_environment_never_hides_the_service_files_other_one(
    vault: Path, tmp_path: Path, monkeypatch,
) -> None:
    """Defect this prevents: an environment that turned one spelling off let a write past the file's other spelling."""
    _managed_install(tmp_path, monkeypatch, vault).write_text("EVERMATTER_VAULT_READ_ONLY=1\n", encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_CLOUD_READ_ONLY", "0")

    with pytest.raises(OpError) as refused:
        _invoke(vault, "remember", {"title": "Field notes", "content": "# Field notes\n\nA note."})

    assert refused.value.code == "VAULT_READ_ONLY"


@pytest.mark.parametrize("address", [
    "https://user:secret@memory.example.org/mcp", "https://memory.example.org/mcp?key=secret",
    "https://memory.example.org/mcp#secret", "https://memory.example.org/mcp?", "https://memory.example.org/mcp#",
])
def test_a_primary_address_that_could_carry_a_secret_is_refused(address: str) -> None:
    """Every refused caller sees the primary's address, so a key written into it would reach them all."""
    assert serving_vault.valid_address(address) is None


# --------------------------------------------------------------------------- admitted work drains


@pytest.mark.parametrize("setting", ["EVERMATTER_VAULT_READ_ONLY", "EVERMATTER_CLOUD_READ_ONLY"])
def test_a_save_queued_before_the_switch_lands_and_pending_counts_it_down(
    vault: Path, managers, drainer, monkeypatch, setting,
) -> None:
    """Defect this prevents: a save that a writable process accepted was lost or failed when the mode began.

    The restart also renames the vault, and the landed save names it as it is now, not as it was when queued.
    """
    _writer, holder = managers
    with _Hold(holder, vault):
        ref = _send(_command("remember"), vault, _remember_kwargs(vault, 1))["queued_write"]["ref"]
        write_intake.stop(vault)
    if setting == "EVERMATTER_CLOUD_READ_ONLY":
        monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv(setting, "1")
    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", "Archive")

    assert serving_vault.refresh_drain_counts(vault) == (1, NOTHING_HELD)
    write_intake.start(vault)
    applied = _wait_for_state(vault, ref, "applied")

    assert applied["outcome"]["user_summary"].startswith("Saved")
    assert applied["outcome"]["user_summary"].endswith("(Archive)")
    assert serving_vault.refresh_drain_counts(vault) == (0, NOTHING_HELD)


def test_an_old_cells_read_only_refusal_keeps_the_queued_save_for_the_next_start(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """A rolling upgrade must preserve both the old wait reason and the accepted save."""
    attempted = threading.Event()

    def old_cell(*args, **kwargs):
        attempted.set()
        raise OpError("CLOUD_CELL_READ_ONLY", "The cell is serving read-only.")

    _, holder = managers
    with monkeypatch.context() as old:
        old.setattr(write_intake, "invoke_in_background", old_cell)
        with _Hold(holder, vault):
            ref = _send(_command("remember"), vault, _remember_kwargs(vault, 1))["queued_write"]["ref"]
        assert attempted.wait(30)
        write_intake.stop(vault)
    assert _wait_for_state(vault, ref, "queued")["last_wait_reason"] == "CLOUD_CELL_READ_ONLY"

    monkeypatch.setenv("EVERMATTER_CLOUD_READ_ONLY", "1")
    write_intake.start(vault)
    assert _wait_for_state(vault, ref, "applied")["outcome"]["user_summary"].startswith("Saved")


def test_the_settings_tool_cannot_switch_the_vault_mode(vault: Path, monkeypatch) -> None:
    mcp = _mcp(monkeypatch)
    shown = _mcp_call(mcp, "memory_settings", {})
    assert "read_only" not in {setting["name"] for setting in shown["settings"]}
    rejected = _mcp_call(mcp, "memory_settings", {"change": {"read_only": True}})
    assert "error" in rejected
    assert not serving_vault.read_only(vault)

    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    rejected = _mcp_call(mcp, "memory_settings", {"change": {"read_only": False}})
    assert "error" in rejected
    assert serving_vault.read_only(vault)


def test_an_upload_commit_resumed_in_read_only_mode_counts_in_pending_until_it_lands(vault: Path, monkeypatch) -> None:
    """Defect this prevents: `pending` reads 0, so the operator exports, while a resumed upload is still landing."""
    from test_upload_sessions import _verified

    from evermatter import server_transfer, upload_sessions

    session, secret = _verified(vault, b'{"samples": [{"heart_rate": 61}]}')
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")  # the restart in read-only mode

    assert serving_vault.refresh_drain_counts(vault) == (1, NOTHING_HELD)
    server_transfer.resume_upload_sessions(vault)
    deadline = time.monotonic() + 30
    while (state := upload_sessions.open_session(vault, session.id, secret).view())["state"] not in (
        upload_sessions.COMMITTED, upload_sessions.FAILED,
    ):
        assert time.monotonic() < deadline, state
        time.sleep(0.05)

    assert state["state"] == upload_sessions.COMMITTED, state
    assert serving_vault.refresh_drain_counts(vault) == (0, NOTHING_HELD)


def test_the_next_part_of_an_unfinished_upload_is_refused_with_the_primary(vault: Path, monkeypatch) -> None:
    """Defect this prevents: a read-only process took the rest of an upload, and its next start landed it."""
    from test_upload_sessions import _client, _create, _patch

    data = b'{"samples": [{"heart_rate": 61}]}'
    client = _client(vault, monkeypatch)
    location, secret = _create(client, data)
    assert _patch(client, location, secret, 0, data[:10]).status_code == 204
    _read_only_with_primary(monkeypatch)  # the restart in read-only mode

    refused = _patch(client, location, secret, 10, data[10:])

    assert refused.status_code == 503
    assert (refused.json()["code"], refused.json()["primary"]) == ("VAULT_READ_ONLY", PRIMARY)
    assert serving_vault.refresh_drain_counts(vault)[0] == 0  # not admitted, so not pending


def test_a_finished_upload_answers_its_own_state_and_names_no_primary(vault: Path, monkeypatch) -> None:
    """Defect this prevents: the sender of a file that this vault already holds was told to send it to the primary."""
    from test_upload_sessions import TUS, _client, _settled, _verified

    from evermatter import upload_sessions

    data = b'{"samples": [{"heart_rate": 61}]}'
    session, secret = _verified(vault, data)
    client = _client(vault, monkeypatch)
    _read_only_with_primary(monkeypatch)  # the restart in read-only mode
    location = f"{upload_sessions.SESSIONS_PATH}/{session.id}"

    head = client.request("HEAD", location, headers={**TUS, "Exomem-Upload-Secret": secret})
    settled = _settled(client, location, secret)

    assert (head.status_code, head.headers["upload-offset"]) == (200, str(len(data)))
    assert settled["state"] == upload_sessions.COMMITTED and "receipt" in settled
    assert "primary" not in settled and "code" not in settled


def test_a_count_is_unknown_while_its_counter_cannot_be_read(vault: Path, monkeypatch) -> None:
    """A partial count shown as 0 would tell the operator that the drain finished and the export is safe."""
    from evermatter import import_filing, upload_sessions
    from evermatter.collection_store import importer

    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")

    def unreadable(_vault):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(upload_sessions, "open_commit_count", unreadable)
    monkeypatch.setattr(import_filing, "unfinished_count", unreadable)
    monkeypatch.setattr(importer, "running_count", unreadable)

    pending, held = serving_vault.refresh_drain_counts(vault)

    assert pending is None
    assert held == {**NOTHING_HELD, "import_stages": None, "running_imports": None}
    assert serving_vault.block(vault)["pending"] is None


def test_a_recorded_store_whose_queue_cannot_be_read_yet_counts_as_unknown(vault: Path, monkeypatch) -> None:
    """Defect this prevents: a store whose schema is pending reads as an empty queue, and the drain looks finished."""
    from evermatter import state_migration

    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    monkeypatch.setattr(state_migration, "vault_store_recorded", lambda _root: True)  # recorded, but no store file yet

    pending, held = serving_vault.refresh_drain_counts(vault)

    assert pending is None
    assert held["projection_intents"] is None
    assert serving_vault.block(vault)["pending"] is None


def test_a_media_job_keeps_no_drain_open(vault: Path, monkeypatch) -> None:
    """Media jobs are derived work that the destination derives again; a job whose engine is missing never drained."""
    store = media_jobs.MediaJobStore(vault)
    jobs = []
    for name in ("queued.mp4", "engine-broken.mp4"):
        binary = vault / "Knowledge Base" / "Evidence" / name
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(b"x")
        jobs.append(store.enqueue(media_jobs.MediaJob(
            binary_path=binary, sidecar_path=binary.with_name(name + ".md"), media_type="video", do_ocr=True)))
    store.mark(jobs[1], media_jobs.BLOCKED, blocked_reason=media_jobs.ENGINE_UNAVAILABLE)  # a person repairs it
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")

    assert serving_vault.refresh_drain_counts(vault) == (0, NOTHING_HELD)


def test_a_read_only_process_queues_no_media_job(vault: Path, monkeypatch) -> None:
    """Defect this prevents: the start pass or the watcher queued new work, so the drain never reached 0."""
    from evermatter import media_processing

    binary = vault / "Knowledge Base" / "Evidence" / "field-recording.mp4"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(b"x")
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")

    media_processing.reconcile_all_media(vault)
    with pytest.raises(OpError) as refused:
        media_processing.reconcile_media(vault, binary)

    assert refused.value.code == "VAULT_READ_ONLY"
    assert not media_jobs.job_store_path(vault).exists() or media_jobs.MediaJobStore(vault).counts()[media_jobs.PENDING] == 0
    monkeypatch.delenv("EVERMATTER_VAULT_READ_ONLY")  # the same file queues a job once the vault is writable
    serving_vault.reset_for_tests()
    media_processing.reconcile_all_media(vault)
    assert media_jobs.MediaJobStore(vault).counts()[media_jobs.PENDING] == 1


# --------------------------------------------------------------------------- a refused redeem


def _kept_plan_item(monkeypatch) -> tuple[object, str]:
    """A plan item that its tool refused for an unknown collection, kept as its caller sent it."""
    mcp = _mcp(monkeypatch)
    sent = {"collection": "Planning/Roadmap", "item": "Ship the beta", "why": "agreed at the planning review"}
    return mcp, _mcp_call(mcp, "add_plan_item", sent)["error"]["kept"]["ref"]


def _redeem(ref: str, overrides: dict | None = None) -> dict:
    arguments: dict = {"ref": ref}
    if overrides is not None:
        arguments["overrides"] = overrides
    return {"operation": "review.redeem_save", "arguments": arguments}


def test_a_refused_redeem_leaves_the_save_held_on_this_vault(vault: Path, monkeypatch) -> None:
    """The primary holds no such kept row: a refusal that sent the redeem there would strand the person's save."""
    mcp, ref = _kept_plan_item(monkeypatch)
    _read_only_with_primary(monkeypatch)

    error = _mcp_call(mcp, "manage_memory", _redeem(ref, {"collection": "Planning/Launch"}))["error"]

    assert error["code"] == "VAULT_READ_ONLY"
    assert "primary" not in error
    assert "stays held on this vault" in error["message"]
    assert serving_vault.refresh_drain_counts(vault)[1]["kept_saves"] == 1  # still held
    assert [state for state, _ in _intake_rows(vault)] == ["kept"]


# --------------------------------------------------------------------------- the store block


def test_every_read_names_the_same_vault(vault: Path, monkeypatch) -> None:
    """Defect this prevents: with two connectors attached, an agent could not tell which vault answered."""
    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", "Home notes")
    mcp = _mcp(monkeypatch)

    blocks = [
        _mcp_call(mcp, "read_page", {"page": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"}),
        _mcp_call(mcp, "search_memory", {"query": "feature flag rollout"}),
        _mcp_call(mcp, "query_records", {}),
        _mcp_call(mcp, "recall_context", {"turn": "how do we roll out feature flags?"}),
    ]

    stores = [reply.get("store") or reply.get("result", {}).get("store") for reply in blocks]
    assert stores[0]["label"] == "Home notes" and "read_only" not in stores[0]
    assert stores == [stores[0]] * len(stores)


def test_a_read_only_vault_still_serves_reads_and_says_so(vault: Path, monkeypatch) -> None:
    _read_only_with_primary(monkeypatch)

    reply = _mcp_call(_mcp(monkeypatch), "read_page", {
        "page": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
    })

    assert "error" not in reply
    assert reply["store"]["read_only"] is True
    assert "pending" in reply["store"] and "held" in reply["store"]


def test_the_block_stays_within_its_bound_with_the_widest_label_and_counts(monkeypatch) -> None:
    """Page and bootstrap budgets reserve this bound; a block past it would push a full page over the wire limit."""
    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", "\U0001F5C2" * serving_vault.LABEL_MAX_CHARACTERS)
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    monkeypatch.setattr(serving_vault, "vault_id", lambda _root: PRIMARY_ID)
    widest = 10**18 - 1
    monkeypatch.setattr(serving_vault, "_cached_counts", lambda _root: (widest, dict.fromkeys(NOTHING_HELD, widest)))

    found = serving_vault.block(Path("/vault"))

    assert serving_vault.block_bytes(found) <= serving_vault.BLOCK_MAX_BYTES
    assert found["name"] and found["vault_id"] == PRIMARY_ID


def test_an_invalid_label_is_left_out_and_the_vault_still_serves(vault: Path, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", "two\nlines")

    reply = _mcp_call(_mcp(monkeypatch), "read_page", {
        "page": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
    })

    assert "label" not in reply["store"]


@pytest.mark.parametrize("raw", ["\u202eseton emoH", "Home\u200bnotes"], ids=["bidi-override", "zero-width-space"])
def test_a_label_with_an_invisible_format_character_is_ignored_with_a_warning(monkeypatch, caplog, raw: str) -> None:
    """Defect this prevents: a label that displays as another vault's name, so a person or an agent reads one vault
    as the other and confirms a save in the wrong place."""
    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", raw)

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"):
        assert serving_vault.label() is None

    assert "EVERMATTER_VAULT_LABEL is not one line" in caplog.text


def test_the_vault_id_appears_once_the_store_exists_and_is_never_invented(vault: Path, monkeypatch) -> None:
    """A guessed id would let rule 1 send a write to the wrong vault."""
    from evermatter.collection_store import connection

    path = connection.store_path(vault)
    if path.exists():
        path.unlink()
    assert serving_vault.vault_id(vault) is None
    path.parent.mkdir(parents=True, exist_ok=True)
    with connection.open_writer(path, lease_check=lambda: True):
        pass  # the store's first writer gives it its id
    assert serving_vault.vault_id(vault) is None  # within the interval: no result pays for a probe
    monkeypatch.setattr(serving_vault, "PROBE_SECONDS", 0.0)

    found = serving_vault.vault_id(vault)

    assert found is not None and serving_vault.valid_vault_id(found) == found
    assert serving_vault.vault_id(vault) == found


# --------------------------------------------------------------------------- summaries


def test_the_recall_summary_names_the_vault_and_its_mode(vault: Path, monkeypatch) -> None:
    _read_only_with_primary(monkeypatch)

    reply = _mcp_call(_mcp(monkeypatch), "recall_context", {"turn": "how do we roll out feature flags?"})

    assert reply["user_summary"].endswith("(Archive, read-only; send a save here first; its refusal says where it may go)")


def test_an_unlabelled_cloud_cell_is_named_by_its_kind(monkeypatch) -> None:
    """Without a label the summary still tells a Cloud cell from a personal install."""
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")

    assert serving_vault.summary_suffix(mark_read_only=True) == "(Evermatter Cloud)"


def test_a_write_summary_names_the_vault_by_its_label(vault: Path, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", "Home notes")
    mcp = _mcp(monkeypatch)

    reply = _mcp_call(mcp, "create_note", {
        "title": "Field notes", "type": "insight", "unlinked_reason": "A standalone test note.",
        "content": "# Field notes\n\n## Observations\n\n- [finding] The north meadow floods in spring #land\n",
    })

    assert "(Home notes)" in reply["user_summary"], reply
    assert reply["store"]["label"] == "Home notes"


# --------------------------------------------------------------------------- cellctl agrees with the runtime


@pytest.mark.parametrize("value", [
    "Home notes", "", " ", "x" * 40, "x" * 41, "two\nlines", "tab\tinside", " ", "\U0001F5C2" * 40,
    "\u202eseton emoH", "Home\u200bnotes",
    "https://memory.example.org/mcp", "http://localhost:8765/mcp", "ftp://example.org", "memory.example.org/mcp",
    "https://example.org/a b", 'https://example.org/"', "https://" + "a" * 200,
    "https://user:secret@example.org/mcp", "https://example.org/mcp?key=x", "https://example.org/mcp#x",
    PRIMARY_ID, PRIMARY_ID.upper(), "abcdefghijklmnop", "ABCDEFGHIJKLMNOP", "not-an-id",
])
def test_cellctl_refuses_exactly_the_values_that_the_runtime_ignores(monkeypatch, value: str) -> None:
    """cellctl keeps copies of the value rules; a drift would pass an entry that the cell then ignores."""
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "infra" / "cellctl" / "src"))
    monkeypatch.syspath_prepend(str(root / "infra" / "key-custodian" / "src"))
    from cellctl import serving_vault_values

    assert serving_vault_values.label_ok(value) == (serving_vault.valid_label(value) is not None)
    assert serving_vault_values.address_ok(value) == (serving_vault.valid_address(value) is not None)
    assert serving_vault_values.vault_id_ok(value) == (serving_vault.valid_vault_id(value) is not None)


def test_the_store_block_preserves_a_separate_text_projection(vault, monkeypatch):
    from evermatter import command_surface, fastmcp_types

    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", "Archive")
    projected = fastmcp_types.TextContent(type="text", text='{"detail":"withheld"}')
    original = fastmcp_types.ToolResult(content=[projected], structured_content={"detail": "private"})

    stamped = command_surface.with_store_block(original, vault)

    assert stamped.structured_content["store"]["label"] == "Archive"
    assert stamped.content == [projected]
    assert original.structured_content == {"detail": "private"}


@pytest.mark.parametrize("with_primary", [True, False])
def test_a_rest_read_only_refusal_matches_the_published_error_schema(vault: Path, monkeypatch, with_primary: bool) -> None:
    """Defect this prevents: a REST client that validates against /api/openapi.json rejected the refusal's own keys."""
    import jsonschema
    from test_upload_endpoint import _client

    if with_primary:
        _read_only_with_primary(monkeypatch)
    else:
        monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    http = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="rest-secret")
    serving_vault.reset_for_tests()
    headers = {"authorization": "Bearer rest-secret"}

    document = http.get("/api/openapi.json", headers=headers).json()
    refused = http.post("/api/remember", headers=headers,
                        json={"title": "Field notes", "content": "# Field notes\n\nA note."})

    assert refused.json()["error"]["code"] == "VAULT_READ_ONLY"
    envelope = {**document["components"]["schemas"]["ErrorEnvelope"], "components": document["components"]}
    jsonschema.validate(refused.json(), envelope)


def test_a_rest_outcome_reply_matches_its_published_success_schema(vault: Path, monkeypatch) -> None:
    """Defect this prevents: an outcome reply carried the owner's reporting choice, which the published success
    envelope did not declare, so a client that validates against /api/openapi.json rejected every reply."""
    import jsonschema
    from test_upload_endpoint import _client

    http = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="rest-secret")
    serving_vault.reset_for_tests()
    headers = {"authorization": "Bearer rest-secret"}

    document = http.get("/api/openapi.json", headers=headers).json()
    found = http.post("/api/search_memory", headers=headers, json={"query": "field notes"})

    assert found.status_code == 200 and found.json()["success"] is True
    published = document["paths"]["/api/search_memory"]["post"]["responses"]["200"]["content"]["application/json"]
    jsonschema.validate(found.json(), {**published["schema"], "components": document["components"]})


def test_a_refusal_that_leaves_an_item_held_says_so_to_the_person(vault: Path, monkeypatch) -> None:
    """Defect this prevents: a refused redeem told the person "nothing was saved" while their save stayed held."""
    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", "Archive")

    summary = serving_vault.refusal(vault, held_here="A kept save").details["user_summary"]

    assert summary == "Archive is read-only, so nothing changed. A kept save stays held on this vault."


def test_a_service_file_link_whose_target_is_gone_turns_the_mode_on(vault: Path, tmp_path: Path, monkeypatch) -> None:
    """Defect this prevents: a dangling service.env link read as "no mode", so a CLI write landed in a frozen vault."""
    service_env = _managed_install(tmp_path, monkeypatch, vault)
    service_env.symlink_to(tmp_path / "moved-away.env")

    assert serving_vault.read_only(vault) is True


def test_a_file_setting_that_holds_the_mode_past_the_environment_is_named(
    vault: Path, tmp_path: Path, monkeypatch, caplog,
) -> None:
    """Defect this prevents: a refusal with no log line when the environment turned one spelling off."""
    _managed_install(tmp_path, monkeypatch, vault).write_text("EVERMATTER_CLOUD_READ_ONLY=1\n", encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "0")

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"):
        assert serving_vault.read_only(vault) is True

    assert "EVERMATTER_CLOUD_READ_ONLY=0" in caplog.text



@pytest.mark.parametrize("written", ["absolute", "relative", "unreadable"])
def test_a_rebound_service_file_keeps_its_mode_on_the_vault_it_now_names(
    vault: Path, tmp_path: Path, monkeypatch, caplog, written: str,
) -> None:
    """Defect this prevents: after a rebind, the vault the service serves read-only took CLI writes until an upgrade."""
    service_env = _managed_install(tmp_path, monkeypatch, tmp_path / "old-vault")  # the manifest still names the old one
    if written == "unreadable":
        service_env.mkdir()
    else:
        named = str(vault) if written == "absolute" else os.path.relpath(vault)
        service_env.write_text(f"EVERMATTER_VAULT_PATH={named}\nEVERMATTER_VAULT_READ_ONLY=1\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"):
        # A relative path resolves against each reader's working directory, so it cannot name the served vault.
        assert serving_vault.read_only(vault) is (written == "absolute")

    # A file that cannot name its vault is not held, but the operator learns why its mode is not read.
    assert ("cannot say which vault it serves" in caplog.text) is (written != "absolute")


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="a closed folder needs POSIX permissions and a non-root user")
def test_a_closed_config_folder_is_reported(vault: Path, tmp_path: Path, monkeypatch, caplog) -> None:
    """Defect this prevents: a service file in a folder this user cannot open was skipped without a word."""
    config = _managed_install(tmp_path, monkeypatch, vault).parent
    service_env = config / "inner" / "service.env"  # the closed folder is an ancestor, not the file's own
    service_env.parent.mkdir()
    service_env.write_text("EVERMATTER_VAULT_READ_ONLY=1\n", encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(service_env))
    config.chmod(0o600)
    try:
        with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"):
            serving_vault.read_only(vault)
    finally:
        config.chmod(0o700)

    assert any(record.getMessage().endswith(f"permission on {config}") for record in caplog.records)


def test_the_override_warning_stays_quiet_when_both_spellings_are_on(
    vault: Path, tmp_path: Path, monkeypatch, caplog,
) -> None:
    """Defect this prevents: a warning told the operator their own setting did not clear a mode it had turned on."""
    _managed_install(tmp_path, monkeypatch, vault).write_text("EVERMATTER_CLOUD_READ_ONLY=1\n", encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")

    with caplog.at_level(logging.WARNING, logger="evermatter.serving_vault"):
        assert serving_vault.read_only(vault) is True

    assert "does not clear it" not in caplog.text
