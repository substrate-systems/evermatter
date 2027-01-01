"""Which vault serves this process, and whether it serves read-only (OpenSpec name-the-serving-vault).

One module owns the operator's serving-vault settings, the `store` block that every MCP result
carries, the read-only mode, its drain counts and its refusal. Bootstrap, the result seam, the
summaries, the dispatcher guard, the write intake, import filing and the upload routes read them
here, so each rule lives in one place.

Only the operator sets these values, in the process environment or, for a CLI process on a
managed install, in the install's `service.env`. No MCP call, settings key or vault file sets them.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import re
import threading
import time
import unicodedata
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import cloud_cell

log = logging.getLogger(__name__)

LABEL_ENV = "EVERMATTER_VAULT_LABEL"
PRIMARY_LABEL_ENV = "EVERMATTER_PRIMARY_VAULT_LABEL"
PRIMARY_ADDRESS_ENV = "EVERMATTER_PRIMARY_VAULT_ADDRESS"
PRIMARY_ID_ENV = "EVERMATTER_PRIMARY_VAULT_ID"
READ_ONLY_ENV = "EVERMATTER_VAULT_READ_ONLY"
#: The vault a managed service serves, as `service.env` records it beside the mode.
VAULT_PATH_ENV = "EVERMATTER_VAULT_PATH"
#: The mode's two names: the older one predates other deployment kinds and keeps working.
READ_ONLY_ENVS = (READ_ONLY_ENV, cloud_cell.CLOUD_READ_ONLY_ENV)
SETTINGS = (LABEL_ENV, PRIMARY_LABEL_ENV, PRIMARY_ADDRESS_ENV, PRIMARY_ID_ENV, *READ_ONLY_ENVS)

VAULT_READ_ONLY = "VAULT_READ_ONLY"
#: The code that Cloud cells returned before the mode served every deployment kind; stored rows keep it.
CLOUD_CELL_READ_ONLY = "CLOUD_CELL_READ_ONLY"
#: Every reader treats both codes as one refusal: a wait that ends when the operator lifts the mode.
READ_ONLY_CODES = frozenset({VAULT_READ_ONLY, CLOUD_CELL_READ_ONLY})

LABEL_MAX_CHARACTERS = 40
ADDRESS_MAX_BYTES = 200
#: The block's own compact UTF-8 JSON never exceeds this. The widest label fits beside ten-digit counts.
BLOCK_MAX_BYTES = 400
#: A boolean setting's spellings: a closed protocol set, not a reading of free text.
_ON = frozenset({"1", "true", "yes", "on"})  # nosemgrep: ep-word-set -- a boolean setting's fixed spellings.
_OFF = frozenset({"0", "false", "no", "off", ""})  # nosemgrep: ep-word-set -- a boolean setting's fixed spellings.
#: Characters that end a line, control a terminal, or change how text shows without showing (bidi controls,
#: zero-width): a label is one printable line, so it cannot display as another vault's name.
_UNPRINTABLE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})  # nosemgrep: ep-word-set -- Unicode category codes.
_ADDRESS_SCHEMES = frozenset({"http", "https"})  # nosemgrep: ep-word-set -- the URL schemes an MCP address uses.
#: The address rule refuses every character that JSON escapes, so the size bound holds for every valid address.
_ADDRESS_REFUSED = frozenset('"\\')

#: How often the store is looked for while it does not exist yet, and how often the drain counts are refreshed.
#: A cost bound, not a product value: a count may lag a landing by one interval.
PROBE_SECONDS = 30.0
COUNT_SECONDS = 15.0

_warned: set[tuple[str, str]] = set()
_warned_lock = threading.Lock()


def _warn_once(setting: str, raw: str, message: str) -> None:
    with _warned_lock:
        if (setting, raw) in _warned:
            return
        _warned.add((setting, raw))
    log.warning(message)


# --------------------------------------------------------------------------- settings


def valid_label(raw: str | None) -> str | None:
    """The label when `raw` is one line of 1 to 40 characters with no control or format character, else None."""
    if raw is None:
        return None
    label = raw.strip()
    if not 1 <= len(label) <= LABEL_MAX_CHARACTERS:
        return None
    if any(unicodedata.category(character) in _UNPRINTABLE_CATEGORIES for character in label):
        return None
    return label


def valid_address(raw: str | None) -> str | None:
    """An absolute http or https URL of at most 200 printable ASCII bytes with no space, quote or backslash.

    It carries no user information, query or fragment, because every refused caller sees the address.
    """
    if raw is None:
        return None
    address = raw.strip()
    if not address or len(address) > ADDRESS_MAX_BYTES:
        return None
    if any(not 0x21 <= ord(character) <= 0x7E or character in _ADDRESS_REFUSED for character in address):
        return None
    try:
        parts = urlsplit(address)
    except ValueError:
        return None
    if parts.scheme not in _ADDRESS_SCHEMES or not parts.hostname or "@" in parts.netloc or "?" in address or "#" in address:
        return None
    return address


def valid_vault_id(raw: str | None) -> str | None:
    """A UUID in its canonical spelling, or a Cloud cell id; else None."""
    if raw is None:
        return None
    value = raw.strip()
    if re.fullmatch(cloud_cell.CELL_ID_PATTERN, value):
        return value
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _mode_value(name: str, raw: str) -> bool:
    """Whether one mode setting turns the mode on. An unknown value turns it on and warns once."""
    value = raw.strip().lower()
    if value in _ON:
        return True
    if value in _OFF:
        return False
    # A typo during a migration would otherwise split writes across two vaults.
    _warn_once(name, raw, f"{name} has an unknown value; the vault serves read-only until it reads 1 or 0")
    return True


class _Fallback:
    """What a managed install's `service.env` says, read once per process for one vault."""

    __slots__ = ("values", "fail_closed", "unnamed")

    def __init__(self, values: Mapping[str, str], fail_closed: Mapping[str, str], *, unnamed: str | None = None) -> None:
        self.values = dict(values)
        # Each mode setting whose value the file cannot give, with the warning that says so; each turns the mode on.
        self.fail_closed = dict(fail_closed)
        # When the manifest names no vault: the warning a mode that holds gives. Only the mode settings were read.
        self.unnamed = unnamed


