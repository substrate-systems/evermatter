"""Send a save to the save core where its command's leaf would run, and serve it here when the core does not take it.

Each command has a switch of its own, and only ``on`` sends its saves. The environment's
`EVERMATTER_SAVE_CORE_<COMMAND>` is its start value, and an entry in this machine's config file counts before it. Each
save reads that file, so ``evermatter save-core off`` holds from the next save on, and also over a restart. The core is
the read engine's process, so it needs that switch as well. Only a command in `_OPEN` has a switch that turns, and no
release turns it itself. The other ported commands stay off, whatever a setting says.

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
from concurrent.futures import Future, wait
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from contextvars import Context
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

from . import (
    __version__,
    metrics,
    mode,
    public_surface,
    read_engine_client,
    save_audit,
    save_door,
    save_place,
    save_protocol,
    save_rebuild,
    save_settle,
)
from .cli_ops import OpError
from .collection_store import connection

if TYPE_CHECKING:
    from .vault_store.read import StoreSnapshot
    from .writer_lease import LeaseManager

logger = logging.getLogger(__name__)

SETTING_PREFIX = "EVERMATTER_SAVE_CORE_"
#: The config file's switches: ``on`` or ``off`` by public command.
CONFIG_KEY = "save_core"
#: What the core can save, and the parts of the state that it plans each one from: a public command, or `_OPERATIONS`'
#: name for some operations of the write door. `Kept` keeps the parts of a page. Those of a row, ``record`` and
#: ``plans``, are read for each save, for what its caller may see.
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
    "manage_memory_file": ("inputs", "note"),
}
#: The operations of the write door that the core saves, and the command that each counts for. The rest of them stay here.
_OPERATIONS: dict[str, str] = {  # nosemgrep: ep-word-set -- the operations that the core ports
    "records.retract": "change_records",
    "files.append": "manage_memory_file",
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
    "change_records",
)
#: The operations that the core may make of a command that has more than one, by the names of `_operation`. They are all that
#: it ports, until 50 real requests of the command ran through both programs. From then on a release names here those that
#: one of them proved, and every other one stays here with the reason `operation_unproven` (design D18).
_ACCEPTED: dict[str, tuple[str, ...]] = {  # nosemgrep: ep-word-dict -- the operations that this release sends to the core
    "edit_note": (
        "replace_text", "replace_section append", "replace_section prepend", "replace_section replace", "replace_body",
        "set_tags", "set_fields", "fill_row", "edit_observation", "remove_observation", "supersede_observation",
        "assess_observation", "link_observation", "revert",
    ),
    "add_record": ("row", "new_collection"),
    "edit_plan_item": ("changes", "status"),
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
}
#: What the core may spend on a save. The client waits one second longer, and settling a silent core needs the rest of
#: the five seconds within which this process has to save again.
BUDGET_MS = 1500
#: How long a save waits for the state that the core plans from, before Python makes it.
STATE_SECONDS = 10.0
#: How often a save is asked again with the places of the pages that it lacked. The core asks for them itself (`places`), and
#: gives the save back only where it got none.
_ASKS_AGAIN = 4
#: How long after a save the state is read again: what follows a commit has followed it by then.
_FOLLOWED_SECONDS = 0.5
#: How many time-outs in a row it takes until no save waits for the core, and how often it is then asked whether it answers.
_SILENCES = 2
_REST_SECONDS = 5.0
#: The saves by writer, with the reason where this process served one, how long the core held the store's turn, and how much
#: later this process began a save because it had put it to the core first.
#: `/metrics.json` serves them, so a label holds only names that the code gives.
SAVES_METRIC = "evermatter_save_core_saves_total"
TURN_METRIC = "evermatter_save_core_turn_ms"
HANDED_BACK_METRIC = "evermatter_save_core_handed_back_ms"


class Filed(NamedTuple):
    """The files of one save, held for whoever makes it: the core, or this process after the core gave the save back."""

    state: dict[str, Any] | None
    """What the core reads as ``state.file``. None where only this process can keep the files."""
    follow: Callable[[dict[str, Any]], None]
    """Does for a terminal of the core what this process does after it kept such files itself."""


def _source_files(manager: LeaseManager, root: Path, wire: Mapping[str, Any]) -> AbstractContextManager[Filed]:
    from . import save_state_files

    return save_state_files.hold(manager, root, wire)


def _evidence_files(manager: LeaseManager, root: Path, wire: Mapping[str, Any]) -> AbstractContextManager[Filed]:
    from . import save_state_files

    return save_state_files.hold_evidence(manager, root, wire)


_FILED: dict[str, Callable[[LeaseManager, Path, Mapping[str, Any]], AbstractContextManager[Filed]]] = {
    "save_source": _source_files,
    "save_evidence": _evidence_files,
}
"""Who holds the files of a save, by its public command. It stands around both writers, so that no file is claimed twice."""


class _Passed(Exception):
    """This process serves the save, for the named reason."""


_Read = TypeVar("_Read")


def _in_time(read: Callable[[], _Read], seconds: float | None) -> _Read:
    """What ``read`` returns. A save that has waited ``seconds`` for it passes, and the read goes on for the next one.
    So it has nothing of this save: its caller's request can end first, and holds an older view of the store."""
    if seconds is None:
        return read()
    done = Future[_Read]()

    def run() -> None:
        try:
            done.set_result(read())
        except BaseException as error:  # noqa: BLE001 -- the save that waits raises it
            done.set_exception(error)

    threading.Thread(target=Context().run, args=(run,), name="save-core-read", daemon=True).start()
    if not wait([done], seconds).done:
        raise _Passed("state_late")
    return done.result()


