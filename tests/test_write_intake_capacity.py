"""An older or competing intake writer cannot undercount retained work."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from evermatter import write_intake
from evermatter import write_intake_capacity as capacity
from evermatter import write_intake_inputs as inputs


def _save(conn, identifier, *, state="queued", arguments=None, principal="{}", surface=None, manifest=None):
    conn.execute(
        "INSERT INTO intake (id, command, arguments, principal, surface, input_manifest, "
        "state, accepted_at, updated_at, next_attempt_at) VALUES (?, 'remember', ?, ?, ?, ?, ?, 1, 1, 1)",
        (identifier, arguments, principal, surface, manifest, state),
    )


def _census(conn):
    records = conn.execute("SELECT state, arguments, principal, surface, input_manifest FROM intake").fetchall()
    return (
        sum(state in write_intake._OPEN_STATES for state, *_envelope in records),
        sum(len(value.encode("utf-8")) for _, *envelope in records for value in envelope if value is not None),
    )


def test_capacity_enrolment_survives_reopen_and_changes_between_batches(vault):
    with write_intake._write(vault, create=True) as conn:
        inputs.install_capacity(conn)
        _save(conn, "enrolled-edit", arguments='{"title":"café"}')
        _save(conn, "enrolled-delete", state="failed", arguments='{"title":"старый"}')
        _save(conn, "later-edit", arguments='{"title":"新規"}')
        _save(conn, "later-delete", state="applying", arguments='{"title":"café"}')
        _save(conn, "later-retained", state="failed", principal='{"role":"é"}', surface='{"tool":"🖊"}')
        _save(conn, "tail-delete", state="applied")
        assert not capacity.ready(conn)
        assert not capacity.advance(conn, write_intake._OPEN_STATES, batch_rows=2)
        with pytest.raises(capacity.CapacityNotReady):
            capacity.usage(conn)

    with write_intake._write(vault) as older_writer:
        # Previously released writers still issue these state transitions and insert shapes.
        older_writer.execute("UPDATE intake SET state='applied', arguments=NULL WHERE id='enrolled-edit'")
        older_writer.execute("DELETE FROM intake WHERE id IN ('enrolled-delete', 'later-delete', 'tail-delete')")
        older_writer.execute("UPDATE intake SET state='failed', arguments=? WHERE id='later-edit'", ('{"title":"🪴"}',))
        older_writer.execute(
            "INSERT INTO intake (id, command, arguments, principal, state, accepted_at, updated_at, next_attempt_at) "
            "VALUES ('new-save', 'remember', ?, '{}', 'queued', 1, 1, 1)", ('{"title":"résumé"}',),
        )
        older_writer.execute("UPDATE intake SET input_manifest=? WHERE id='new-save'", ('{"file":"資料"}',))
        inputs.begin_preparation(older_writer, "staged", now=1, max_preparations=1)
        inputs.reserve_bytes(older_writer, "staged", 11, max_bytes=20)
        assert not capacity.advance(older_writer, write_intake._OPEN_STATES, batch_rows=2)

    with write_intake._write(vault) as resumed:
        assert capacity.advance(resumed, write_intake._OPEN_STATES, batch_rows=2)

    with write_intake._store(vault, mode="read") as reader:
        assert capacity.ready(reader)
        open_saves, envelope_bytes = _census(reader)
        assert open_saves == 1
        assert capacity.usage(reader) == capacity.CapacityUsage(open_saves, envelope_bytes, 11)
        assert capacity.fits(reader, max_open=1, max_bytes=envelope_bytes + 11)
        assert not capacity.fits(reader, max_open=1, max_bytes=envelope_bytes + 10)


def test_competing_writes_for_one_slot_leave_only_the_winners_charge(vault):
    class IntakeFull(Exception):
        pass

    with write_intake._write(vault, create=True) as conn:
        inputs.install_capacity(conn)
        _save(conn, "already queued", arguments='{"title":"one"}')
        assert capacity.advance(conn, write_intake._OPEN_STATES)

    contenders = Barrier(2)

    def attempt(identifier):
        contenders.wait(timeout=5)
        try:
            with write_intake._write(vault) as conn:
                inputs.begin_preparation(conn, identifier, now=1, max_preparations=2)
                inputs.reserve_bytes(conn, identifier, 10, max_bytes=20)
                _save(conn, identifier, arguments='{"title":"two"}')
                inputs.transfer_preparation(conn, identifier, identifier, retained_bytes=10)
                if not capacity.fits(conn, max_open=2, max_bytes=1024):
                    raise IntakeFull
        except IntakeFull:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as workers:
        accepted = list(workers.map(attempt, ("left", "right")))

    assert accepted.count(True) == 1
    with write_intake._store(vault, mode="read") as reader:
        open_saves, envelope_bytes = _census(reader)
        assert open_saves == 2
        assert capacity.usage(reader) == capacity.CapacityUsage(2, envelope_bytes, 10)
