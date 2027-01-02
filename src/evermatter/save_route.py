"""Send a save to the save core where its command's leaf would run, and serve it here when the core does not take it.

Each command has a switch of its own, and only ``on`` sends its saves. The environment's
`EVERMATTER_SAVE_CORE_<COMMAND>` is its start value, and an entry in this machine's config file counts before it. Each
save reads that file, so ``evermatter save-core off`` holds from the next save on, and also over a restart. The core is
the read engine's process, so it needs that switch as well. Only a command in `_OPEN` has a switch that turns, and no
release turns it itself. The other ported commands stay off, whatever a setting says. Of a command that is on, the core gets
only the operations that the daily audit judges by their requests; Python goes on making the others. A check right after each
commit turns the switch off for the command of a wrong save, and Python makes every save while these checks are behind
(`save_check`).

The commands of `save_settings` have the same switch. They save nothing in the store: their own writers ask the core for each
change of a settings file, so none of what follows here is about them.

A save stays one call of `writer_lease.LeaseManager.invoke`: its claim, its receipt and its reply are made there for
both writers, so the caller cannot tell which of them saved.

Until the core committed, this process can take the save over in the same call. Afterwards nobody can, and when the
core's reply is lost, the store says whether it committed (`save_settle`).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import Context
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic.fields import FieldInfo

from . import (
    __version__,
    metrics,
    mode,
    public_surface,
    public_tools,
    read_engine_client,
    save_audit,
    save_check,
    save_door,
    save_place,
    save_protocol,
    save_rebuild,
    save_settings,
    save_settle,
    save_state_accept,
    save_state_move,
)
from .cli_ops import OpError
from .collection_store import connection

if TYPE_CHECKING:
    from .governance.artifact_census import VaultListing
    from .save_watch import Watch
    from .writer_lease import LeaseManager

logger = logging.getLogger(__name__)

SETTING_PREFIX = "EVERMATTER_SAVE_CORE_"
#: The config file's switches: ``on`` or ``off`` by public command.
CONFIG_KEY = "save_core"
#: What the core can save in the store, and the parts of the state that it plans each one from: a public command, or `_OPERATIONS`'
#: name for some operations of the write door. `Kept` keeps the parts of a page. Those of a row, ``record`` and
#: ``plans``, are read for each save, for what its caller may see, and so is ``export``, for what its caller selects.
_PORTED: dict[str, tuple[str, ...]] = {  # nosemgrep: ep-word-set -- the commands that the core ports
    "add_observation": ("inputs", "note"),
    "create_note": ("inputs", "note", "new_page"),
    "edit_note": ("inputs", "note", "new_page"),
    "supersede_note": ("inputs", "note", "new_page"),
    "save_episode": ("inputs", "source"),
    "save_source": ("inputs", "source"),
    "save_evidence": ("inputs", "note", "source", "evidence"),
    "add_record": ("record",),
    "edit_record": ("record",),
    "add_plan_item": ("record", "plans"),
    "edit_plan_item": ("record", "plans"),
    "change_records": ("record",),
    "manage_memory_file": ("inputs", "note", "classify", "move"),
    "connect_memory": ("inputs", "note", "new_page", "hub"),
    "schema_memory": ("inputs", "schema", "binding"),
    "manage_packs": ("export",),
}
#: The operations of the write door that the core saves, and the command that each counts for. The rest of them stay here.
_OPERATIONS: dict[str, str] = {  # nosemgrep: ep-word-set -- the operations that the core ports
    "records.retract": "change_records",
    "files.append": "manage_memory_file",
    "files.move": "manage_memory_file",
    "connections.create_entity": "connect_memory",
    save_state_accept.OPERATION: "connect_memory",
    "files.classify": "manage_memory_file",
    "files.delete": "manage_memory_file",
    "files.recover": "manage_memory_file",
    "schema.save": "schema_memory",
    "schema.restore": "schema_memory",
    "schema.bind_project": "schema_memory",
    "schema.unbind_project": "schema_memory",
    "pack.export": "manage_packs",
}
#: The ported commands whose saves may go to the core, each by its own switch, which is off until someone turns it. Every
#: other one stays off by name until a release adds its line here.
_OPEN: tuple[str, ...] = (  # nosemgrep: ep-word-set -- the commands that this release may switch on
    "add_observation",
    "create_note",
    "edit_note",
    "supersede_note",
    "save_episode",
    "add_record",
    "edit_record",
    "add_plan_item",
    "edit_plan_item",
    "save_source",
    "save_evidence",
    "manage_memory_file",
    "connect_memory",
    "manage_packs",
    "schema_memory",
)
#: The operations that the core may make of a command that has more than one, by the names of `_operation`. They are all that
#: it ports. Before a command is switched on, a release names here those that a compared save proved, and every other one
#: stays here with the reason `operation_unproven` (design D18). An operation without a rule in the daily audit (`not_ready`)
#: stays here with the same reason, whether it stands in this list or not, and a save with an argument without a rule with the
#: reason `argument_unproven`.
_ACCEPTED: dict[str, tuple[str, ...]] = {  # nosemgrep: ep-word-dict -- the operations that this release sends to the core
    "edit_note": (
        "replace_text", "replace_section append", "replace_section prepend", "replace_section replace", "replace_body",
        "set_tags", "set_fields", "fill_row", "edit_observation", "edit_observation links", "remove_observation",
        "supersede_observation", "assess_observation", "link_observation", "revert",
    ),
    "add_record": ("row", "new_collection"),
    "edit_plan_item": ("changes", "status"),
    "save_source": ("text", "files"),
    "save_evidence": ("text", "files"),
    "manage_memory_file": ("files.delete", "files.recover", "files.move", "files.classify"),
}
#: The public commands that a grouped command carries.
_CARRIED: dict[str, tuple[str, ...]] = {  # nosemgrep: ep-word-set -- the commands that the core ports
    "observe_memory": ("add_observation", "edit_note"),
    "remember": ("create_note",),
    "edit_memory": ("edit_note",),
    "replace_memory": ("supersede_note",),
    "episode_memory": ("save_episode",),
    "capture_source": ("save_source",),
    "preserve_evidence": ("save_evidence",),
    "preserve_artifacts": ("save_evidence",),
    "record_memory": ("add_record", "edit_record", "change_records"),
    "plan_memory": ("add_plan_item", "edit_plan_item"),
    "manage_memory_file": ("manage_memory_file",),
    "schema_memory": ("schema_memory",),
    "connect_memory": ("connect_memory",),
    "manage_packs": ("manage_packs",),
}
#: What the core may spend on a save. The client waits one second longer, and settling a silent core needs the rest of
#: the five seconds within which this process has to save again.
BUDGET_MS = 1500
#: How often a save is asked again with the places of the pages that it lacked. The core names those of the note and its
#: links first and then those that the commit reaches, so a save after a start takes three.
_ASKS_AGAIN = 4
#: How often a save looks at the files again outside the turn, because another save committed first. After that it takes
#: its turn and looks inside it, so that a busy vault does not send it round for ever.
_LOOKS_AGAIN = 2
#: How long after the last save the state is read again: what follows a commit has followed it by then.
_FOLLOWED_SECONDS = 0.5
#: How many time-outs in a row it takes until no save waits for the core, and how often it is then asked whether it answers.
_SILENCES = 2
_REST_SECONDS = 5.0
#: The saves by writer and by operation (`save_audit.operation_of`), with the reason where this process served one, how long the core held the store's turn, and how much
#: later this process began a save because it had put it to the core first.
#: `/metrics.json` serves them, so a label holds only names that the code gives.
SAVES_METRIC = "evermatter_save_core_saves_total"
READ_BACK_METRIC = "evermatter_save_core_read_back_total"
TURN_METRIC = "evermatter_save_core_turn_ms"
HANDED_BACK_METRIC = "evermatter_save_core_handed_back_ms"


def _pointer_writes(root: Path) -> Path | None:
    """The folder of the records that take a pointer write back, or None where this user has no private one. The core then
    makes no such write, and every other save goes on."""
    from . import pointer_write, private_state

    try:
        return private_state.store(root, pointer_write.STORE)
    except OSError:
        return None


def _make_lasting(journal: Path) -> None:
    """Make the folder of the core's journals so that it outlives a loss of power, which only its first grant pays for."""
    from . import private_state

    try:
        journal.mkdir(mode=0o700)
    except FileExistsError:
        return
    try:
        private_state.sync_directory(journal.parent)
    except OSError:
        journal.rmdir()  # the next grant would take the folder for a lasting one
        raise


