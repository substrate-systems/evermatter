"""A store vault whose folder was renamed, copied or restored opens again (make-vault-store-canonical, design D15).

The first cases run the real command in an empty home, as a person would. The rest run in this process and hold what
the take-over of a state directory must never do.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path

import pytest
from test_local_store_lease import OPERATOR, Install, _new_vault, clean, install  # noqa: F401

from evermatter import embedded_lease, state_paths
from evermatter.cli_ops import OpError
from evermatter.collection_store import custody
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.governance.principal import library_scope
from evermatter.lease_coordinator import start_embedded
from evermatter.vault_store import availability, marker, mode, moved_folder, release

pytestmark = [pytest.mark.timeout(400),
              pytest.mark.skipif(sys.platform != "linux", reason="only a new vault on Linux brings its own coordinator")]

COLLECTION = "0b1c2d3e-4f50-4a61-8b72-9c83ad94be05"
MANIFEST = f"""---
type: collection
exomem_id: {COLLECTION}
title: Garden log
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [title]
  fields:
    title:
      type: string
      required: true
---
# Garden log
"""


# --- the real command ------------------------------------------------------------------------


def _done(ran) -> str:
    assert ran.returncode == 0, ran.stdout + ran.stderr
    return ran.stdout


def _start(install: Install) -> None:  # noqa: F811
    """A new vault with one saved page and one record."""
    _done(install.command("init", "--vault", str(install.vault)))
    install.save_by_command("copper kettle")
    _done(install.command("record_memory", "--action", "create", "--manifest-path", "Records/Garden/_collection.md",
                          "--manifest-text", MANIFEST, "--why", "start a log"))
    _add_record(install, "tomato bed")


def _add_record(install: Install, title: str) -> None:  # noqa: F811
    _done(install.command("record_memory", "--action", "append", "--collection", COLLECTION,
                          "--item", json.dumps({"title": title}), "--why", "a row"))


def _records(install: Install) -> str:  # noqa: F811
    return _done(install.command("record_memory", "--action", "query", "--collection", COLLECTION))


def _page(install: Install, name: str) -> str:  # noqa: F811
    found = _done(install.command("search_memory", f"Where is the {name}?"))
    assert name in found.split('"next_action"')[0], found[:900]
    return found


def _states(install: Install) -> list[str]:  # noqa: F811
    return sorted(path.parent.name for path in install.home.rglob("collections.sqlite"))


def test_a_renamed_vault_folder_opens_with_its_pages_and_records(install):  # noqa: F811
    """Defect: a renamed folder refused every command, and the way out asked for an operator token."""
    _start(install)
    assert _states(install) == [state_paths.vault_state_key(install.vault)]

    install.vault = install.vault.rename(install.root / "renamed")

    _page(install, "copper kettle")
    assert "tomato bed" in _records(install)
    install.save_by_command("green lamp")
    _add_record(install, "rose bed")
    assert _states(install) == [state_paths.vault_state_key(install.vault)], "the state did not follow the folder"


def test_a_copied_vault_folder_opens_after_the_one_command_that_the_refusal_names(install):  # noqa: F811
    """Defect: the only way out of a copied folder needed a coordinator's operator token."""
    _start(install)
    original = install.vault
    install.vault = Path(shutil.copytree(original, install.root / "copied"))

    refused = install.command("record_memory", "--action", "query", "--collection", COLLECTION)

    said = refused.stdout + refused.stderr
    assert refused.returncode != 0 and "VAULT_STORE_ELSEWHERE" in said, said
    assert "copy" in said and "Markdown files" in said and "give up" in said, said
    claim = said.split("--claim ")[1].split()[0]
    _done(install.command("store-mode", "release", "--vault", str(install.vault), "--apply", "--claim", claim,
                          "--why", "the copy goes on by itself"))
    assert "tomato bed" in _records(install)
    _add_record(install, "herb bed")
    install.save_by_command("green lamp")
    _page(install, "green lamp")

    install.vault = original
    _page(install, "copper kettle")
    assert "herb bed" not in _records(install)

    # A copy of the released copy has its Records in the replica only, with no claim to release.
    install.vault = Path(shutil.copytree(install.root / "copied", install.root / "again"))
    refused = install.command("record_memory", "--action", "query", "--collection", COLLECTION)
    assert refused.returncode != 0 and "store-mode release --dry-run" in refused.stderr, refused.stderr
    named = _done(install.command("store-mode", "release", "--vault", str(install.vault), "--dry-run"))
    claim = named.split("--claim ")[1].split("`")[0]
    _done(install.command("store-mode", "release", "--vault", str(install.vault), "--apply", "--claim", claim,
                          "--why", "the second copy goes on by itself"))
    assert "herb bed" in _records(install)


