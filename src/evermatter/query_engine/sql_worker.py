"""The process that compiles and runs a caller's SQL statement, and the parent's handle on it.

SQLite offers no bound on three costs of a statement: the compile of nested common table expressions, one
function call over a long value, and a sort's spill between two progress checks. A process does: the parent
waits for the worker under a wall-clock deadline and kills it past that, and the worker runs with its own
temporary directory and, where the platform has them, address-space and file-size limits.

The worker imports no store code, so it starts in a fraction of a second. It speaks JSON lines on its standard
streams, one reply per request, and never pickle: the parent must trust nothing that the worker sends.
The parent keeps every decision. It resolves relations, builds the copies and turns a worker's refusal into
the call's refusal; the worker only compiles and runs.
"""

from __future__ import annotations

import json
import math
import os
import queue
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path

from . import sql_policy as policy
from . import sql_totals
from .wire import wire_bytes

#: What the worker's address space may hold, beyond which allocation fails and the statement is refused.
ADDRESS_SPACE_BYTES = 1024 * policy.MIB
# Only Linux has verified enforcement of both limits. A platform exposing the constants is insufficient.
ENFORCES_LIMITS = sys.platform == "linux"
#: How long the parent waits past the call's own wall deadline for the worker's refusal before it kills the worker.
KILL_GRACE_SECONDS = 0.25
#: How long the parent waits for a killed worker to leave before it goes on.
TEARDOWN_SECONDS = 1.0
_POLL_SECONDS = 0.05
#: VM instructions between deadline checks inside one statement: about a millisecond of SQLite work.
PROGRESS_PERIOD = 200_000


class WorkerUnavailable(Exception):
    """The worker process could not start, so the call cannot run: a service fault, not a cost."""