class Filed(NamedTuple):
    """The files of one save, held for whoever makes it: the core, or this process after the core gave the save back."""

    state: dict[str, Any] | None
    """What the core reads as ``state.file``. None where only this process can keep the files."""
    follow: Callable[[dict[str, Any]], None]
    """Does for a terminal of the core what this process does after it kept such files itself."""
    parts: Callable[[AskPart], AbstractContextManager[None]] | None = None
    """For several files, which this process's own leaf keeps one by one. Inside the body the leaf puts each to the core."""


#: Gets one file's terminal by index, or gives it to Python with a refusal reason.
AskPart = Callable[[int, Mapping[str, Any], dict[str, Any] | None, str], dict[str, Any] | None]


def _source_files(manager: LeaseManager, root: Path, wire: Mapping[str, Any], **options: Any) -> AbstractContextManager[Filed]:
    from . import save_state_files

    return save_state_files.hold(manager, root, wire, **options)


def _evidence_files(manager: LeaseManager, root: Path, wire: Mapping[str, Any], **options: Any) -> AbstractContextManager[Filed]:
    from . import save_state_files

    return save_state_files.hold_evidence(manager, root, wire, **options)


_FILED: dict[str, Callable[..., AbstractContextManager[Filed]]] = {
    "save_source": _source_files,
    "save_evidence": _evidence_files,
}
"""Who holds the files of a save, by its public command. It stands around both writers, so that no file is claimed twice."""


class _Passed(Exception):
    """This process serves the save, for the named reason."""


_LOCK = threading.Lock()
_ROUTES: dict[Path, Route] = {}


def _setting(command: str) -> dict[str, str]:
    """Check the serving process too. Its audit setting can differ from the one that wrote the config."""
    if command not in (*_OPEN, *save_settings.COMMANDS):
        return {"state": "off", "reason": "not_open"}
    config = mode.read_config_if_valid()
    switches = None if config is None else config.get(CONFIG_KEY, {})
    if not isinstance(switches, Mapping):  # what cannot be read may say ``off``
        return {"state": "off"}
    value = switches.get(command, os.environ.get(f"{SETTING_PREFIX}{command.upper()}", ""))
    if str(value).strip().lower() != "on":
        return {"state": "off"}
    if not connection.wal_reset_fixed():
        return {"state": "refused", "reason": "sqlite_version"}
    if not save_audit.enabled():
        return {"state": "refused", "reason": "audit_off"}
    return {"state": "on"}


def state(command: str) -> str:
    """A command requested on stays with Python if the audit or SQLite cannot support it."""
    return _setting(command)["state"]


def is_on(command: str) -> bool:
    """Whether the saves of this public command go to the core."""
    return state(command) == "on"


def commands() -> list[str]:
    """The public commands that the core can save."""
    return [*_PORTED]


def not_ready() -> dict[str, list[str]]:
    """By command, its operations and the arguments of the others that the daily audit has no rule for; a command without
    operations names itself.

    A clean audit says nothing about them, so the core never gets a save with one.
    """
    lacking = {command: [*dict.fromkeys((*_unjudged_operations(command), *_unjudged_arguments(command)))] for command in _PORTED}
    return {command: found for command, found in lacking.items() if found}


def _operations(command: str) -> tuple[str, ...]:
    """The operations that the core may make of a command, by the names of `_operation`. One that has no several names itself."""
    if command in _ACCEPTED:
        return _ACCEPTED[command]
    return tuple(name for name, public in _OPERATIONS.items() if public == command) or (command,)


def _unjudged_operations(command: str) -> list[str]:
    """The operations of a command that the daily audit has no rule for. An argument can have the name of one."""
    judged = save_audit.JUDGED.get(command)
    return [name for name in _operations(command) if name not in save_audit.JUDGED
            and (judged is None or judged.operations and name not in judged.operations)]


def _unjudged_arguments(command: str) -> Iterator[str]:
    """The arguments of a command that the daily audit has no rule for. An operation of the write door has its own ones, so
    each stands behind the name of the operation."""
    is_of_the_door = command in _OPERATIONS.values()
    for name in _operations(command) if is_of_the_door else (command,):
        if (rule := save_audit.JUDGED.get(name)) is not None:
            yield from (_argument(name, each) for each in rule.without_a_rule(arguments(name)))


def _argument(name: str, argument: str) -> str:
    """How `not_ready` names an argument of a command, or of an operation of the write door."""
    return f"{name}.{argument}" if name in _OPERATIONS else argument


def arguments(command: str) -> Mapping[str, Any]:
    """The arguments that the registry declares for the saves of a command, without those that only its operations
    without a rule take, or for an operation of the write door, which declares only the names."""
    if command in _OPERATIONS:
        is_accept = command == save_state_accept.OPERATION
        names = save_state_accept.FIELDS if is_accept else public_surface.public_surface().operation_fields(command)
        return dict.fromkeys(names, FieldInfo(annotation=object))
    declared = public_tools.TOOLS[command].model.model_fields
    if command != "edit_note":
        return declared
    taken = public_tools.edit_arguments(each.partition(" ")[0] for each in save_audit.JUDGED[command].operations)
    return {name: field for name, field in declared.items() if name in taken}


def switch(chosen: Iterable[str], value: str) -> Path:
    """Send the saves of these commands to the core (``on``) or keep them here (``off``), from the next save on.

    Every service that reads this machine's config file follows it, without a restart.
    """
    if value == "on":
        connection.check_second_writer_sqlite()
        if not save_audit.enabled():
            raise connection.CollectionStoreUnavailable(
                "audit_off", f"Enable the daily audit with {save_audit.SETTING}=on in the local service and this shell first.",
            )
    with mode.changed_config() as config:
        save_rebuild.change_switch(config, chosen, value, key=CONFIG_KEY)
    return mode.config_path()