#: Keyed by the vault as the caller spelled it, so a call reads the cache without resolving a path.
_FALLBACKS: dict[str, _Fallback] = {}
_FALLBACK_LOCK = threading.Lock()
_NO_FALLBACK = _Fallback({}, {})


def _resolved(path: Path | str) -> Path | None:
    try:
        return Path(path).expanduser().resolve()
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def _fallback(vault_root: Path | str | None) -> _Fallback:
    """The `service.env` values for `vault_root`, when this process may read them; read once per process."""
    if vault_root is None:
        return _NO_FALLBACK
    key = os.fspath(vault_root)
    with _FALLBACK_LOCK:
        cached = _FALLBACKS.get(key)
    if cached is not None:
        return cached
    vault = _resolved(vault_root)
    found = _NO_FALLBACK if vault is None else _read_fallback(vault)
    with _FALLBACK_LOCK:
        _FALLBACKS.setdefault(key, found)
        return _FALLBACKS[key]


def _lookup(name: str, path: Path) -> tuple[str, str]:
    """The loader's outcome for one setting; a link whose target is gone is unreadable, never absent."""
    from ._hooks.evermatter_local_credentials import service_env_lookup

    status, value = service_env_lookup(name, path)
    if status == "absent" and not os.path.exists(path):
        # Only `os.path.lexists` admitted the file, so it is a dangling link: a mode it held may be on.
        return "unreadable", ""
    return status, value


def _rebound_to(vault: Path, path: Path) -> bool | None:
    """Whether the file's own vault path names `vault`, or None when the file cannot say which vault it names.

    A manifest written before a rebind still names the old vault, and the file then describes the one served.
    """
    status, value = _lookup(VAULT_PATH_ENV, path)
    if status in ("unreadable", "conflict"):
        return None
    if status != "set":
        return False
    # A relative path resolves against each reader's own working directory, so it cannot identify the served vault.
    if not Path(value.strip()).is_absolute():
        return None
    return _resolved(value.strip()) == vault


def _clears(status: str, name: str) -> str:
    """The settings that clear a hold: an unreadable file holds both spellings, and each one clears on its own."""
    names = READ_ONLY_ENVS if status == "unreadable" else (name,)
    return " and ".join(f"{each}=0" for each in names)


