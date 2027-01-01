"""How many tool calls were done, by client, kind of call and outcome, as day totals that survive a restart.

Each call of a caller is counted once, as ``done``, ``partial``, ``preview``, ``accepted``, ``not_done`` or
``unknown``. The outcome is read from what the call's own work returned (``run``), before the reply is shortened
(``note_save``), and the surface that answers the call adds it (``labels``, ``add``).

A total holds the day, the client, the tool, its operation, the outcome and the refusal code, and nothing else. No row
stands for one call, and no total names a person, a sign-in, a page or a question. The client is one of a closed set.
What a sign-in registered decides it first. A client that cannot be told apart is ``other``, never a guess.

Counting never fails a call and never waits for the disk: a call adds to a dictionary, and one background thread adds
the sums to a SQLite file in this vault's own state folder. Each write adds to what the file holds, so parallel
processes and a restart never lower a total. A process that is killed loses at most about one second of counts.
"""

from __future__ import annotations

import atexit
import datetime as dt
import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache, partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import bootstrap_core

log = logging.getLogger(__name__)

DONE, PARTIAL, PREVIEW = "done", "partial", "preview"  # nosemgrep: ep-word-set -- the closed outcomes the spec fixes.
ACCEPTED, NOT_DONE, UNKNOWN = "accepted", "not_done", "unknown"  # nosemgrep: ep-word-set -- the closed outcomes the spec fixes.
OUTCOMES = (DONE, PARTIAL, PREVIEW, ACCEPTED, NOT_DONE, UNKNOWN)

CLAUDE_AI, CLAUDE_CODE, CHATGPT = "claude-ai", "claude-code", "chatgpt"  # nosemgrep: ep-word-set -- the closed client labels the spec fixes.
CODEX, CLI, OTHER = "codex", "cli", "other"  # nosemgrep: ep-word-set -- the closed client labels the spec fixes.

#: The public counter: the tool and the outcome alone, because `/metrics.json` asks for no sign-in.
COUNTER = "evermatter_tool_outcomes_total"

SIDECAR_NAME = ".call-outcomes.sqlite"
#: A day's totals are removed once the day is this many days old.
RETENTION_DAYS = 400
#: How long a count waits in memory before it is written. A process that is killed loses at most this.
FLUSH_SECONDS = 1.0
#: The most series that one day, or the memory of a process whose file cannot be written, holds. Beyond it a new
#: series counts under its outcome alone.
MAX_SERIES = 5_000
#: The most rows that one reply of the owner's read lists.
MAX_ROWS = 200
DEFAULT_DAYS = 7
_BUSY_SECONDS = 1.0

# --------------------------------------------------------------------------- the outcome of one call


@dataclass(slots=True)
class Seen:
    """What is known of one call while it runs. The threads of the call share this object."""

    root: Path | None
    tool: str
    sent: Mapping[str, Any] = field(default_factory=dict)
    command: Any = None
    writes: bool = False
    outcome: str | None = None
    code: str | None = None
    #: The outcome of this call's own save, read before its reply was shortened.
    saved: str | None = None
    left_out: bool = False
    counted: bool = False


_SEEN: ContextVar[Seen | None] = ContextVar("evermatter_call_outcome", default=None)


@contextmanager
def watching(root: Path | None, tool: str, sent: Mapping[str, Any] | None = None) -> Iterator[Seen]:
    """Watch the one call that runs inside. The surface that opened this counts it."""
    seen = Seen(root, tool, sent if isinstance(sent, Mapping) else {})
    token = _SEEN.set(seen)
    try:
        yield seen
    finally:
        _SEEN.reset(token)


def current() -> Seen | None:
    return _SEEN.get()


def run(invoke: Callable[..., Any], command: Any, *args: Any, **kwargs: Any) -> Any:
    """`invoke(command, ...)`, with its outcome noted for the call that is watched. It returns and raises the same."""
    seen = _SEEN.get()
    if seen is None:
        return invoke(command, *args, **kwargs)
    _begin(seen, command, kwargs)
    try:
        result = invoke(command, *args, **kwargs)
    except BaseException as error:
        _note(seen, partial(_of_error, seen, error))
        raise
    _note(seen, partial(_of_result, seen, command, kwargs, result))
    return result