def main(argv: list[str]) -> int:
    """`evermatter save-core on|off [COMMAND ...]`, `evermatter save-core request|seen SAVE ...` and `evermatter save-core saves PAGE`:
    0 when it is as asked, 1 when nothing was changed or found, or the text that was kept for a closed finding stays.

    A command that is on may leave some of its saves with the service. That is how it is meant, so the switch names them and
    ends with 0."""
    if argv and argv[0] in ("request", "seen"):
        return _finding(*argv)
    if argv and argv[0] == "saves":
        return _saves_of(*argv[1:])
    from . import save_findings

    parser = argparse.ArgumentParser(
        prog="evermatter save-core",
        description="Send the saves of a command to the save core, or keep them in the service. A running service "
        "follows from its next save on, without a restart. `evermatter status` shows who made the saves, and names each save that "
        "its check found wrong: `evermatter save-core request SAVE` prints what that save was asked for and the earlier text of its "
        "pages, and `evermatter save-core seen SAVE` closes what stands against it now. " + save_findings.AFTER_CLOSING + " "
        "It also lets a save go whose checks never end and so keep the save core from saving. In a vault without an access rule, "
        "and without a page that was deleted under one and is not restored, an assistant shows the same with the reference of the "
        "save. It also prepares the closing where the service has a public address (EVERMATTER_BASE_URL), and the owner then "
        "confirms that at a link. `evermatter save-core saves PAGE` names "
        "the saves of the last days that replaced a page, with the path that the page has in the vault, also an index page.")
    parser.add_argument("value", choices=("on", "off"))
    known = [*commands(), *save_settings.COMMANDS]
    parser.add_argument("command", nargs="*", help=f"{', '.join(known)}; without one, `off` means every command")
    args = parser.parse_args(argv)
    if unknown := sorted({*args.command} - {*known}):
        parser.error(f"the save core has no command {', '.join(unknown)}")
    if args.value == "on" and not args.command:
        parser.error("name the commands to switch on")
    if args.value == "on" and (closed := sorted({*args.command} - {*_OPEN, *save_settings.COMMANDS})):
        parser.error(f"this release keeps {', '.join(closed)} in the service; it can switch on "
                     f"{', '.join((*_OPEN, *save_settings.COMMANDS))}")
    chosen = args.command or known
    try:
        path = switch(chosen, args.value)
    except (mode.UnreadableConfig, connection.CollectionStoreUnavailable, OSError) as error:
        print(f"save-core: nothing was changed: {getattr(error, 'remediation', error)}", file=sys.stderr)
        return 1
    holds = mode.read_config().get(CONFIG_KEY, {})
    if other := [command for command in chosen if holds.get(command) != args.value]:
        print(f"save-core: {path} does not say {args.value} for {', '.join(other)}; run the command again", file=sys.stderr)
        return 1
    print(f"{', '.join(chosen)}: {args.value} from the next save on ({path})")
    lacking = not_ready() if args.value == "on" else {}
    for command in chosen:
        if command in lacking:
            print(f"{command}: the service goes on making the saves with {', '.join(lacking[command])}, because the daily audit "
                  "has no rule for them")
    given_back = _given_back() if args.value == "on" else []
    if given_back is None:
        print("save-core: the daily audits may have given operations of these commands back to the service, and this shell cannot tell "
              "which, because it does not know the vault or cannot read its audits; name the vault in EVERMATTER_VAULT_PATH to see it")
    for operation in given_back or ():
        if operation.partition(" ")[0] in chosen:
            print(f"{operation}: the service goes on making all these saves, because the daily audits could judge fewer than half of "
                  "them by their requests")
    return 0


def _finding(action: str, *tokens: str) -> int:
    """Print the requests of the saves ``tokens``, or keep that the owner has seen what their checks have found so far."""
    from . import save_findings, vault
    from .save_audit_saves import is_token

    if not tokens or not all(map(is_token, tokens)):
        print(f"save-core {action}: name the saves as `evermatter status` does", file=sys.stderr)
        return 2
    try:
        root = vault.resolve_local_vault()
        if root is None:
            raise RuntimeError("name the vault in EVERMATTER_VAULT_PATH")
        if action == "seen":
            kept = {token: save_findings.kept_text(root, token) for token in tokens}
            save_findings.close(root, tokens)
            left = [token for token in tokens if save_findings.is_held(root, token)]
            for token in tokens:
                print(f"{token}: closed" + ("" if token in left else f". {save_findings.TEXT}: {kept[token].after}."))
            if left:
                print(f"{', '.join(left)}: the kept text stays. Look at `evermatter status`: where no finding names the save, run this "
                      "again.", file=sys.stderr)
                return 1
        else:
            print(json.dumps([save_findings.request(root, token) for token in tokens], ensure_ascii=False, indent=1))
    except (RuntimeError, OpError, OSError) as error:
        print(f"save-core {action}: nothing was done: {error}", file=sys.stderr)
        return 1
    return 0


def _saves_of(*pages: str) -> int:
    """Print the saves that still have an earlier text of the page, the newest first. No check reads an index page, so the status
    names none of them to a person who misses a line there."""
    from . import save_findings, vault
    from .save_audit_saves import made_ms

    if len(pages) != 1:
        print("save-core saves: name one page by its path in the vault", file=sys.stderr)
        return 2
    try:
        root = vault.resolve_local_vault()
        if root is None:
            raise RuntimeError("name the vault in EVERMATTER_VAULT_PATH")
        tokens, unread = save_findings.replaced(root, pages[0])
    except (RuntimeError, OpError, OSError) as error:
        print(f"save-core saves: the saves cannot be read: {error}", file=sys.stderr)
        return 1
    for token in tokens:
        print(f"{token}  {save_check._moment(made_ms(token))}")
    if unread:
        print(f"save-core saves: {unread} journals could not be read", file=sys.stderr)
    if not tokens:
        print(f"save-core saves: no kept save of the core replaced {pages[0]}", file=sys.stderr)
    return 0 if tokens else 1


def _given_back() -> list[str] | None:
    """The operations that the audits of this machine's vault gave back to the service (`save_audit.mostly_unjudged`), or None
    where the vault cannot be told or its audits cannot be read: the switch is turned all the same."""
    from . import vault

    try:
        root = vault.resolve_local_vault()
        return None if root is None else sorted(save_audit.mostly_unjudged(root))
    except (RuntimeError, OpError, OSError):
        return None