def test_a_vault_that_lost_its_lease_database_continues_after_one_command(install):  # noqa: F811
    """Defect: without its lease database a vault refused reads, `rollback` and `release`."""
    _start(install)
    database = install.state(embedded_lease.DATABASE_NAME)
    for path in database.parent.glob(f"{embedded_lease.DATABASE_NAME}*"):
        path.unlink()

    refused = install.command("search_memory", "Where is the copper kettle?")

    assert refused.returncode != 0 and "store-mode release --dry-run" in refused.stderr, refused.stderr
    named = _done(install.command("store-mode", "release", "--vault", str(install.vault), "--dry-run"))
    claim = named.split("--claim ")[1].split("`")[0]
    apply = ("store-mode", "release", "--vault", str(install.vault), "--apply", "--claim", claim,
             "--why", "the lease database is gone")
    # A process with the settings of a coordinator has the store open, and must not get a second one beside it.
    with closing(sqlite3.connect(install.state("collections.sqlite"))) as served:
        served.execute("SELECT 1 FROM store_meta").fetchone()
        beside = install.command(*apply)
    assert beside.returncode != 0 and "VAULT_STORE_RELEASE_IN_USE" in beside.stderr + beside.stdout, beside.stderr
    assert not database.exists()

    _done(install.command(*apply))
    _page(install, "copper kettle")
    install.save_by_command("green lamp")
    _add_record(install, "rose bed")


@pytest.mark.parametrize("tool", ["a plugin", "a folder marker", "a synced parent"])
def test_a_sync_tool_that_is_switched_on_later_stops_no_save(install, tool):  # noqa: F811
    """Defect: Obsidian Git, Syncthing or a move into a synced folder refused every save, and the rollback too."""
    _start(install)
    if tool == "a plugin":
        (install.vault / ".obsidian").mkdir()
        (install.vault / ".obsidian" / "community-plugins.json").write_text('["obsidian-git"]')
    elif tool == "a folder marker":
        (install.vault / ".stfolder").mkdir()
    else:
        synced = install.root / "synced"
        synced.mkdir()
        (synced / ".dropbox").write_text("")
        install.vault = install.vault.rename(synced / "vault")

    install.save_by_command("green lamp")
    _add_record(install, "rose bed")
    _page(install, "copper kettle")
    _done(install.command("store-mode", "rollback", "--vault", str(install.vault), "--apply", "--why", "a sync tool",
                          "--export-to", str(install.root / "export")))
    install.save_by_command("walnut chair")
    _add_record(install, "herb bed")
    shown = _records(install)
    assert "tomato bed" in shown and "rose bed" in shown and "herb bed" in shown
    refused = install.command("store-mode", "migrate", "--vault", str(install.vault), "--apply", "--why", "back again")
    assert refused.returncode == 1 and "COLLECTION_STORE_CUSTODY_UNVERIFIED" in refused.stderr, refused.stderr


@pytest.mark.parametrize("lacks", ["nothing", "mode.json"])
def test_a_synced_folder_opens_on_a_second_computer_by_the_step_that_is_named(install, lacks):  # noqa: F811
    """Defect: the release that the refusal names was itself refused, because of the sync tool, or because the folder
    had been deleted once and came back without `mode.json`."""
    _start(install)
    (install.vault / ".stfolder").mkdir()
    install.save_by_command("green lamp")
    (install.root / "second").mkdir()
    second = Install(install.root / "second")
    shutil.copytree(install.vault, second.vault, dirs_exist_ok=True)
    if lacks != "nothing":
        next(second.vault.rglob(lacks)).unlink()

    refused = second.command("search_memory", "Where is the green lamp?")
    said = refused.stdout + refused.stderr
    assert refused.returncode != 0 and "--claim " in said, said
    _done(second.command("store-mode", "release", "--vault", str(second.vault), "--apply", "--why", "use it here",
                         "--claim", said.split("--claim ")[1].split()[0].strip("`'\".,")))
    second.save_by_command("walnut chair")
    _page(second, "copper kettle")
    _add_record(second, "herb bed")
    shown = _records(second)
    assert "tomato bed" in shown and "herb bed" in shown


