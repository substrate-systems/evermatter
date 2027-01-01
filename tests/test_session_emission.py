"""A worker beside a read door keeps what each conversation was told in a file that the door shares.

Each test runs the worker's own `due_state` and `pending_recall` functions over a real runtime directory, and the
cross-process cases use real processes.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import due_state, pending_recall, runtime_state, session_emission

#: Fewer than the ledger's cap, so that no claim in the race evicts another.
ROUNDS = session_emission.EMISSION_CAP - 64
SCOPE = "scope"
SESSION = "conversation-1"


@pytest.fixture
def runtime(monkeypatch):
    """The runtime directory a service manager hands its worker. Its path stays short, as a Unix socket needs it."""
    with tempfile.TemporaryDirectory(prefix="se-") as name:
        monkeypatch.setattr(runtime_state, "worker_directory", lambda: Path(name))
        due_state.reset_emission_state()
        yield Path(name)
        due_state.reset_emission_state()


@pytest.fixture
def vault(tmp_path) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    return root


def process(runtime_dir: Path, vault_root: Path, body: str) -> str:
    """Run `body` in a worker of its own over the same runtime directory, and return what it prints."""
    program = textwrap.dedent(
        f"""
        import pathlib, sys, time
        from evermatter import due_state, pending_recall, runtime_state, session_emission
        runtime_state.worker_directory = lambda: pathlib.Path({str(runtime_dir)!r})
        vault = pathlib.Path({str(vault_root)!r})
        """
    ) + textwrap.dedent(body)
    result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_two_workers_claiming_one_key_on_one_file_have_exactly_one_winner(runtime, vault, tmp_path):
    assert session_emission.shared(vault).get(("s", "a", str(vault), "warm")) is None  # the file and its tables exist
    meeting = tmp_path / "meeting"
    meeting.mkdir()
    program = textwrap.dedent(
        f"""
        import pathlib, sys
        from evermatter import due_state, runtime_state
        runtime_state.worker_directory = lambda: pathlib.Path({str(runtime)!r})
        vault, meeting = pathlib.Path({str(vault)!r}), pathlib.Path({str(meeting)!r})
        me, other = sys.argv[1], sys.argv[2]
        (meeting / f"{{me}}-ready").touch()
        while not (meeting / f"{{other}}-ready").exists():
            pass
        wins = []
        for round in range({ROUNDS}):
            (meeting / f"{{me}}-{{round}}").touch()
            while not (meeting / f"{{other}}-{{round}}").exists():  # spin: both claim within microseconds
                pass
            wins.append(due_state.claim(f"scope-{{round}}", "told", previous=None, vault_root=vault, session="s"))
        print("".join("1" if won else "0" for won in wins))
        """
    )
    racers = [
        subprocess.Popen([sys.executable, "-c", program, me, other], stdout=subprocess.PIPE, text=True)
        for me, other in (("a", "b"), ("b", "a"))
    ]
    first, second = (racer.communicate(timeout=120)[0].strip() for racer in racers)
    assert len(first) == len(second) == ROUNDS
    both = [int(a) + int(b) for a, b in zip(first, second, strict=True)]
    assert both == [1] * ROUNDS, "each key was won by exactly one of the two workers that claimed it together"


def test_a_file_that_another_process_is_writing_is_a_lost_claim_at_once(runtime, vault):
    key = (*due_state.emission_key(vault, session=SESSION), SCOPE)
    assert due_state.claim(SCOPE, "first", previous=None, vault_root=vault, session=SESSION)
    path = runtime_state.vault_file(runtime_state.EMISSION_FILE, vault)
    import sqlite3

    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # another process is in the middle of a write
    try:
        won = due_state.claim(SCOPE, "second", previous="first", vault_root=vault, session=SESSION)
        released = due_state.release(SCOPE, "first", previous=None, vault_root=vault, session=SESSION)
        assert (won, released) == (False, False)
        patience = session_emission.shared(vault)._open().execute("PRAGMA busy_timeout").fetchone()
        assert patience == (0,), "a busy file is a lost claim at once, never a wait"
        assert due_state.acknowledged(SCOPE, vault_root=vault, session=SESSION) == "first", "readers are not blocked"
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert due_state.claim(SCOPE, "second", previous="first", vault_root=vault, session=SESSION)
    assert session_emission.shared(vault).get(key) == "second"


def test_a_worker_restart_keeps_the_ledger_and_the_custody_mark_and_a_service_start_clears_them(runtime, vault):
    process(runtime, vault, """
        assert due_state.claim("scope", "told", previous=None, vault_root=vault, session="s")
        session_emission.shared(vault).note_custody()
    """)
    read = """
        print(due_state.acknowledged("scope", vault_root=vault, session="s"), pending_recall.custody_observed(vault))
    """
    assert process(runtime, vault, read) == "told True", "the next worker still knows what was told"
    runtime_state.clear_emission(runtime)
    assert process(runtime, vault, read) == "None False", "a new service forgets both"


def test_a_vault_with_no_runtime_directory_keeps_its_ledger_in_process(vault, monkeypatch):
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: None)
    due_state.reset_emission_state()
    assert session_emission.shared(vault) is None
    assert due_state.claim(SCOPE, "told", previous=None, vault_root=vault, session=SESSION)
    assert due_state.acknowledged(SCOPE, vault_root=vault, session=SESSION) == "told"
    assert not due_state.claim(SCOPE, "other", previous=None, vault_root=vault, session=SESSION)
    due_state.reset_emission_state()


def run_sequence(vault: Path, cap: int) -> list[object]:
    """One run of every ledger operation through the worker's own functions, returning what each answered."""
    seen: list[object] = []

    def told(scope: str) -> object:
        return due_state.acknowledged(scope, vault_root=vault, session=SESSION)

    def claim(scope: str, value: str, previous: str | None) -> object:
        return due_state.claim(scope, value, previous=previous, vault_root=vault, session=SESSION)

    seen.append(claim("a", "1", "stale"))  # a claim over a value the ledger does not hold is lost
    seen += [claim("a", "1", None), claim("a", "1", None), told("a")]
    seen += [claim("a", "2", "1"), told("a")]
    seen += [due_state.release("a", "1", previous=None, vault_root=vault, session=SESSION), told("a")]  # stale release
    seen += [due_state.release("a", "2", previous="1", vault_root=vault, session=SESSION), told("a")]
    seen += [due_state.release("a", "1", previous=None, vault_root=vault, session=SESSION), told("a")]
    for index in range(cap + 1):  # the oldest entry makes room at the cap
        claim(f"k{index}", "v", None)
    seen += [told("k0"), told("k1")]
    seen += [claim("k1", "w", "v"), claim("k2", "w", "v")]  # updates at the cap evict the oldest and move to the end
    claim("another", "v", None)
    seen += [told(f"k{index}") for index in range(cap + 1)] + [told("another")]
    return seen