class Route:
    """One vault's way to its core (`save_door.Core`): the grant, and the state that this process keeps for the saves."""

    def __init__(self, vault_root: Path, socket: Path) -> None:
        from . import save_state, save_state_notes

        self.root = vault_root
        # An engine that an upgrade left running saves by the rules of its own release.
        self.client = save_protocol.SaveClient(socket, release=__version__)
        self._kept = save_state.Kept(vault_root)
        #: What a row's state keeps. All else of it is decided for the caller of one save.
        self.titles = save_state_notes.Titles()
        #: Held while the core gets its grant and while it is closed, so that no grant outlives an exclusive window.
        self._turn = threading.Lock()
        self._stale = threading.Event()
        #: The time-outs since the core's last answer. From `_SILENCES` on, no save waits for it.
        self._silent = 0
        #: Whether a thread waits for the core to answer again, and the lock that both change under.
        self._resting, self._hearing = False, threading.Lock()
        threading.Thread(target=self._keep_fresh, name="save-core-state", daemon=True).start()

    # -- the door's side -------------------------------------------------------------------------------------------

    def close(self) -> None:
        with self._turn:
            self.client.end_grant()
            if not self.client.close_store(read_engine_client._EPOCH):
                raise save_door.CoreSilent

    def kill(self) -> None:
        if not self.client._kill_engine(read_engine_client.CLOSE_BOUND_SECONDS):
            raise RuntimeError("the save core's process did not exit")

    # -- a save's side ---------------------------------------------------------------------------------------------

    def grant(self, manager: LeaseManager) -> dict[str, Any]:
        """Have the core hold a grant for the served store, and return the store as a save names it."""
        from . import embedded_lease, mutation_lock, read_gate, runtime_state, writer_lease

        if embedded_lease.shares_lease():
            # Another process of this computer may ask for the lease at any time. The manager then ends its own store
            # and releases the lease, and no test has shown yet that the core's connection ends before that.
            raise _Passed("shared_lease")
        if (granted := manager.store_grant()) is None:
            raise _Passed("no_lease")
        (store_id, instance_id, fencing_token), expires = granted
        if (gate := read_gate.frame_paths(self.root, runtime_state.gate_directory())) is None:
            raise _Passed("no_gate")
        path, coordinator = connection.store_path(self.root), manager._mutation_coordinator_for(self.root)
        store = {
            "root": str(path.parent), "store_id": store_id, "instance_id": instance_id, "gate": gate,
            "files": {path.name: read_engine_client.file_identity(path)},
        }
        journal = path.with_name("save-core")
        pointer_writes = _pointer_writes(self.root)
        with self._turn:  # the saves that wait here for a silent core are the first to hear of it
            if self.is_silent():
                raise _Passed("core_silent")
            try:
                save_door.serve(self.root, self)
            except connection.CollectionStoreError as error:
                raise _Passed(error.code.lower()) from None
            if not self.client.is_open:
                self.client.reopen_store(read_engine_client._EPOCH)
            _make_lasting(journal)
            refused = self.client.grant(
                store=store, fencing_token=fencing_token, follows=True, coordinated=manager.config.enabled,
                expires_ns=int(expires * 1e9),
                sqlite_version=sqlite3.sqlite_version, journal=journal, pointer_writes=pointer_writes,
                boundary=save_protocol.Boundary(
                    lock=coordinator.lock_path, waiters=mutation_lock._waiters_lock_path(coordinator.lock_path),
                    holder=coordinator.metadata_path,
                    generation=writer_lease._commit_generation_path(manager.config.state_dir, self.root)))
            if refused is not None:
                self.heard(refused)
                raise _Passed(refused)
        return store

    def is_silent(self) -> bool:
        """Whether the core did not answer the last calls, so that none waits for it now."""
        return self._silent >= _SILENCES

    def heard(self, reason: str | None) -> None:
        """Count the core's time-outs in a row; ``reason`` is None for a save that it made.

        Every answer ends the row, a refusal too. A lost connection is no answer, and its name starts with `engine_`.

        A core that hangs costs each save its whole wait until the manager replaces it. So after a few of them the
        saves stay here, until the core, or the one in its place, answers again.
        """
        with self._hearing:
            if reason is None or not reason.startswith("engine_"):
                self._silent = 0
            elif reason == "engine_timeout":
                self._silent += 1
                if self._silent >= _SILENCES and not self._resting:
                    logger.warning("the save core does not answer, so the saves stay here until it does")
                    threading.Thread(target=self._await_core, name="save-core-rest", daemon=True).start()
                    self._resting = True

    def _await_core(self) -> None:
        while True:
            time.sleep(_REST_SECONDS)
            try:
                read_engine_client.probe(self.client.socket_path)
            except (read_engine_client.EngineFailure, OSError):
                continue
            with self._hearing:
                self._silent, self._resting = 0, False
            return

    def state(
        self, owners: tuple[str, ...], asked: Iterable[str] = (), files: object = None,
    ) -> dict[str, dict[str, Any]]:
        """What the core plans from, with the places of the pages that it ``asked`` for.

        ``files`` is the census of the files beside the store that the save's `Watch` began with. The watch looks at them
        again before the core is asked, so the walk of the vault that gave it need not run once more here."""
        from .governance import principal
        from .vault_store import read

        # Whatever one request may see, the state is the vault's own, because the next request uses it too. All of it is
        # read from one view, as each part would open its own.
        with principal.request_scope(principal.owner_principal(surface="library")), \
                read.snapshot(self.root, join_request=False) as view, read.pinned(self.root, view):
            return self._kept.at(view, owners, asked, files)

    def saved(self) -> None:
        """The vault changed, so read again what went stale for the commands that go to the core."""
        if any(map(is_on, commands())):
            self._stale.set()

    def _keep_fresh(self) -> None:
        """Read the state ahead for the next save, once no save runs: the reading takes the processor from those that do.

        One owner's parts after the other, as a save that comes meanwhile waits for the reading that has begun."""
        while True:
            self._stale.wait()
            time.sleep(_FOLLOWED_SECONDS)
            _RUNNING.wait_until_quiet()
            self._stale.clear()
            try:
                for owner in sorted({owner for command in commands() if is_on(command) for owner in _PORTED[command]}):
                    _RUNNING.wait_until_quiet()
                    self.state((owner,))
            except save_protocol.FAILED:  # the next save reads it itself, or passes
                logger.debug("the save core's state could not be read ahead", exc_info=True)


def _route(root: Path) -> Route:
    engine = read_engine_client.client()
    if engine is None:
        raise _Passed("engine_off")
    with _LOCK:
        if root not in _ROUTES:
            _ROUTES[root] = Route(root, engine.socket_path)
        return _ROUTES[root]


def _state(
    route: Route, public: str, asked: Iterable[str] = (), call: Mapping[str, Any] | None = None,
    listing: VaultListing | None = None, files: object = None,
) -> dict[str, Any]:
    """What the core plans this command's save from, with the places of the pages that it ``asked`` for.

    ``call`` is the save's own arguments, for the state that depends on them. ``listing`` and ``files`` are the listing and
    the census that the `Watch` of the save's files began with."""
    owners = _PORTED[public]
    if "schema" in owners:
        from . import save_state_schema

        return {**route.state(owners, asked, files), "schema": save_state_schema.state(route.root, call or {})}
    if "export" in owners:
        from . import save_state_packs

        return {"export": save_state_packs.export_state(route.root, call or {})}
    if "record" not in owners:
        # The route keeps what it stated for the next save, so this call's part goes into a copy.
        stated = route.state(owners, asked, files)
        if public == "edit_note":
            from . import save_state_fields_note

            claimed = save_state_fields_note.claimed(route.root, call or {})
            return stated if claimed is None else {**stated, "note": {**stated["note"], "claimed": claimed}}
        # Only a move pays for the walk of the vault that its part takes.
        is_move = "move" in owners and (call or {}).get("operation") == save_state_move.OPERATION
        return {**stated, "move": save_state_move.at(route.root, call or {})} if is_move else stated
    from . import save_state_records

    return save_state_records.state(
        route.root, plans="plans" in owners, call=call, titles=route.titles, listing=listing, loose=False)