def _read_fallback(vault: Path) -> _Fallback:
    from ._hooks.evermatter_local_credentials import service_env_path
    from .install_info import managed_vault_root

    # Windows has no `service.env` path: a CLI process there reads its own environment only.
    path = service_env_path()
    if path is None:
        return _NO_FALLBACK
    try:
        os.lstat(path)
    except FileNotFoundError:
        return _NO_FALLBACK
    except OSError as error:
        # A closed config folder hides the manifest as well, so a hold here would freeze every vault; say it instead.
        if isinstance(error, PermissionError):
            # Name the folder that is closed: the first one from the root that this user cannot search.
            closed = next((folder for folder in reversed(path.parents) if not os.access(folder, os.X_OK)), path.parent)
            fix = f"give this user search (x) permission on {closed}"
        else:
            fix = f"repair the path to {path}"
        _warn_once("service.env", str(path), f"{path} cannot be checked ({error.strerror}); "
                   f"a read-only mode it sets is not read; {fix}")
        return _NO_FALLBACK
    managed = managed_vault_root()
    if managed is None:
        # The manifest names no vault, so the file may describe this one. Only its mode is read, and a mode it turns
        # on, or cannot give, holds: refusing a write on another vault costs less than taking one on a moving vault.
        # `{name}` stays a placeholder, replaced as text (a path may hold braces): the warning names the setting that clears the hold.
        hold = (f"the install manifest names no vault, so {path} may describe this one and its read-only mode holds; "
                "restore the manifest's vault_root, or set {name}=0 in this process's environment")
        modes: dict[str, str] = {}
        unknown: dict[str, str] = {}
        for name in READ_ONLY_ENVS:
            status, value = _lookup(name, path)
            if status == "set":
                modes[name] = value
            elif status in ("unreadable", "conflict"):
                unknown[name] = f"{path} cannot say {name} ({status}); {hold.replace('{name}=0', _clears(status, name))}"
        return _Fallback(modes, unknown, unnamed=hold)
    rebound = _resolved(managed) == vault or _rebound_to(vault, path)
    if not rebound:
        # The file describes the managed install's default vault, which the manifest names without reading it.
        if not any(os.environ.get(name, "").strip() for name in READ_ONLY_ENVS):
            # A file that cannot name its vault is not held either: the manifest is positive evidence that the file
            # describes another vault, which stays held. The installer keeps that evidence current after each run.
            why = ("cannot say which vault it serves, and the install manifest names another"
                   if rebound is None else "belongs to another vault")
            _warn_once("service.env", str(path), f"{path} {why}; this process reads only its own environment")
        return _NO_FALLBACK
    values: dict[str, str] = {}
    fail_closed: dict[str, str] = {}
    for name in SETTINGS:
        status, value = _lookup(name, path)
        if status == "set":
            values[name] = value
        elif status in ("unreadable", "conflict") and name in READ_ONLY_ENVS:
            # A writable vault that refuses one CLI write costs less than a read-only vault that takes one.
            fail_closed[name] = (f"{path} cannot say {name} ({status}); the vault serves read-only; "
                                 f"repair the file, or set {_clears(status, name)} in this process's environment")
    return _Fallback(values, fail_closed)


def _setting(name: str, vault_root: Path | str | None) -> str | None:
    raw = os.environ.get(name)
    if raw is not None and raw.strip():
        return raw
    if vault_root is None:
        return raw
    return _fallback(vault_root).values.get(name, raw)


def label(vault_root: Path | str | None = None) -> str | None:
    """The operator's label for this vault, or None. An invalid label is omitted with one warning."""
    raw = _setting(LABEL_ENV, vault_root)
    if raw is None or not raw.strip():
        return None
    found = valid_label(raw)
    if found is None:
        _warn_once(LABEL_ENV, raw, f"{LABEL_ENV} is not one line of 1 to {LABEL_MAX_CHARACTERS} printable characters; it is ignored")
    return found


