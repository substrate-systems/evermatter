"""Rotating-file JSONL logger configuration for Evermatter."""

from __future__ import annotations

import logging
import os
import sys
import threading
from copy import copy
from logging.handlers import RotatingFileHandler
from pathlib import Path
from queue import Full, Queue

from . import machine_paths
from .log_events import JsonLinesFormatter

# Windows cannot share a single RotatingFileHandler across processes (the
# rename-on-rotate step fails when another process holds the file open), and
# one checkout runs more than one process kind: the long-lived server,
# one-shot CLI invocations, and the media worker child. Each gets its own
# file so nothing contends for another's handle. Two servers still share the
# server file during a standby handoff, and roles without an entry here log to
# it too, so the handler follows the path when another process rotates it.
_LOG_FILENAMES: dict[str, str] = {
    "server": "exomem.log",
    "cli": "exomem-cli.log",
    "media": "exomem-media.log",
    "door": "exomem-door.log",
}
_HTTP_LOG_QUEUE_SIZE = 256
_HTTP_LOG_DRAIN_SECONDS = 0.5


def _is_source_checkout(candidate_root: Path) -> bool:
    """Whether `candidate_root` (the `parents[2]` hop from this module's
    `__file__`) is genuinely this project's source checkout, not the
    `<venv>/Lib` (or `<venv>/lib/pythonX.Y`) hop a wheel install produces at
    that same index.

    Two markers, both required, chosen so a wheel install cannot satisfy them
    by accident:

    - This module's immediate parent directory is literally named `src`. A
      wheel (or any non-editable) install copies `logging_config.py` straight
      into `.../site-packages/exomem/`, never into
      `.../site-packages/src/evermatter/` — only a genuine src-layout checkout
      (including an editable install, whose `__file__` still points at the
      real source tree) has `src` as this module's parent.
    - `candidate_root / "pyproject.toml"` exists, confirming `candidate_root`
      is an actual project root and not just some directory that happens to
      sit two hops up.

    `site-packages`/`dist-packages` anywhere in the module's own path is
    rejected outright as an independent second guard, even if the two
    markers above were somehow both satisfied.
    """
    package_dir = Path(__file__).resolve().parent
    if package_dir.parent.name != "src":
        return False
    lowered_parts = {part.lower() for part in package_dir.parts}
    if "site-packages" in lowered_parts or "dist-packages" in lowered_parts:
        return False
    return (candidate_root / "pyproject.toml").is_file()


def _safe_home() -> Path | None:
    """`Path.home()`, but non-raising.

    It raises `RuntimeError` when the home directory cannot be determined —
    a real case, not a hypothetical: a container running as a UID with no
    matching `/etc/passwd` entry and no `$HOME` set. `resolve_log_dir()`
    previously could never raise, and none of its three call sites
    (`server.py`, `__main__.py`, `media_worker_child.py`) guard against it —
    a homeless environment must degrade to `_homeless_fallback()`, not crash
    startup.
    """
    try:
        return Path.home()
    except RuntimeError:
        return None


def _homeless_fallback() -> Path:
    """Last resort when even `Path.home()` cannot resolve: the OS temp
    directory, which has its own robust fallback chain (`TMPDIR`/`TEMP`/`TMP`,
    then a platform default) and does not depend on a resolvable home
    directory. Trades "correctly per-user" for "always returns a path
    `resolve_log_dir()` can hand back without raising".
    """
    import tempfile

    temporary = Path(tempfile.gettempdir())
    return _either(temporary / "exomem" / "logs", temporary / "evermatter" / "logs")


def _either(legacy: Path, renamed: Path) -> Path:
    """The folder under the old name while it exists, else the renamed one that a later release made.

    With neither folder this release still creates the old name. Never raises: an unreadable path counts as absent.
    """
    return renamed if not os.path.isdir(legacy) and os.path.isdir(renamed) else legacy


