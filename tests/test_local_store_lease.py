"""A local install without lease settings keeps its vault in the store (make-vault-store-canonical, design D15 step 1).

The first cases run the real command in an empty home: `init`, then stdio servers as a chat app starts them. The rest
run in this process and hold what must not change: an install that names a coordinator, a Cloud cell, Windows.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import OPERATOR_SECRET, coordinator_url  # noqa: F401
from test_setup_wizard import Recorder, _setup

from evermatter import __main__ as cli
from evermatter import adoption_run, embedded_lease, server_runtime, state_paths, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import capability, custody
from evermatter.collection_store import runtime as store_runtime
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.governance.principal import library_scope
from evermatter.init import init_vault
from evermatter.lease_coordinator import start_embedded
from evermatter.vault_store import availability, default_migration, mode, release, rollback

OPERATOR = "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"
# Creating a store vault commits its schema step by step, which a busy disk makes slow.
pytestmark = [pytest.mark.timeout(300),
              pytest.mark.skipif(sys.platform != "linux", reason="only a new vault on Linux brings its own coordinator")]
LEASE_PREFIXES = ("EVERMATTER_WRITER_LEASE_", "EVERMATTER_LEASE_COORDINATOR_")


# --- the real command in an empty home -------------------------------------------------------


class Install:
    """One person's computer: an empty home, a vault path and no Evermatter setting but that path."""

    def __init__(self, root: Path) -> None:
        self.root, self.vault = root, root / "vault"
        self.home = root / "home"
        self.home.mkdir()

    def environment(self, role: str) -> dict[str, str]:
        kept = {name: value for name, value in os.environ.items()
                if not name.startswith(("EVERMATTER_", "EXOMEM_", "KB_MCP_", "XDG_"))}
        return kept | {
            "HOME": str(self.home), "XDG_STATE_HOME": str(self.home / "state"),
            "XDG_CACHE_HOME": str(self.home / "cache"), "XDG_CONFIG_HOME": str(self.home / "config"),
            "EVERMATTER_VAULT_PATH": str(self.vault), "EVERMATTER_LOG_DIR": str(self.root / "logs" / role),
            "EVERMATTER_DISABLE_EMBEDDINGS": "1",
        }

    def command(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "evermatter", *arguments], env=self.environment("command"),
                              cwd=self.root, capture_output=True, text=True, timeout=180)

    def save_by_command(self, name: str) -> None:
        saved = self.command("capture_source", "--title", name, "--content", f"The {name} is in the hall.",
                             "--source-kind", "note")
        assert saved.returncode == 0 and "Saved" in saved.stdout, saved.stdout + saved.stderr
        assert "Traceback" not in saved.stderr, saved.stderr

    @contextlib.asynccontextmanager
    async def chat(self, role: str):
        """A stdio server of the real command, ready to save, as a chat app holds it."""
        from fastmcp import Client
        from fastmcp.client.transports import StdioTransport

        # Record only our own child's PID. exec keeps it for the actual server on Linux and macOS.
        launch = 'echo "$$" > "$1" && exec "$2" -m evermatter --transport stdio'
        transport = StdioTransport(
            command="/bin/sh", args=["-c", launch, "chat", str(self.root / f"{role}.pid"), sys.executable],
            env=self.environment(role),
            cwd=str(self.root), keep_alive=False, log_file=self.root / f"{role}.log")
        async with Client(transport, timeout=120, init_timeout=120) as client:
            yield Chat(client, role)

    def state(self, name: str) -> Path | None:
        return next(self.home.rglob(name), None)

    def lease(self) -> tuple[str | None, int]:
        with closing(sqlite3.connect(f"{self.state(embedded_lease.DATABASE_NAME).as_uri()}?mode=ro", uri=True)) as db:
            return db.execute("SELECT holder, fencing_token FROM leases").fetchone()

    def kill(self, role: str) -> None:
        """SIGKILL the server of ``role``, which this test started."""
        os.kill(int((self.root / f"{role}.pid").read_text()), signal.SIGKILL)


class Chat:
    def __init__(self, client, role: str) -> None:
        self.client, self.role = client, role

    async def _call(self, tool: str, arguments: dict) -> str:
        reply = await self.client.call_tool(tool, arguments, raise_on_error=False)
        return "".join(part.text for part in reply.content)

    async def save(self, name: str) -> None:
        """Save a source called ``name``. Only a server that still starts up may ask for another try."""
        deadline = time.monotonic() + 60
        while True:
            reply = await self._call("save_source", {
                "title": name, "content": f"The {name} is in the hall.", "source_kind": "note"})
            if "MUTATION_WARMING" not in reply or time.monotonic() > deadline:
                break
            await asyncio.sleep(0.5)
        assert "Saved" in reply and '"error"' not in reply, f"{self.role} could not save {name}: {reply[:900]}"

    async def reads(self, tool: str, arguments: dict) -> str:
        """The answer of a read. Only a server that still starts up may ask for another try."""
        deadline = time.monotonic() + 60
        while "MUTATION_WARMING" in (reply := await self._call(tool, arguments)) and time.monotonic() < deadline:
            await asyncio.sleep(0.5)
        return reply

    async def finds(self, name: str) -> None:
        deadline = time.monotonic() + 60
        while True:
            reply = await self._call("search_memory", {"query": f"Where is the {name}?"})
            # The reply says so itself while the rows of a page that another process just saved are on their way.
            if "not yet in the search" not in reply or time.monotonic() > deadline:
                break
            await asyncio.sleep(0.5)
        assert name in reply.split('"next_action"')[0], f"{self.role} did not find {name}: {reply[:900]}"


