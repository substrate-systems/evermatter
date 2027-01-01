"""A kept file save whose link expired, sent again in store mode."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_vault_store_migration import (  # noqa: F401 - fixtures
    coordinator_url,
    vault,
)
from test_vault_store_read_write import stored  # noqa: F401 - the fixture
from test_vault_store_served import service  # noqa: F401 - the fixture
from test_write_intake import _command, _send
from test_write_intake_source_outcome import _answering, _redeem

from evermatter import write_intake, write_intake_pins, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime


def test_a_redeem_with_an_expired_link_stays_kept_in_store_mode_and_lands_once_with_a_fresh_one(
    stored, service, source_schema, monkeypatch,  # noqa: F811
):
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    _answering(monkeypatch, 200)
    server = runtime._SERVERS[stored.resolve()]
    held, release = threading.Event(), threading.Event()

    def occupy():
        held.set()
        assert release.wait(60)

    arguments = {"title": "Kept fixture Source", "source_kind": "session", "files": [
        {"file_id": "expired", "file_name": "expired.txt", "download_url": "https://files.example/expired"}]}
    with ThreadPoolExecutor(max_workers=1) as pool:
        occupied = pool.submit(server.call, occupy)
        try:
            assert held.wait(10)
            with monkeypatch.context() as busy, pytest.raises(OpError) as refused:
                busy.setattr(write_intake_pins, "plan", lambda *_args: None)
                busy.setattr(writer_lease.get_manager(), "_mutation_timeout_seconds", 0.1)
                _send(_command("capture_source"), stored, arguments, injected=(source_schema,))
        finally:
            release.set()
            occupied.result(timeout=10)
    ref = refused.value.kept["ref"]
    assert refused.value.code == "COLLECTION_STORE_BUSY"

    _answering(monkeypatch, 403)
    with pytest.raises(OpError) as failed:
        _redeem(stored, ref)
    assert (failed.value.code, failed.value.details["committed"]) == (write_intake.NO_FILE_STORED, False)
    assert write_intake.read(stored, ref)["queued_write"]["state"] == "kept"

    _answering(monkeypatch, 200)
    landed = _redeem(stored, ref)
    assert landed["redeemed"] == {"ref": ref, "state": "applied"}
    assert [file["outcome"] for file in landed["files"]] == ["stored"]
    assert write_intake.read(stored, ref)["queued_write"]["state"] == "applied"