def _user_log_dir() -> Path:
    """Per-platform log location for when this isn't a source checkout (e.g.
    a wheel install with EVERMATTER_LOG_DIR unset) — the venv's own
    `Lib`/`site-packages` directory is not writable by convention and not
    where a log directory belongs.

    Windows is machine-wide (`%PROGRAMDATA%/evermatter/logs`, or `%PROGRAMDATA%/exomem/logs`
    on an install that has not moved, decided by `install_names.windows_machine_dir()`
    over the `mode.windows_machine_wide_root()` fallback chain), NOT the user profile:
    the Evermatter service commonly runs as `LocalSystem` while an operator's
    `evermatter` CLI runs as their own logged-in user, and a home- or
    `%LOCALAPPDATA%`-relative path resolves to two different, mutually
    unreadable profiles — exactly `mode.config_path()`'s own rationale,
    reused here rather than `install_info.managed_manifest_path()`'s
    per-user root, which answers a different question (per-user CLI install
    identity, correctly per-user) and would send a LocalSystem service's logs
    to its restricted system profile where no operator-run `evermatter doctor`
    could ever find them.

    macOS and Linux keep the per-user convention (services there commonly run
    as the user, not a system account): `~/Library/Logs/Exomem` on macOS
    (`~/Library/Logs/Evermatter` when only that folder exists),
    `$XDG_STATE_HOME/evermatter/logs` (falling back to `~/.local/state`) on
    Linux — state, not configuration, per the XDG Base Directory spec. The Linux
    directory takes the machine's product name (`machine_paths.name`): `exomem` until
    `evermatter move-state` renames it.
    """
    if sys.platform == "win32":
        return machine_paths.windows_machine_dir() / "logs"
    if sys.platform == "darwin":
        home = _safe_home()
        if home is not None:
            logs = home / "Library" / "Logs"
            return _either(logs / "Exomem", logs / "Evermatter")
        return _homeless_fallback()
    try:
        return machine_paths.resolved_state_home() / "logs"
    except RuntimeError:  # `Path.home()` names no home: this function never raises
        return _homeless_fallback()


def resolve_log_dir(default: Path | None = None) -> Path:
    """The log directory: $EVERMATTER_LOG_DIR when set, else `default`, else the
    checkout-derived `<repo>/logs` when this genuinely IS a source checkout,
    else a per-platform log location (`_user_log_dir()`).

    EVERMATTER_LOG_DIR exists for installs where the package directory isn't
    writable — containers (the image sets it to /data/logs) and non-root
    wheel installs. It must be a PROCESS env var (container ENV, service
    environment, shell): logging configures before the server loads `.env`,
    so a value only in `.env` arrives too late.

    The final fallback used to assume a src-layout checkout unconditionally
    (`Path(__file__).resolve().parents[2] / "logs"`), which is correct for
    `<repo>/src/evermatter/logging_config.py` but silently wrong for a wheel
    install, where the same two-hop climb from
    `<venv>/Lib/site-packages/evermatter/logging_config.py` lands inside the venv
    itself (`<venv>/Lib`) — logs then land at `<venv>/Lib/logs`, invisible
    next to the actual venv/service layout. `_is_source_checkout()` detects
    the checkout case positively instead of assuming it.

    This function never raises: `_user_log_dir()`'s Windows branch never
    touches `Path.home()` (it reads `%PROGRAMDATA%`/`%ALLUSERSPROFILE%`, with
    a hardcoded `ProgramData` last resort), and its macOS/Linux branches
    fall back to the OS temp directory if `Path.home()` itself cannot
    resolve — every one of this function's callers is unguarded against a
    raise from an early-startup logging bootstrap.

    Every process-role log (`exomem.log`/`exomem-cli.log`/`exomem-media.log`)
    and every JSONL sidecar (`queries.jsonl`/`writes.jsonl`/`reads.jsonl` via
    `query_log.py`, `mutations.jsonl`, and the relevance-audit reader in
    `audit.py`) route through this SAME function so they always stay
    co-located — none of them may compute a log directory independently.
    """
    env = os.environ.get("EVERMATTER_LOG_DIR", "").strip()
    if env:
        return Path(env)
    from .cloud_cell import cloud_mode_enabled

    if cloud_mode_enabled():
        # A cloud cell's home and default state live on the tenant volume that
        # backups copy (design D1.2 "Log directory"), so an unset or empty
        # EVERMATTER_LOG_DIR falls back to the pod's writable temp dir, never there.
        import tempfile

        return Path(tempfile.gettempdir()) / "exomem-logs"
    if default is not None:
        return default
    checkout_root = Path(__file__).resolve().parents[2]
    if _is_source_checkout(checkout_root):
        return checkout_root / "logs"
    return _user_log_dir()