@pytest.fixture
def install(tmp_path):
    return Install(tmp_path)


@pytest.mark.timeout(400)
def test_a_new_install_without_lease_settings_is_in_the_store_and_survives_a_restart(install, monkeypatch):
    """Defect: the same steps gave a vault on files, and nothing said so."""
    initialized = install.command("init", "--vault", str(install.vault))

    assert initialized.returncode == 0, initialized.stderr
    assert "file mode" not in initialized.stdout
    assert install.state("collections.sqlite") is not None, "init left the new vault on files"
    status = install.command("store-mode", "status", "--vault", str(install.vault))
    assert status.returncode == 0 and "file mode" not in status.stdout, status.stdout + status.stderr

    async def first():
        async with install.chat("first") as chat:
            await chat.save("copper kettle")
            await chat.finds("copper kettle")

    async def second():
        async with install.chat("second") as chat:
            await chat.finds("copper kettle")
            await chat.finds("green lamp")
            await chat.save("walnut chair")

    asyncio.run(first())
    assert install.lease()[0] is None, "a closed chat kept the lease"
    install.save_by_command("green lamp")
    assert install.lease()[0] is None, "an ended command kept the lease"
    asyncio.run(second())
    assert install.lease()[0] is None, "a closed chat kept the lease after restart"

    # Restore just the state a backup kept, with the vault folder still at its original path.
    from evermatter import vault_backup

    state = install.state(embedded_lease.DATABASE_NAME).parent
    stage = install.root / "staged"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state.parent))
    assert state_paths.vault_state_dir(install.vault) == state
    _, findings = vault_backup.stage_state(install.vault, stage)
    assert not findings
    assert (stage / embedded_lease.DATABASE_NAME).is_file()
    assert (stage / "collections.sqlite").is_file()
    state.rename(install.root / "before-restore")
    stage.rename(state)
    assert mode.state(install.vault) == mode.STORE_MODE

    async def restored():
        async with install.chat("restored") as chat:
            await chat.finds("walnut chair")
            await chat.save("brass key")
            await chat.finds("brass key")

    asyncio.run(restored())
    assert install.lease()[0] is None


@pytest.mark.timeout(400)
def test_two_open_chats_both_save_and_a_killed_one_leaves_the_vault_to_the_other(install):
    """Defect: with one lease and no way to ask for it, the second open chat could never save."""
    assert install.command("init", "--vault", str(install.vault)).returncode == 0

    async def exercise():
        async with install.chat("first") as first:
            await first.save("copper kettle")
            await asyncio.to_thread(install.save_by_command, "red bicycle")
            await first.finds("red bicycle")
            # The killed server's own client reports its end; the first chat is what this test asks.
            killed = False
            try:
                async with install.chat("second") as second:
                    await second.finds("copper kettle")
                    await second.save("walnut chair")
                    await first.finds("walnut chair")
                    for left, right in (("green lamp", "silver spoon"), ("desk fan", "glass vase"),
                                        ("linen cloth", "door bell")):
                        await asyncio.gather(first.save(left), second.save(right))
                    held = install.lease()
                    await asyncio.sleep(3)
                    assert install.lease() == held, "two idle servers passed the lease back and forth"
                    await second.save("paper crane")
                    second_holder = install.lease()[0]
                    install.kill("second")
                    killed = True
            except Exception:
                if not killed:
                    raise
            await first.save("iron gate")
            assert second_holder is not None and install.lease()[0] not in (None, second_holder)
            for name in ("walnut chair", "silver spoon", "paper crane", "green lamp", "door bell", "linen cloth"):
                await first.finds(name)

    asyncio.run(exercise())
    logs = [path for path in install.root.rglob("*") if path.is_file() and ".log" in path.name]
    assert logs and not [path for path in logs if "carries no mark" in path.read_text(errors="replace")]


# --- in this process -------------------------------------------------------------------------