def _stated_again(
    route: Route, public: str, stated: dict[str, Any], asked: Iterable[str], call: Mapping[str, Any], files: object = None,
) -> dict[str, Any]:
    """``stated`` with what the core ``asked`` for: the places of pages, or the files that a link of a row may name."""
    if "record" in _PORTED[public]:
        from . import save_state_records

        return save_state_records.with_loose(route.root, stated, route.titles)
    # The parts of the one call stay: they name the files that are held or placed for it, or what it accepts.
    # nosemgrep: ep-word-search -- the protocol of the core fixes these parts of a stated call
    held = {name: stated[name] for name in ("file", "lifecycle", "accept") if name in stated}
    return {**_state(route, public, asked, call, files=files), **held}


def _meant(command: Any, arguments: Mapping[str, Any]) -> str:
    """The public command that a call counts for which no tool can spell: the one whose operation it selects."""
    tools, carried = public_surface.public_surface().tools, _CARRIED[command.name]
    selected = (public for public in carried if public in tools for route in tools[public].routes
                if route.command == command.name and route.when.items() <= arguments.items())
    return next(selected, carried[0])


def _operation(public: str, wire: Mapping[str, Any]) -> str | None:
    """What a call asks of a command, by its name in `_operations`."""
    if public in _OPERATIONS.values():
        return wire.get("operation")
    if public not in _ACCEPTED:
        return public
    if public == "add_record":
        return "new_collection" if wire.get("new_collection") else "row"
    return save_audit.named_operation(public, wire)


#: The vaults for which this process has said since when its release makes saves.
_ANNOUNCED: set[Path] = set()


def _announce(root: Path) -> None:
    """Tell the daily audit from when on it can judge saves by the writers of this release."""
    if root in _ANNOUNCED:
        return
    try:
        save_audit.note_release(root)
    except OSError:  # the audit then counts these saves as another release's, and the next one tells it
        logger.warning("could not note since when this release makes saves", exc_info=True)
    else:
        _ANNOUNCED.add(root)


class _Running:
    """The saves that this process makes now, and when the last one ended."""

    def __init__(self) -> None:
        self._lock, self._count, self._ended = threading.Lock(), 0, 0.0

    @contextmanager
    def one(self) -> Iterator[None]:
        with self._lock:
            self._count += 1
        try:
            yield
        finally:
            with self._lock:
                self._count, self._ended = self._count - 1, time.monotonic()

    def quiet_in(self) -> float:
        """The seconds until no save has run for `_FOLLOWED_SECONDS`, as far as that is known now."""
        with self._lock:
            return _FOLLOWED_SECONDS if self._count else self._ended + _FOLLOWED_SECONDS - time.monotonic()

    def wait_until_quiet(self) -> None:
        while (left := self.quiet_in()) > 0:
            time.sleep(left)


_RUNNING = _Running()


def run(
    manager: LeaseManager, command: Any, injected: tuple[Any, ...], arguments: dict[str, Any],
    *, key: str | None, public_key: str | None,
) -> tuple[Any, dict[str, Any] | None]:
    """The result of the command's leaf, and the save's terminal where the core made the save."""
    if command.name in save_settings.COMMANDS and is_on(command.name):
        with save_settings.serving(command.name, Path(injected[0]).resolve()):
            return command.leaf(*injected, **arguments), None
    carried = _CARRIED.get(command.name, ())
    resumed = _is_batch(arguments) and manager.idempotency.batch_open(key)
    if not resumed and not any(map(is_on, carried)):
        return command.leaf(*injected, **arguments), None
    public, tool, wire = _spelled(command, arguments)
    if public not in carried or not (resumed or is_on(public)):  # another operation of the grouped command
        if resumed:
            raise save_settle.not_known()
        return command.leaf(*injected, **arguments), None
    root = Path(injected[0]).resolve()
    holder = _FILED.get(public) if tool is not None and wire.get("files") else None
    options = {"key": key} if key is not None and _is_batch(wire) else {}
    with _RUNNING.one(), nullcontext() if holder is None else holder(manager, root, wire, **options) as filed:
        _announce(root)
        if filed is not None and filed.parts is not None:
            with filed.parts(partial(_save_part, manager, root, public, key=key, public_key=public_key)):
                return command.leaf(*injected, **arguments), None
        if resumed:
            raise save_settle.not_known()
        token, began = save_protocol.new_token(), time.perf_counter()
        try:
            if tool is None or filed is not None and filed.state is None:
                raise _Passed("args_unported")
            _pass_unproven(root, public, wire)
            terminal = _save(manager, root, public, wire, token, key=key, public_key=public_key,
                             file=None if filed is None else filed.state)
        except _Passed as passed:
            _count_passed(public, wire, passed, began)
        else:
            _follow(root, public, wire, terminal, None if filed is None else filed.follow)
            return terminal["leaf_result"], terminal
        # A claim that holds the token needs a commit that says `saved` for it. Any other claim keeps what is bound for
        # it: over that, a commit would speak for a token that nothing names, and its caller would hear that nothing was
        # saved.
        held = key is not None and manager.idempotency.holds(key, token)
        with save_settle.serving(token if held else None):
            return command.leaf(*injected, **arguments), None


def _spelled(command: Any, arguments: Mapping[str, Any]) -> tuple[str | None, str | None, dict[str, Any]]:
    """The public command that a call counts for, and the tool and its arguments that spell the call."""
    tool, wire = public_surface.spelled(command, arguments)
    if tool is None and (accepted := save_state_accept.spelled(command, arguments)) is not None:
        tool, wire = public_surface.DOORS["write"], accepted
    is_grouped = tool == public_surface.DOORS["write"]
    return _OPERATIONS.get(wire["operation"]) if is_grouped else tool or _meant(command, arguments), tool, wire


def _follow(
    root: Path, public: str | None, wire: Mapping[str, Any], terminal: dict[str, Any],
    file: Callable[[dict[str, Any]], None] | None,
) -> None:
    """Do what follows a save of the core beside `save_door.follow_saved`, whoever ends the save: its call, a retry or a
    sweep. ``file`` does it for a save of a file. The save stands, so a failure here is only logged."""
    try:
        if file is not None:
            file(terminal)
        elif public == "save_source":
            _advise_text(root, wire, terminal)
        elif public == "save_evidence":  # a text. The hook of a file does this for a file
            from . import media_store

            media_store.enqueue_offload(root, root / terminal["leaf_result"]["path"])
    except save_protocol.FAILED as error:
        logger.warning("Could not finish what follows a committed save (%s).", type(error).__name__)