_LOCK = threading.Lock()
_ROUTES: dict[Path, Route] = {}


def _setting(command: str) -> dict[str, str]:
    """Check the serving process too. Its audit setting can differ from the one that wrote the config."""
    if command not in _OPEN:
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
    """`evermatter save-core on|off [COMMAND ...]`."""
    parser = argparse.ArgumentParser(
        prog="evermatter save-core",
        description="Send the saves of a command to the save core, or keep them in the service. A running service "
        "follows from its next save on, without a restart. `evermatter status` shows who made the saves.")
    parser.add_argument("value", choices=("on", "off"))
    parser.add_argument("command", nargs="*", help=f"{', '.join(commands())}; without one, `off` means every command")
    args = parser.parse_args(argv)
    if unknown := sorted({*args.command} - {*commands()}):
        parser.error(f"the save core has no command {', '.join(unknown)}")
    if args.value == "on" and not args.command:
        parser.error("name the commands to switch on")
    if args.value == "on" and (closed := sorted({*args.command} - {*_OPEN})):
        parser.error(f"this release keeps {', '.join(closed)} in the service; it can switch on {', '.join(_OPEN)}")
    chosen = args.command or commands()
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
    return 0


class Route:
    """One vault's way to its core (`save_door.Core`): the grant, and the state that this process keeps for the saves."""

    def __init__(self, vault_root: Path, socket: Path) -> None:
        from . import save_state

        self.root = vault_root
        # An engine that an upgrade left running saves by the rules of its own release.
        self.client = save_protocol.SaveClient(socket, release=__version__)
        self._kept = save_state.Kept(vault_root)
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
        from . import mutation_lock, read_gate, runtime_state, writer_lease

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
        journal.mkdir(mode=0o700, exist_ok=True)
        with self._turn:  # the saves that wait here for a silent core are the first to hear of it
            if self._silent >= _SILENCES:
                raise _Passed("core_silent")
            try:
                save_door.serve(self.root, self)
            except connection.CollectionStoreError as error:
                raise _Passed(error.code.lower()) from None
            if not self.client.is_open:
                self.client.reopen_store(read_engine_client._EPOCH)
            refused = self.client.grant(
                store=store, fencing_token=fencing_token, follows=True, coordinated=manager.config.enabled,
                expires_ns=int(expires * 1e9),
                sqlite_version=sqlite3.sqlite_version, journal=journal,
                boundary=save_protocol.Boundary(
                    lock=coordinator.lock_path, waiters=mutation_lock._waiters_lock_path(coordinator.lock_path),
                    holder=coordinator.metadata_path,
                    generation=writer_lease._commit_generation_path(manager.config.state_dir, self.root)))
            if refused is not None:
                self.heard(refused)
                raise _Passed(refused)
        return store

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
        self, owners: tuple[str, ...], asked: Iterable[str] = (), files: object = None, *, seconds: float | None = None,
    ) -> dict[str, dict[str, Any]]:
        """What the core plans from, with the places of the pages that it ``asked`` for. ``files`` is this save's walk
        (`save_state.walk`), where it has made one. ``seconds`` is how long a save waits for it."""
        return self._kept_in_time(lambda view: self._kept.at(view, owners, asked, files), seconds)

    def with_places(
        self, stated: dict[str, Any], asked: Iterable[str], *, seconds: float | None = None,
    ) -> dict[str, Any] | None:
        """``stated`` with the places of the pages that the core ``asked`` for, or None where all of it is old."""
        return self._kept_in_time(lambda view: self._kept.with_places(view, stated, asked), seconds)

    def _kept_in_time(self, read_it: Callable[[StoreSnapshot], _Read], seconds: float | None) -> _Read:
        from .governance import principal
        from .vault_store import read

        def of_the_vault() -> _Read:
            # Whatever one request may see, the state is the vault's own, because the next request uses it too.
            with principal.request_scope(principal.owner_principal(surface="library")), \
                    read.snapshot(self.root, join_request=False) as view:
                return read_it(view)

        return _in_time(of_the_vault, seconds)

    def places(self, paths: list[str]) -> dict[str, Any]:
        """The places of the pages that the core asks for while it plans a save, or while it writes one."""
        from .governance import principal
        from .vault_store import read

        with principal.request_scope(principal.owner_principal(surface="library")), \
                read.snapshot(self.root, join_request=False) as view:
            return self._kept.places(view, paths)

    def saved(self) -> None:
        """The vault changed, so read again what went stale for the commands that go to the core."""
        if any(map(is_on, commands())):
            self._stale.set()

    def _keep_fresh(self) -> None:
        while True:
            self._stale.wait()
            time.sleep(_FOLLOWED_SECONDS)
            self._stale.clear()
            try:
                self.state(tuple({owner for command in commands() if is_on(command) for owner in _PORTED[command]}))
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
    route: Route, public: str, asked: Iterable[str] = (), call: Mapping[str, Any] | None = None, files: object = None,
    *, seconds: float | None = None,
) -> dict[str, Any]:
    """What the core plans this command's save from, with the places of the pages that it ``asked`` for.

    ``call`` is the save's own arguments, for the state that depends on them. A save waits ``seconds`` for the state of the
    vault, or `STATE_SECONDS`. The state of a collection is read from its own rows and files, and has no bound.
    The vault's state is the same for every caller. What an answer says in the words of its caller's surface is added here,
    in the request, because only the request knows its surface."""
    from . import save_state_notes, save_state_records

    if "record" not in (owners := _PORTED[public]):
        stated = route.state(owners, asked, files, seconds=STATE_SECONDS if seconds is None else seconds)
        if "note" in stated:
            stated["note"].update(save_state_notes.missing())
        return stated

    return save_state_records.state(route.root, plans="plans" in owners, call=call)