def test_a_computer_whose_vault_was_taken_over_cannot_take_it_back_by_going_on(install):  # noqa: F811
    """Defect: the step that the refusal names put the first computer's claim back, and both computers saved."""
    _start(install)
    (install.root / "second").mkdir()
    second = Install(install.root / "second")
    shutil.copytree(install.vault, second.vault, dirs_exist_ok=True)
    refused = second.command("search_memory", "Where is the copper kettle?")
    claim = (refused.stdout + refused.stderr).split("--claim ")[1].split()[0].strip("`'\".,")
    _done(second.command("store-mode", "release", "--vault", str(second.vault), "--apply", "--why", "use it here",
                         "--claim", claim))
    second.save_by_command("walnut chair")
    _add_record(second, "herb bed")
    shutil.copytree(second.vault, install.vault, dirs_exist_ok=True)
    install.command("store-mode", "rollback", "--vault", str(install.vault), "--apply", "--export-held",
                    "--export-to", str(install.root / "export"), "--why", "the other one took it")
    told = []

    async def exercise() -> None:
        async with install.chat("owner") as chat:
            step = {"operation": "maintenance.adopt_local", "arguments": {}}
            for _ in range(60):
                told.append(await chat._call("inspect_memory", step))
                if "MUTATION_WARMING" not in told[-1]:
                    return
                await asyncio.sleep(0.5)

    asyncio.run(exercise())
    assert "VAULT_STORE_CLAIM_DISPLACED" in told[-1] and "nother store took this vault over" in told[-1], told[-1]
    shutil.copytree(install.vault, second.vault, dirs_exist_ok=True)
    second.save_by_command("green lamp")
    _add_record(second, "rose bed")
    shown = _records(second)
    assert "herb bed" in shown and "rose bed" in shown


def test_a_replica_with_a_later_record_is_kept_when_an_older_store_is_restored(install):  # noqa: F811
    """Defect: the older store wrote over it, and the later record left the answers without a word."""
    _start(install)
    state = next(install.home.rglob("collections.sqlite")).parent
    yesterday = Path(shutil.copytree(state, install.root / "yesterday"))
    _add_record(install, "herb bed")
    replica = next(install.vault.rglob("collections.sqlite"))
    shutil.rmtree(state)
    shutil.copytree(yesterday, state)

    refused = install.command("record_memory", "--action", "append", "--collection", COLLECTION,
                              "--item", json.dumps({"title": "rose bed"}), "--why", "a row")

    said = refused.stdout + refused.stderr
    assert refused.returncode != 0 and "COLLECTION_STORE_DIVERGED" in said and "maintenance.adopt_local" in said
    kept = [path for path in replica.parent.rglob("*") if path.is_file() and b"herb bed" in path.read_bytes()]
    assert kept


def test_a_chat_goes_on_when_a_person_deletes_the_generated_folder(install):  # noqa: F811
    """Defect: every later save of an open chat was refused, because it held the folder that was gone."""
    _start(install)
    replica = next(install.vault.rglob("collections.sqlite"))

    async def exercise() -> None:
        async with install.chat("owner") as chat:
            await chat.save("walnut chair")
            shutil.rmtree(replica.parent)
            await chat.save("green lamp")

    asyncio.run(exercise())
    _add_record(install, "rose bed")
    assert replica.is_file() and "tomato bed" in _records(install)