def note_save(command: Any, stored: Any) -> None:
    """Read a save's outcome from its full stored result, before the reply drops parts of it."""
    seen = _SEEN.get()
    if seen is None or seen.command is not command:
        return  # a replay of the queue, or a save that the watched call sent on its own account
    try:
        seen.saved = _of_write(command, seen.sent, stored)
    except Exception:  # noqa: BLE001 - counting never changes a save
        log.debug("a save's outcome could not be read", exc_info=True)


def note_left_out() -> None:
    """The read that runs answers without something that it was asked for, such as a column that does not exist."""
    seen = _SEEN.get()
    if seen is not None:
        seen.left_out = True


def _begin(seen: Seen, command: Any, kwargs: Mapping[str, Any]) -> None:
    from . import commands

    seen.command, seen.sent = command, kwargs
    seen.outcome = seen.code = seen.saved = None
    seen.left_out = False
    try:
        seen.writes = not commands.invocation_is_read_only(command, kwargs) or commands.invocation_writes_outside_writer(
            command, kwargs)
    except Exception:  # noqa: BLE001 - a selector that the registry does not know; the call itself refuses it
        seen.writes = not getattr(command, "read_only", False)


def _note(seen: Seen, read: Callable[[], str]) -> None:
    try:
        seen.outcome = read()
    except Exception:  # noqa: BLE001 - counting never changes a call
        seen.outcome = UNKNOWN
        log.debug("the outcome of a call could not be read", exc_info=True)


def _of_error(seen: Seen, error: BaseException) -> str:
    """The outcome of a call that its work refused. An error that names no refusal leaves a write in doubt."""
    code, details = getattr(error, "code", None), getattr(error, "details", None)
    if not isinstance(code, str):
        code = str(error).partition(":")[0]
        code = code if _CODE.fullmatch(code) else None
    seen.code = code or ""
    if not seen.writes:
        return NOT_DONE
    details = details if isinstance(details, Mapping) else {}
    if details.get("committed") is True or code == _COMMITTED:
        return PARTIAL if details.get("unapplied") else DONE
    if "committed" in details:
        return UNKNOWN if details["committed"] is None else NOT_DONE
    if details.get("status") == "uncertain" or code == _UNCONFIRMED or (code or "").endswith(_NOT_KNOWN):
        return UNKNOWN
    return NOT_DONE if code or isinstance(error, (ValueError, TypeError)) else UNKNOWN


def _of_result(seen: Seen, command: Any, kwargs: Mapping[str, Any], result: Any) -> str:
    from . import commands

    if commands.invocation_previews_write(command, kwargs):
        return PREVIEW
    if not seen.writes:
        # What a read found may speak of a failed save or a refused page. The read itself is done.
        return PARTIAL if seen.left_out else DONE
    if seen.saved is not None and not commands.invocation_writes_outside_writer(command, kwargs):
        return seen.saved
    return _of_write(command, kwargs, result)


def _of_write(command: Any, kwargs: Mapping[str, Any], result: Any) -> str:
    """The outcome that the result of a write states."""
    from . import commands, maintenance_jobs, mutation_terminal

    if not isinstance(result, Mapping):
        return UNKNOWN
    leaf = result["leaf_result"] if mutation_terminal.is_canonical_terminal(result) else result
    leaf = leaf if isinstance(leaf, Mapping) else {}
    if command.name == "capture_source" and kwargs.get("fetch_link"):
        return _of_fetch(leaf)
    if result.get("state") == "needs_review" or leaf.get("validate_only") is True:
        return PREVIEW
    if result.get("state") == "queued" and isinstance(result.get("queued_write"), Mapping):
        return ACCEPTED
    if leaf.get("run_id") and leaf.get("state") == maintenance_jobs.RUNNING:
        return ACCEPTED
    committed = result.get("committed", leaf.get("committed"))
    if result.get("success") is False or result.get("ok") is False:
        return DONE if committed is True else UNKNOWN if committed is None and "committed" in result else NOT_DONE
    if committed is None and ("committed" in result or "committed" in leaf):
        return UNKNOWN
    if isinstance(stopped := leaf.get("stopped"), Mapping):
        # A batch that stopped keeps the steps before the stop.
        return PARTIAL if leaf.get("mutated") is not False else UNKNOWN if stopped.get("committed") is None else NOT_DONE
    if command.name != "transfer_artifact" and commands.invocation_issues_ticket(command, kwargs):
        return ACCEPTED  # the file that the save waits for has not arrived
    parts = [part for name in ("files", "results") for part in _mappings(leaf.get(name))]
    failed = sum(part.get("outcome") == "failed" for part in parts)
    if failed:
        return NOT_DONE if failed == len(parts) else PARTIAL
    return PARTIAL if mutation_terminal.left_input_out(result) else DONE