@pytest.fixture
def clean(tmp_path, monkeypatch):
    """A state root and no lease setting; whatever a case embeds ends with it."""
    for name in list(os.environ):
        if name.startswith(LEASE_PREFIXES):
            monkeypatch.delenv(name)
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    # Set through the fixture, so that what a case adds to the environment is taken back.
    for name in ("URL", "TOPOLOGY", "VAULT_ID", "REPLICA_ID", "TOKEN", "TTL", "EMBEDDED_BY", "PREFERRED", "IDLE_SECONDS"):
        monkeypatch.setenv(f"EVERMATTER_WRITER_LEASE_{name}", "")
        monkeypatch.delenv(f"EVERMATTER_WRITER_LEASE_{name}")
    monkeypatch.setenv(OPERATOR, "")
    monkeypatch.delenv(OPERATOR)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "lease"))
    yield tmp_path / "vault"
    writer_lease.reset_managers_for_tests()
    embedded_lease.reset_local_for_tests()


def _lease_settings() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name.startswith(LEASE_PREFIXES)}


def _new_vault(vault: Path) -> str:
    """A vault as a person's `init` leaves it, and the vault id that its fence records."""
    before = _lease_settings()
    with library_scope():
        assert init_vault(vault, own_coordinator=True)["store_mode"] is True
    assert _lease_settings() == before, "init left its own lease settings behind"
    vault_id = embedded_lease.fenced_vault(embedded_lease.database_path(vault))
    assert vault_id is not None
    return vault_id


def test_each_new_vault_has_its_own_id_and_every_process_reads_the_same_one(clean, tmp_path):
    """Defect: a lost or shared vault id, under which one vault's fence would answer for another."""
    first, second = _new_vault(tmp_path / "one"), _new_vault(tmp_path / "two")

    assert first != second
    availability.require_servable(tmp_path / "one")
    assert os.environ["EVERMATTER_WRITER_LEASE_VAULT_ID"] == first
    with pytest.raises(CollectionStoreError) as other:
        availability.require_servable(tmp_path / "two")
    assert other.value.code == embedded_lease.OTHER_VAULT


def test_an_install_with_a_configured_coordinator_is_untouched(clean, monkeypatch, coordinator_url):  # noqa: F811
    """The owner's service: no coordinator, no database and no setting of its own, and no shared lease."""
    configured = {
        "EVERMATTER_WRITER_LEASE_URL": coordinator_url, "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "vault", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": "lease", "EVERMATTER_WRITER_LEASE_PREFERRED": "1", OPERATOR: OPERATOR_SECRET,
    }
    for name, value in configured.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("evermatter.lease_coordinator.start_embedded",
                        lambda *a, **kw: pytest.fail("a configured install started a coordinator of its own"))
    before = _lease_settings()

    with library_scope():
        assert init_vault(clean, own_coordinator=True)["store_mode"] is True
    availability.require_servable(clean)
    manager = writer_lease.get_manager()
    from evermatter.tui.backend import BackendError, EvermatterBackend

    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(clean))
    with pytest.raises(BackendError) as no_service:
        EvermatterBackend().capture_thought("The copper kettle is in the hall.", "Copper kettle", source_type="note")

    assert no_service.value.code == availability.SERVICE_REQUIRED
    assert not manager._serves_collection_store, "a command took the service's part"
    assert mode.store_mode_active(clean)
    assert _lease_settings() == before
    assert not embedded_lease.database_path(clean).exists()
    assert not embedded_lease.shares_lease()
    # Without peers the manager keeps its replica's own idempotency store, waits and refusals.
    assert manager._peers is None
    names = [writer_lease.hashlib.sha256(f"vault\0{replica}".encode()).hexdigest()[:20] for replica in ("service", "local")]
    assert names[0] in str(manager.idempotency.path) and names[1] not in str(manager.idempotency.path)
    # Another vault id, which has no store fence, so that a manager without a served store gets the grant.
    config = replace(writer_lease.LeaseConfig.from_env(), vault_id="plain")
    with closing(writer_lease.LeaseManager(config)) as holder, \
            closing(writer_lease.LeaseManager(replace(config, replica_id="second"))) as second:
        held = holder.ensure_writer()
        started = time.monotonic()
        with second.peer_request(), pytest.raises(writer_lease.OpError) as refused:
            second.ensure_writer()
        assert refused.value.code == "WRITER_LEASE_REQUIRED"
        assert time.monotonic() - started < 2, "a configured install waited for its holder"
        assert holder.ensure_writer().fencing_token == held.fencing_token


def test_another_configured_coordinator_refuses_and_the_same_database_is_accepted(clean, monkeypatch, coordinator_url):  # noqa: F811
    """Defect: an owner who adds a coordinator of their own forks the vault, because two authorities grant one store."""
    vault_id = _new_vault(clean)
    database = embedded_lease.database_path(clean)
    for name, value in {"URL": coordinator_url, "TOPOLOGY": "single-host", "VAULT_ID": vault_id,
                        "REPLICA_ID": "service", "TOKEN": "lease"}.items():
        monkeypatch.setenv(f"EVERMATTER_WRITER_LEASE_{name}", value)

    with pytest.raises(CollectionStoreError) as refused:
        availability.require_servable(clean)
    assert refused.value.code == embedded_lease.OTHER_AUTHORITY
    assert str(database) in refused.value.reason and vault_id in refused.value.reason

    with closing(start_embedded(database, bearer_token="lease", operator_token=None)) as own:
        monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", own.url)
        availability.require_servable(clean)
        assert not embedded_lease.shares_lease()
        monkeypatch.setenv("EVERMATTER_WRITER_LEASE_VAULT_ID", "another")
        with pytest.raises(CollectionStoreError) as misnamed:
            availability.require_servable(clean)
        assert misnamed.value.code == embedded_lease.OTHER_AUTHORITY

    # The listener is down. Letting it through would let a different coordinator start on its port later.
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_VAULT_ID", vault_id)
    with pytest.raises(CollectionStoreError) as unavailable:
        availability.require_servable(clean)
    assert unavailable.value.code == embedded_lease.OTHER_AUTHORITY