def _meant(command: Any, arguments: Mapping[str, Any]) -> str:
    """The public command that a call counts for which no tool can spell: the one whose operation it selects."""
    tools, carried = public_surface.public_surface().tools, _CARRIED[command.name]
    selected = (public for public in carried if public in tools for route in tools[public].routes
                if route.command == command.name and route.when.items() <= arguments.items())
    return next(selected, carried[0])


def _operation(public: str, wire: Mapping[str, Any]) -> str | None:
    """What a call asks of a command that has several operations, by its name in `_ACCEPTED`."""
    if public == "edit_note":  # an edit through `observe_memory` is spelled as one of these too
        action = wire.get("action")
        return f"{action} {wire.get('position') or 'append'}" if action == "replace_section" else action
    if public == "add_record":
        return "new_collection" if wire.get("new_collection") else "row"
    return "status" if wire.get("status") is not None else "changes"


def run(
    manager: LeaseManager, command: Any, injected: tuple[Any, ...], arguments: dict[str, Any],
    *, key: str | None, public_key: str | None,
) -> tuple[Any, dict[str, Any] | None]:
    """The result of the command's leaf, and the save's terminal where the core made the save."""
    carried = _CARRIED.get(command.name, ())
    if not any(map(is_on, carried)):
        return command.leaf(*injected, **arguments), None
    tool, wire = public_surface.spelled(command, arguments)
    is_grouped = tool == public_surface.DOORS["write"]
    public = _OPERATIONS.get(wire["operation"]) if is_grouped else tool or _meant(command, arguments)
    if public not in carried or not is_on(public):  # another operation of the grouped command
        return command.leaf(*injected, **arguments), None
    root = Path(injected[0]).resolve()
    holder = _FILED.get(public) if tool is not None and wire.get("files") else None
    with nullcontext() if holder is None else holder(manager, root, wire) as filed:
        token, began = save_protocol.new_token(), time.perf_counter()
        try:
            if tool is None or filed is not None and filed.state is None:
                raise _Passed("args_unported")
            if public in _ACCEPTED and _operation(public, wire) not in _ACCEPTED[public]:
                raise _Passed("operation_unproven")
            terminal = _save(manager, root, public, wire, token, key=key, public_key=public_key,
                             file=None if filed is None else filed.state)
        except _Passed as passed:
            metrics.inc_counter(SAVES_METRIC, {"command": public, "by": "python", "reason": str(passed)})
            metrics.observe_duration_ms(HANDED_BACK_METRIC, (time.perf_counter() - began) * 1000, {"command": public})
        else:
            try:
                if filed is not None:
                    filed.follow(terminal)
                elif public == "save_source":
                    _advise_text(root, wire, terminal)
            except save_protocol.FAILED as error:
                logger.warning("Could not finish advice for a committed save (%s).", type(error).__name__)
            return terminal["leaf_result"], terminal
        # A claim that holds the token needs a commit that says `saved` for it. Any other claim keeps what is bound for
        # it: over that, a commit would speak for a token that nothing names, and its caller would hear that nothing was
        # saved.
        held = key is not None and manager.idempotency.holds(key, token)
        with save_settle.serving(token if held else None):
            return command.leaf(*injected, **arguments), None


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
    *, key: str | None, public_key: str | None, file: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The terminal of a save that the core committed. Raises `_Passed` while this process may still save instead."""
    try:
        request = _request(manager, root, public, token, wire, key=key, public_key=public_key)
    except _Passed:
        raise
    except save_protocol.FAILED as error:  # the core knows nothing of this save yet, so it is served here
        logger.warning("a save could not be put to the save core (%s)", type(error).__name__,
                       exc_info=logger.isEnabledFor(logging.DEBUG))
        raise _Passed("error") from None
    route, frame, stands = request
    if file is not None:
        frame["state"] = {**frame["state"], "file": file}
    confirm: Callable[[int], str | None] = partial(_unless_moved, partial(_confirm, manager, root), stands)
    made: list[Any] = []
    reply = _ask(route, public, dict(wire), token, frame, confirm, partial(save_place.place, root, made))
    route.heard(reply.reason)
    if reply.skew is not None:
        logger.warning("the save core gave a save back, because the state does not fit: %s", reply.skew)
    if reply.status == save_protocol.UNSETTLED or (
            reply.status != save_protocol.SAVED and save_settle.stands(root, token)):
        settled = save_settle.settle(root, token, made)
        reply = save_protocol.SaveReply(save_protocol.SAVED, None, terminal=settled.result, intents=settled.intents) \
            if settled.saved else save_protocol.SaveReply(save_protocol.REFUSED, reply.reason)
    if reply.status != save_protocol.SAVED:
        assert key is not None
        manager.idempotency.core_refused(key)
        raise _Passed(reply.reason or reply.status)
    metrics.inc_counter(SAVES_METRIC, {"command": public, "by": "core"})
    if "turn_ms" in reply.timings:
        metrics.observe_duration_ms(TURN_METRIC, reply.timings["turn_ms"], {"command": public})
    return save_door.follow_saved(root, reply)


def _ask(
    route: Route, public: str, wire: dict[str, Any], token: str, frame: dict[str, Any],
    confirm: Callable[[int], str | None], place: save_protocol.Place,
) -> save_protocol.SaveReply:
    """The core's reply, once it has the place of each page that it needs. A core that names a page has saved nothing."""
    until, named = time.monotonic() + BUDGET_MS / 1000, set[str]()
    ask = partial(route.client.save, public, wire, token=token, confirm=confirm, place=place, places=route.places)

    def left() -> float:
        return max(until - time.monotonic(), 0.0)

    reply = ask(budget_ms=BUDGET_MS, **frame)
    for _ in range(_ASKS_AGAIN):
        # A page that is named once more has no place, so asking again would not end.
        if reply.reason != save_protocol.UNPLACED or named.issuperset(reply.unplaced):
            break
        named.update(reply.unplaced)
        try:
            stated = frame["state"]
            # What a row is planned from has no places, so all of it is read again.
            placed = route.with_places(stated, reply.unplaced, seconds=left()) if "inputs" in stated else None
            if placed is None:
                held = {name: part for name, part in stated.items() if name == "file"}
                placed = {**_state(route, public, reply.unplaced, wire, seconds=left()), **held}
            frame = {**frame, "state": placed}
        except save_protocol.FAILED as error:  # the token is free, so the save is served here
            logger.warning("the places of a save's pages could not be read (%s)", type(error).__name__,
                           exc_info=logger.isEnabledFor(logging.DEBUG))
            break
        if (budget := int(left() * 1000)) <= 0:
            break
        reply = ask(budget_ms=budget, **frame)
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