def test_init_in_a_synced_folder_makes_a_vault_on_files_and_no_store(install):  # noqa: F811
    """Defect: it made the store for the collections and then refused the pages, so Records worked on one computer."""
    (install.vault / ".stfolder").mkdir(parents=True)
    told = _done(install.command("init", "--vault", str(install.vault)))

    assert "outside every synced folder" in told and "store-mode migrate" not in told
    assert not list(install.home.rglob(embedded_lease.DATABASE_NAME)), "a vault on files needs no lease database"
    assert not _states(install) and not list(install.vault.rglob("collections.sqlite"))
    on_files = MANIFEST.replace("strategy: sqlite", "strategy: markdown-items")
    install.save_by_command("copper kettle")
    _done(install.command("record_memory", "--action", "create", "--manifest-path", "Records/Garden/_collection.md",
                          "--manifest-text", on_files, "--why", "start a log"))
    _add_record(install, "tomato bed")
    assert "tomato bed" in _records(install)
    assert any("tomato bed" in path.read_text() for path in install.vault.rglob("*.md"))


def test_a_second_vault_is_made_while_the_settings_name_one_with_another_layout(install):  # noqa: F811
    """Defect: the move looked for the new vault's pages in the folder that only the older vault has."""
    _done(install.command("init", "--vault", str(install.vault), "--layout", "nested"))
    install.save_by_command("copper kettle")
    another = install.root / "another"

    told = _done(install.command("init", "--vault", str(another)))

    assert "file mode" not in told, told
    assert json.loads(_done(install.command("store-mode", "status", "--vault", str(another))))["mode"] == "store"
    _page(install, "copper kettle")
    install.vault = another
    install.save_by_command("green lamp")
    _page(install, "green lamp")


def test_a_vault_that_stays_on_files_works_under_a_configured_coordinator(install):  # noqa: F811
    """Defect: `init` left a lease database beside a vault on files, and the owner's own coordinator was then refused."""
    (install.vault / ".stfolder").mkdir(parents=True)
    _done(install.command("init", "--vault", str(install.vault)))
    other = start_embedded(install.root / "other.sqlite", bearer_token="writer", operator_token=None)
    configured = {"URL": other.url, "TOPOLOGY": "single-host", "VAULT_ID": "shared", "REPLICA_ID": "this-computer",
                  "TOKEN": "writer"}
    environment = install.environment
    install.environment = lambda role: environment(role) | {
        f"EVERMATTER_WRITER_LEASE_{name}": value for name, value in configured.items()}
    try:
        install.save_by_command("copper kettle")
        _page(install, "copper kettle")
    finally:
        other.close()


@pytest.mark.parametrize(("table", "verified"), [
    ("/dev/sda / ext4 rw 0 0\nhost:/home {home} nfs4 rw 0 0\n", False),
    ("/dev/sda / ext4 rw 0 0\nhost:/other /srv/other nfs4 rw 0 0\n", True),
    ("host:/all / nfs4 rw 0 0\n/dev/sdb {home} ext4 rw 0 0\n", True),
], ids=["home on the network", "another folder on the network", "home on a local drive"])
def test_a_store_never_starts_on_a_network_drive(tmp_path, monkeypatch, table, verified):
    """Prevents: two computers that share a home and open one SQLite store."""
    path = tmp_path / "home"
    mounts = tmp_path / "mounts"
    mounts.write_text(table.format(home=path))
    monkeypatch.setattr(custody, "open", lambda _path, **kwargs: mounts.open(**kwargs), raising=False)
    assert (custody._network_mount(path / "state" / "evermatter") is None) is verified


def test_a_replica_from_before_the_first_record_is_written_again(install):  # noqa: F811
    """Defect: a new store's first replica has no commit to compare, so it counted as another store's."""
    _done(install.command("init", "--vault", str(install.vault)))
    replica = next(install.vault.rglob("collections.sqlite"))
    empty = replica.read_bytes()
    _done(install.command("record_memory", "--action", "create", "--manifest-path", "Records/Garden/_collection.md",
                          "--manifest-text", MANIFEST, "--why", "start a log"))
    _add_record(install, "tomato bed")
    assert replica.read_bytes() != empty
    replica.write_bytes(empty)

    install.save_by_command("green lamp")
    _add_record(install, "herb bed")
    shown = _records(install)
    assert "tomato bed" in shown and "herb bed" in shown