def follow_settled(
    root: Path, command: Any, arguments: Mapping[str, Any], terminal: dict[str, Any], part: Mapping[str, Any] | None = None,
) -> None:
    """`_follow` for a save whose own call died. ``part`` says which file of several this is (`write_intake_sweep._follow_parts`)."""
    if command.name not in _CARRIED:
        return
    public, _tool, wire = _spelled(command, arguments)
    file = None
    if public in _FILED and wire.get("files"):
        from . import save_state_files, writer_lease

        manager = writer_lease.active_manager()
        settled = save_state_files.follow_settled if part is None else partial(save_state_files.follow_settled_part, **part)
        file = partial(settled, manager, root, public, wire)
    _follow(root, public, wire, terminal, file)


def _pass_unproven(root: Path, public: str, wire: Mapping[str, Any]) -> None:
    """Leave to Python a save that the daily audit could not speak for."""
    operation = _operation(public, wire)
    lacking = not_ready().get(public, ())
    if operation not in _operations(public) or operation in lacking and operation in _unjudged_operations(public):
        raise _Passed("operation_unproven")
    # The write door carries the arguments of its operation in one of its own, beside those of every call.
    given = {**wire, **wire.get("arguments", {})} if operation in _OPERATIONS else wire
    if any(value is not None and _argument(operation, name) in lacking for name, value in given.items()):
        raise _Passed("argument_unproven")
    if save_audit.operation_of(public, wire) in save_audit.mostly_unjudged(root):
        raise _Passed("audit_unjudged")
    if save_check.holds(root):  # no save by the core without a check behind it
        raise _Passed("checks_behind")


def _count_passed(public: str, wire: Mapping[str, Any], passed: _Passed, began: float) -> None:
    metrics.inc_counter(SAVES_METRIC, {
        "command": public, "operation": save_audit.operation_of(public, wire), "by": "python", "reason": str(passed)})
    metrics.observe_duration_ms(HANDED_BACK_METRIC, (time.perf_counter() - began) * 1000, {"command": public})


def _is_batch(arguments: Mapping[str, Any]) -> bool:
    files = arguments.get("files")
    return isinstance(files, list) and len(files) > 1


def _save_part(
    manager: LeaseManager, root: Path, public: str, index: int, wire: Mapping[str, Any], file: dict[str, Any] | None,
    reason: str,
    *, key: str | None, public_key: str | None,
) -> dict[str, Any] | None:
    """Recover a settled file or ask for one new file under the batch's claim."""
    if key is not None and (settled := manager.idempotency.settled_parts(key).get(index)) is not None:
        return save_door.follow_saved(root, save_protocol.SaveReply(
            save_protocol.SAVED, None, terminal=settled.result, intents=settled.intents))
    began = time.perf_counter()
    try:
        if file is None:
            raise _Passed(reason)
        if not is_on(public):
            raise _Passed("args_unported")
        _pass_unproven(root, public, wire)
        return _save(manager, root, public, wire, save_protocol.new_token(), key=key, public_key=public_key,
                     file=file, part=index)
    except _Passed as passed:
        _count_passed(public, wire, passed, began)
        return None


def _advise_text(root: Path, wire: Mapping[str, Any], terminal: dict[str, Any]) -> None:
    """Say of a kept text what it is near to. The core has no vectors, and says nothing of it. The hook of a file does this
    for a file."""
    from . import corpus_aware

    source = terminal["leaf_result"]["source"]
    source["warnings"] = [*source["warnings"], *corpus_aware.capture_warnings(
        root, self_path=source["path"], title=wire["title"], body=wire["content"])]
    terminal["warnings_count"] = len(source["warnings"])


def _save(
    manager: LeaseManager, root: Path, public: str, wire: Mapping[str, Any], token: str,
    *, key: str | None, public_key: str | None, file: dict[str, Any] | None = None, part: int | None = None,
) -> dict[str, Any]:
    """The terminal of a save that the core committed. Raises `_Passed` while this process may still save instead."""
    try:
        request = _request(manager, root, public, token, wire, key=key, public_key=public_key, part=part)
    except _Passed:
        raise
    except save_protocol.FAILED as error:  # the core knows nothing of this save yet, so it is served here
        logger.warning("a save could not be put to the save core (%s)", type(error).__name__,
                       exc_info=logger.isEnabledFor(logging.DEBUG))
        raise _Passed("error") from None
    route, frame, stands = request
    if file is not None:
        frame["state"] = {**frame["state"], "file": file}

    def unmoved() -> bool:
        if file is None:  # the core waits for this answer, so a save without a file loads nothing for it
            return stands()
        from . import save_state_files

        return stands() and save_state_files.preview_stands(file)

    confirm: Callable[[int], str | None] = partial(_unless_moved, partial(_confirm, manager, root), unmoved)
    from . import save_state_lifecycle

    if not save_state_lifecycle.is_asked(wire):
        reply = _settled(manager, root, route, public, wire, token, frame, confirm, stands.files, key=key, part=part)
    else:
        with save_state_lifecycle.placed(root, wire, partial(_unplaced, manager, key)) as placed:
            frame = {**frame, "state": {**frame["state"], "lifecycle": placed.state}}
            reply = _settled(
                manager, root, route, public, wire, token, frame, confirm, stands.files, key=key, part=part)
        # Python warns in its reply of a file that did not get its name. The core's reply stood before the rename.
        reply = placed.told(reply)
    metrics.inc_counter(SAVES_METRIC, {"command": public, "operation": save_audit.operation_of(public, wire), "by": "core"})
    if "turn_ms" in reply.timings:
        metrics.observe_duration_ms(TURN_METRIC, reply.timings["turn_ms"], {"command": public})
    return save_door.follow_saved(root, reply)


def _unplaced(manager: LeaseManager, key: str | None, error: BaseException) -> _Passed:
    """Give the claim back for a save whose file could not be placed: the core was not asked, so it is served here."""
    assert key is not None
    manager.idempotency.core_refused(key)
    logger.warning("a file could not be placed for the save core (%s)", type(error).__name__,
                   exc_info=logger.isEnabledFor(logging.DEBUG))
    return _Passed("unplaced_file")


def _settled(
    manager: LeaseManager, root: Path, route: Route, public: str, wire: Mapping[str, Any], token: str, frame: dict[str, Any],
    confirm: Callable[[int], str | None], files: Watch, *, key: str | None, part: int | None,
) -> save_protocol.SaveReply:
    """The reply of a save that the core committed. Raises `_Passed` once it is certain that it did not."""
    made: list[Any] = []
    reply = _ask(route, public, dict(wire), token, frame, confirm, partial(save_place.place, root, made), files)
    route.heard(reply.reason)
    if reply.field is not None:
        logger.debug("The save core refused a field in a %s request: %r", public, reply.field)
    if reply.skew is not None:
        logger.warning("the save core gave a save back, because the state does not fit: %s", reply.skew)
    if reply.status == save_protocol.UNSETTLED or (
            reply.status != save_protocol.SAVED and save_settle.stands(root, token)):
        settled = save_settle.settle(root, token, made)
        if settled.left:  # to save it here would store the file twice, and without a key a retry would do that
            from . import writer_lease

            raise save_settle.not_known() if key is not None else writer_lease._mutation_outcome_unknown_error(settled.left)
        reply = save_protocol.SaveReply(save_protocol.SAVED, None, terminal=settled.result, intents=settled.intents) \
            if settled.saved else save_protocol.SaveReply(save_protocol.REFUSED, reply.reason)
    if part is not None or reply.status != save_protocol.SAVED:  # a saved file leaves the rest of its call to be saved
        assert key is not None
        manager.idempotency.core_refused(key)
    if reply.status != save_protocol.SAVED:
        raise _Passed(reply.reason or reply.status)
    return reply


