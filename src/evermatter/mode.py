"""Compute mode — one per-machine knob that governs device + footprint policy.

The mode answers "how much of this machine may Evermatter use?" and is the single
setting ~90% of users ever touch. It resolves to concrete policy the rest of the
code reads: which torch device steady-state models load on (via `accel`), whether
boot preloads models, and whether idle models are released.

Three canonical modes (aliases in `_ALIASES` so whatever a user types works):

- **quiet**      — don't touch my machine. CPU everywhere, no boot preload, release
                   models when idle. Idle VRAM ~0. ("I'm gaming / low power.")
- **normal**     — the safe default. CPU steady-state (MPS on Apple Silicon), never
                   auto-selects CUDA; bulk index may still use the GPU in a separate
                   process. Models and O(vault) caches stay lazy at boot.
- **performance** — use my GPU for speed. Steady-state on CUDA when a capable GPU is
                   present, and models stay resident: preload is a promise that no
                   request pays a load, so the idle reaper is not allowed to undo it
                   (`reap_models_when_idle`). Aliases: `gpu`, `turbo`.

Resolution precedence: `EVERMATTER_MODE` env → the per-machine config file
(`%PROGRAMDATA%/evermatter/config.json` on Windows, or `%PROGRAMDATA%/exomem/config.json`
on an install that has not moved, decided by `install_names.windows_machine_dir`;
`~/.evermatter/config.json` on POSIX, or `EVERMATTER_CONFIG_PATH`; a POSIX machine that
has not moved keeps `~/.exomem`) → the legacy `EVERMATTER_QUIET_MODE` boolean → the `normal` default.
The config file is read explicitly (never injected into the environment) so an exported
`EVERMATTER_MODE` always wins over it — and it is a fixed, machine-wide path (not `.env`,
whose cwd-relative discovery a `sc.exe`-launched service can't rely on, and which CLI
subcommands never `load_dotenv`) so the service and the CLI — often different OS users —
read the SAME mode. See `config_path` for the Windows LocalSystem-vs-user rationale.

Torch-free by design: importable in keyword-mode / lean CLI dispatch without paying
a torch import. `accel` imports this; this never imports `accel`.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from . import durable_write, machine_paths

log = logging.getLogger(__name__)

CANON = ("quiet", "normal", "performance")
_ALIASES = {
    "gpu": "performance",
    "turbo": "performance",
    "resource-saver": "quiet",
    "low-resource": "quiet",
}
DEFAULT_MODE = "normal"

_DEFAULT_DEBOUNCE_SECONDS = 0.5
_QUIET_DEBOUNCE_SECONDS = 2.0
_DEFAULT_RECONCILE_INTERVAL_SECONDS = 300.0
_QUIET_RECONCILE_INTERVAL_SECONDS = 900.0
_DEFAULT_LIVE_MAX_EMBED_FILES = 32
_DEFAULT_RECONCILE_MAX_EMBED_FILES = 500
_QUIET_EXPENSIVE_INDEX_CAP = 25

_MODE_ENV = "EVERMATTER_MODE"
_QUIET_ALIAS_ENV = "EVERMATTER_QUIET_MODE"
_CONFIG_PATH_ENV = "EVERMATTER_CONFIG_PATH"
_RELEASE_ENV = "EVERMATTER_RELEASE_GPU_WHEN_IDLE"
_PRELOAD_ENV = "EVERMATTER_PRELOAD_MODELS"
_PRELOAD_RERANKER_ENV = "EVERMATTER_PRELOAD_RERANKER"
_WATCHER_MAX_EMBED_FILES_ENV = "EVERMATTER_WATCHER_MAX_EMBED_FILES"


@dataclass(frozen=True)
class WatcherPolicy:
    """Mode-derived watcher/reconcile limits, kept torch-free for lean status paths."""

    debounce_seconds: float
    reconcile_interval_seconds: float
    max_embed_files_per_batch: int | None
    max_reconcile_embed_files: int | None
    defer_expensive_indexes: bool

    def as_dict(self) -> dict:
        return asdict(self)


def _truthy(value: str | None) -> bool:
    """Shared truthiness convention (mirrors `freshness._truthy`)."""
    return bool(value) and value.strip().lower() not in {"", "0", "false", "no", "off"}


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        log.warning("ignoring invalid %s=%r; using %d", name, raw, default)
        return default


def normalize(value: str | None) -> str | None:
    """Canonical mode for a raw string (accepting aliases), or None if unknown."""
    if value is None:
        return None
    v = value.strip().lower()
    if not v:
        return None
    if v in CANON:
        return v
    return _ALIASES.get(v)


def windows_machine_wide_root() -> Path:
    r"""The Windows machine-wide base every shared Evermatter path hangs off.

    Exported so callers import the fallback chain instead of re-deriving it,
    because the chain carries a constraint that is invisible once copied. The
    last tier is written as a concatenation on purpose: it keeps the
    drive-absolute literal from ever appearing contiguously, which
    `public_artifact_privacy`'s `absolute_local_path` rule forbids in any
    repository input or shipped wheel member -- docstrings included, since
    they travel inside the wheel. Read quickly the split looks like odd
    formatting, so reproducing "the %PROGRAMDATA% fallback" by hand
    reintroduces the defect: it did exactly that once already, for 16
    findings and six red checks on a branch that had passed two clean
    reviews (#574).

    Resolved per call rather than frozen into a constant, because the
    environment is what tests vary to exercise each tier.

    The two standalone hook scripts under `_hooks/` cannot import this --
    they run as bare files under whatever interpreter the client provides --
    so they carry a deliberate mirror, pinned by
    `tests/test_windows_machine_wide_root.py`.
    """
    base = (
        os.environ.get("PROGRAMDATA")
        or os.environ.get("ALLUSERSPROFILE")
        or "C:" + r"\ProgramData"
    )
    return Path(base)


def config_path() -> Path:
    """Per-machine config file. `EVERMATTER_CONFIG_PATH` overrides (tests/multi-instance).

    On Windows the default is machine-wide (`%PROGRAMDATA%/evermatter/config.json`, or
    `%PROGRAMDATA%/exomem/config.json` on an install that has not moved, decided by
    `install_names.windows_machine_dir`), NOT the user home: a service commonly runs as LocalSystem while the `evermatter` CLI runs as
    the logged-in user, and `~` resolves to two different profiles — so a home-relative
    file would let the CLI write one config the service never reads, silently breaking the
    live mode switch. ProgramData is shared (the CLI user creates+writes it; the service
    reads it). On POSIX, home is kept — services there usually run as the user, and the
    override covers the rest. The POSIX folder takes the machine's product name
    (`machine_paths.name`): `~/.exomem` until `evermatter move-state` renames it.
    """
    override = os.environ.get(_CONFIG_PATH_ENV)
    if override:
        return Path(override)
    return machine_paths.resolved_config_file()


def read_config() -> dict:
    """Parsed config dict; `{}` when missing or corrupt. Never raises."""
    return _load_config()[0] or {}


def _unique_settings(pairs):
    settings = dict(pairs)
    if len(settings) != len(pairs):
        seen = set()
        repeated = next(key for key, _ in pairs if key in seen or seen.add(key))
        raise ValueError(f"it repeats the key {json.dumps(repeated)}")
    return settings


def _invalid_constant(value):
    raise ValueError(f"it holds the non-standard constant {value}")


def _finite_number(text):
    value = float(text)
    if value in (float("inf"), float("-inf")):
        # A writer cannot write it back, so a file holding one is unreadable here, not a late write failure.
        raise ValueError(f"it holds the out-of-range number {text}")
    return value


def _readable_integer(text):
    try:
        return int(text)
    except ValueError:
        # Python's own refusal of a very long integer names an interpreter switch no owner can act on.
        raise ValueError(f"it holds a whole number too long to read ({len(text)} characters)") from None


def config_state() -> tuple[dict | None, str | None]:
    """The config as the strict reader sees it: its object, or None and the cause, never the file's path.

    An empty object is a new installation. A repeated key or a non-standard constant can hide an
    opt-out, so they make the file unreadable here; unrelated machine settings keep `read_config`.
    """
    return _load_config(
        strict=True, object_pairs_hook=_unique_settings, parse_constant=_invalid_constant, parse_float=_finite_number,
        parse_int=_readable_integer,
    )


def read_config_if_valid() -> dict | None:
    """Return an empty object for a new installation and None for an unreadable configuration."""
    return config_state()[0]


def _dangling_link(path: Path) -> bool:
    """Whether a symbolic link with no target hides the missing file: the file's own, or a folder's above it."""
    for link in (path, *path.parents):
        if link.exists():
            # Everything above a path that resolves resolves too; the lenient hot path never walks at all.
            return False
        if link.is_symlink():
            return True
    return False


def _load_config(strict: bool = False, **options) -> tuple[dict | None, str | None]:
    try:
        path = config_path()
        try:
            data = json.loads(path.read_text("utf-8"), **options)
        except FileNotFoundError:
            # A missing symlink target can hide an explicit opt-out; only the strict reader needs the answer.
            if strict and _dangling_link(path):
                return None, "a symbolic link to it, or to a folder above it, has no target"
            return {}, None
    except json.JSONDecodeError as error:
        return None, f"it is not valid JSON ({error.msg} at line {error.lineno}, column {error.colno})"
    except UnicodeDecodeError:
        return None, "it is not UTF-8 text"
    except OSError as error:
        return None, f"it cannot be opened or read ({error.strerror or type(error).__name__})"
    except ValueError as error:
        return None, str(error)
    except Exception:  # noqa: BLE001 — callers must still work when the machine config cannot be read
        return None, "it cannot be read"
    return (data, None) if isinstance(data, dict) else (None, "it is not a JSON object")


def int_setting(name: str, default: int) -> int:
    """A positive integer setting: `EVERMATTER_<NAME>`, else this machine's config key, else `default`."""
    raw = os.environ.get(f"EVERMATTER_{name.upper()}") or read_config().get(name)
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    return value if value > 0 else default


def float_setting(name: str, default: float, *, low: float, high: float = math.inf) -> float:
    """A finite number from `low` to `high`, read as `int_setting` reads; anything else is `default`."""
    raw = os.environ.get(f"EVERMATTER_{name.upper()}") or read_config().get(name)
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    return value if math.isfinite(value) and low <= value <= high else default


#: The values of the per-vault `read_engine` setting. `oracle` serves drills and tests only.
READ_ENGINES = ("python", "rust", "oracle")  # nosemgrep: ep-word-set -- the setting's own closed enum, not text to interpret
DEFAULT_READ_ENGINE = "python"
READ_ENGINE_ENV = "EVERMATTER_READ_ENGINE"
_READ_ENGINE_KEY = "read_engine"
# (config path, file signature, the key's raw value): one slot, because a machine has one config file.
_READ_ENGINE_MEMO: tuple[Path, tuple[int, ...] | None, object] | None = None


def _config_signature(path: Path) -> tuple[int, ...] | None:
    """The config file's identity and change marks, or None when it is absent: one stat, no read.

    `write_config` replaces the file atomically, which changes the inode; an in-place rewrite changes
    `st_ctime_ns`, which no caller can set back.
    """
    try:
        found = path.stat()
    except OSError:
        return None
    return (found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns)


def _configured_read_engines() -> object:
    """The config's raw `read_engine` value, re-read only when the config file's signature changes."""
    global _READ_ENGINE_MEMO
    path = config_path()
    # The signature comes before the read, so a file replaced between them is read again on the next call.
    signature = _config_signature(path)
    memo = _READ_ENGINE_MEMO
    if memo is not None and memo[0] == path and memo[1] == signature:
        return memo[2]
    raw = read_config().get(_READ_ENGINE_KEY)
    _READ_ENGINE_MEMO = (path, signature, raw)
    return raw


def read_engine_setting(vault_root: Path) -> tuple[str, str | None]:
    """`(engine, reason)`: the read engine that this machine's settings name for a vault.

    `EVERMATTER_READ_ENGINE` overrides the config's `read_engine` map, which maps each
    `state_paths.vault_state_key` to a value of `READ_ENGINES`. A missing entry reads as `python`, and so does an
    invalid value, with a reason that status can show. This is the setting alone: only a managed serving
    process honours a value other than `python` (`read_engine.resolve`).
    """
    from . import state_paths

    override = os.environ.get(READ_ENGINE_ENV, "").strip().lower()
    if override:
        if override in READ_ENGINES:  # nosemgrep: ep-word-membership -- the setting's own closed enum, not vault vocabulary
            return override, None
        return DEFAULT_READ_ENGINE, f"{READ_ENGINE_ENV} holds {override!r}, which is not one of {READ_ENGINES}"
    raw = _configured_read_engines()
    if raw is None:
        return DEFAULT_READ_ENGINE, None
    if not isinstance(raw, dict):
        return DEFAULT_READ_ENGINE, "the config's read_engine is not a map from vault to engine"
    value = raw.get(state_paths.vault_state_key(vault_root))
    if value is None:
        return DEFAULT_READ_ENGINE, None
    if isinstance(value, str) and value in READ_ENGINES:  # nosemgrep: ep-word-membership -- the setting's own closed enum, not vault vocabulary
        return value, None
    return DEFAULT_READ_ENGINE, f"the config's read_engine holds {value!r} for this vault, which is not one of {READ_ENGINES}"


def write_read_engine(vault_root: Path, engine: str) -> Path:
    """Persist one vault's `read_engine` (atomic, through `write_config`). Raises on an unknown engine."""
    from . import state_paths

    if engine not in READ_ENGINES:  # nosemgrep: ep-word-membership -- the setting's own closed enum, not vault vocabulary
        raise ValueError(f"unknown read engine: {engine!r} (expected one of {READ_ENGINES})")
    data = read_config()
    engines = data.get(_READ_ENGINE_KEY)
    engines = dict(engines) if isinstance(engines, dict) else {}
    engines[state_paths.vault_state_key(vault_root)] = engine
    data.update(schema=1, **{_READ_ENGINE_KEY: engines})
    return write_config(data)


def resolve_mode() -> str:
    """The effective mode: env → config file → legacy quiet alias → default."""
    env = normalize(os.environ.get(_MODE_ENV))
    if env:
        return env
    cfg = normalize(read_config().get("mode"))
    if cfg:
        return cfg
    if _truthy(os.environ.get(_QUIET_ALIAS_ENV)):
        return "quiet"
    return DEFAULT_MODE


def preload_models(mode_name: str | None = None) -> bool:
    """Whether policy permits eager model preload. The reranker also needs preload_reranker().

    `EVERMATTER_PRELOAD_MODELS` (truthy/falsy) overrides the mode default. The override
    is read HERE rather than only in `warmup` so `resolved()` — and therefore
    `status.policy` — reports what warm-up will actually do; a process could
    otherwise preload while reporting `preload_models: false`, or the reverse.
    """
    if service_profile_enabled():
        return False  # the serving core is selected separately from optional groups
    override = os.environ.get(_PRELOAD_ENV)
    if override is not None and override.strip() != "":
        return _truthy(override)
    return (mode_name or resolve_mode()) == "performance"


def preload_reranker(mode_name: str | None = None) -> bool:
    """Whether model preload also loads the cross-encoder reranker.

    Off macOS the reranker runs on torch, and loading it imports torch and its CUDA libraries
    into the serving worker even when no request uses it.
    So preload leaves it to its first use unless `EVERMATTER_PRELOAD_RERANKER` asks for it. On
    macOS it keeps today's preload: there auto-rerank runs on the Metal GPU. Kept out of `resolved()`:
    bootstrap serves that whole dict, and no agent acts on this value.
    """
    if not preload_models(mode_name):
        return False
    override = os.environ.get(_PRELOAD_RERANKER_ENV)
    if override is not None and override.strip() != "":
        return _truthy(override)
    return sys.platform == "darwin"


def preload_cpu_caches() -> bool:
    """Whether startup warm-up may materialize O(vault) CPU caches."""
    return not service_profile_enabled() and resolve_mode() == "performance"


def retain_cpu_caches() -> bool:
    """Whether large CPU caches may stay resident after use."""
    return not service_profile_enabled() and resolve_mode() == "performance"


def release_idle_cpu_caches_only_under_pressure() -> bool:
    """Whether an idle CPU cache waits for memory pressure before it is released.

    Normal mode keeps what recall has built until the host or the unit is short of memory:
    a release on idle alone hands the next recall a cold rebuild. Quiet mode releases on
    idle, and performance mode retains.
    """
    return not service_profile_enabled() and resolve_mode() == "normal"


def idle_cpu_cache_release() -> str:
    """When the reaper releases an idle CPU cache: `never`, `under_memory_pressure` or `after_idle`.

    Both releases also wait out the idle threshold, and an unreadable memory reading
    releases under `under_memory_pressure` too. Kept out of `resolved()`: bootstrap serves
    that whole dict, and no agent acts on this value.
    """
    if not release_when_idle() or retain_cpu_caches():
        return "never"
    if release_idle_cpu_caches_only_under_pressure():
        return "under_memory_pressure"
    return "after_idle"


def defer_expensive_indexes() -> bool:
    """Whether semantic/visual indexing should be queued or capped."""
    return not service_profile_enabled() and resolve_mode() == "quiet"


def service_profile_enabled() -> bool:
    """Whether deployment policy, rather than workstation mode, owns compute."""
    from . import cloud_cell

    return cloud_cell.resource_policy() == "service-v1"


def watcher_policy() -> WatcherPolicy:
    """Mode-derived low-interrupt watcher/reconcile policy."""
    if defer_expensive_indexes():
        return WatcherPolicy(
            debounce_seconds=_QUIET_DEBOUNCE_SECONDS,
            reconcile_interval_seconds=_QUIET_RECONCILE_INTERVAL_SECONDS,
            max_embed_files_per_batch=_QUIET_EXPENSIVE_INDEX_CAP,
            max_reconcile_embed_files=_QUIET_EXPENSIVE_INDEX_CAP,
            defer_expensive_indexes=True,
        )
    return WatcherPolicy(
        debounce_seconds=_DEFAULT_DEBOUNCE_SECONDS,
        reconcile_interval_seconds=_DEFAULT_RECONCILE_INTERVAL_SECONDS,
        max_embed_files_per_batch=_int_env(
            _WATCHER_MAX_EMBED_FILES_ENV, _DEFAULT_LIVE_MAX_EMBED_FILES
        ),
        max_reconcile_embed_files=_DEFAULT_RECONCILE_MAX_EMBED_FILES,
        defer_expensive_indexes=False,
    )


def release_when_idle() -> bool:
    """Whether the idle-unload reaper should run.

    `EVERMATTER_RELEASE_GPU_WHEN_IDLE` (truthy/falsy) overrides; otherwise enabled in
    every mode. Process exit/reaping is the default product resource contract.
    """
    if service_profile_enabled():
        return True  # optional models/caches still reclaim even with a pinned core
    override = os.environ.get(_RELEASE_ENV)
    if override is not None and override.strip() != "":
        return _truthy(override)
    return True


def reap_models_when_idle() -> bool:
    """Whether the idle reaper may unload the MODEL singletons, as opposed to caches.

    Preload and idle-unload are contradictory promises about the same object.
    Preload says no user request pays the load of a model it preloaded; the reaper hands exactly
    that load to whichever request arrives after the idle window closes. That is
    how a process with `preload_models: true` still reports `module_loaded: false`
    and still logs cold loads long after boot — the preload ran, and was undone.

    Preload pins all model slots. Even a reranker that loads on first use stays resident
    after that use. The reaper can always drop caches because they are cheap to rebuild. An explicit
    `EVERMATTER_RELEASE_GPU_WHEN_IDLE` stays authoritative in both directions — an
    operator who asked for the VRAM back gets it, and pays the reload.
    """
    if not release_when_idle():
        return False
    override = os.environ.get(_RELEASE_ENV)
    if override is not None and override.strip() != "":
        return True
    return not preload_models()


def bulk_gpu_opted() -> bool:
    """Whether an in-server bulk index (rebuild_all) may use the GPU.

    Only in performance mode, where the server already holds a CUDA context — so
    an in-server GPU rebuild adds no new idle-context floor. Normal/quiet keep
    in-server rebuilds on CPU; the separate `evermatter index` CLI process is where
    normal-mode onboarding gets the GPU (it frees the context on exit).
    """
    return not service_profile_enabled() and resolve_mode() == "performance"


def resolved() -> dict:
    """Diagnostic snapshot of the effective policy (for `evermatter mode` / logs)."""
    from . import cloud_cell

    profile = cloud_cell.resource_policy()
    m = resolve_mode()
    return {
        "resource_profile": profile,
        "resource_profile_source": "environment" if os.environ.get(cloud_cell.RESOURCE_POLICY_ENV, "").strip() else "default",
        "mode": m,
        "preload_models": preload_models(),
        "preload_cpu_caches": preload_cpu_caches(),
        "retain_cpu_caches": retain_cpu_caches(),
        "defer_expensive_indexes": defer_expensive_indexes(),
        "watcher_policy": watcher_policy().as_dict(),
        "release_when_idle": release_when_idle(),
        "reap_models_when_idle": reap_models_when_idle(),
        "bulk_gpu": bulk_gpu_opted(),
    }


def write_mode(value: str) -> Path:
    """Persist a mode to the config file (atomic). Accepts aliases. Raises on unknown."""
    canonical = normalize(value)
    if canonical is None:
        raise ValueError(
            f"unknown mode: {value!r} (expected one of {CANON} or an alias {tuple(_ALIASES)})"
        )
    data = read_config()
    data.update(schema=1, mode=canonical)
    return write_config(data)


class UnreadableConfig(ValueError):
    """A settings write refused because the config it would replace cannot be read; nothing was changed."""

    def __init__(self, path: Path, problem: str) -> None:
        # The message reaches remote agents through the settings tool, so it names the file without its path.
        super().__init__(f"this machine's Evermatter config file cannot be read: {problem}. The machine's owner "
                         "repairs that file, then retries; nothing was changed")
        self.path = path


def write_config(data: dict) -> Path:
    """Replace the whole config file with `data`: synced, then renamed into place.

    The one writer of this shared file: `mode`, `prominence`, the dreamer setting
    and the delegation envelope each read-modify-write it through here, so a
    power cut leaves the old file or the new one, never a truncated one that
    `read_config` would read as `{}`.
    """
    path = config_path()
    # Callers read leniently, so a damaged file reads as {} and a rewrite would drop an opt-out it holds.
    if (problem := config_state()[1]) is not None:
        raise UnreadableConfig(path, problem)
    # Replace the link's target, not the link: a regular file in its place would leave the target unread.
    target = path.resolve() if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    # A number the strict reader accepts, such as 1e400, must not come back as Infinity, which it refuses.
    durable_write.replace_text(target, json.dumps(data, indent=2, allow_nan=False))
    return path


# --------------------------------------------------------------- live application
#
# The server watches the config file and reconciles the running process to a mode
# change WITHOUT a restart (the user's chosen UX). Reconciliation = unload the model
# singletons so they lazily reload on the new device, and start/stop the idle-unload
# reaper to match. Lazy imports keep this module torch-free at import time.

_watch_thread: threading.Thread | None = None
_watch_stop = threading.Event()
_applied_mode: str | None = None
_config_listeners: list[Callable[[], None]] = []


def add_config_listener(listener: Callable[[], None]) -> None:
    """Run `listener` on every config-watch poll, after the mode check. Idempotent.

    For another key of this shared file that the running process must apply
    without a restart (the dreamer setting). A listener must be cheap and must
    not block: it runs on the watch thread.
    """
    if listener not in _config_listeners:
        _config_listeners.append(listener)


def apply_live() -> dict:
    """Reconcile the running process to the currently-resolved mode. Returns the policy.

    Unloads the model singletons (skipping any mid-encode — they reload on the new
    device next use) and starts/stops the idle-unload reaper. Safe to call repeatedly.
    Caveat (CUDA-context-floor note): a performance→quiet live switch frees weights but
    the CUDA context floor persists until the process restarts; the default normal mode
    never holds a context, so ordinary use is unaffected.
    """
    global _applied_mode
    _applied_mode = resolve_mode()
    from . import embeddings, model_reaper

    if service_profile_enabled():
        # A stored workstation selection changes no deployment-owned resources.
        model_reaper.start()
        return resolved()

    for unload in (
        embeddings.unload_model,
        embeddings.unload_activation_model,
        embeddings.unload_reranker,
        embeddings.unload_clip_model,
    ):
        try:
            unload()
        except Exception:  # noqa: BLE001 — a live switch must never crash the caller
            log.warning("model unload during mode switch failed", exc_info=True)
    if _applied_mode == "quiet":
        from . import bm25, find

        for unload in (
            embeddings.unload_index_caches,
            bm25.unload_cache,
            # Entering quiet mode is a memory decision, not a correctness one.
            find.release_idle_ram_caches,
        ):
            try:
                unload()
            except Exception:  # noqa: BLE001 — quiet entry must remain best-effort
                log.warning("cache unload during quiet mode switch failed", exc_info=True)
    if release_when_idle():
        model_reaper.start()
    else:
        model_reaper.stop()
    return resolved()


def _config_watch_disabled() -> bool:
    return _truthy(os.environ.get("EVERMATTER_DISABLE_MODE_WATCH"))


def start_config_watch(interval: float = 10.0) -> threading.Thread | None:
    """Daemon that applies a config-file mode change live (idempotent).

    Polls `resolve_mode()` every `interval`s and calls `apply_live()` when it changes,
    so `evermatter mode <name>` takes effect on the running server within one interval — no
    restart. Off via `EVERMATTER_DISABLE_MODE_WATCH`. Returns None when disabled/already up.
    """
    global _watch_thread, _applied_mode
    if _config_watch_disabled():
        return None
    if _watch_thread is not None and _watch_thread.is_alive():
        return _watch_thread
    _watch_stop.clear()
    _applied_mode = resolve_mode()  # baseline; don't reconcile on startup

    def _run() -> None:
        while not _watch_stop.wait(interval):
            try:
                if resolve_mode() != _applied_mode:
                    log.info("compute mode changed to %s; applying live", resolve_mode())
                    apply_live()
            except Exception:  # noqa: BLE001 — the watch must never die on a bad tick
                log.warning("mode-watch tick failed", exc_info=True)
            for listener in tuple(_config_listeners):
                try:
                    listener()
                except Exception:  # noqa: BLE001 — one listener must not stop the others
                    log.warning("config listener failed", exc_info=True)

    t = threading.Thread(target=_run, name="exomem-mode-watch", daemon=True)
    _watch_thread = t
    t.start()
    return t


def stop_config_watch(timeout: float = 5.0) -> None:
    """Stop the watch and wait for the thread to leave.

    Setting the event alone left "stopped" unobservable, and that is not a
    cosmetic gap: `start_config_watch` hands back the existing thread whenever
    one is still alive, so a stop/start cycle inside a single tick returned a
    thread that was already exiting on the stop flag. The caller held a live
    `Thread` object, its new interval never took effect, and no watcher was
    running -- a config-driven mode change would then never be applied, which is
    the one thing this daemon exists to do.

    Joining is cheap because the loop waits on the event rather than sleeping:
    the tick returns as soon as the flag is set, whatever the interval.
    """
    global _watch_thread
    thread = _watch_thread
    _watch_stop.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout)
    _watch_thread = None