def primary(vault_root: Path | str | None = None) -> dict[str, str] | None:
    """The vault that takes writes instead of this one: label, address and vault id, all valid, or None."""
    raws = {name: _setting(name, vault_root) for name in (PRIMARY_LABEL_ENV, PRIMARY_ADDRESS_ENV, PRIMARY_ID_ENV)}
    if not any(raw is not None and raw.strip() for raw in raws.values()):
        return None
    found = {
        "label": valid_label(raws[PRIMARY_LABEL_ENV]),
        "address": valid_address(raws[PRIMARY_ADDRESS_ENV]),
        "vault_id": valid_vault_id(raws[PRIMARY_ID_ENV]),
    }
    for (name, raw), value in zip(raws.items(), found.values(), strict=True):
        if value is None:
            _warn_once(name, str(raw), f"{name} is missing or invalid; no primary vault is configured")
    if not all(found.values()):
        return None
    if found["vault_id"] == vault_id(vault_root):
        # Rule 1 would send the refused call back to this read-only vault, so a primary that names it is unset.
        _warn_once(PRIMARY_ID_ENV, str(found["vault_id"]), f"{PRIMARY_ID_ENV} names this vault; no primary vault is configured")
        return None
    return found  # type: ignore[return-value]


def read_only(vault_root: Path | str | None = None) -> bool:
    """Whether this vault serves read-only: either mode setting on, or a `service.env` that cannot say."""
    # Each setting falls back on its own, so an environment that sets one name never hides the file's other one.
    on = []
    for name in READ_ONLY_ENVS:
        raw = os.environ.get(name)
        if raw is not None and raw.strip():
            on.append(_mode_value(name, raw))
            continue
        fallback = _fallback(vault_root)
        # Each warning comes only from a setting this process takes from the file, so none blames an overridden one.
        if name in fallback.fail_closed:
            _warn_once(name, fallback.fail_closed[name], fallback.fail_closed[name])
            on.append(True)
        elif name in fallback.values:
            held = _mode_value(name, fallback.values[name])
            if held and fallback.unnamed is not None:
                _warn_once(name, fallback.unnamed, f"{name}: {fallback.unnamed.replace('{name}', name)}")
            elif held and _turned_off_here(name):
                # This process turned the mode's other spelling off, so say which file setting still turns it on.
                _warn_once(name, "file-held", f"{name} in the service file turns the read-only mode on; "
                           f"this process's own setting does not clear it; set {name}=0 to clear it")
            on.append(held)
    return any(on)


def _turned_off_here(name: str) -> bool:
    """Whether this process's environment sets the mode's other spelling, and sets it off."""
    return any(_mode_value(other, raw) is False for other in READ_ONLY_ENVS
               if other != name and (raw := os.environ.get(other)) is not None and raw.strip())


def display_name(vault_root: Path | str | None = None) -> str:
    """The name a summary gives this vault: the operator's label, else the store's name."""
    return label(vault_root) or cloud_cell.store_identity()["name"]


def summary_suffix(*, mark_read_only: bool = False) -> str:
    """The parenthesis that ends a `user_summary`, read at render time: "(Home notes)", or on a read-only vault
    "(Archive, read-only; send a save here first; its refusal says where it may go)".

    A summary has no vault in scope, so it names the vault that this process serves.
    """
    root = bound_root()
    name = display_name(root)
    if not (mark_read_only and read_only(root)):
        return f"({name})"
    # Naming the primary here let agents route by its label and skip the refusal and the store check, and
    # "takes no new saves" read as "use the other one". Saying only "read-only" made agents give up before any
    # refusal. So the summary sends the save here, where the refusal names a primary only with its vault id.
    return f"({name}, read-only; send a save here first; its refusal says where it may go)"


_BOUND: list[Path] = []


def bind(vault_root: Path | str) -> None:
    """Name the vault that this process serves, for a result built where no call names it (a refusal)."""
    resolved = _resolved(vault_root)
    if resolved is not None:
        _BOUND[:] = [resolved]


def bound_root() -> Path | None:
    return _BOUND[0] if _BOUND else None


# --------------------------------------------------------------------------- the vault id


class _StoreId:
    __slots__ = ("value", "probed_at", "warmed")

    def __init__(self) -> None:
        self.value: str | None = None
        self.probed_at: float | None = None
        self.warmed = False