def _python_refuses(root: Path, owners: tuple[str, ...], files: object) -> str | None:
    """Why Python refuses every such save as things stand, whatever its page is, or None. The core knows none of these
    reasons, so each one is asked of the function by which Python's own save refuses. ``files`` is this save's walk."""
    from . import activation_manifest, semantic_contract
    from .governance import catalog_publication

    # Python's save of Evidence reads no manifest, and a corpus only for a vault whose catalog refused already.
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
    # Elsewhere Python builds a corpus that is missing, and refuses nothing.
    if semantic_contract.refuses_build(root):
        try:
            semantic_contract.require_corpus(root, files)
        except OpError as error:
            if error.code != "MUTATION_WARMING":
                raise
            return "corpus_warming"
    return None


@contextmanager
def _claim_holds(manager: LeaseManager, key: str, token: str) -> Iterator[None]:
    """Write ``token`` into the save's claim while the body reads what the save needs, and end once the claim holds it.

    The write waits for the disk, and the reads do not need it. The core hears of the save only after both. A body that
    fails has told the core nothing, so this process may save, once the claim is written and says so."""
    written = Future[bool]()

    def write() -> None:
        try:
            written.set_result(manager.idempotency.ask_core(key, token))
        except BaseException as error:  # noqa: BLE001 -- the save that waits raises it
            written.set_exception(error)

    threading.Thread(target=Context().run, args=(write,), name="save-core-claim", daemon=True).start()
    try:
        yield
    except BaseException:
        if written.exception() is None and written.result():
            manager.idempotency.core_refused(key)
        raise
    if not written.result():
        raise _Passed("claimed_before")