class WorkerLimit(Exception):
    """The worker passed a bound that the parent enforces, or ended without a reply."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Worker:
    """One call's worker process, started on first use.

    The parent resolves relations and builds the copies, and the worker compiles and runs: ``call`` sends one
    request and waits for the reply under the call's wall deadline, then kills the worker if it has not answered.
    """

    def __init__(self, limits, deadline) -> None:
        self._limits = limits
        self._deadline = deadline
        self._directory: tempfile.TemporaryDirectory | None = None
        self._process: subprocess.Popen | None = None
        self._replies: queue.Queue = queue.Queue()
        self._reader: threading.Thread | None = None

    def __enter__(self) -> Worker:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    @property
    def directory(self) -> Path:
        """The call's private directory: the worker's temporary files go in its ``spill`` folder."""
        self._start()
        return Path(self._directory.name)

    def _start(self) -> None:
        if self._process is not None:
            return
        self._directory = tempfile.TemporaryDirectory(prefix="evermatter-sql-")
        spill = Path(self._directory.name) / "spill"
        spill.mkdir()
        # The worker gets no environment of the service: it holds no credential and reads no setting.
        env = {name: os.environ[name] for name in ("SYSTEMROOT", "LD_LIBRARY_PATH") if name in os.environ}
        env.update(PYTHONPATH=str(Path(__file__).resolve().parents[2]), TMPDIR=str(spill), SQLITE_TMPDIR=str(spill),
                   TMP=str(spill), TEMP=str(spill))
        # A new session (POSIX) or process group (Windows, with no console window) lets the parent end the whole tree.
        isolation = ({"start_new_session": True} if os.name == "posix" else
                     {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                      | getattr(subprocess, "CREATE_NO_WINDOW", 0)})
        try:
            self._process = subprocess.Popen(
                [sys.executable, "-P", "-s", "-m", __spec__.name], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=env, cwd=self._directory.name, text=True, encoding="utf-8",
                bufsize=1, **isolation)
        except OSError as error:
            raise WorkerUnavailable(str(error)) from error
        self._reader = threading.Thread(target=self._read, args=(self._process.stdout,), daemon=True,
                                        name="sql-worker-reader")
        self._reader.start()
        from ..collection_store import connection as store_connection

        try:
            self.call("start", address_space=ADDRESS_SPACE_BYTES, file_bytes=self._limits.max_temp_bytes,
                      pragmas=list(store_connection.QUERY_MEMORY_PRAGMAS))
        except (WorkerLimit, RuntimeError) as error:
            # A worker that cannot start, or cannot import its module, is a service fault, not a cost of the statement.
            raise WorkerUnavailable(str(error)) from error

    def _read(self, stream) -> None:
        try:
            for line in stream:
                self._replies.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self._replies.put(None)
            # This thread owns the stream: closing it from another thread waits for the buffer lock that this
            # loop holds until the worker leaves, which a stuck worker never does.
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def call(self, method: str, **arguments) -> dict:
        """One request and its reply; the worker is killed and ``WorkerLimit`` raised when it passes the deadline."""
        if self._process is None:
            self._start()
        process = self._process
        # Charge the worker's CPU to the call's budget as its replies arrive, so one budget bounds the whole call.
        arguments.update(cpu_ms=max(0.0, self._deadline.cpu_ms - self._deadline.elapsed_ms()),
                         wall_ms=max(0.0, (self._deadline.wall_until() - time.monotonic()) * 1000))
        try:
            process.stdin.write(json.dumps({"method": method, "arguments": arguments}) + "\n")
            process.stdin.flush()
        except (OSError, ValueError) as error:
            self.kill()
            raise WorkerLimit("died") from error
        until = self._deadline.wall_until() + KILL_GRACE_SECONDS
        while True:
            remaining = until - time.monotonic()
            if remaining <= 0:
                self.kill()
                raise WorkerLimit("wall")
            try:
                line = self._replies.get(timeout=min(remaining, _POLL_SECONDS))
            except queue.Empty:
                continue
            if line is None:
                self.kill()
                raise WorkerLimit("died")
            reply = _decode(line, method)
            if reply is None:
                self.kill()
                raise WorkerLimit("died")
            self._deadline.charge_cpu(reply["cpu_ms"])
            # nosemgrep: ep-lexical-intent -- the tags are this module's own worker protocol, a closed set
            if reply["outcome"] == "memory":
                raise WorkerLimit("memory")
            if reply["outcome"] == "crash":  # nosemgrep: ep-lexical-intent -- same closed protocol
                raise RuntimeError(f"the SQL worker failed: {reply['message']}")
            return reply

    def kill(self) -> None:
        """End the worker and everything it started."""
        _terminate(self._process)

    def close(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            _terminate(process)
            # The call may run on the store thread, so the wait for the process to leave is bounded. A process that
            # does not leave in time is already killed, and the operating system reaps it.
            try:
                process.wait(timeout=TEARDOWN_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            try:
                process.stdin.close()
            except (OSError, ValueError):
                pass
            if self._reader is not None:
                self._reader.join(timeout=0.2)
        if self._directory is not None:
            try:
                self._directory.cleanup()
            except OSError:
                shutil.rmtree(self._directory.name, ignore_errors=True)
            self._directory = None


def _decode(line: str, method: str) -> dict | None:
    """Check each method's required wire fields before the parent consumes a tagged response."""
    try:
        reply = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(reply, dict):
        return None
    cpu = reply.get("cpu_ms")
    if type(cpu) not in (int, float) or not 0 <= cpu < math.inf:
        return None
    match method, reply:
        case _, {"outcome": "memory"} | {"outcome": "crash", "message": str()}:
            return reply
        case "start" | "ddl", {"outcome": "done"}:
            return reply
        case "compile" | "view", {"outcome": "done", "too_large": True}:
            return reply
        case "view", {"outcome": "done", "failure": str(), "denied": list()}:
            return reply
        case "view", {"outcome": "done"} if "failure" not in reply:
            return reply
        case "compile", {"outcome": "done", "failure": str(), "denied": list()}:
            return reply
        case "compile", {"outcome": "done", "selects": int() as selects, "width": int() as width}:
            if not selects or width != policy.PROGRAM_COLUMNS:
                return reply
            match reply:
                case {"shape": _, "reads": list(), "compound": bool(),
                      "unclear": None | {"kind": "sql", "code": str(), "expected": str(), "repair": str()}}:
                    return reply
        case "execute", {"outcome": "refused", "refusal": refusal}:
            match refusal:
                case {"kind": "program"} | {"kind": "cost", "why": str()} | {"kind": "unsupported", "what": str()}:
                    return reply
                case {"kind": "sql", "code": str(), "expected": str(), "repair": str()}:
                    return reply
        case "execute", {"outcome": "done", "answer": {"plan": list()}}:
            return reply
        case "execute", {"outcome": "done", "answer": {"columns": list(), "rows": list(),
                                                       "returned": int(), "has_more": bool()}}:
            return reply
    return None