def _resolve_level(level: int) -> int:
    # EVERMATTER_LOG_LEVEL is canonical; FASTMCP_LOG_LEVEL is honored as a
    # fallback so fastmcp's auth/JWT DEBUG lines (e.g. the exact reason
    # behind an `invalid_token` 401) stay surfaceable without a code change.
    for name in ("EVERMATTER_LOG_LEVEL", "FASTMCP_LOG_LEVEL"):
        raw = os.environ.get(name, "").strip().upper()
        if raw:
            return getattr(logging, raw, level)
    return level


def _positive_float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _positive_int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


class _ReopeningRotatingFileHandler(RotatingFileHandler):
    """A rotating handler that follows its path when another process rotates the file.

    During a standby handoff the outgoing and incoming servers both log to the
    server file. When one of them rotates it, the other would keep writing to the
    renamed backup, and the live file would show a silent service until its own
    size check rotated again. Reopening on an inode change, as `WatchedFileHandler`
    does, keeps every process writing to the path that readers open.
    """

    def shouldRollover(self, record: logging.LogRecord) -> int:  # noqa: N802 - stdlib name
        # The base `emit` calls this inside its try, so a failed reopen reaches
        # `handleError` instead of the code that logged.
        self._reopen_if_replaced()
        return super().shouldRollover(record)

    def _reopen_if_replaced(self) -> None:
        if self.stream is None:
            return
        try:
            on_disk = os.stat(self.baseFilename)
        except FileNotFoundError:
            on_disk = None
        except OSError:
            return
        held = os.fstat(self.stream.fileno())
        if on_disk is not None and (on_disk.st_dev, on_disk.st_ino) == (held.st_dev, held.st_ino):
            return
        self.stream.close()
        # A failed open leaves no stream, and the base `shouldRollover` opens the path again on the next record.
        self.stream = None
        self.stream = self._open()


class _QueuedRotatingFileHandler(_ReopeningRotatingFileHandler):
    """Let the HTTP loop enqueue records while one daemon owns the rotating file."""

    def __init__(self, filename: Path, *, maxBytes: int, backupCount: int) -> None:
        super().__init__(filename, maxBytes=maxBytes, backupCount=backupCount, encoding="utf-8")
        self._records: Queue[logging.LogRecord | None] = Queue(maxsize=_HTTP_LOG_QUEUE_SIZE)
        self._gate = threading.Lock()
        self._closing = False
        self._dropped = 0
        self._write_failed = False
        self._writer = threading.Thread(target=self._write_pending, name="exomem-http-log-writer", daemon=True)
        self._writer.start()

    def handle(self, record: logging.LogRecord) -> bool | logging.LogRecord:
        # Keep formatters, exception rendering and the file's logging lock out of request threads.
        accepted = self.filter(record)
        if not accepted:
            return accepted
        if isinstance(accepted, logging.LogRecord):
            record = accepted
        with self._gate:
            if self._closing:
                return False
            try:
                self._records.put_nowait(copy(record))
            except Full:
                self._dropped += 1
        return accepted

    def _write_pending(self) -> None:
        try:
            while True:
                with self._gate:
                    if self._closing and self._records.empty():
                        return
                record = self._records.get()
                try:
                    if record is None:
                        return
                    if self._write_record(record):
                        self._report_drops()
                    else:
                        with self._gate:
                            self._dropped += 1
                finally:
                    self._records.task_done()
        finally:
            if self.stream is not None:
                try:
                    self.stream.close()
                except OSError:
                    pass
                finally:
                    self.stream = None

    def _write_record(self, record: logging.LogRecord) -> bool:
        self._write_failed = False
        try:
            self.emit(record)
        except Exception:  # noqa: BLE001 - a failed diagnostic counts as a dropped record
            return False
        return not self._write_failed

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 - stdlib name
        self._write_failed = True

    def _report_drops(self) -> None:
        with self._gate:
            dropped, self._dropped = self._dropped, 0
        if not dropped:
            return
        summary = logging.LogRecord(
            __name__, logging.WARNING, __file__, 0, "Dropped %d HTTP log records", (dropped,), None,
        )
        summary.event = "log_write_error"
        summary.fields = {"dropped_records": dropped}
        if not self._write_record(summary):
            with self._gate:
                self._dropped += dropped

    def flush(self) -> None:
        # logging.shutdown also calls this. A caller never flushes the worker's file.
        if threading.current_thread() is self._writer and self.stream is not None:
            self.stream.flush()

    def close(self) -> None:
        with self._gate:
            if self._closing:
                return
            self._closing = True
            try:
                self._records.put_nowait(None)
            except Full:
                pass  # The worker exits after the already queued records.
        if threading.current_thread() is not self._writer:
            self._writer.join(timeout=_HTTP_LOG_DRAIN_SECONDS)
        logging.Handler.close(self)