def test_a_child_process_does_not_use_the_lease_of_the_process_that_started_it(clean, monkeypatch):
    """Defect: a child inherits the settings, so it would hold its parent's grant and lose it when the parent ends."""
    vault_id = _new_vault(clean)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TOPOLOGY", "single-host")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_REPLICA_ID", "local-parent")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_EMBEDDED_BY", str(os.getppid()))

    availability.require_servable(clean)

    assert os.environ["EVERMATTER_WRITER_LEASE_URL"] != "http://127.0.0.1:9"
    assert os.environ["EVERMATTER_WRITER_LEASE_REPLICA_ID"] != "local-parent"
    assert os.environ["EVERMATTER_WRITER_LEASE_VAULT_ID"] == vault_id
    assert embedded_lease._EMBEDDED_BY not in embedded_lease.child_environment(os.environ)


def test_a_cloud_cell_windows_and_a_read_door_embed_no_local_lease(clean):
    _new_vault(clean)
    for where in ("cloud", "windows", "read door"):
        with pytest.MonkeyPatch.context() as there:
            if where == "cloud":
                there.setenv("EVERMATTER_CLOUD_CELL", "1")
                there.setenv("EVERMATTER_CLOUD_CELL_ID", "abcdefghijklmnop")
            elif where == "windows":
                there.setattr(capability, "vault_store_migration_platform_refusal",
                              lambda: "VAULT_STORE_WINDOWS_UNSUPPORTED")
            else:
                there.setattr("evermatter.read_door.in_door", lambda: True)
            before = _lease_settings()

            assert embedded_lease.embed_local(clean) is False, where
            assert _lease_settings() == before, where
            assert not embedded_lease.shares_lease(), where


def test_a_vault_without_a_fence_of_its_own_embeds_nothing(clean):
    """Defect: a store that another coordinator guards would get a second authority on a start without its settings."""
    clean.mkdir()
    assert embedded_lease.embed_local(clean) is False
    database = embedded_lease.database_path(clean)
    database.parent.mkdir(parents=True)
    start_embedded(database, bearer_token="lease", operator_token=None).close()

    assert embedded_lease.embed_local(clean) is False
    assert not embedded_lease.shares_lease()


def test_the_owners_commands_find_the_coordinator_of_the_vault_that_they_name(clean, tmp_path, monkeypatch, capsys):
    """Defect: on such a vault the export preview always refused, `lease status` said that nothing is configured, and
    a move under another vault's path asked for a lease id that the person never had."""
    own = _new_vault(clean)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(clean))

    assert cli._collections_main(["export", "--dry-run", "--vault", str(clean)]) == 0
    assert '"verdict": "exportable"' in capsys.readouterr().out
    embedded_lease.reset_local_for_tests()
    assert cli._lease_main(["status"]) == 0
    status = capsys.readouterr().out
    assert "coordinator_healthy: True" in status
    assert f"vault_id: {own}" in status and str(embedded_lease.database_path(clean)) in status
    embedded_lease.reset_local_for_tests()
    assert cli._lease_main(["release", "--yes"]) == 1
    assert "of its own" in capsys.readouterr().err

    other = tmp_path / "other"
    _new_vault(other)
    default_migration.require_own_settings(other.resolve())
    # A configured coordinator serves the vault that the path names, so there the refusal stays.
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", "http://127.0.0.1:9")
    with pytest.raises(OpError) as refused:
        default_migration.require_own_settings(other.resolve())
    assert refused.value.code == default_migration.SETTINGS_OF_ANOTHER_VAULT