def _terminate(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except OSError:
        process.kill()


def refusal_of(payload: Mapping, profile: str):
    """The refusal that a worker's reply names, built by the parent from the reply's data."""
    from . import sql_copy

    kind = payload["kind"]
    if kind == "unsupported":
        return sql_copy.unsupported(payload["what"])
    if kind == "cost":
        return sql_copy.cost_limit(payload["why"], profile=profile)
    return sql_copy.refusal_at_sql(payload["code"], payload["expected"], payload["repair"])


# --- The worker process ------------------------------------------------------------------------------------------


class _Clock:
    """What the call has left, as of one request: CPU of this process and wall-clock time."""

    def __init__(self, cpu_ms: float, wall_ms: float) -> None:
        self._cpu, self._wall = time.process_time(), time.monotonic()
        self.cpu_ms, self.wall_ms = cpu_ms, wall_ms

    def used_ms(self) -> float:
        return (time.process_time() - self._cpu) * 1000

    def expired(self) -> bool:
        return self.used_ms() >= self.cpu_ms or (time.monotonic() - self._wall) * 1000 >= self.wall_ms


def _limit_resources(address_space: int, file_bytes: int) -> None:
    """Keep stricter inherited limits. On Linux, never start discovery without both verified bounds."""
    try:
        import resource
    except ImportError:
        if ENFORCES_LIMITS:
            raise
        return
    for name, value in (("RLIMIT_AS", address_space), ("RLIMIT_FSIZE", file_bytes)):
        try:
            limit = getattr(resource, name)
            soft, hard = resource.getrlimit(limit)
            bound = min(n for n in (value, soft, hard) if n != resource.RLIM_INFINITY)
            resource.setrlimit(limit, (bound, bound))
            if resource.getrlimit(limit) != (bound, bound):
                raise OSError(f"{name} did not take effect")
        except (AttributeError, ValueError, OSError):
            if ENFORCES_LIMITS:
                raise
    # A write past the file-size limit then fails with an error that SQLite reports, not a signal that ends the worker.
    if hasattr(signal, "SIGXFSZ"):
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)


def _short(text: str) -> str:
    """The caller's own text in a message, cut where it is long."""
    return text if len(text) <= 120 else text[:119] + "…"


def _cost(why: str) -> dict:
    return {"kind": "cost", "why": why}


def _invalid(code: str, expected: str, repair: str) -> dict:
    return {"kind": "sql", "code": code, "expected": expected, "repair": repair}


def _unclear(found: str) -> dict:
    """The refusal of a name, called ``found``, that may mean the result column of a total or another column."""
    return _invalid("QUERY_SQL_INVALID", f"{found} can mean a total beside it or another column",
                    "Give that total another name with AS, and use that name.")


class _Refused(Exception):
    def __init__(self, payload: dict) -> None:
        super().__init__(payload["kind"])
        self.payload = payload