def _mappings(value: Any) -> Iterable[Mapping[str, Any]]:
    return [one for one in value if isinstance(one, Mapping)] if isinstance(value, (list, tuple)) else ()


def _of_fetch(reply: Mapping[str, Any]) -> str:
    from . import link_acquisition as link

    outcome = reply.get("outcome")
    if outcome in (link.REFUSED, link.FAILED):
        return NOT_DONE
    if outcome == link.STILL_WORKING or isinstance(reply.get("queued_write"), Mapping):
        return ACCEPTED
    if outcome in (link.SAVED, link.ALREADY_SAVED, link.SAVED_TEXT_ONLY):
        return DONE
    return PARTIAL if outcome == link.SAVED_LINK_ONLY else UNKNOWN


# --------------------------------------------------------------------------- the labels

#: A refusal code as the product spells it: words of capitals joined by underscores.
_CODE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
_MAX_LABEL = 64
_COMMITTED = "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"
_UNCONFIRMED = "MUTATION_ACKNOWLEDGEMENT_PENDING"
_NOT_KNOWN = "OUTCOME_UNKNOWN"


@lru_cache(maxsize=1)
def _operations() -> dict[str, tuple[str, frozenset[str]]]:
    """Each command that has operations: the argument that selects one, and the values that the registry knows."""
    from .governance import egress

    return {command: (selector, frozenset(values)) for (command, selector), values in egress.selector_registry().items()}


@lru_cache(maxsize=1)
def _commands() -> dict[str, Any]:
    from . import commands

    return {name: command for command in commands.PRODUCT_COMMANDS for name in (command.name, command.public_name)}


def _kind(seen: Seen) -> tuple[str, str]:
    """The tool and the operation of a call, each from the product's own registry. A call over MCP counts under the tool
    that the client named, which says by itself what was asked."""
    from . import commands, public_tools

    command = seen.command or _commands().get(seen.tool)
    if command is None:
        return OTHER, ""
    tool = seen.tool if seen.tool in public_tools.TOOLS else command.public_name
    selector, known = _operations().get(command.name, (None, frozenset()))
    if selector is None:
        return tool, ""
    asked = commands._resolved_invocation_selector(command, dict(seen.sent), selector)  # noqa: SLF001 - the one resolver
    if not isinstance(asked, str):
        return tool, ""
    return tool, asked if asked in known else OTHER


def _code_label(code: str | None, sent: Any) -> str:
    """The refusal code, or `other` for one that is no code of the product or that the caller itself sent."""
    if not code:
        return ""
    if len(code) > _MAX_LABEL or _CODE.fullmatch(code) is None or _holds(sent, code):
        return OTHER
    return code


def _holds(value: Any, text: str) -> bool:
    if isinstance(value, str):
        return text in value
    if isinstance(value, Mapping):
        return any(_holds(one, text) for pair in value.items() for one in pair)
    return isinstance(value, (list, tuple)) and any(_holds(one, text) for one in value)


# --------------------------------------------------------------------------- the client