def test_a_lease_database_that_serves_several_vaults_answers_for_the_right_one(clean, monkeypatch):
    """Defect: an owner who ran one coordinator over this database for a second vault, as the deployment guide
    allows, could open neither: every process refused a database with more than one fence."""
    own = _new_vault(clean)
    database = embedded_lease.database_path(clean)
    with closing(sqlite3.connect(database)) as store, store:
        columns = [row[1] for row in store.execute("PRAGMA table_info(lease_collection_store_fences)")]
        others = ", ".join(name for name in columns if name != "vault_id")
        store.execute(f"INSERT INTO lease_collection_store_fences (vault_id, {others}) "
                      f"SELECT 'the-second', {others} FROM lease_collection_store_fences")
    assert embedded_lease.fenced_vaults(database) == sorted([own, "the-second"])

    # The vault's own process needs no setting, and no setting makes it answer for the other vault.
    assert embedded_lease.fenced_vault(database) == own
    assert embedded_lease.fenced_vault(database, configured="the-second") == own
    assert embedded_lease.embed_local(clean)
    assert os.environ["EVERMATTER_WRITER_LEASE_VAULT_ID"] == own
    embedded_lease.reset_local_for_tests()

    # A database that does not say whose it is, as a shared coordinator's own: the settings decide.
    monkeypatch.setattr(embedded_lease, "own_vault", lambda _database: None)
    assert embedded_lease.fenced_vault(database, configured="the-second") == "the-second"
    for configured in ("a-third", None):
        with pytest.raises(CollectionStoreError) as refused:
            embedded_lease.fenced_vault(database, configured=configured)
        assert refused.value.code == embedded_lease.OTHER_AUTHORITY
        assert own in str(refused.value) and "the-second" in str(refused.value)
        assert configured is None or configured in str(refused.value)


@pytest.mark.parametrize("ambiguous", [False, True])
def test_an_unreadable_or_ambiguous_fence_cannot_start_a_second_authority(clean, monkeypatch, ambiguous):
    clean.mkdir()
    database = embedded_lease.database_path(clean)
    database.parent.mkdir(parents=True)
    if ambiguous:
        with closing(sqlite3.connect(database)) as store, store:
            store.execute("CREATE TABLE lease_collection_store_fences (vault_id TEXT)")
            store.execute("INSERT INTO lease_collection_store_fences VALUES ('one'), ('two')")
    else:
        database.write_bytes(b"unreadable database")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", "http://127.0.0.1:9")
    with pytest.raises(CollectionStoreError) as refused:
        embedded_lease.embed_local(clean)
    assert refused.value.code == embedded_lease.OTHER_AUTHORITY
    assert not embedded_lease.shares_lease()


def test_a_new_vault_on_another_platform_gets_no_coordinator_of_its_own(clean, monkeypatch, capsys):
    monkeypatch.setattr(embedded_lease, "sys", SimpleNamespace(platform="darwin"))

    assert cli._init_main(["--vault", str(clean)]) == 0

    assert "configure the single-host writer-lease coordinator" in capsys.readouterr().out
    assert mode.state(clean) == mode.FILE_MODE
    assert not embedded_lease.database_path(clean).exists()


@pytest.mark.parametrize(("settings", "reason"), [
    ({"EVERMATTER_WRITER_LEASE_URL": "http://127.0.0.1:9", "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host"},
     "EVERMATTER_WRITER_LEASE_VAULT_ID"),
    ({"EVERMATTER_WRITER_LEASE_URL": "https://lease.example"}, "across machines"),
    ({"EVERMATTER_WRITER_LEASE_TOPOLOGY": "multi-host"}, "across machines"),
    ({}, "not yet supported on this platform"),
])
def test_init_says_in_one_sentence_why_a_new_vault_is_on_files(clean, monkeypatch, capsys, settings, reason):
    """Defect: an incomplete setting ended in a traceback, and every other reason stayed unsaid."""
    if not settings:
        monkeypatch.setattr(capability, "vault_store_migration_platform_refusal", lambda: "VAULT_STORE_WINDOWS_UNSUPPORTED")
    for name, value in settings.items():
        monkeypatch.setenv(name, value)

    assert cli._init_main(["--vault", str(clean)]) == 0

    said = [line for line in capsys.readouterr().out.splitlines() if "file mode" in line]
    assert len(said) == 1 and reason in said[0]
    assert mode.state(clean) == mode.FILE_MODE
    assert not state_paths.vault_state_dir(clean).joinpath("collections.sqlite").exists()


def test_the_terminal_ui_creates_a_vault_in_the_store_and_goes_on_with_it(clean, monkeypatch):
    """Defect: the terminal UI created its vault without the owner's standing, so the move to the store refused.
    Its later saves refused too, because no service served the store."""
    from evermatter.tui.backend import EvermatterBackend

    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(clean))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    backend = EvermatterBackend()

    created = backend.init_vault(clean)

    assert created["store_mode"] is True and mode.store_mode_active(clean)
    assert backend.adopt_vault_root(clean).initialized
    backend.start_runtime()
    pack = backend.packs_state()["catalog"][0]["id"]
    assert backend.apply_packs([pack])["selected_pack_ids"] == [pack]
    assert backend.packs_state()["selected"] == [pack]
    saved = backend.capture_thought("The copper kettle is in the hall.", "Copper kettle", source_type="note")
    assert "kettle" in backend.read_page(saved["path"])["body"]


