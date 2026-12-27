"""The private copies of earlier text that the core's saves leave end, and no save ever loses its outcome."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import _kept
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import save_audit, save_audit_expiry, save_settle, writer_lease
from evermatter.collection_store import connection, preview, runtime

DAY = 86_400.0
NOW = 1_800_000_000.0


@pytest.fixture
def claims(tmp_path):
    return writer_lease.IdempotencyStore(tmp_path / "claims" / "idempotency.sqlite")


@pytest.fixture
def night(stored, writer, claims, monkeypatch):  # noqa: F811
    """The audit's daily run at a time, in a service whose store thread is this one. What it judges is told elsewhere."""
    server = SimpleNamespace(call=lambda work, **_: work(), manager=SimpleNamespace(idempotency=claims))
    monkeypatch.setattr(runtime, "_server", lambda _root: server)
    monkeypatch.setattr(preview, "bound_writer", lambda _root: writer)
    monkeypatch.setattr(save_audit_expiry, "_BATCH", 2)

    def audit(at: float) -> int | None:
        monkeypatch.setattr(save_audit, "time", SimpleNamespace(time=lambda: at, monotonic=time.monotonic))
        found = {name: value for name, value in _kept(stored, at).items() if name != "at"}
        monkeypatch.setattr(save_audit, "run", lambda *_, **__: found)
        return save_audit.audit_now(stored, stop=threading.Event())["removed"]

    return audit


@pytest.fixture
def left(stored, writer):  # noqa: F811
    """Leave what a save of some days before `NOW` leaves, and say which saves still have a result and a journal."""
    settled = set()
    folder = connection.store_path(stored).with_name(save_audit.JOURNAL_DIRNAME)
    folder.mkdir(mode=0o700)

    def save(name: str, days: float, outcome: str | None = save_settle.SAVED) -> str:
        token = f"{int((NOW - days * DAY) * 1000):012x}7abc8def0{ord(name):011x}"
        (folder / f"{token}.jsonl").write_text('{"token": "", "command": "edit_note", "args": {}}\n', "utf-8")
        if outcome is not None:
            with writer.handle.transaction() as tx:
                tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (save_settle.OUTCOME + token, outcome))
                if outcome == save_settle.SAVED:
                    tx.execute("INSERT INTO store_meta(key, value) VALUES (?, '{}')", (save_settle.RESULT + token,))
            settled.add(token)
        return token

    def stand() -> tuple[str, str]:
        def names(tokens) -> str:
            return "".join(sorted(chr(int(token[-11:], 16)) for token in tokens))

        kept = [key for (key,) in rows(stored, "SELECT key FROM store_meta WHERE key LIKE 'core.%'")]
        outcomes, results = ([key.removeprefix(kind) for key in kept if key.startswith(kind)]
                             for kind in (save_settle.OUTCOME, save_settle.RESULT))
        assert set(outcomes) == settled, "every outcome stays"
        return names(results), names(path.stem for path in folder.iterdir())

    return SimpleNamespace(save=save, stand=stand)


def test_what_a_save_left_ends_after_thirty_days(night, left):
    """Catches a private copy of an earlier text that stays for good, because the owner took the saves back and only a new
    save removed the old ones, and a journal that goes although nothing says how its save ended."""
    for name, days, outcome in (("a", 31, "saved"), ("b", 32, "cancelled"), ("c", 33, "saved"), ("d", 34, None), ("e", 29, "saved")):
        left.save(name, days, outcome)
    assert night(NOW - DAY) == 0  # no audit before it says that the clock is right
    assert night(NOW) == 2
    assert left.stand() == ("ae", "ade")
    assert night(NOW + DAY) == 1
    assert left.stand() == ("e", "de")
    assert night(NOW + 2 * DAY) == 0


def test_a_clock_that_jumped_ahead_takes_no_outcome(night, left):
    """Catches a save that is made twice: its claim is asked again, and the outcome that proves the first one is gone."""
    left.save("a", 0)
    night(NOW)
    assert night(NOW + 90 * DAY) == 0
    assert left.stand() == ("a", "a")


def test_nothing_ends_from_the_oldest_open_claim_on(night, left, claims):
    """Catches a save that is made twice after a month: its call is still open, and what proves the first one is gone."""
    left.save("a", 33)
    token = left.save("b", 32)
    left.save("c", 31)
    assert save_settle.claim(claims, "buoy", "same edit", token)
    night(NOW - DAY)
    assert night(NOW) == 1
    assert left.stand() == ("bc", "bc")
    save_settle.release(claims, "buoy", token)
    assert night(NOW + DAY) == 2
    assert left.stand() == ("", "")


def test_an_audit_keeps_its_finding_when_nothing_could_be_removed(night, left, monkeypatch):
    """Catches a busy store that costs the owner the finding of the night."""
    left.save("a", 31)
    night(NOW)
    monkeypatch.setattr(save_audit_expiry, "_forget", lambda *_: 1 / 0)
    assert night(NOW + DAY) is None