class _Worker:
    """The worker's side: a discovery connection, then the sandbox file the parent hands over."""

    def __init__(self) -> None:
        self.discovery: sqlite3.Connection | None = None
        self.defaults: tuple = ()
        self.pragmas: list[str] = []

    def start(self, *, address_space, file_bytes, pragmas, **_clock) -> dict:
        _limit_resources(address_space, file_bytes)
        self.pragmas = pragmas
        conn = self.discovery = sqlite3.connect(":memory:", isolation_level=None)
        policy.strict_names(conn)
        self.defaults = tuple((category, conn.getlimit(category)) for category, _ in policy.DISCOVERY_LIMITS)
        return {}

    def ddl(self, *, sql: str, **_clock) -> dict:
        """One CREATE TABLE of the catalogue, which is no caller's text, so the statement bounds lift."""
        policy.apply_limits(self.discovery, self.defaults)
        self.discovery.execute(sql)
        return {}

    def view(self, *, name: str, body: str, **_clock) -> dict:
        """Create the saved view ``name`` over ``body``, whose relations discovery already resolved, as a temporary
        view of the discovery connection, under the statement bounds and the view authorizer."""
        denied: list[str] = []
        try:
            policy.create_view(self.discovery, name, body, policy.DISCOVERY_LIMITS, denied)
        except MemoryError:
            return {"too_large": True}
        except (sqlite3.Error, sqlite3.Warning) as error:
            return {"failure": str(error), "denied": denied[:1]}
        return {}

    def compile(self, *, statement: str, tables: dict, **_clock) -> dict:
        """Compile ``statement`` against the empty tables: what it reads, or why it did not compile."""
        conn = self.discovery
        policy.apply_limits(conn, policy.DISCOVERY_LIMITS)
        reads, denied, selects = [], [], []
        conn.set_authorizer(policy.authorizer(frozenset(tables), denied, selects, reads))
        try:
            cursor = conn.execute("EXPLAIN " + statement)
            program, width = cursor.fetchall(), len(cursor.description)
        except MemoryError:
            return {"too_large": True}
        except (sqlite3.Error, sqlite3.Warning) as error:
            return {"failure": str(error), "denied": denied[:1]}
        finally:
            conn.set_authorizer(None)
        reply = {"selects": len(selects), "width": width, "denied": denied[:1]}
        if not selects or width != policy.PROGRAM_COLUMNS:
            return reply
        reads.extend(policy.program_reads(conn, program, tables))
        reply["reads"] = reads
        reply["shape"] = _shape(conn, statement)
        reply["compound"] = _compound(conn, statement)
        # The run refuses such a name, so a save and a dry run, which only compile, must know of it too.
        unclear = sql_totals.Guard([statement]).unclear
        reply["unclear"] = None if unclear is None else _unclear(_short(unclear[1]))
        return reply

    def execute(self, *, job: dict, cpu_ms: float, wall_ms: float, **_clock) -> dict:
        clock = _Clock(cpu_ms, wall_ms)
        try:
            return self._execute(job, clock)
        except _Refused as refused:
            return {"outcome": "refused", "refusal": refused.payload}
        except MemoryError:
            return {"outcome": "refused", "refusal": {"kind": "program"}}

    def _execute(self, job: dict, clock: _Clock) -> dict:
        conn = sqlite3.connect(job["path"], isolation_level=None)
        try:
            policy.strict_names(conn)
            for pragma in self.pragmas:
                conn.execute(pragma)
            # Nothing here outlives the call, so the statement needs no journal or sync.
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
            conn.execute(f"PRAGMA max_page_count={max(16, job['temp_bytes'] // page_size)}")
            conn.set_progress_handler(lambda: int(clock.expired()), PROGRESS_PERIOD)
            return _Run(conn, job, clock).answer()
        finally:
            conn.close()


def _result_value(value):
    """A result value as the reply carries it; a value JSON cannot carry exactly is refused with its fix."""
    if type(value) is bytes:
        raise _Refused(_invalid("QUERY_UNSUPPORTED", "a result value is a BLOB, which the reply cannot carry",
                                "Wrap the column in hex(), or CAST it to TEXT."))
    if type(value) is float and not math.isfinite(value):
        raise _Refused(_invalid("QUERY_UNSUPPORTED", "a result value is infinite or not a number",
                                "CAST it to TEXT, or bound the arithmetic that overflows."))
    return value


def _shape(conn, statement: str):
    """The statement's result columns with their declared types, or None when SQLite cannot name them."""
    try:
        conn.execute(f'CREATE TEMP VIEW "__shape" AS {statement}')
        described = conn.execute('PRAGMA temp.table_info("__shape")').fetchall()
    except (sqlite3.Error, sqlite3.Warning):
        return None
    finally:
        # Discovery compiles a saved view's body before the statement that reads it, so the helper view must not
        # outlive one compile, or the next would find it, or a relation of that name would resolve to it.
        conn.execute('DROP VIEW IF EXISTS temp."__shape"')
    return [[row[1], row[2]] for row in described]


#: The query-plan lines by which SQLite marks SELECTs combined into one result: a compound, the merge it becomes
#: with ORDER BY, and the two parts of a recursive common table expression. This is SQLite's own plan vocabulary,
#: not a reading of the statement; the tests that run each kind of compound pin it against the shipped SQLite.
_COMBINED_PLAN = ("COMPOUND QUERY", "MERGE (", "SETUP", "RECURSIVE STEP")


def _compound(conn, statement: str) -> bool:
    """Whether the statement combines SELECTs anywhere, which SQLite types from one of them only."""
    try:
        plan = conn.execute("EXPLAIN QUERY PLAN " + statement).fetchall()
    except (sqlite3.Error, sqlite3.Warning):
        return True  # a plan SQLite cannot show proves no column's unit
    return any(str(row[-1]).startswith(_COMBINED_PLAN) for row in plan)