def test_the_file_ledger_answers_as_the_in_process_one_does(runtime, vault, monkeypatch):
    monkeypatch.setattr(session_emission, "EMISSION_CAP", 3)
    in_file = run_sequence(vault, cap=3)
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: None)
    due_state.reset_emission_state()
    in_process = run_sequence(vault, cap=3)
    assert in_file == in_process
    assert in_file[:9] == [False, True, False, "1", True, "2", False, "2", True], "the sequence exercised the claims"


def test_custody_seen_by_a_worker_is_what_the_read_engine_finds_in_the_file_it_is_told_of(runtime, vault):
    assert pending_recall.custody_observed(vault) is False
    snapshot = SimpleNamespace(snapshot_generation=2, paths=())
    assert pending_recall._accept_custody_snapshot(pending_recall._key(vault), snapshot)  # noqa: SLF001
    assert pending_recall.custody_observed(vault) is True
    pending_recall.reset()
    assert pending_recall.custody_observed(vault) is True, "a restart of the worker keeps the mark"
    lost = SimpleNamespace(snapshot_generation=0, paths=())
    assert not pending_recall._accept_custody_snapshot(pending_recall._key(vault), lost)  # noqa: SLF001
    assert session_emission.custody_mark_file(vault) == str(runtime_state.vault_file(runtime_state.EMISSION_FILE, vault))


def test_cell_shares_only_the_custody_mark_with_its_child(tmp_path, vault, monkeypatch):
    from evermatter import read_engine_client

    monkeypatch.setattr(runtime_state, "worker_directory", lambda: None)
    monkeypatch.setattr(read_engine_client, "cell_client", read_engine_client.ReadEngineClient(tmp_path / "engine"))
    assert session_emission.shared(vault) is None
    assert not pending_recall.custody_observed(vault)
    mark = session_emission.custody_mark_file(vault)
    assert mark == str(runtime_state.vault_file(runtime_state.EMISSION_FILE, vault, tmp_path))
    snapshot = SimpleNamespace(snapshot_generation=1, paths=())
    assert pending_recall._accept_custody_snapshot(pending_recall._key(vault), snapshot)  # noqa: SLF001
    pending_recall.reset()
    assert pending_recall.custody_observed(vault)
    assert session_emission.shared(vault) is None


def test_the_service_manager_forgets_the_ledger_when_the_service_starts(
    runtime, vault, monkeypatch
):
    from evermatter import service_manager

    assert due_state.claim(SCOPE, "told", previous=None, vault_root=vault, session=SESSION)
    assert session_emission.shared(vault).get(("x", "y", "z", "w")) is None
    emission_file = runtime_state.vault_file(runtime_state.EMISSION_FILE, vault)
    assert emission_file.exists()
    served = []

    async def serve(*args, **kwargs):
        served.append(emission_file.exists())

    monkeypatch.setattr(service_manager, "verify_systemd_identity", lambda unit: {})
    monkeypatch.setattr(service_manager, "enable_subreaper", lambda: None)
    monkeypatch.setattr(service_manager, "serve", serve)
    monkeypatch.setattr(service_manager, "installed_version", lambda: "0", raising=False)
    monkeypatch.setattr("evermatter.install_info.installed_version", lambda: "0")
    monkeypatch.setenv("EVERMATTER_HOST", "127.0.0.1")
    monkeypatch.delenv(service_manager.LOCAL_PORT_ENV, raising=False)
    assert service_manager.main([
        "serve", "--runtime-dir", str(runtime), "--worker-python", sys.executable, "--unit-name", "u", "--port", "18765",
    ]) == 0
    assert served == [False], "the file was gone before the service served anything"