def _ask(
    route: Route, public: str, wire: dict[str, Any], token: str, frame: dict[str, Any],
    confirm: Callable[[int], str | None], place: save_protocol.Place, files: Watch | None = None,
) -> save_protocol.SaveReply:
    """The core's reply, once it has the place of each page that it needs, and a look at the files that no other writer has
    committed after. A core that asks for either has saved nothing."""
    with nullcontext() if files is None else files.coming():
        return _asked(route, public, wire, token, frame, confirm, place, files)


def _asked(
    route: Route, public: str, wire: dict[str, Any], token: str, frame: dict[str, Any],
    confirm: Callable[[int], str | None], place: save_protocol.Place, files: Watch | None,
) -> save_protocol.SaveReply:
    until, reply, named = 0.0, None, set[str]()
    asks, looks = _ASKS_AGAIN, _LOOKS_AGAIN
    while True:
        if files is not None and not files.look_again():
            return save_protocol.SaveReply(save_protocol.REFUSED, "conflict")
        if reply is None:
            until, left = time.monotonic() + BUDGET_MS / 1000, BUDGET_MS
        elif (left := int((until - time.monotonic()) * 1000)) <= 0:
            return reply
        # Without the number the core takes the save's turn, and the look runs inside it if it has to.
        looked = {} if files is None or not looks or files.looked_at is None else {"looked_at": files.looked_at}
        reply = route.client.save(public, wire, token=token, budget_ms=left, confirm=confirm, place=place, **frame, **looked)
        if reply.reason == save_protocol.LOOKED_BEFORE:
            looks -= 1
            continue
        # A page that is named once more has no place, so asking again would not end.
        if not asks or reply.reason != save_protocol.UNPLACED or named.issuperset(reply.unplaced):
            return reply
        asks -= 1
        named.update(reply.unplaced)
        try:
            frame = {**frame, "state": _stated_again(
                route, public, frame["state"], sorted(named), wire, None if files is None else files.census)}
        except save_protocol.FAILED as error:  # the token is free, so the save is served here
            logger.warning("the places of a save's pages could not be read (%s)", type(error).__name__,
                           exc_info=logger.isEnabledFor(logging.DEBUG))
            return reply


def _confirm(manager: LeaseManager, root: Path, fencing_token: int) -> str:
    """What this process's own writer asks before each transaction, for the core that asks inside its own: whether this
    process still has its lease, its admission and its folders, and whether the store's head is the last commit's."""
    if (runtime := manager._collection_store) is None or runtime.door_state() is None:
        raise _Passed("no_lease")
    runtime._admit(fencing_token)
    # The request keeps the policy that it began with. The commit needs the one that stands now.
    return Context().run(read_engine_client.governance_digest, root)


def _unless_moved(confirm: Callable[[int], str | None], stands: Callable[[], bool], fencing_token: int) -> str | None:
    """What ``confirm`` answers, or no policy at all once a file or a setting that the state was read from has changed."""
    return confirm(fencing_token) if stands() else None


def _is_open(root: Path, command: str, opening: str) -> bool:
    """Whether the store still keeps this opening, so that an undo rebuilds what the core saves now.

    A config file that nobody can read for a moment ends the opening, and the next read of the file gives the same one
    again. The core asks inside its transaction, and an opening ends only in another one, so the answer holds until the
    commit."""
    from .collection_store import runtime

    server = runtime._server(root)
    if server is None or server.runtime is None:
        return False
    with connection.store_reader(server.runtime.path, server.runtime.reader_pool()) as reader:
        window = save_rebuild._window(reader, command)
    return window is not None and window.state == "open" and window.epoch == opening


def _python_refuses(root: Path, owners: tuple[str, ...]) -> str | None:
    """Why Python refuses every such save as things stand, whatever its page is, or None. The core knows none of these
    reasons, so each one is asked of the function by which Python's own save refuses."""
    from . import activation_manifest
    from .governance import catalog_publication

    # Python also has its callers wait while the corpus that it judges a page with is not read yet, after a start or a wide
    # change. The core judges with its own reads, so that is no reason here, and to ask for it takes a walk of the vault.
    # Python's save of Evidence reads no manifest.
    is_page = "note" in owners and "evidence" not in owners
    if not is_page and "source" not in owners:
        return None
    try:
        # A vault without an enrolled catalog publishes nothing. In every other one a batch of no pages is refused, and
        # the core would leave the catalog behind its pages.
        catalog_publication.prepare_planned_markdown_batch(root, writes=())
    except catalog_publication.CatalogPublicationError:
        return "governance_catalog"
    if not is_page:
        return None
    try:
        activation_manifest.load_manifest(root)
    except activation_manifest.ActivationManifestError:
        return "activation_manifest"
    return None


@dataclass(frozen=True)
class _Stands:
    """Whether the command is still open as it was when a save began, with what it accepts as it was judged then, and whether
    the files that its state was read from are still the same."""

    is_open: Callable[[], bool]
    files: Watch

    def __call__(self) -> bool:
        return self.is_open() and self.files()