def configure_logging(
    log_dir: Path, level: int = logging.INFO, *, process: str = "server", queued: bool = False
) -> _QueuedRotatingFileHandler | None:
    """Configure root JSONL file logging for one process role.

    `process` selects the per-process-role log file
    (`server`/`cli`/`media`/`door`, default `server`) under `log_dir`.
    HTTP callers select `queued` and close the returned handler after serving.
    """
    level = _resolve_level(level)
    filename = _LOG_FILENAMES.get(process, _LOG_FILENAMES["server"])
    max_bytes = int(_positive_float_env("EVERMATTER_LOG_MAX_MB", 5.0) * 1024 * 1024)
    backup_count = _positive_int_env("EVERMATTER_LOG_BACKUPS", 5)
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = (
        _QueuedRotatingFileHandler(log_dir / filename, maxBytes=max_bytes, backupCount=backup_count)
        if queued
        else _ReopeningRotatingFileHandler(
            log_dir / filename, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8",
        )
    )
    handler.setFormatter(JsonLinesFormatter())
    root = logging.getLogger()
    root.setLevel(level)
    # Avoid duplicate handlers on reconfiguration.
    for existing in list(root.handlers):
        if isinstance(existing, RotatingFileHandler):
            root.removeHandler(existing)
            if isinstance(existing, _QueuedRotatingFileHandler):
                existing.close()
    root.addHandler(handler)
    if process in ("server", "door"):
        _silence_uvicorn_access()
        _log_plain_tracebacks()
    return handler if isinstance(handler, _QueuedRotatingFileHandler) else None


def _log_plain_tracebacks() -> None:
    """Make fastmcp log an error with the standard library's traceback, not with rich's.

    fastmcp logs a failed tool call on the event loop. rich follows `__cause__` and keeps no list of what it has
    seen, so one error whose causes form a circle would stop every call and fill the memory. The standard library
    ends there.
    """
    if (fastmcp := sys.modules.get("fastmcp")) is None:
        return
    from fastmcp.utilities.logging import configure_logging as configure_fastmcp

    fastmcp.settings.enable_rich_tracebacks = False
    configure_fastmcp(level=fastmcp.settings.log_level)


def _silence_uvicorn_access() -> None:
    """Silence uvicorn's own unstructured access log the SAME moment the
    structured `AccessLogMiddleware` record becomes the access log, so the
    same request is never described by both an unparseable text line and a
    JSONL record.

    `uvicorn.Config.__init__` calls its own `configure_logging()` later
    (inside `mcp.run()`, after this function returns), which re-applies its
    default `dictConfig` and would re-add a handler for this logger name —
    but `disable_existing_loggers` is `False` in that config and `disabled`
    is not a key `dictConfig` ever sets, so `.disabled = True` set here
    survives that later call intact. Setting `propagate = False` and
    clearing handlers too matches uvicorn's own `access_log=False` behavior
    for defense in depth.
    """
    access_logger = logging.getLogger("uvicorn.access")
    access_logger.handlers = []
    access_logger.propagate = False
    access_logger.disabled = True