_STORE_IDS: dict[Path, _StoreId] = {}
_STORE_IDS_LOCK = threading.Lock()


def read_store_id(vault: Path, *, busy_timeout_ms: int | None = None) -> str | None:
    """Probe the current collection store without the per-path serving ID cache."""
    from contextlib import closing

    from .collection_store import connection, schema

    path = connection.store_path(vault)
    if not path.is_file():
        return None
    try:
        timeout = connection.BUSY_TIMEOUT_MS if busy_timeout_ms is None else busy_timeout_ms
        with closing(connection.open_reader(path, oldest=0, governed=False, busy_timeout_ms=timeout)) as conn:
            row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (schema.META_STORE_ID,)).fetchone()
    except Exception:  # noqa: BLE001 - an unreadable store is an unknown id, never an invented one
        log.debug("the store id could not be read", exc_info=True)
        return None
    return str(row[0]) if row is not None and row[0] else None


def vault_id(vault_root: Path | str | None) -> str | None:
    """The cell id on Cloud, else the collection store's `store_id`; None while no store exists.

    A store never changes its id, so a found id is kept for the process. A missing store is looked
    for at most once per `PROBE_SECONDS`, never once per result.
    """
    if cloud_cell.cloud_mode_enabled():
        cell = os.environ.get("EVERMATTER_CLOUD_CELL_ID", "").strip()
        return cell or None
    key = None if vault_root is None else _resolved(vault_root)
    if key is None:
        return None
    with _STORE_IDS_LOCK:
        entry = _STORE_IDS.setdefault(key, _StoreId())
        if entry.value is not None:
            return entry.value
        now = time.monotonic()
        if entry.probed_at is not None and now - entry.probed_at < PROBE_SECONDS:
            return None
        entry.probed_at = now
    found = read_store_id(key)
    if found is not None:
        with _STORE_IDS_LOCK:
            entry.value = found
    return found


def warm_vault_id(vault_root: Path | str | None) -> None:
    """Read an existing store's id now, when a tool is bound, so no result pays for the first read.

    Each vault is read once per process, however many tools bind to it. Only a found id is kept: a
    store that does not exist yet, or cannot say its id, leaves the interval probe to the results,
    exactly as if this call had not run.
    """
    if vault_root is None or cloud_cell.cloud_mode_enabled():
        return
    key = _resolved(vault_root)
    if key is None:
        return
    with _STORE_IDS_LOCK:
        entry = _STORE_IDS.setdefault(key, _StoreId())
        if entry.warmed or entry.value is not None:
            return
        entry.warmed = True
    try:
        found = read_store_id(key)
    except Exception:  # noqa: BLE001 - a bind never fails on the block's id; the results look for it again
        log.debug("the store id could not be read ahead of the first result", exc_info=True)
        return
    if found is not None:
        with _STORE_IDS_LOCK:
            _STORE_IDS.setdefault(key, _StoreId()).value = found


# --------------------------------------------------------------------------- admitted work

_ADMITTED: contextvars.ContextVar[bool] = contextvars.ContextVar("serving_vault_admitted", default=False)


@contextlib.contextmanager
def admitted_work():
    """Mark the calls inside as work that the vault admitted before the mode began, which the guard serves (D12).

    A drainer replay carries its own mark; this one serves admitted work that is not an intake row, such as a
    link fetch that a writable process accepted. The mode is read once per process, so no such work can be
    admitted while the mode is on.
    """
    token = _ADMITTED.set(True)
    try:
        yield
    finally:
        _ADMITTED.reset(token)


def in_admitted_work() -> bool:
    return _ADMITTED.get()


def frozen(vault_root: Path | str | None) -> bool:
    """Whether new work must wait here: the vault serves read-only and the caller is not admitted work (D12).

    The dispatcher guard and every background job that would queue new work read this one rule. A drainer
    replay and a resumed upload commit or link fetch are admitted work, so they land.
    """
    from . import write_intake

    if write_intake._REPLAY.get() is not None or in_admitted_work():  # noqa: SLF001
        return False
    return read_only(vault_root)


# --------------------------------------------------------------------------- the drain counts


#: `store.held` by kind; a kind is None while it cannot be read, and the whole is None before the first count.
Held = dict[str, int | None]