def test_an_import_that_creates_the_vault_says_that_it_is_on_files(clean):
    """Defect: the import's own `init` runs inside a process that serves the vault, and its result was dropped."""
    notes = clean / "Old Notes"
    notes.mkdir(parents=True)
    (notes / "kettle.md").write_text("The copper kettle is in the hall.\n", encoding="utf-8")

    run = adoption_run.start(clean, initialize_kb=True)

    assert len(run["warnings"]) == 1 and "file mode" in run["warnings"][0]
    assert mode.state(clean) == mode.FILE_MODE
    assert not embedded_lease.database_path(clean).exists()
    assert "warnings" not in adoption_run.status(clean, run_id=run["run_id"])


def test_a_failed_move_to_the_store_leaves_a_usable_vault_on_files_and_says_so(clean, monkeypatch, capsys):
    def failed(*args, **kwargs):
        raise CollectionStoreError("VAULT_STORE_VERIFY_FAILED", "a page differs")

    monkeypatch.setattr("evermatter.vault_store.default_migration.migrate_new_vault", failed)

    assert cli._init_main(["--vault", str(clean)]) == 0

    said = capsys.readouterr().out
    assert "file mode and ready to use. It is not in store mode because: VAULT_STORE_VERIFY_FAILED: a page differs" in said
    assert f"evermatter store-mode migrate --apply --why 'finish the setup' --vault {clean}" in said
    assert mode.state(clean) == mode.FILE_MODE
    availability.require_servable(clean)


def test_a_move_to_the_store_that_one_slow_request_ended_is_tried_once_more(clean, monkeypatch, capsys):
    """Defect: on a busy disk one request of the lease took too long, and the new vault stayed in files for good."""
    fence, calls = writer_lease.LeaseCoordinatorClient.transition_collection_store_fence, []

    def slow_once(self, *args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise OpError("WRITER_COORDINATOR_UNAVAILABLE", "timed out")
        return fence(self, *args, **kwargs)

    monkeypatch.setattr(writer_lease.LeaseCoordinatorClient, "transition_collection_store_fence", slow_once)
    assert cli._init_main(["--vault", str(clean)]) == 0
    assert "file mode" not in capsys.readouterr().out and len(calls) > 1
    assert mode.store_mode_active(clean)


@pytest.mark.parametrize("left", ["nothing", "an empty folder"])
def test_init_refuses_a_folder_whose_earlier_vault_left_its_store(clean, tmp_path, capsys, left):
    """Defect: where a person had deleted the vault's folder, init said that it "already holds a vault" and to use
    --force, which refused too. The refusal now names what it found, and what it says to do works."""
    assert cli._init_main(["--vault", str(clean)]) == 0
    shutil.rmtree(clean)
    if left == "an empty folder":
        clean.mkdir()
    capsys.readouterr()
    state = state_paths.vault_state_dir(clean)

    for flags in ([], ["--force"]):
        assert cli._init_main(["--vault", str(clean), *flags]) == 1
        said = capsys.readouterr().err
        assert "earlier vault" in said and str(state) in said and "--force" not in said
    assert not clean.exists() or not any(clean.iterdir())

    code, said = _setup(clean, tmp_path / "home", Recorder(), skip_claude_register=True)
    assert code == 1 and "earlier vault" in said

    embedded_lease.reset_local_for_tests()  # setup ended, and the owner moves the folder that the refusal names
    state.rename(state.with_name("kept-by-the-owner"))
    assert cli._init_main(["--vault", str(clean)]) == 0
    assert mode.store_mode_active(clean)


def test_init_makes_no_second_coordinator_over_a_store_that_a_configured_one_guards(clean, tmp_path, capsys):
    """Defect: with no lease database beside that store, init made one. The configured coordinator and the new one
    then each granted the lease of one store, and the new vault answered with the records of the deleted one."""
    _new_vault(clean)
    with library_scope():  # on files again, so the store holds only its records
        rollback.apply_route(clean, export_to=tmp_path / "export", why="back to files")
    embedded_lease.reset_local_for_tests()
    database = embedded_lease.database_path(clean)
    for file in database.parent.glob(f"{database.name}*"):
        file.unlink()
    shutil.rmtree(clean)
    capsys.readouterr()

    assert cli._init_main(["--vault", str(clean)]) == 1

    said = capsys.readouterr().err
    assert "lease settings" in said and str(database.parent) in said
    assert not database.exists() and not clean.exists()


def test_a_refused_release_leaves_no_lease_database(clean, monkeypatch):
    """Defect: a wrong claim id was refused after the database was made, and the vault's configured coordinator was
    refused from then on."""
    monkeypatch.setenv("EVERMATTER_KEEP_VAULT_IN_FILES", "1")
    assert cli._init_main(["--vault", str(clean)]) == 0

    with library_scope(), pytest.raises(OpError) as caught:
        release.apply_route(clean, claim="no-such-claim", why="a typing mistake")

    assert caught.value.code == "VAULT_STORE_RELEASE_NOTHING_HELD"
    assert not embedded_lease.database_path(clean).exists()


def test_a_release_makes_no_lease_database_on_a_network_drive(clean, monkeypatch):
    """Prevents: two computers that mount one home and each get the lease of one store."""
    monkeypatch.setattr(custody, "_network_mount", lambda path: Path("/home"))

    with pytest.raises(OpError) as caught:
        release._create_lease_database(clean)

    assert caught.value.code == "VAULT_STORE_RELEASE_NETWORK_DRIVE"
    assert not embedded_lease.database_path(clean).exists()


@pytest.mark.parametrize("configured", ["the same vault", "another"])
def test_a_service_looks_for_a_second_authority_before_it_serves_the_store(clean, monkeypatch, configured):
    """Prevents: a release, in the seconds of a service's start, that gives the store a second coordinator. The look
    asks the coordinator nothing, which does not answer here."""
    made = _new_vault(clean)
    embedded_lease.reset_local_for_tests()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(clean))
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", "http://127.0.0.1:9")
    served = []
    monkeypatch.setattr(store_runtime, "serve", lambda *args: served.append(args))

    vault_id = made if configured == "the same vault" else configured
    writer_lease.serve_vault_collection_store(SimpleNamespace(config=SimpleNamespace(vault_id=vault_id)))

    assert len(served) == (configured == "the same vault")