class _Run:
    """One statement on the sealed sandbox: the checks before it, the statement and its rows."""

    def __init__(self, conn, job: dict, clock: _Clock) -> None:
        self.conn, self.job, self.clock = conn, job, clock
        self.denied: list[str] = []
        self.tables: dict[str, list[str]] = job["tables"]
        self.unread = {tuple(pair) for pair in job["unread"]}
        self.views = views = job["views"]
        written = [job["statement"], *(body for _name, body in views)]
        self.guard = guard = sql_totals.Guard(written)
        if guard.unclear is not None:
            which, name = guard.unclear
            raise _Refused(_unclear(f"a name in {self._view(which)}" if which else _short(name)))
        self.statement, *bodies = guard.sent
        self.views = [(name, body) for (name, _), body in zip(views, bodies, strict=True)]
        # The check's own text, nesting and program come on top of the caller's bounds. It writes an argument four more
        # times at most, and discovery has compiled the caller's text within those bounds.
        grown = max(len(sent.encode("utf-8", "surrogatepass")) - len(body.encode("utf-8", "surrogatepass"))
                    for sent, body in zip(guard.sent, written, strict=True))
        room = {sqlite3.SQLITE_LIMIT_SQL_LENGTH: grown, sqlite3.SQLITE_LIMIT_EXPR_DEPTH: 8 * guard.calls,
                sqlite3.SQLITE_LIMIT_VDBE_OP: 5 * policy.STATEMENT_OPS if guard.calls else 0}
        self.limits = tuple((category, value + room.get(category, 0)) for category, value in policy.SANDBOX_LIMITS)
        #: The refusal of a value that the statement totals, once `_checked` met one.
        self.stopped: dict | None = None
        if guard.calls:
            conn.create_function(guard.name, -1, self._checked, deterministic=True)

    def _checked(self, value, total):
        """A value that the statement totals, or the end of the statement when it is no number."""
        try:
            return sql_totals.checked(value)
        except ValueError:
            which, spelled = self.guard.totals[total]
            why = "text that is not a number, such as a time or an amount with its unit"
            # The reader may not be allowed to read the view's statement, so the view's name alone says where it is.
            self.stopped = _invalid(
                "QUERY_SQL_INVALID", f"a total in {self._view(which)} reads {why}",
                "Repair that view so that it converts the text or leaves those rows out, or query the collection "
                "directly. Until then a statement that reads the view can be refused.") if which else _invalid(
                "QUERY_SQL_INVALID", f"{' or '.join(map(_short, spelled))} reads {why}",
                "Read the distinct values of the column first. Then write the conversion of that text in the "
                "statement, for example hours and minutes into minutes, or leave those rows out with WHERE and tell "
                "the user how many. CAST is no conversion: it keeps the number that the text starts with and drops the "
                "rest.")
            raise

    def _view(self, which: int) -> str:
        return f"the saved view {policy.quote(self.views[which - 1][0])}"

    def answer(self) -> dict:
        conn, statement = self.conn, self.statement
        defaults = tuple((category, conn.getlimit(category)) for category, _ in policy.SANDBOX_LIMITS)
        for name, body in self.views:
            # Each saved view compiled in discovery; here it is created before anything reads it, under the
            # sandbox's bounds and the view authorizer, and a failure names nothing inside the view.
            try:
                policy.create_view(conn, name, body, self.limits, [])
            except sqlite3.Error as error:
                raise _Refused(_invalid("QUERY_SQL_INVALID", "a saved view the statement reads could not be created",
                                        "Retry the call; the view compiled when the statement was resolved.")) from error
        policy.apply_limits(conn, defaults)  # the statement's own limits apply below, as without a view
        # The other limits apply at the seal.
        conn.setlimit(sqlite3.SQLITE_LIMIT_VDBE_OP, dict(self.limits)[sqlite3.SQLITE_LIMIT_VDBE_OP])
        try:
            compiled = conn.execute("EXPLAIN " + statement)
        except MemoryError:
            raise
        except sqlite3.Error:
            # The statement names a relation that it never reads, such as one in an unused common table expression.
            # Its table stays empty, so none of its columns can read a value.
            for name, columns in self.job["catalogue"].items():
                if name not in self.tables:
                    conn.execute(f"CREATE TABLE {policy.quote(name)}({', '.join(map(policy.quote, columns))})")
                    self.tables[name] = columns
            try:
                compiled = conn.execute("EXPLAIN " + statement)
            except MemoryError:
                raise
            except sqlite3.Error as error:
                # It compiled on the catalogue, so it reads a column that neither the authorizer nor the program scan
                # traced, and the copy left out; refused rather than read as NULL.
                raise _Refused(_invalid(
                    "QUERY_UNSUPPORTED", f"the statement reads a column in a way the SQL mode cannot trace ({error})",
                    "Name each column you read directly, in the select list, WHERE or an ON clause.")) from error
        with closing(compiled):
            # A row marker exists only because SQLite needs one column. It supplies no field value.
            if self.unread and any(read in self.unread for read in
                                   policy.program_reads(conn, compiled.fetchall(), self.tables)):
                raise _Refused(_invalid("QUERY_UNSUPPORTED", "the statement reads a column the SQL mode did not copy",
                                        "Name each column you read directly, in the select list, WHERE or an ON clause."))
        conn.execute("PRAGMA query_only=ON")
        policy.apply_limits(conn, self.limits)
        conn.set_authorizer(policy.authorizer(frozenset(self.job["names"]), self.denied, unread=self.unread,
                                              check=self.guard.name))
        try:
            if self.job["mode"] == "explain":
                plan = conn.execute("EXPLAIN QUERY PLAN " + statement).fetchall()
                return {"answer": {"plan": [{"id": row[0], "parent": row[1], "detail": row[3]} for row in plan]}}
            return {"answer": self._rows(statement)}
        except MemoryError:
            raise
        except sqlite3.Error as error:
            raise _Refused(self._refusal(error)) from error

    def _rows(self, statement: str) -> dict:
        job = self.job
        cursor = self.conn.execute(statement)
        labels = [column[0] for column in cursor.description or ()]
        shape = job["shape"] if job["shape"] is not None and len(job["shape"]) == len(labels) else None
        columns = [{"name": label, "type": shape[index]["type"] if shape else "expression"}
                   for index, label in enumerate(labels)]
        rows, has_more = [], False
        used = wire_bytes({"columns": columns, "rows": [], "returned": 0, "has_more": False}) + job["reserve"] \
            + job["beside"]
        for row in cursor:
            if len(rows) == job["row_cap"]:
                has_more = True
                break
            values = [_result_value(value) for value in row]
            size = wire_bytes(values) + 2
            if self.clock.expired():
                raise _Refused(_cost("running the statement or encoding its result passed the profile's time limit"))
            if used + size > job["result_bytes"]:
                if not rows:
                    raise _Refused(_invalid("QUERY_RESULT_TOO_LARGE", "one row exceeds the result size cap",
                                            "Select fewer columns, or shorten long text with substr()."))
                has_more = True
                break
            rows.append(values)
            used += size
        cursor.close()
        return {"columns": columns, "rows": rows, "returned": len(rows), "has_more": has_more}

    def _refusal(self, error: sqlite3.Error) -> dict:
        """The refusal of a statement that failed in the sandbox."""
        code = getattr(error, "sqlite_errorcode", 0) & 255
        if self.denied:
            return {"kind": "unsupported", "what": self.denied[0]}
        if self.stopped is not None:
            return self.stopped
        if code == sqlite3.SQLITE_INTERRUPT or self.clock.expired():
            return _cost("the statement ran past the profile's CPU deadline")
        # A write past the file-size limit, on a sort's spill, arrives as an I/O error.
        if code in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_TOOBIG, sqlite3.SQLITE_NOMEM, sqlite3.SQLITE_IOERR):
            return _cost("the statement passed the sandbox's byte cap")
        # SQLite reports an over-long pattern as a statement error; the prefix check names the cap to change.
        if str(error).startswith("LIKE or GLOB pattern too complex"):
            return _invalid("QUERY_SQL_INVALID", str(error),
                            f"Use a LIKE or GLOB pattern of at most {policy.LIKE_PATTERN_BYTES} bytes.")
        # The statement compiled against the catalogue and failed on the caller's own admitted values.
        return _invalid("QUERY_SQL_INVALID", str(error), "Revise the statement; SQLite stopped it on a value it holds.")


def serve(requests, replies) -> None:
    """Answer requests until the parent closes the stream. Every reply names its outcome and the CPU it cost."""
    worker = _Worker()
    for line in requests:
        request = json.loads(line)
        clock = _Clock(0, 0)
        try:
            reply = {"outcome": "done", **getattr(worker, request["method"])(**request["arguments"])}
        except MemoryError:
            reply = {"outcome": "memory"}
        except Exception as error:  # noqa: BLE001 - the parent reports a worker that fails, with this text
            reply = {"outcome": "crash", "message": f"{type(error).__name__}: {error}"}
        reply["cpu_ms"] = clock.used_ms()
        replies.write(json.dumps(reply) + "\n")
        replies.flush()


def main() -> None:
    # Standard output carries the replies alone; anything else that prints goes to the standard error.
    replies = os.fdopen(os.dup(1), "w", encoding="utf-8")
    sys.stdout = sys.stderr
    serve(sys.stdin, replies)


if __name__ == "__main__":
    main()