def _request(
    manager: LeaseManager, root: Path, public: str, token: str, wire: Mapping[str, Any], *,
    key: str | None, public_key: str | None, part: int | None = None,
) -> tuple[Route, dict[str, Any], _Stands]:
    """The route of this save and what it tells the core, once the save's claim holds ``token`` for the call or its part.

    The third part tells whether the command is still open as it was then, and whether what its state was read from
    beside the store is still the same."""
    from . import (
        access,
        save_state_notes,
        save_state_records,
        save_state_rows,
        vault,
        write_intake,
        writer_lease,
    )
    from .governance import raw_protection
    from .governance.principal import effective_principal

    if vault._log_rotate_bytes() != vault.LOG_ROTATE_BYTES_DEFAULT:  # the only size that the core knows
        raise _Passed("log_rotation")
    who, trace = effective_principal(), writer_lease.active_mutation_trace()
    if not raw_protection.is_owner(who):
        raise _Passed("not_owner")
    if key is None or trace is None:
        raise _Passed("unkeyed")
    if manager._mutation_coordinator_for(root).current_thread_holds_boundary():
        raise _Passed("wide_boundary")
    route = _route(root)
    store = route.grant(manager)
    # A change after either gate must invalidate the save, even when it precedes the state read.
    digests = {"governance": read_engine_client.governance_digest(root)}
    if (opening := save_rebuild.activation(root, public)) is None or not save_rebuild.admit(root, public, opening):
        raise _Passed("opening_unavailable")
    if refusal := _python_refuses(root, _PORTED[public]):
        raise _Passed(refusal)
    if access.indexable_filter(root)[1] is not None:
        # No name, title or link leads to a page in an excluded folder, and the core reads them over every page of the
        # store. The engine reads nothing from such a vault either.
        raise _Passed("excluded_pages")
    try:
        files_stand = save_state_records.watch(root, wire) if "record" in _PORTED[public] else save_state_notes.watch(root)
        if files_stand is None:  # the core would plan the save, and then hear that the files moved
            raise _Passed("folders_unsafe")
        state = {**_state(route, public, call=wire, listing=files_stand.listing, files=files_stand.census),
                 **save_state_accept.at(root, wire)}
    except save_state_rows.Unstated:
        raise _Passed("unstated") from None
    except OpError as error:
        if error.code != "MUTATION_BUSY":
            raise
        # The core commits only while it holds the same boundary, and names it so.
        raise _Passed("boundary_busy") from None
    request_id, _name, receipt = trace
    given = save_protocol.Given.here(
        request_id=request_id, receipt_id=None if receipt == "none" else receipt, idempotency_key=public_key)
    who_frame = read_engine_client.principal_frame(root, who)
    if not (manager.idempotency.ask_core(key, token) if part is None else manager.idempotency.ask_part(key, part, token)):
        raise _Passed("claimed_before")
    try:
        # A queued save that stops after this point is settled by its claim's token, and never sent as a new one.
        write_intake.mark_replay_reached_commit()
    except Exception:
        manager.idempotency.core_refused(key)
        raise

    return route, {"principal": who_frame, "given": given, "store": store, "digests": digests, "state": state,
                   "write_root": root}, _Stands(lambda: save_rebuild.activation(root, public) == opening
                                                and _is_open(root, public, opening)
                                                and save_state_accept.stands(root, state), files_stand)


def committed(vault_root: Path | None) -> None:
    """A command of this process committed: once its reply is kept, read again what the core's next save needs."""
    if not _ROUTES or vault_root is None:
        return
    route = _ROUTES.get(Path(vault_root).resolve())
    if route is not None:
        from . import writer_lease

        writer_lease.defer_until_terminal_persisted(lambda: route.saved() or [])


def status() -> dict[str, Any]:
    """For each command: whether it is on here, and the saves by writer, also of each of its ``operations``, that the serving
    process kept at ``as_of``. The
    reason of ``not_open`` says that no setting switches the command on. ``not_ready`` names what the audit has no rule for
    (`not_ready`). ``read_back`` says for each operation what Python found in a settings file after the core changed it
    (`save_settings.found`), because no audit judges those. ``turn_ms`` says how long the core held the
    store's turn, and ``handed_back_ms`` how much later Python began the saves that the core did not make.

    The serving process keeps its counts every minute, over its restarts. ``as_of`` is None when it kept none.
    """
    from . import writer_lease

    kept: dict[str, Any] = {}
    as_of = None
    path = metrics.snapshot_path(writer_lease.LeaseConfig.from_env().state_dir)
    try:
        kept, as_of = json.loads(path.read_text(encoding="utf-8")), int(path.stat().st_mtime)
    except (OSError, ValueError):
        pass
    shown: dict[str, dict[str, Any]] = {command: _setting(command) for command in (*commands(), *save_settings.COMMANDS)}
    if as_of is not None:
        for found in shown.values():
            found.update(core=0, python={}, operations={}, turn_ms=None, handed_back_ms=None)
        for command in save_settings.COMMANDS:
            shown[command]["read_back"] = {}
        # Another release may have counted a command that this one does not send.
        ours = [entry for kind in ("counters", "histograms") for entry in kept.get(kind, ())
                if entry["name"] in (SAVES_METRIC, READ_BACK_METRIC, TURN_METRIC, HANDED_BACK_METRIC)
                and entry["labels"]["command"] in shown]
        for entry in ours:
            found, labels = shown[entry["labels"]["command"]], entry["labels"]
            if entry["name"] == READ_BACK_METRIC:
                counts = found["read_back"].setdefault(labels["operation"], {})
                counts[labels["found"]] = counts.get(labels["found"], 0) + entry["value"]
                continue
            if entry["name"] != SAVES_METRIC:
                shares = entry["buckets"], kept["bucket_bounds_ms"]
                found["turn_ms" if entry["name"] == TURN_METRIC else "handed_back_ms"] = {
                    "saves": entry["count"], "mean": round(entry["sum"] / entry["count"], 1),
                    "p50_below": _bound(*shares, 0.5), "max_below": _bound(*shares, 1.0)}
                continue
            # A count of an earlier release has no operation.
            for counts in (found, found["operations"].setdefault(labels.get("operation", labels["command"]), {"core": 0, "python": {}})):
                if labels["by"] == "core":
                    counts["core"] += entry["value"]
                else:
                    counts["python"][labels["reason"]] = counts["python"].get(labels["reason"], 0) + entry["value"]
    return {"as_of": as_of, "commands": shown, "not_ready": not_ready()}


def lines(status: Mapping[str, Any]) -> list[str]:
    """One line for each command that is on, was asked for and refused, or was ever saved by the core."""
    said = []
    for command, found in status["commands"].items():
        by_core, by_python = found.get("core", 0), found.get("python", {})
        if found["state"] == "off" and not by_core:
            continue
        why = ", ".join(f"{reason} {count}" for reason, count in sorted(by_python.items(), key=lambda each: -each[1]))
        state = found["state"] + (f" ({found['reason']})" if found.get("reason") else "")
        counts = f"{by_core} saves by the core, {sum(by_python.values())} by Python" if status["as_of"] else "no counts yet"
        back = found.get("handed_back_ms")
        later = f", each {back['mean']} ms later on average because the core was asked first" if back else ""
        each = "; ".join(f"{operation} {counts['core']} by the core, {sum(counts['python'].values())} by Python"
                         for operation, counts in sorted(found.get("operations", {}).items()) if operation != command)
        lacking = ", ".join(status["not_ready"].get(command, ()))
        read_back = "; ".join(f"{operation} " + ", ".join(f"{count} {what}" for what, count in sorted(counts.items()))
                              for operation, counts in sorted(found.get("read_back", {}).items()))
        said.append(f"{command}: {state}, {counts}" + (f" ({why})" if why else "") + (f"; {each}" if each else "") + later
                    + (f"; read back {read_back}" if read_back else "")
                    + (f"; the service makes {lacking} itself, because the daily audit has no rule for it" if lacking else ""))
    return said


def _bound(buckets: list[int], bounds: list[float], share: float) -> float | None:
    """The bucket bound that this share of the saves stays within. None is above every bound."""
    seen = 0
    for count, bound in zip(buckets, bounds, strict=False):  # the last bucket has no bound
        seen += count
        if seen >= share * sum(buckets):
            return bound
    return None