#: The hosts that only one product's sign-in returns to.
_SIGN_IN_HOSTS = {"claude.ai": CLAUDE_AI, "claude.com": CLAUDE_AI, "chatgpt.com": CHATGPT}  # nosemgrep: ep-word-dict -- the closed hosts of the two chat apps.
#: The client documents of one vendor that share a host.
_DOCUMENTS = {  # nosemgrep: ep-word-dict -- the closed addresses of these client documents.
    "https://claude.ai/oauth/claude-code-client-metadata": CLAUDE_CODE,
    "https://claude.ai/oauth/mcp-oauth-client-metadata": CLAUDE_AI,
}
_LOOPBACK = ("localhost", "127.0.0.1", "::1")  # nosemgrep: ep-word-set -- the closed loopback hosts.
_ON_COMPUTER = "on-computer"
#: What each product calls itself, whole and exact. A name that only resembles one of these names nobody.
_NAMES = {  # nosemgrep: ep-word-dict -- the closed wire names by which these clients announce themselves.
    "claude.ai": CLAUDE_AI, "claude": CLAUDE_AI, "claude-ai": CLAUDE_AI, "claude-user": CLAUDE_AI,
    "anthropic/claudeai": CLAUDE_AI,
    "claude-code": CLAUDE_CODE, "claude code": CLAUDE_CODE,
    "chatgpt": CHATGPT,
    "codex": CODEX, "codex-mcp-client": CODEX, "codex_cli_rs": CODEX,
}


def registered_client(client_id: str, redirect_uris: Iterable[Any]) -> str | None:
    """The client that a sign-in's registration proves, or None when it proves nothing.

    `other` is a service that is neither chat app. `_ON_COMPUTER` is a program that runs on a person's own computer,
    because its sign-in returns there: a chat app's sign-in never does.
    """
    if client_id in _DOCUMENTS:
        return _DOCUMENTS[client_id]
    host = urlsplit(client_id).hostname if client_id.startswith("https://") else None
    if host is not None and _SIGN_IN_HOSTS.get(host) == CHATGPT:
        return CHATGPT
    addresses = [urlsplit(str(address)) for address in redirect_uris]
    if not addresses:
        return None if host is None or host in _SIGN_IN_HOSTS else OTHER
    if any(address.hostname in _LOOPBACK or address.scheme != "https" for address in addresses):
        return _ON_COMPUTER
    found = {_SIGN_IN_HOSTS.get(address.hostname or "", OTHER) for address in addresses}
    return found.pop() if len(found) == 1 else OTHER


def _named(name: str | None) -> str | None:
    """The client of a name that it gives itself, with or without a version behind a slash."""
    if not name:
        return None
    spelled = name.strip().casefold()
    return _NAMES.get(spelled) or _NAMES.get(spelled.partition("/")[0].rstrip())


def _signed_in() -> str | None:
    """The client that this request's verified sign-in names."""
    from . import cloud_cell, cloud_origin
    from .governance import principal

    if not cloud_cell.cloud_mode_enabled():
        found = getattr(principal._verified_access_token(), "_registered_client", None)  # noqa: SLF001 - the one reader
        return found if isinstance(found, str) else None
    # The gateway signs the client's address and writes its name beside it, as `cloud_origin.openai_app` reads them.
    request = cloud_origin.current()
    found = registered_client(request.origin.client_id or "", ()) if request is not None else None
    return found or _named(cloud_origin._gateway_client())  # noqa: SLF001 - the one reader


def client_of(name: str | None) -> str:
    """The client label of this request: what its sign-in registered, else the name it gave, else `other`."""
    try:
        signed_in, named = _signed_in(), _named(name)
        if signed_in == _ON_COMPUTER:
            return named if named in (CLAUDE_CODE, CODEX) else OTHER
        return signed_in or named or OTHER
    except Exception:  # noqa: BLE001 - a client that cannot be read cannot be told apart
        return OTHER


# --------------------------------------------------------------------------- the counting


def labels(seen: Seen | None, *, client: str, refusal: str | None = None, replied: bool = True) -> dict[str, str] | None:
    """What the count of this call holds, once: None for a call that is counted already or watched by nobody.

    `refusal` is the code that the surface answered with. `replied` is false
    when the caller left, or the surface failed, before a reply.
    """
    if seen is None or seen.counted:
        return None
    seen.counted = True
    try:
        return _labels(seen, client, refusal, replied)
    except Exception:  # noqa: BLE001 - counting never fails a call
        log.debug("a call was not counted", exc_info=True)
        return None


def _labels(seen: Seen, client: str, refusal: str | None, replied: bool) -> dict[str, str]:
    outcome = seen.outcome
    if refusal is not None and seen.code is None:
        # The work returned and the reply was refused, or the call was refused before its work.
        outcome = NOT_DONE if outcome is None or not seen.writes else UNKNOWN
    elif outcome is None:
        if not replied or seen.writes:
            outcome = UNKNOWN
        else:
            # A receipt that its own short path delivered is done. A read that its deadline answered is a part.
            outcome = DONE if seen.command is None else PARTIAL
    tool, operation = _kind(seen)
    return {"client": client, "tool": tool, "operation": operation, "outcome": outcome,
            "code": _code_label(refusal or seen.code, seen.sent)}