def _go_on(install: Install, page: str) -> None:  # noqa: F811
    """Choose this computer's records in a chat, then save a page there."""
    async def exercise() -> None:
        async with install.chat("owner") as chat:
            step = {"operation": "maintenance.adopt_local"}
            told = await chat._call("inspect_memory", step | {"arguments": {}})
            arguments = {"plan_id": json.loads(told)["plan_id"], "why": "these records go on", "apply": True}
            for _ in range(20):
                told = await chat._call("manage_memory", step | {"arguments": arguments})
                if "MUTATION_WARMING" not in told:
                    break
                await asyncio.sleep(1)
            assert json.loads(told).get("status") == "adopted", told[:900]
            await chat.save(page)

    asyncio.run(exercise())


def test_a_rollback_here_does_not_count_as_another_computer(install):  # noqa: F811
    """Defect: an older state directory from before a rollback had no way on, and the refusal named another computer."""
    _start(install)
    state = install.home / "state"
    shutil.copytree(state, install.root / "before")
    _done(install.command("store-mode", "rollback", "--vault", str(install.vault), "--apply", "--export-to",
                          str(install.root / "export"), "--why", "back to files"))
    install.save_by_command("green lamp")
    shutil.rmtree(state)
    (install.root / "before").rename(state)
    refused = install.command("store-mode", "rollback", "--vault", str(install.vault), "--apply", "--export-held",
                              "--export-to", str(install.root / "again"), "--why", "back to files")
    assert refused.returncode != 0 and "maintenance.adopt_local" in refused.stdout + refused.stderr

    _go_on(install, "walnut chair")

    _add_record(install, "rose bed")
    assert "rose bed" in _records(install)


@pytest.mark.parametrize("lost", ["the folder", "the file", "an older file", "a damaged file"])
def test_a_lost_replica_is_written_again(install, lost):  # noqa: F811
    """Defect: a deleted or restored `_Collections` stopped every save for good, and no step that was named helped."""
    _start(install)
    replica = next(install.vault.rglob("collections.sqlite"))
    older = replica.read_bytes()
    _add_record(install, "herb bed")
    if lost == "the folder":
        shutil.rmtree(replica.parent)
    else:
        replica.unlink()
        if lost == "an older file":
            replica.write_bytes(older)
        if lost == "a damaged file":
            replica.write_bytes(b"not a database")

    install.save_by_command("green lamp")
    _add_record(install, "rose bed")

    assert replica.is_file() and replica.read_bytes() != older
    shown = _records(install)
    assert "herb bed" in shown and "rose bed" in shown
    _page(install, "copper kettle")


def test_the_owner_continues_past_a_foreign_replica_in_an_open_chat(install):  # noqa: F811
    """Defect: the step that the refusal names answered that the store was busy for as long as the service ran."""
    _start(install)
    with closing(sqlite3.connect(next(install.vault.rglob("collections.sqlite")))) as foreign, foreign:
        foreign.execute("UPDATE store_meta SET value = ? WHERE key = 'store_id'", (str(uuid.uuid4()),))

    _go_on(install, "walnut chair")


def test_an_older_copy_never_replaces_newer_pages(install):  # noqa: F811
    """Defect: with the last folder gone, a copy from an earlier day took the store over, and its files won."""
    _start(install)
    last = install.vault
    page = next(path for path in last.rglob("*.md") if "copper-kettle" in path.name)
    older = Path(shutil.copytree(last, install.root / "older"))
    page.write_text(page.read_text() + "\nIt is indigo now.\n")
    install.save_by_command("green lamp")
    trash = last.rename(install.root / "trash")
    install.vault = older
    before = {path: path.read_bytes() for path in older.rglob("*") if path.is_file()}

    refused = install.command("search_memory", "Where is the green lamp?")

    said = refused.stdout + refused.stderr
    assert refused.returncode != 0 and "older copy" in said and str(last) in said, said
    assert {path: path.read_bytes() for path in older.rglob("*") if path.is_file()} == before

    trash.rename(last)
    install.vault = last
    _page(install, "green lamp")
    assert "indigo" in _done(install.command("read_memory", str(page.relative_to(last))))
    assert "tomato bed" in _records(install)