class _Counts:
    __slots__ = ("pending", "held", "refreshed_at", "running")

    def __init__(self) -> None:
        self.pending: int | None = None
        self.held: Held | None = None
        self.refreshed_at: float | None = None
        self.running = False


_COUNTS: dict[Path, _Counts] = {}
_COUNTS_LOCK = threading.Lock()


def _sum(parts: list[int | None]) -> int | None:
    # One unreadable part makes the whole count unknown: a partial count is never shown as the whole.
    return None if any(part is None for part in parts) else sum(parts)  # type: ignore[arg-type]


def _guarded(read) -> int | None:
    try:
        return read()
    except Exception:  # noqa: BLE001 - an unreadable counter is unknown, never 0
        log.debug("a drain counter could not be read", exc_info=True)
        return None


def drain_counts(vault_root: Path | str) -> tuple[int | None, Held]:
    """Read `pending` and `held` now: admitted work that has not landed, and work that waits for a person, by kind.

    Every admitted state that is not terminal counts in one of them, so `pending` 0 and each `held` kind 0 mean
    drained. Media jobs count in neither: they are derived work, which the destination derives again (D12).
    """
    from . import import_filing, link_acquisition, upload_sessions, write_intake
    from .collection_store import importer
    from .vault_store import mode

    vault = Path(vault_root)
    saves = _guarded(lambda: write_intake.drain_counts(vault)) or (None, None)
    intents = _guarded(lambda: mode.queued_projections(vault)) or (None, None)
    pending = _sum([saves[0], intents[0],
                    _guarded(lambda: link_acquisition.open_count(vault)),
                    _guarded(lambda: upload_sessions.open_commit_count(vault))])
    held = {
        "kept_saves": saves[1],
        "import_stages": _guarded(lambda: import_filing.unfinished_count(vault)),
        "projection_intents": intents[1],
        "running_imports": _guarded(lambda: importer.running_count(vault)),
    }
    return pending, held


def refresh_drain_counts(vault_root: Path | str) -> tuple[int | None, Held | None]:
    """Refresh the cached counts now and return them; the background refresh calls this."""
    key = _resolved(vault_root)
    if key is None:
        return None, None
    pending, held = drain_counts(key)
    with _COUNTS_LOCK:
        entry = _COUNTS.setdefault(key, _Counts())
        entry.pending, entry.held, entry.refreshed_at, entry.running = pending, held, time.monotonic(), False
    return pending, held


def _cached_counts(vault_root: Path | str | None) -> tuple[int | None, Held | None]:
    """The last counts, starting a refresh off the result path when they are older than `COUNT_SECONDS`."""
    key = None if vault_root is None else _resolved(vault_root)
    if key is None:
        return None, None
    with _COUNTS_LOCK:
        entry = _COUNTS.setdefault(key, _Counts())
        stale = entry.refreshed_at is None or time.monotonic() - entry.refreshed_at >= COUNT_SECONDS
        start = stale and not entry.running
        if start:
            entry.running = True
        pending, held = entry.pending, entry.held
    if start:
        def refresh() -> None:
            try:
                refresh_drain_counts(key)
            except Exception:  # noqa: BLE001 - a failed refresh leaves the counts unknown
                log.debug("the drain counts could not be refreshed", exc_info=True)
                with _COUNTS_LOCK:
                    entry.running = False

        threading.Thread(target=refresh, name="serving-vault-counts", daemon=True).start()
    return pending, held


# --------------------------------------------------------------------------- the block


def block(vault_root: Path | str | None) -> dict[str, Any]:
    """The `store` block: which vault served this result, and whether it serves read-only.

    It reads no store per result: settings are environment reads, the id is cached, and the
    counts come from the last background refresh.
    """
    found: dict[str, Any] = {**cloud_cell.store_identity(), "vault_id": vault_id(vault_root)}
    if (name := label(vault_root)) is not None:
        found["label"] = name
    if read_only(vault_root):
        pending, held = _cached_counts(vault_root)
        # A copy, so no result shares the cached breakdown with the next one.
        found.update(read_only=True, pending=pending, held=None if held is None else dict(held))
    if block_bytes(found) > BLOCK_MAX_BYTES:
        # Page and bootstrap budgets reserve this bound; a wide label with huge counts gives way, the name stays.
        found.pop("label", None)
    return found