@contextmanager
def command_line(root: Path, command: Any, sent: Mapping[str, Any]) -> Iterator[None]:
    """Count the one command that the command line runs inside, or none for a call that is watched already."""
    if _SEEN.get() is not None:
        yield
        return
    with watching(root, command.name, sent) as seen:
        refusal = None
        try:
            yield
        except BaseException as error:
            refusal = str(getattr(error, "code", ""))
            raise
        finally:
            add(root, labels(seen, client=CLI, refusal=refusal))


_LOCK = threading.Lock()
_WRITING = threading.Lock()
#: (file, vault) -> {(day, client, tool, operation, outcome, code): calls}
_pending: dict[tuple[Path, Path], dict[tuple[str, ...], int]] = {}
_wake = threading.Event()
_writer: threading.Thread | None = None
_failing = False
_swept: set[tuple[Path, str]] = set()


def add(root: Path | None, counted: Mapping[str, str] | None) -> None:
    """Add one call to today's totals of this vault. It never raises and never waits for the disk."""
    if root is None or not counted:
        return
    try:
        _add(Path(root), counted)
    except Exception:  # noqa: BLE001 - counting never fails a call
        log.debug("a call was not counted", exc_info=True)


def _add(root: Path, counted: Mapping[str, str]) -> None:
    values = tuple(str(counted[name]) for name in ("client", "tool", "operation", "outcome", "code"))
    if values[3] not in OUTCOMES or any(len(value) > _MAX_LABEL for value in values):
        return
    key, path = (_today().isoformat(), *values), _path(root)
    with _LOCK:
        _merge(_pending.setdefault((path, root), {}), key, 1)
        _start()
    _wake.set()


def _merge(series: dict[tuple[str, ...], int], key: tuple[str, ...], calls: int) -> None:
    if key not in series and len(series) >= MAX_SERIES:
        key = _folded(key)
    series[key] = series.get(key, 0) + calls


def _folded(key: tuple[str, ...]) -> tuple[str, ...]:
    return (key[0], OTHER, OTHER, "", key[4], "")


def _today() -> dt.date:
    return dt.datetime.now(dt.UTC).date()


def _path(root: Path) -> Path:
    from . import state_paths

    return _state_folder(root, state_paths.state_store_root()) / SIDECAR_NAME


@lru_cache(maxsize=64)
def _state_folder(root: Path, _state_root: Path) -> Path:
    # Resolving the folder checks it on the disk, so each vault pays for it once, not once for each call.
    from . import state_paths

    return state_paths.vault_state_dir(root)


def _start() -> None:
    global _writer
    if _writer is None:
        atexit.register(flush)
    if _writer is None or not _writer.is_alive():
        _writer = threading.Thread(target=_write_on, name="evermatter-call-outcomes", daemon=True)
        _writer.start()


def _write_on() -> None:
    pause = threading.Event()
    while True:
        _wake.wait()
        pause.wait(FLUSH_SECONDS)
        _wake.clear()
        flush()


def flush() -> bool:
    """Write every count that waits. What cannot be written waits on, and the owner's read says so."""
    global _failing
    written = True
    with _WRITING:
        with _LOCK:
            batches = list(_pending.items())
            _pending.clear()
        for (path, root), series in batches:
            try:
                totals = _write(path, root, series)
            except Exception as error:  # noqa: BLE001 - counting never stops the service
                written = False
                with _LOCK:
                    waiting = _pending.setdefault((path, root), {})
                    for key, calls in series.items():
                        _merge(waiting, key, calls)
                if not _failing:
                    log.warning("the counts of calls could not be written; they wait in memory: %s", type(error).__name__)
            else:
                _publish(totals)
        _failing = not written
    return written