def test_the_lease_command_drops_the_lease_of_the_process_that_started_its_shell(clean, monkeypatch, capsys):
    """Prevents: `lease release` in such a shell that gives up the lease of an open chat."""
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_EMBEDDED_BY", "1")

    cli._lease_main(["status"])

    assert "EVERMATTER_WRITER_LEASE_URL" not in os.environ


#: Each ends `init` as a power cut does, at the named step.
_KILLED_INIT = {
    "before the store": "default_migration.migrate_new_vault = die",
    "before the store's fence": "writer_lease.LeaseCoordinatorClient.transition_collection_store_fence = die",
    "after the collections":
        "move = default_migration._move_collections; default_migration._move_collections = lambda root: die(move(root))",
}


@pytest.mark.parametrize("moment", list(_KILLED_INIT))
def test_an_init_that_was_killed_is_finished_by_the_command_that_the_next_one_names(install, moment):
    """Defect: the next `init` said only that the folder "already holds a vault", and the vault stayed in files."""
    killed = subprocess.run(
        [sys.executable, "-c", "import os, sys\nfrom evermatter import writer_lease\n"
         "from evermatter.vault_store import default_migration\ndef die(*_, **__): os._exit(137)\n"
         f"{_KILLED_INIT[moment]}\nfrom evermatter.__main__ import main\nsys.argv[0] = 'evermatter'\nmain()", "init"],
        env=install.environment("killed"), cwd=install.root, capture_output=True, text=True, timeout=180)
    assert killed.returncode == 137, killed.stderr

    said = install.command("init").stderr
    command = shlex.split(said.split("run `", 1)[1].split("`", 1)[0])
    assert command[0] == "evermatter" and command[-1] == str(install.vault), said
    finished = install.command(*command[1:])
    assert finished.returncode == 0, finished.stderr  # also while the killed process's lease still runs

    assert '"mode": "store"' in install.command("store-mode", "status").stdout
    install.save_by_command("lamp")


def test_the_process_that_asked_first_takes_the_lease_first_and_a_dead_one_stops_asking(tmp_path, monkeypatch):
    database = tmp_path / "leases.sqlite"
    start_embedded(database, bearer_token="lease", operator_token=None).close()
    monkeypatch.setattr(embedded_lease, "_ASK_TTL_SECONDS", 0.5)
    first, second, holder = (embedded_lease.LeasePeers(database, name) for name in ("local-a", "local-b", "local-c"))
    early, late = first.new_ask(), second.new_ask()
    second.ask(late)
    first.ask(early)

    assert holder.asked()
    assert first.is_next(early) and not second.is_next(late)
    first.withdraw(early)
    assert second.is_next(late) and not second.asked()
    time.sleep(0.6)
    assert not holder.asked()


def test_background_work_leaves_a_free_lease_to_the_process_that_asked(clean):
    """Defect: the holder's own maintenance takes the lease back before the asking process tries again."""
    clean.mkdir()
    # Without a store fence, so that a manager without a served store gets the grant.
    assert embedded_lease.embed_local(clean, create=True)
    manager = writer_lease.get_manager()
    peer = embedded_lease.LeasePeers(embedded_lease.database_path(clean), "local-peer")
    ask = peer.new_ask()
    peer.ask(ask)

    with pytest.raises(writer_lease.OpError) as given:
        manager.ensure_writer(cause="probe")
    assert given.value.code == "WRITER_LEASE_REQUIRED"
    peer.withdraw(ask)
    assert manager.ensure_writer(cause="probe").granted