def block_bytes(found: Mapping[str, Any]) -> int:
    return len(json.dumps(found, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


# --------------------------------------------------------------------------- the refusal

# The skills' `## Memory connectors` block states rules 1 to 3 for an agent; these texts and the refusal below
# word them for the server's reader, and tests/test_serving_vault.py keeps their shared phrases in step.

#: Rule 2: every failed-write message ends with it, so it arrives when it applies. A read-only refusal
#: carries rule 1 instead, and a refusal whose change was saved carries none. The fix that the refusal
#: names still runs here.
FAILED_WRITE_RULE = (
    "Never send this write through another memory connector; if it cannot succeed here, tell the person."
)
#: Rule 3: the compact bootstrap core carries it, because it applies before the first write.
WRITABLE_SERVERS_RULE = (
    "Use the chosen or default connector first, even if read-only. Only VAULT_READ_ONLY can redirect a save. "
    "With neither, read each store and ask first if writable store.vault_id values differ."
)
#: Rule 3 for the tools that create an item, which an agent that loads no skill reads at the moment it saves. It words
#: the skills' sentence itself, so `tests/test_serving_vault.py` keeps the two in step.
NEW_ITEM_RULE = (
    "If no connector is chosen or default and writable connectors show different store.vault_id values, "
    "ask which to use before writing."
)


def refusal(vault_root: Path | str | None, *, held_here: str | None = None):
    """The `VAULT_READ_ONLY` refusal: it names this vault, states rule 1 for a primary, and never offers a retry.

    `held_here` names what stays held on this vault ("A kept save", "A held upload") when the refused call acts
    on it: a kept save's refs and held bytes, or an upload id, mean nothing on another vault, so the refusal
    names no primary to send the call to.
    """
    from .cli_ops import OpError

    name = display_name(vault_root)
    found = None if held_here else primary(vault_root)
    lead = f"Nothing was saved: {name} is read-only."
    # The message carries rule 1 for an agent; a command that reports to the person prints this sentence instead.
    details: dict[str, Any] = {"committed": False, "user_summary": f"{name} is read-only, so nothing was saved."}
    if held_here:
        # Nothing new was saved, and the held item is still here: the person hears both.
        details["user_summary"] = f"{name} is read-only, so nothing changed. {held_here} stays held on this vault."
        message = f"{lead} {held_here} stays held on this vault. Tell the person, and write nothing elsewhere."
    elif found is not None:
        message = (f"{lead} Read each candidate connector's store before writing. "
                   f"Send the same call once only where you verified store.vault_id {found['vault_id']} "
                   f"({found['label']}) and store.read_only is absent or false. Never guess by name. "
                   "If none matches, tell the person and write nothing elsewhere.")
        details["primary"] = found
    else:
        message = f"{lead} Tell the person, and write nothing elsewhere."
    return OpError(VAULT_READ_ONLY, message, "", details=details)


def upload_refusal(vault_root: Path | str | None, *, verified: bool) -> dict[str, Any]:
    """The body of an upload route's read-only answer (status 503), sent before the route takes a ticket or a byte.

    An upload whose bytes have not all arrived is not admitted work: its next request gets this answer, and the
    bytes stay with the sender. Only a `verified` caller learns the operator's label and the primary, which takes
    the file instead; another caller learns only the store's default name. `verified` has no default, so a new
    route says whether it checked the credential.
    """
    name = display_name(vault_root) if verified else cloud_cell.store_identity()["name"]
    body: dict[str, Any] = {"code": VAULT_READ_ONLY, "reason": f"{name} is serving read-only"}
    if verified and (found := primary(vault_root)) is not None:
        body["reason"] += f"; send the file to {found['label']} at {found['address']}"
        body["primary"] = found
    return body


def reset_for_tests() -> None:
    """Forget every cached read, so a test sees its own settings and store."""
    with _FALLBACK_LOCK:
        _FALLBACKS.clear()
    with _STORE_IDS_LOCK:
        _STORE_IDS.clear()
    with _COUNTS_LOCK:
        _COUNTS.clear()
    with _warned_lock:
        _warned.clear()
    _BOUND.clear()