def _connect(path: Path, root: Path) -> sqlite3.Connection:
    if not path.parent.is_dir():
        from . import state_paths

        if state_paths.vault_state_dir(root) != path.parent:
            raise OSError("the state folder of these counts is not this process's own any more")
        state_paths.ensure_vault_state_dir(root)
    new = not path.exists()
    connection = sqlite3.connect(path, timeout=_BUSY_SECONDS)
    try:
        if new:
            connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS calls (day TEXT, client TEXT, tool TEXT, operation TEXT, outcome TEXT, code TEXT, "
            "calls INTEGER NOT NULL, PRIMARY KEY (day, client, tool, operation, outcome, code)) WITHOUT ROWID")
        # The public counter's own totals: no removal of an old day lowers them.
        connection.execute(
            "CREATE TABLE IF NOT EXISTS totals (tool TEXT, outcome TEXT, calls INTEGER NOT NULL, "
            "PRIMARY KEY (tool, outcome)) WITHOUT ROWID")
    except BaseException:
        connection.close()
        raise
    return connection


def _write(path: Path, root: Path, series: Mapping[tuple[str, ...], int]) -> list[tuple[str, str, int]]:
    """Add these counts to the file in one transaction, and return the totals of the public counter."""
    with closing(_connect(path, root)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        held: dict[str, int] = {}
        for key, calls in series.items():
            day = key[0]
            if day not in held:
                held[day] = connection.execute("SELECT count(*) FROM calls WHERE day = ?", (day,)).fetchone()[0]
            if held[day] + len(series) > MAX_SERIES and connection.execute(
                "SELECT 1 FROM calls WHERE day=? AND client=? AND tool=? AND operation=? AND outcome=? AND code=?", key,
            ).fetchone() is None:
                key = _folded(key)
            connection.execute(
                "INSERT INTO calls VALUES (?,?,?,?,?,?,?) ON CONFLICT DO UPDATE SET calls = calls + excluded.calls",
                (*key, calls))
            connection.execute(
                "INSERT INTO totals VALUES (?,?,?) ON CONFLICT DO UPDATE SET calls = calls + excluded.calls",
                (key[2], key[4], calls))
        today = _today()
        if (path, today.isoformat()) not in _swept:
            oldest = today - dt.timedelta(days=RETENTION_DAYS)
            connection.execute("DELETE FROM calls WHERE day < ?", (oldest.isoformat(),))
            _swept.add((path, today.isoformat()))
        return _totals(connection)


def _totals(connection: sqlite3.Connection) -> list[tuple[str, str, int]]:
    return connection.execute("SELECT tool, outcome, calls FROM totals").fetchall()


def _publish(totals: Iterable[tuple[str, str, int]]) -> None:
    from . import metrics

    for tool, outcome, calls in totals:
        metrics.raise_counter(COUNTER, {"tool": tool, "outcome": outcome}, calls)


def publish(root: Path) -> None:
    """Show the public counter as the file holds it, so that it goes on where the last process stopped."""
    try:
        with closing(_open_to_read(_path(Path(root)))) as connection:
            _publish(_totals(connection))
    except FileNotFoundError:
        return
    except Exception:  # noqa: BLE001 - a counter never stops the start of a service
        log.warning("the counts of calls could not be read at the start", exc_info=True)


def _open_to_read(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise FileNotFoundError(path.name)
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=_BUSY_SECONDS)


# --------------------------------------------------------------------------- the owner's read

SECTION = bootstrap_core.CALL_COUNTS_SECTION
_FORMS = f"{SECTION}, {SECTION}:YYYY-MM-DD for one day, or {SECTION}:YYYY-MM-DD..YYYY-MM-DD for a range, in UTC days"


def names_section(section: str) -> bool:
    return section == SECTION or section.startswith(f"{SECTION}:")


def _range(section: str) -> tuple[dt.date, dt.date]:
    asked = section.partition(":")[2]
    if section == SECTION:
        today = _today()
        return today - dt.timedelta(days=DEFAULT_DAYS - 1), today
    first, dots, last = asked.partition("..")
    try:
        start = dt.date.fromisoformat(first.strip())
        end = dt.date.fromisoformat(last.strip()) if dots else start
    except ValueError:
        raise ValueError(f"INVALID_CALL_COUNTS: {asked!r} is no day and no range of days. Use {_FORMS}.") from None
    if end < start:
        raise ValueError(f"INVALID_CALL_COUNTS: the range ends before it starts. Use {_FORMS}.")
    return start, end


def payload(vault_root: Path, section: str) -> dict[str, Any]:
    """The totals of a day or a range for the calling owner, by client, kind of call and outcome."""
    from .cli_ops import OpError
    from .governance.principal import OWNER_AUDIENCE, effective_principal

    who = effective_principal()
    if not who.resolved or who.audience_id != OWNER_AUDIENCE:
        raise OpError("CALL_COUNTS_OWNER_REQUIRED", "the counts of calls are for the owner only")
    start, end = _range(section)
    written = flush()
    try:
        with closing(_open_to_read(_path(Path(vault_root)))) as connection:
            since = connection.execute("SELECT min(day) FROM calls").fetchone()[0]
            found = connection.execute(
                "SELECT client, tool, operation, outcome, code, sum(calls) FROM calls WHERE day BETWEEN ? AND ? "
                "GROUP BY client, tool, operation, outcome, code", (start.isoformat(), end.isoformat())).fetchall()
    except FileNotFoundError:
        since, found = None, []
    except sqlite3.Error as error:
        raise OpError("CALL_COUNTS_UNAVAILABLE", "the counts of calls could not be read, so they are not known") from error
    return {SECTION: _report(start, end, since, found, written)}


def _report(start: dt.date, end: dt.date, since: str | None, found: Iterable[tuple], written: bool) -> dict[str, Any]:
    whole: dict[str, int] = {}
    clients: dict[str, dict[str, int]] = {}
    kinds: dict[tuple[str, str, str], dict[str, int]] = {}
    codes: dict[tuple[str, str, str], dict[str, int]] = {}
    for client, tool, operation, outcome, code, calls in found:
        kind = (client, tool, operation)
        for sums in (whole, clients.setdefault(client, {}), kinds.setdefault(kind, {})):
            sums[outcome] = sums.get(outcome, 0) + calls
        if code:
            of_kind = codes.setdefault(kind, {})
            of_kind[code] = of_kind.get(code, 0) + calls
    rows = sorted(kinds.items(), key=lambda row: (-sum(row[1].values()), row[0]))
    report: dict[str, Any] = {
        "user_summary": _sentence(start, end, whole),
        "from": start.isoformat(),
        "to": end.isoformat(),
        "counted_since": since,
        "total": _figures(whole),
        "by_client": [{"client": client, **_figures(sums)} for client, sums in sorted(
            clients.items(), key=lambda row: (-sum(row[1].values()), row[0]))],
        "by_kind": [
            {"client": kind[0], "tool": kind[1], **({"operation": kind[2]} if kind[2] else {}), **_figures(sums),
             **({"codes": dict(sorted(codes[kind].items()))} if kind in codes else {})}
            for kind, sums in rows[:MAX_ROWS]
        ],
        "reading": (
            "These are calls, not requests, and a repeated call counts again, so the share of calls that were done is at "
            "most the share of requests that succeeded the first time. `accepted` is a save or a job that was still "
            "waiting when its call ended; its end is not counted here. `unknown` is a call whose result could not be "
            "confirmed. `other` is a client that could not be told apart. Days are UTC days, and a day is removed after "
            f"{RETENTION_DAYS} days."),
    }
    if len(rows) > MAX_ROWS:
        report["kinds_not_shown"] = len(rows) - MAX_ROWS
    if not written:
        report["warning"] = "Some calls are counted but not written yet, so these totals are too low."
    return report


def _figures(sums: Mapping[str, int]) -> dict[str, Any]:
    calls = sum(sums.values())
    return {"calls": calls, **{outcome: sums[outcome] for outcome in OUTCOMES if outcome in sums},
            "done_percent": round(100 * sums.get(DONE, 0) / calls, 1) if calls else None}


def _sentence(start: dt.date, end: dt.date, whole: Mapping[str, int]) -> str:
    when = f"on {start}" if start == end else f"from {start} to {end}"
    calls = sum(whole.values())
    if not calls:
        return f"No call was counted {when}."
    share = _figures(whole)["done_percent"]
    return (f"{whole.get(DONE, 0):,} of {calls:,} calls {when} were done ({share}%). "
            "These are calls, not requests: a repeated call counts again.")