def test_an_earlier_waiter_goes_before_a_new_foreground_request(clean, monkeypatch):
    clean.mkdir()
    assert embedded_lease.embed_local(clean, create=True)
    manager = writer_lease.get_manager()
    peer = embedded_lease.LeasePeers(embedded_lease.database_path(clean), "local-peer")
    ask = peer.new_ask()
    peer.ask(ask)
    # Withdraw only once the new request has joined the queue behind us.
    join = manager._peers.ask

    def joined(key):
        join(key)
        assert peer.asked()
        peer.withdraw(ask)

    monkeypatch.setattr(manager._peers, "ask", joined)
    with manager.peer_request():
        assert not manager._peers.asked()
        assert manager.ensure_writer().granted


def test_a_waiter_cannot_take_the_lease_between_writes_of_one_request(clean, monkeypatch):
    clean.mkdir()
    assert embedded_lease.embed_local(clean, create=True)
    manager = writer_lease.get_manager()
    peer = embedded_lease.LeasePeers(embedded_lease.database_path(clean), "local-peer")
    monkeypatch.setattr(writer_lease, "_PEER_TENURE_SECONDS", 0)
    with manager.peer_request():
        token = manager.ensure_writer().fencing_token
        peer.ask(peer.new_ask())
        assert not manager._yield_to_peer(token)
        assert manager._peer_draining
        assert manager.ensure_writer().fencing_token == token
    assert manager._yield_to_peer(token)
    assert not manager._peer_draining


def test_a_chat_that_closes_while_its_store_opens_hands_the_lease_back(clean, monkeypatch):
    """Defect: a stop while the store thread settled its first grant kept the lease until its TTL ended."""
    from evermatter.collection_store import admission

    _new_vault(clean)
    availability.require_servable(clean)
    settle, reached, go_on = admission._settle, threading.Event(), threading.Event()

    def slow(*arguments, **options):
        reached.set()
        go_on.wait(20)
        return settle(*arguments, **options)

    monkeypatch.setattr(admission, "_settle", slow)
    manager = writer_lease.get_manager()
    writer_lease.serve_own_store(clean)
    assert reached.wait(20) and manager.client.status().holder is not None
    release = threading.Timer(0.5, go_on.set)
    release.start()

    writer_lease.stop_server_lifecycle()

    release.join()
    assert manager.client.status().holder is None


def test_a_process_that_takes_the_store_over_again_owes_what_its_peer_left(clean, monkeypatch):
    """Defect: a chat killed after its save left its pages underived until some process started."""
    from evermatter.vault_store import derivation

    _new_vault(clean)
    availability.require_servable(clean)
    manager = writer_lease.get_manager()
    writer_lease.serve_own_store(clean)
    monkeypatch.setattr(writer_lease, "_PEER_TENURE_SECONDS", 0)
    with manager.peer_request():
        token = manager.ensure_writer().fencing_token
    peer = embedded_lease.LeasePeers(embedded_lease.database_path(clean), "local-peer")
    ask = peer.new_ask()
    peer.ask(ask)
    deadline = time.monotonic() + 20
    while manager.client.status().holder is not None:
        manager._yield_to_peer(token)
        assert time.monotonic() < deadline, "the lease never went to the peer"
        time.sleep(0.05)
    peer.withdraw(ask)
    owed = []
    monkeypatch.setattr(derivation, "owe", lambda root, at=None: owed.append(root))

    with manager.peer_request():
        assert manager.ensure_writer().fencing_token > token

    assert clean.resolve() in owed


def test_a_closing_chat_hands_its_lease_back_before_a_termination_signal_ends_it(clean, monkeypatch):
    """Defect: a chat app closes the input and soon sends SIGTERM, which ended the process during its hand-back.
    The next chat then waited for the lease to lapse."""
    _new_vault(clean)
    assert embedded_lease.embed_local(clean)
    runtime = server_runtime.LocalRuntimeActivation(clean)
    seen = []

    async def finish(*, server):
        seen.append(signal.getsignal(signal.SIGTERM))

    monkeypatch.setattr(runtime, "_finish_shutdown", finish)

    async def serve_and_close():
        async with runtime.lifespan()(None):
            seen.append(signal.getsignal(signal.SIGTERM))

    monkeypatch.setattr(runtime, "start", lambda: None)
    previous = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    try:
        asyncio.run(serve_and_close())
        assert seen == [signal.SIG_DFL, signal.SIG_IGN]
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
    finally:
        signal.signal(signal.SIGTERM, previous)


def test_a_command_that_exits_during_startup_cannot_acquire_a_late_lease(clean, monkeypatch):
    from evermatter.collection_store import runtime

    clean.mkdir()
    assert embedded_lease.embed_local(clean, create=True)
    manager = writer_lease.get_manager()
    # Pause the store thread just after it checked admission, before it took the lock to acquire.
    monkeypatch.setattr(runtime, "serve", lambda root, owner: None)
    writer_lease.serve_own_store(clean)
    acquire = manager._acquire_writer

    def after_exit(**kwargs):
        writer_lease.stop_server_lifecycle()
        return acquire(**kwargs)

    monkeypatch.setattr(manager, "_acquire_writer", after_exit)
    with pytest.raises(writer_lease.OpError) as refused:
        manager.ensure_writer()
    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert manager.client.status().holder is None