def _request(
    manager: LeaseManager, root: Path, public: str, token: str, wire: Mapping[str, Any], *,
    key: str | None, public_key: str | None,
) -> tuple[Route, dict[str, Any], Callable[[], bool]]:
    """The route of this save and what it tells the core, once the save's claim holds ``token``.

    The third part tells whether the command is still open as it was then, and of a row whether what its state was read
    from beside the store is still the same."""
    from . import (
        access,
        save_state,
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
    if access.indexable_filter(root)[1] is not None:
        # No name, title or link leads to a page in an excluded folder, and the core reads them over every page of the
        # store. The engine reads nothing from such a vault either.
        raise _Passed("excluded_pages")
    with _claim_holds(manager, key, token):
        # A large vault is walked once for a save. The walk comes before all that is read, so a file that changes after
        # it has another stat at the next save.
        files = None if "record" in _PORTED[public] else save_state.walk(root)
        if refusal := _python_refuses(root, _PORTED[public], files):
            raise _Passed(refusal)
        try:
            row_stands = save_state_records.watch(root) if "record" in _PORTED[public] else None
            state = _state(route, public, call=wire, files=files)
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
    try:
        # A queued save that stops after this point is settled by its claim's token, and never sent as a new one.
        write_intake.mark_replay_reached_commit()
    except Exception:
        manager.idempotency.core_refused(key)
        raise

    def stands() -> bool:
        return save_rebuild.activation(root, public) == opening and _is_open(root, public, opening) \
            and (row_stands is None or row_stands())

    return route, {"principal": who_frame, "given": given, "store": store, "digests": digests, "state": state,
                   "write_root": root}, stands


def read_ahead(vault_root: Path) -> None:
    """A service began: read what the core's first save needs, which that save would else read from the start."""
    if any(map(is_on, commands())):
        with suppress(_Passed):  # without an engine every save stays in Python
            _route(Path(vault_root).resolve()).saved()


def committed(vault_root: Path | None) -> None:
    """A command of this process committed: once its reply is kept, read again what the core's next save needs."""
    if not _ROUTES or vault_root is None:
        return
    route = _ROUTES.get(Path(vault_root).resolve())
    if route is not None:
        from . import writer_lease

        writer_lease.defer_until_terminal_persisted(lambda: route.saved() or [])


def status() -> dict[str, Any]:
    """For each command: whether it is on here, and the saves by writer that the serving process kept at ``as_of``. The
    reason of ``not_open`` says that no setting switches the command on. ``turn_ms`` says how long the core held the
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
    shown: dict[str, dict[str, Any]] = {command: _setting(command) for command in commands()}
    if as_of is not None:
        for found in shown.values():
            found.update(core=0, python={}, turn_ms=None, handed_back_ms=None)
        # Another release may have counted a command that this one does not send.
        ours = [entry for kind in ("counters", "histograms") for entry in kept.get(kind, ())
                if entry["name"] in (SAVES_METRIC, TURN_METRIC, HANDED_BACK_METRIC) and entry["labels"]["command"] in shown]
        for entry in ours:
            found, labels = shown[entry["labels"]["command"]], entry["labels"]
            if entry["name"] != SAVES_METRIC:
                shares = entry["buckets"], kept["bucket_bounds_ms"]
                found["turn_ms" if entry["name"] == TURN_METRIC else "handed_back_ms"] = {
                    "saves": entry["count"], "mean": round(entry["sum"] / entry["count"], 1),
                    "p50_below": _bound(*shares, 0.5), "max_below": _bound(*shares, 1.0)}
            elif labels["by"] == "core":
                found["core"] = entry["value"]
            else:
                found["python"][labels["reason"]] = entry["value"]
    return {"as_of": as_of, "commands": shown}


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
        said.append(f"{command}: {state}, {counts}" + (f" ({why})" if why else "") + later)
    return said


def _bound(buckets: list[int], bounds: list[float], share: float) -> float | None:
    """The bucket bound that this share of the saves stays within. None is above every bound."""
    seen = 0
    for count, bound in zip(buckets, bounds, strict=False):  # the last bucket has no bound
        seen += count
        if seen >= share * sum(buckets):
            return bound
    return None