@pytest.mark.parametrize("lacks", ["the first page", "a record"])
def test_a_copy_that_lacks_one_save_is_refused(install, lacks):  # noqa: F811
    """Defect: a copy made before the first save, or older by a record only, took the store over."""
    if lacks == "a record":
        _start(install)
    else:
        _done(install.command("init", "--vault", str(install.vault)))
    older = Path(shutil.copytree(install.vault, install.root / "older"))
    if lacks == "a record":
        _add_record(install, "rose bed")
    else:
        install.save_by_command("copper kettle")
    shutil.rmtree(install.vault)
    install.vault = older

    refused = install.command("search_memory", "Where is the copper kettle?")

    assert refused.returncode != 0 and "older copy" in refused.stderr, refused.stderr


def test_an_older_copy_goes_on_by_itself_after_the_command_that_the_refusal_names(install):  # noqa: F811
    """Defect: a refusal that names a command which then refuses too."""
    _start(install)
    older = Path(shutil.copytree(install.vault, install.root / "older"))
    install.save_by_command("green lamp")
    shutil.rmtree(install.vault)
    install.vault = older
    refused = install.command("search_memory", "Where is the copper kettle?")
    assert refused.returncode != 0 and "older copy" in refused.stderr, refused.stderr

    _done(install.command(*shlex.split(refused.stderr.split("`")[1])[1:]))

    _page(install, "copper kettle")
    install.save_by_command("red chair")


# --- what the take-over never does -----------------------------------------------------------


@pytest.fixture
def renamed(clean):  # noqa: F811
    """A store vault whose folder has a new name: the folder, and its state directory under the old name."""
    _new_vault(clean)
    return clean.rename(clean.with_name("renamed")), state_paths.vault_state_dir(clean)


def _refused(vault: Path) -> str:
    with pytest.raises(CollectionStoreError) as caught:
        availability.require_servable(vault)
    assert caught.value.code == availability.STORE_ELSEWHERE
    return caught.value.reason


def test_a_renamed_folder_with_a_page_that_a_person_edited_opens(renamed):
    """Prevents: a check for older copies that also refuses a person's own edit after the rename."""
    vault, state = renamed
    page = next(path for path in vault.rglob("*.md") if path.name == "index.md")
    page.write_text(page.read_text() + "\nA line by hand.\n")
    page.with_name("by-hand.md").write_text("# A new page by hand\n")

    availability.require_servable(vault)

    assert mode.state(vault) == mode.STORE_MODE and not state.exists()


def test_a_renamed_folder_whose_log_page_waits_for_the_person_opens(renamed):
    """Prevents: a check for older copies that refuses a log page which the store holds as the person's edit."""
    vault, state = renamed
    log_page = next(vault.rglob("log.md"))
    log_page.write_text(log_page.read_text() + "\nA line by hand.\n")
    content = log_page.read_bytes()
    with closing(sqlite3.connect(state / "collections.sqlite")) as store, store:
        store.execute("INSERT INTO store_held(path, kind, sha256, body, detected_at) VALUES (?, 'edit', ?, ?, ?)",
                      (log_page.relative_to(vault).as_posix(), hashlib.sha256(content).hexdigest(), content, "2026-01-01"))

    availability.require_servable(vault)

    assert mode.state(vault) == mode.STORE_MODE and not state.exists()


def test_a_copy_whose_replica_is_a_hard_link_is_refused(renamed):
    """Defect: a copy that shares its files with the folder it came from ended the start in a plain error."""
    vault, _state = renamed
    os.link(next(vault.rglob("collections.sqlite")), vault.with_name("shared.sqlite"))

    assert "older copy" in _refused(vault)


def test_a_folder_that_still_holds_the_vault_keeps_its_state(renamed):
    """Prevents: a copy that takes the state away from the vault it was copied from."""
    vault, state = renamed
    shutil.copytree(vault, vault.with_name("vault"))

    assert "copy" in _refused(vault)

    assert mode.state(vault.with_name("vault")) == mode.STORE_MODE
    assert (state / embedded_lease.DATABASE_NAME).is_file()


