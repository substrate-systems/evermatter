"""Credential issuance needs no vault boundary, so a held boundary does not refuse it.

`upload_files` mints a bearer capability, and `govern_memory`
session open and rotate write only the authorization-session store inside its own SQLite
transaction. None of them writes a vault-owned file. `download_files` signs one grant per
stored page; this test stores none, so it exercises upload issuance only.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from held_boundary import held_boundary
from starlette.testclient import TestClient
from test_authorization_session_wire_reconnect import (
    _build_replica,
    _call,
    _configure_v4_authority,
    _reset_writer_state,  # noqa: F401  (autouse fixture)
)

from evermatter import writer_lease
from evermatter.collection_store import connection
from evermatter.collection_store import runtime as store_runtime

_SESSION = {"operation": "session", "ttl_seconds": 600}


def _issued_bearer(terminal: dict) -> str:
    credential = terminal.get("issued_credential") or terminal["diagnostics"]["issued_credential"]
    return credential["bearer"]


@pytest.fixture
def custody(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_v4_authority(vault, tmp_path / "custody", monkeypatch)
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "issuance-upload-secret")
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://exomem.example")
    # A manager reads its acquire timeout when built, and the server is built before the hold.
    monkeypatch.setenv("EVERMATTER_MUTATION_TIMEOUT", "0.1")
    # The holder and the server must share one lock directory to contend.
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(vault.parent / "writer-lease-state"))


@pytest.mark.usefixtures("custody")
def test_upload_issues_while_another_writer_holds_the_boundary(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(_build_replica(vault, monkeypatch)) as client:
        with held_boundary(vault, monkeypatch, release_when_refused=False, expect_refusal=False):
            upload = _call(client, 1, {"lane": "source"}, tool_name="upload_files")

    assert upload["upload_url"] == "https://exomem.example/upload"


@pytest.mark.usefixtures("custody")
def test_upload_issues_while_the_collection_store_refuses_its_writes(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store-mode vault runs every write on its store thread, so a busy thread refuses the write.

    A ticket changes nothing the store owns (its row lives in private state), so it never takes that route.
    """
    store_thread = object()
    busy_calls: list[str] = []
    routed = store_runtime.route_with_proof

    def route(command, vault_root, arguments, *, write=False):
        if write:
            return store_runtime.Routed(store_thread, store_mode_write=True)
        return routed(command, vault_root, arguments, write=write)

    def busy(_manager, _func, command, *_arguments, **_keywords):
        busy_calls.append(command.name)
        raise connection.busy("the store thread is still serving earlier writes")

    monkeypatch.setattr(store_runtime, "route_with_proof", route)
    monkeypatch.setattr(writer_lease.LeaseManager, "_attempt_store_write", busy)
    with TestClient(_build_replica(vault, monkeypatch)) as client:
        upload = _call(client, 1, {"lane": "source"}, tool_name="upload_files")

    assert upload.get("upload_url") == "https://exomem.example/upload", upload
    assert busy_calls == []


@pytest.mark.usefixtures("custody")
def test_a_session_opens_and_rotates_while_another_writer_holds_the_boundary(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(_build_replica(vault, monkeypatch)) as client:
        with held_boundary(vault, monkeypatch, release_when_refused=False, expect_refusal=False):
            opened = _call(client, 1, {**_SESSION, "session_action": "open"})
            rotated = _call(
                client,
                2,
                {
                    **_SESSION,
                    "session_action": "rotate",
                    "authorization_session_credential": _issued_bearer(opened),
                },
            )

    assert _issued_bearer(rotated) != _issued_bearer(opened)
