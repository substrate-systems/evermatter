"""A private read leaves no record of either comparison copy."""

from contextlib import closing, nullcontext
from dataclasses import replace
import os
import sqlite3
import subprocess
import sys

import pytest

from evermatter import commands, query_log, writer_lease
from evermatter.collection_store import connection
from evermatter.governance import egress, receipts
from evermatter.governance.principal import library_scope


def _read_scope(private):
    if not private:
        return nullcontext([])
    from evermatter import read_door

    assert hasattr(read_door, "collecting_marks"), "the worker has no private read scope"
    return read_door.collecting_marks(private=True)


def _members(root):
    return {path.relative_to(root): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("case", ["match", "difference", "error", "large"])
def test_private_read_leaves_no_trace(vault, tmp_path, monkeypatch, caplog, case):
    state = tmp_path / "compare-state"
    spill = tmp_path / "spill"
    state.mkdir()
    spill.mkdir()
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(state))
    monkeypatch.setenv("SQLITE_TMPDIR", str(spill))
    monkeypatch.setenv("TMPDIR", str(spill))
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    secret_request = "request-marker-" + case
    secret_page = "page-marker-" + case
    secret_row = "row-marker-" + case
    secret_error = "error-marker-" + case
    database = state / "query.sqlite"
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE inventory (text TEXT)")

    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "read_memory")

    def read(root, *, path):
        query_log.log_get_call(read_path=path)
        egress.record_direct_text_release(
            secret_page, stable_ref="exomem://memory/12345678-1234-1234-1234-123456789abc",
            representation="page_body",
        )
        return {"content": secret_page}

    command = replace(command, leaf=read)
    written = []
    append = receipts.append_event

    def track(*args, **kwargs):
        written.append(kwargs["event_type"])
        return append(*args, **kwargs)

    monkeypatch.setattr(receipts, "append_event", track)

    def execute():
        with library_scope():
            return writer_lease.invoke_command(command, vault, path=secret_request)

    # A stand-in for the image lane's authenticated engine seam. It gets an
    # intent collector and never returns its reply to the command surface.
    def serve_cell(attempt, *, differs=False):
        attempt.note_receipt(vault, event_type="disclosure", payload={"row": secret_row})
        if case == "error":
            raise RuntimeError(secret_error)
        return {"content": secret_page + (secret_row if differs else "")}

    from evermatter.read_door import Attempt

    execute()
    assert written
    receipt_count = len(written)
    before = _members(tmp_path)
    assert any(secret_request.encode() in payload for payload in before.values())
    with _read_scope(True) as marks:
        python = execute()
        attempt = Attempt(command.name, shadow=True)
        if case == "error":
            with pytest.raises(RuntimeError, match=secret_error):
                serve_cell(attempt)
        else:
            assert (python == serve_cell(attempt, differs=case == "difference")) == (case != "difference")
        with closing(sqlite3.connect(database)) as db:
            connection.apply_query_memory_policy(db)
            assert db.execute("PRAGMA temp_store").fetchone()[0] == 2
            if case == "large":
                with pytest.raises(sqlite3.OperationalError, match="full"):
                    db.execute("CREATE TEMP TABLE copies AS SELECT ? || hex(zeroblob(16777216))", (secret_row,))
    assert len(written) == receipt_count
    assert any(mark.startswith("receipt:") for mark in marks)
    assert any(mark.startswith("query_log:") for mark in marks)

    after = _members(tmp_path)
    needles = [text.encode() for text in (secret_request, secret_page, secret_row, secret_error)]
    for path in set(before) | set(after):
        if before.get(path) != after.get(path):
            assert not any(needle in after.get(path, b"") for needle in needles), path
        if path.suffix in (".jsonl", ".log"):
            assert before.get(path) == after.get(path), path
    assert not list(spill.iterdir())
    assert all(needle.decode() not in caplog.text for needle in needles)


def test_process_death_cannot_commit_a_private_copy(tmp_path):
    witness = tmp_path / "spill"
    witness.mkdir()
    program = """
import os
import sqlite3
from evermatter import query_log, read_door
from evermatter.collection_store import connection

with read_door.collecting_marks(private=True):
    query_log.log_get_call(read_path="interrupted-request")
    attempt = read_door.Attempt(command="read_memory", shadow=True)
    attempt.note_receipt(None, event_type="disclosure", payload={"row": "interrupted-row"})
    db = sqlite3.connect(":memory:")
    connection.apply_query_memory_policy(db)
    db.execute("CREATE TEMP TABLE copies AS SELECT ? || hex(zeroblob(4194304))", ("interrupted-row",))
    os._exit(73)
"""
    environment = {**os.environ, "SQLITE_TMPDIR": str(witness), "TMPDIR": str(witness),
                   "EVERMATTER_LOG_DIR": str(tmp_path / "logs")}
    environment.pop("EVERMATTER_DISABLE_QUERY_LOG", None)
    process = subprocess.run([sys.executable, "-c", program], env=environment,
                             capture_output=True, check=False)
    assert process.returncode == 73, process.stderr.decode(errors="replace")
    assert not process.stdout and not process.stderr
    assert _members(tmp_path) == {}