@pytest.mark.parametrize("left", ["a schema without its replica", "a replica that no reader opens"])
def test_an_old_folder_that_may_still_hold_the_vault_keeps_its_state(renamed, left):
    """Prevents: a take-over while a folder sync has written only a part of the old folder."""
    vault, state = renamed
    old = Path(shutil.copytree(vault, vault.with_name("vault")))
    replica = next(old.rglob("collections.sqlite"))
    if left == "a schema without its replica":
        replica.unlink()
    else:
        replica.write_bytes(b"not a database")

    _refused(vault)

    assert (state / embedded_lease.DATABASE_NAME).is_file()


def test_a_vault_that_is_open_under_its_old_name_is_not_moved(renamed):
    """Prevents: a state directory that moves away under the process that writes in it."""
    vault, state = renamed
    with closing(sqlite3.connect(state / embedded_lease.DATABASE_NAME)) as leases, leases:
        leases.execute("UPDATE leases SET holder = 'another-window', expires_at = ?", (time.time() + 60,))

    assert "Close it" in _refused(vault)

    assert state.is_dir()
    with closing(sqlite3.connect(state / embedded_lease.DATABASE_NAME)) as leases, leases:
        leases.execute("UPDATE leases SET holder = NULL, expires_at = NULL")
    availability.require_servable(vault)
    assert mode.state(vault) == mode.STORE_MODE and not state.exists()


def test_two_state_directories_with_one_claim_are_left_alone(renamed):
    """Prevents: a guess between a state directory and a backup of it."""
    vault, state = renamed
    shutil.copytree(state, state.with_name("vault-backup"))

    _refused(vault)

    assert state.is_dir() and state.with_name("vault-backup").is_dir()


@pytest.mark.parametrize("damaged", [True, False])
def test_a_store_that_is_not_whole_is_not_moved(renamed, damaged):
    """Prevents: a move that hides damage under a new name, or takes a store that its lease database does not guard."""
    vault, state = renamed
    if damaged:
        with (state / "collections.sqlite").open("r+b") as store:
            store.seek(-8192, 2)
            store.write(b"\xff" * 8192)
    else:
        with closing(sqlite3.connect(state / embedded_lease.DATABASE_NAME)) as leases, leases:
            leases.execute("UPDATE lease_collection_store_fences SET store_id = 'another-store'")

    _refused(vault)

    assert state.is_dir()


def test_a_kill_between_the_two_steps_of_the_move_is_finished_by_the_next_start(renamed, monkeypatch):
    """Prevents: a state directory that names neither path, which every later start would refuse."""
    vault, state = renamed

    class Killed(BaseException):
        pass

    def killed(source, target):
        raise Killed

    with monkeypatch.context() as patched:
        patched.setattr(moved_folder.os, "rename", killed)
        with pytest.raises(Killed):
            availability.require_servable(vault)
    assert state.is_dir()

    availability.require_servable(vault)

    assert mode.state(vault) == mode.STORE_MODE and not state.exists()


def test_an_install_with_lease_settings_takes_nothing_over_and_keeps_its_refusal(renamed, monkeypatch):
    """Holds: a configured coordinator's answers, whose remedy names the operator token."""
    vault, state = renamed
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", "http://127.0.0.1:1")

    assert OPERATOR in _refused(vault)

    assert state.is_dir()


def test_release_makes_no_coordinator_beside_a_store_that_another_one_guards(renamed, monkeypatch):
    """Prevents: a terminal without the service's lease settings that gives the vault a second authority."""
    vault, state = renamed
    availability.require_servable(vault)
    embedded_lease.reset_local_for_tests()
    database = embedded_lease.database_path(vault)
    database.unlink()
    claim = marker.view(vault).here.claim

    with library_scope(), pytest.raises(OpError) as caught:
        release.apply_route(vault, claim="another-claim", why="a wrong id")

    assert caught.value.code == "VAULT_STORE_RELEASE_PAGES_HERE" and not database.exists()
    with library_scope():
        assert release.dry_run(vault)["diagnostics"]["claim"] == claim
    assert not database.exists(), "a preview made a coordinator"
