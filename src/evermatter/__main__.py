"""`python -m evermatter` entry point.

Subcommands:
- (default) serve the MCP server — `python -m evermatter [--transport ...]`
- `setup` — guided one-command local onboarding (scan → init → doctor → register → skill)
- `setup --remote` — guided remote-connector onboarding (tunnel → .env + GitHub OAuth
  → `doctor --profile remote --probe` gate → connector URL) for claude.ai / iOS access
- `init` — bootstrap a fresh Evermatter scaffold into a vault
- `install-skill` — install the Evermatter skill into Claude Code
- `personalize` — scan a vault and generate a starter `_access.yaml` (readonly/excluded siblings)
- `install-hook` — wire the KB capture + retrieval hooks into Claude Code or Codex
- `demo` — the packaged 30-second proof: doctor → find → get → audit against a
  bundled sample vault, no clone/config/vault needed (`uvx evermatter demo`)
- `studio` — print the local Review Studio URL; `--open` launches it explicitly
- `tui` — launch the interactive terminal UI over the same product commands
  (requires the optional `tui` extra; needs an interactive terminal)
- `doctor` — read-only local install/setup preflight
- `agenda` — print the owner's whole agenda from the running service as one JSON object; reads no vault
- `auth sessions|revoke` — durable MCP session administration
- `governance-schema status|plan-migration|stage-migration|commit-migration|restore-migration-backup|downmigrate` — offline schema control
- `cell-init` — idempotent Evermatter Cloud cell init-container entrypoint: vault
  init when absent, then offline state migration; no governance schema
  migration, no custody environment
- `cell-export` — Evermatter Cloud owner export Job: the canonical ZIP of a held
  cell, uploaded to controller-presigned parts; reports sizes and digests only
- `cell-media-census` — Evermatter Cloud backup Job: the cell's last census of its
  evicted originals from its drain record, or `unknown unknown` when it cannot say
- `cell-media-storage` — Evermatter Cloud backup Job: the cell's last reading of its
  vault and media storage figures from its storage record, or nothing when it cannot say
- `cell-media-manifest` — Evermatter Cloud backup Job: the media manifest that each
  snapshot carries, or an unknown manifest when the census cannot say
- `cell-media-collect` — Evermatter Cloud backup Job: condemn the released media
  names that no retained snapshot's manifest reaches
- `cell-original-offer` — Evermatter Cloud operator Job: keep one original from a backup
  snapshot as the serving cell's fixity kept copy, so the next pass restores it
- `status` — resource posture/residency diagnostics without loading models
- `warm` — pre-download/load the search models (bge, reranker, CLIP) so the first
  server start doesn't pay the download in the background; optional `--vault`
  also warms the lexical caches
- `backfill-media` — make pre-existing Evidence binaries searchable (sidecar + OCR/ASR/PDF + CLIP)
- `index` — build/refresh the semantic (bge) vector index incrementally; `--scope vault`
  (or EVERMATTER_INDEX_SCOPE=vault) makes notes OUTSIDE the managed root semantically searchable
- `enroll-speaker` / `list-speakers` / `remove-speaker` — manage named-speaker voice profiles
  for opt-in diarization (desk-side admin; never an MCP tool)
"""

from __future__ import annotations

import time

#: When this process reached the package's own code: `evermatter agenda` counts its deadline from here, so the
#: imports below are inside it (`agenda_client`). The imports after this clock are why E402 is waived on them.
STARTED = time.monotonic()

import argparse  # noqa: E402
import asyncio  # noqa: E402
import contextlib  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import sys  # noqa: E402
from collections.abc import Callable, Iterable, Iterator  # noqa: E402
from dataclasses import replace  # noqa: E402
from pathlib import Path  # noqa: E402

from . import env_compat, semantic_authoring  # noqa: E402
from .kbdir import Layout, managed_join, managed_root_label, managed_root_rel  # noqa: E402


def _module_available(name: str) -> bool:
    """Cheaply detect an optional local capability without importing it."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _configure_local_search_capabilities(action: str | None) -> tuple[str, ...]:
    """Keep lean direct CLI retrieval on its intentionally installed lanes.

    The managed service can carry model/media extras while PATH-visible uv-tool
    commands stay lean. A local ``ask``/legacy ``find`` must not import missing
    model stacks merely to discover that BM25 is its available backend. Return
    only the fallback variables introduced for this invocation so callers can
    restore the surrounding process environment without touching explicit user
    configuration.
    """
    if action not in {"ask", "ask_memory"}:
        return ()
    model_stack_available = _module_available("torch") and _module_available(
        "sentence_transformers"
    )
    introduced: list[str] = []
    if not model_stack_available:
        for name in (
            "EVERMATTER_DISABLE_EMBEDDINGS",
            "EVERMATTER_DISABLE_RANKING",
            "EVERMATTER_DISABLE_CLIP",
        ):
            if name not in os.environ:
                os.environ[name] = "1"
                introduced.append(name)
    return tuple(introduced)


def _is_cli_only_invocation(raw: list[str]) -> bool:
    """Whether `raw` routes to a one-shot CLI command rather than `serve`."""
    if not raw or raw[0].startswith("-"):
        return False
    if raw[0] in _CLI_ONLY_SUBCOMMANDS:
        return True
    if raw[0] in _core_op_names(expose_tier2=True):
        return True
    return raw[0] in _simple_cli_action_names()


# The cell Jobs' commands, which `main` runs before it loads the CLI, the server framework or the native
# runtime: each bounds itself in seconds on one CPU. A Job pod is not a Cloud-mode process, so the runtime bootstrap
# would refuse the cell image's service resource profile.
# nosemgrep: ep-word-set -- This CLI's own parser registers these subcommand names.
_LEAN_COMMANDS: frozenset[str] = frozenset(
    {"cell-backup", "cell-restore", "cell-media-census", "cell-media-storage", "cell-media-manifest", "cell-media-collect",
     "cell-original-offer"}
)


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except env_compat.SettingsConflict as conflict:
        print(f"evermatter: not run. {conflict}", file=sys.stderr)
        return 2


def _main(argv: list[str] | None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw[:1] == ["agenda"]:
        # Ahead of the lean commands: `_run_command` imports vault code, and this command opens no vault. It reads
        # no placement setting either, so a placement conflict does not stop it.
        from . import agenda_client

        return agenda_client.run(raw[1:], started=STARTED)
    serving = (not raw or raw[0].startswith("-")) and not env_compat.asks_only_to_identify(raw)
    from . import folder_settings

    # Before the first read of a setting: only an HTTP server uses the `.env` of whatever folder it starts in.
    folder_settings.begin(
        http_server=serving and _serve_parser().parse_args(raw).transport != "stdio", vault=_vault_flag_value(raw)
    )
    if not serving:
        from .fastmcp_env import ignore_working_folder

        ignore_working_folder()
    if raw[:1] and raw[0] in _LEAN_COMMANDS:
        env_compat.refuse_process_conflicts()
        return _run_command(raw[0], raw[1:])
    from .runtime_resources import bootstrap, preload_local_dotenv_policy

    preload_local_dotenv_policy()
    bootstrap()
    # Named commands and identification/help keep their completion wait. A
    # serving route skips it only when its managed lifecycle already joined.
    try:
        return _run_cli(argv)
    finally:
        from . import graph_sync, service_standby

        drained = (
            graph_sync.drain_active_rebuilds(timeout=0.0)
            if serving and service_standby.graph_cleanup_attempted()
            else graph_sync.drain_active_rebuilds()
        )
        if not drained:
            print(
                "evermatter: a graph rebuild did not finish before exit; the change is "
                "committed and `evermatter reconcile` will bring the graph up to date",
                file=sys.stderr,
            )
        # A local command or TUI can own the store. Flush while its worker threads can still run.
        # Keep the identification and help paths free of lease imports.
        if not serving and "evermatter.embedded_lease" in sys.modules:
            from . import embedded_lease, writer_lease

            if embedded_lease.shares_lease():
                writer_lease.stop_server_lifecycle()


def _run_cli(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw in (["--version"], ["--version", "--json"]):
        # Keep this before command-registry and optional capability imports.  A
        # lean uv-tool command must always be able to identify itself and the
        # separately managed service it is paired with.
        from .install_info import print_version

        return print_version(as_json="--json" in raw)
    if not env_compat.asks_only_to_identify(raw):  # help acts on no setting
        env_compat.refuse_process_conflicts()
    if raw and raw[0] == "find":
        # `find` was the original friendly retrieval command.  Keep existing
        # scripts useful while the current product language calls it `ask`.
        raw[0] = "ask"
    refusal = _unsupported_platform_refusal(raw)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 2
    if _is_cli_only_invocation(raw):
        from .logging_config import configure_logging, resolve_log_dir

        configure_logging(resolve_log_dir(), process="cli")
    introduced = _configure_local_search_capabilities(raw[0] if raw else None)
    try:
        return _dispatch_main(raw)
    finally:
        for name in introduced:
            os.environ.pop(name, None)


#: Commands that must keep working where Evermatter cannot serve a vault. A user
#: on an unsupported platform has to be able to ask what is wrong and get an
#: answer, so diagnosis and identification stay reachable; everything else
#: touches a vault and would otherwise fail per-operation, deep in a write,
#: describing a permanent platform fact as an unavailable filesystem route.
_PLATFORM_INDEPENDENT_COMMANDS = frozenset({"doctor", "install-info"})


def _unsupported_platform_refusal(raw: list[str]) -> str | None:
    """One clear refusal for a host with no held-filesystem backend, or None."""
    # A bare invocation prints usage, and a bare flag identifies or explains.
    # Neither touches a vault, and a user who cannot run Evermatter still needs to
    # be able to read what it would have done.
    if not raw or raw[0] in _PLATFORM_INDEPENDENT_COMMANDS or raw[0].startswith("-"):
        return None
    from . import held_fs

    support = held_fs.platform_support()
    if support.supported:
        return None
    command = raw[0] if raw else "evermatter"
    return (
        f"evermatter: {command} cannot run here. {support.reason}. "
        "Run `evermatter doctor` for the full report."
    )


def _vault_flag_value(raw: list[str]) -> str | None:
    """The value of the last `--vault` in `raw`, in either spelling (`--vault X`, `--vault=X`), or None."""
    # `--vault` is a flag that this CLI defines, so reading it here is reading its own grammar, not guessing at free text.
    found = None
    for index, token in enumerate(raw):
        if token == "--vault" and index + 1 < len(raw):
            found = raw[index + 1]
        elif token.startswith("--vault="):
            found = token.partition("=")[2]
    return found


def _bind_vault_flag(raw: list[str]) -> Exception | None:
    """Bind the managed root of the vault this command reads, so it reads that vault's layout.

    The vault is the one `--vault` names, else `EVERMATTER_VAULT_PATH`, the order every command applies.
    A process serves a single vault (design L2), and many commands read the vault path without
    `resolve_vault`, so they would read a `root` vault as `nested`. Return the failure when the vault
    cannot say its layout, else None. `_run_command` refuses a subcommand that declares that it reads
    pages (`cli_fence.refuse_unread_layout`); every other command runs and reports the vault itself, as
    status and doctor do.
    """
    value = _vault_flag_value(raw) or os.environ.get("EVERMATTER_VAULT_PATH")
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_dir():
        return None
    from . import layout

    try:
        layout.bind(path)
    except Exception as failure:  # noqa: BLE001 - the store's read errors are open-ended; the caller refuses or reports each one
        return failure
    return None


def _dispatch_main(raw: list[str]) -> int:
    unread_layout = _bind_vault_flag(raw)
    if raw and raw[0] in _COMMANDS:
        return _run_command(raw[0], raw[1:], unread_layout=unread_layout)
    # Registry-driven product operations (reads + writes): `evermatter ask_memory "..."`,
    # `evermatter remember ...`, etc. Product commands take precedence over old
    # short aliases when a name overlaps.
    if raw and not raw[0].startswith("-") and raw[0] in _core_op_names():
        # What it prints for a person holds no control character already, so this changes its JSON only.
        with _json_output():
            return _core_op_main(raw)
    if raw and not raw[0].startswith("-") and raw[0] in _simple_cli_action_names():
        with _plain_command(raw[0], raw):
            return _simple_action_main(raw)
    # A real tier-2 op invoked while EVERMATTER_DISABLE_TIER2 is set would otherwise fall
    # through to the serve parser and emit a confusing argparse error — name it instead.
    if (
        raw
        and not raw[0].startswith("-")
        and not _expose_tier2()
        and raw[0] in _core_op_names(expose_tier2=True)
    ):
        print(
            f"Error [UNAVAILABLE]: operation {raw[0]!r} is unavailable (tier-2 disabled)",
            file=sys.stderr,
        )
        return 2
    return _serve_main(raw)


class _DotenvConflict(Exception):
    """The working-directory `.env` would replace exported values; a credential write must not guess."""

    def __init__(self, keys: list[str]) -> None:
        super().__init__(", ".join(keys))
        self.keys = keys


class _SessionStoreRefused(ValueError):
    """The settings leave it open which session store the operator means; the message says what to set."""


class _DamagedGeneration(Exception):
    """The store answered with a generation record that cannot be read; the message says where the record is."""


#: Settings that say where the service's own settings and mode come from: never the working folder's to choose.
_SERVICE_PLACE_SETTINGS = ("EVERMATTER_SERVICE_ENV", "EVERMATTER_CLOUD_CELL")


def _dotenv_conflict_message(command: str, conflict: _DotenvConflict) -> str:
    return (
        f"{command}: not run. The working-directory .env sets {', '.join(conflict.keys)} "
        f"(under that name or an alias: {', '.join(p + '*' for p in env_compat.ALIAS_PREFIXES)}) "
        "to a different value than this process's environment, so it is unclear which "
        "deployment to act on. Unset those variables, remove them from the .env, or run "
        "from a directory without that .env."
    )


def _load_cwd_dotenv(*, refuse_conflicts: bool = False) -> dict[str, str]:
    """Load the operator's cwd `.env`, as the local CLI always has.

    Never in a cloud cell: its environment is the pod spec, and "no `.env`
    file is loaded" (design D1.6) covers every loader, the CLI's included.
    Never from inside a vault: a `.env` a remote writer planted there (for
    example to set `EVERMATTER_OAUTH_STORAGE_URL`) must not become CLI
    configuration just because an operator ran a command from inside it --
    the same guard `server_runtime` applies to the service's own load.

    The `.env` still wins over exported values. A command that writes
    credentials or sessions passes `refuse_conflicts`: when the `.env` would
    replace an exported value with a different one, or either source sets an
    `EXOMEM_X` and `EVERMATTER_X` to different values, it stops instead of
    acting on a store the operator did not name. Other commands warn, except
    that a placement setting in conflict always stops the command. The
    comparison uses the `.env`'s names renamed to `EVERMATTER_*`, so an
    `EXOMEM_X` line conflicts with an exported `EVERMATTER_X`.

    No command takes one of fastmcp's settings from the file. With
    `refuse_conflicts`, only Evermatter's own settings are taken, without the
    two that say where the service's settings come from: any other line could
    move the session store, which `agenda_session.take_service_store` finds
    through the environment and the service's `service.env` only. The file's
    shared storage is refused beside a signing key or a storage token that only
    the environment holds.

    A file that does not count is named on stderr, except with `refuse_conflicts`: that caller does so itself, once
    it knows that it goes on.

    Returns all that the file sets, also what was not taken.
    """
    from . import cloud_cell, folder_settings

    if refuse_conflicts:
        env_compat.refuse_process_conflicts(every_setting=True)
    if cloud_cell.cloud_mode_enabled():
        return {}
    from .dotenv_guard import working_directory_dotenv

    dotenv_path = working_directory_dotenv(takes=None if refuse_conflicts else folder_settings.COMMAND_TAKES)
    if dotenv_path is None:
        return {}
    accepted, conflicts = env_compat.dotenv_settings(dotenv_path)
    settings = {key: value for key, value in accepted.items() if not env_compat.is_fastmcp_setting(key)}
    if refuse_conflicts:
        settings = {
            key: value for key, value in settings.items()
            if key.startswith(env_compat.CANONICAL_PREFIX) and key not in _SERVICE_PLACE_SETTINGS
        }
    env_compat.settle_conflicts(
        conflicts, source="the working-directory .env", refuse_all=refuse_conflicts
    )
    # Names only: the values may be secrets.
    replaced = sorted(
        key for key, value in settings.items() if key in os.environ and os.environ[key] != value
    )
    if replaced and refuse_conflicts:
        raise _DotenvConflict(replaced)
    if refuse_conflicts:
        _refuse_storage_for_an_exported_secret(settings)
    if replaced:
        print(
            f"warning: the working-directory .env replaces exported {', '.join(replaced)}",
            file=sys.stderr,
        )
    env_compat.apply_settings(settings, override=True)
    return accepted


def _refuse_storage_for_an_exported_secret(settings: dict[str, str]) -> None:
    """Refuse a `.env` that picks the shared storage for a signing key or a storage token of the environment alone."""
    from .session_settings import storage_identity

    # The command proves itself to the storage with these two.
    secrets = {"EVERMATTER_JWT_SIGNING_KEY": "signing key", "EVERMATTER_OAUTH_STORAGE_TOKEN": "storage token"}
    exported = [what for name, what in secrets.items()
                if os.environ.get(name, "").strip() and not settings.get(name, "").strip()]
    if not exported:
        return
    chosen = storage_identity({**os.environ, **settings})
    if chosen[0] and chosen != storage_identity(os.environ):
        raise _SessionStoreRefused(
            f"the working-directory .env sets EVERMATTER_OAUTH_STORAGE_* for a {' and a '.join(exported)} that comes "
            "from the environment. Export the same EVERMATTER_OAUTH_STORAGE_URL and EVERMATTER_OAUTH_STORAGE_NAMESPACE "
            "beside it, or run from a directory without that .env"
        )


def _say_unused_file(error: Exception | None = None) -> None:
    """Name a file of the folder that does not count, once an auth command goes on without it or stops with `error`."""
    from . import folder_settings

    unused = folder_settings.current_notice(without=folder_settings.GO_ON if error is None else (
        "To go on without the file, correct the environment that starts the command."))
    if error is not None:
        said = f"{str(error).rstrip('.')}. Also, {unused}" if unused else error
        print(f"auth configuration error: {said}", file=sys.stderr)
    elif unused:
        print(f"warning: {unused}", file=sys.stderr)


def _load_session_settings(*, writes: bool = False) -> None:
    """The settings of a command that opens the session store, in place before fastmcp loads and reads its own.

    The service's store is found before the working folder's `.env` is applied, so no line of it can move the store.
    A command that `writes` stops when it cannot tell which store the operator means; a listing says so and goes on.
    """
    from . import cloud_cell, folder_settings
    from .agenda_session import chosen_home, take_service_store
    from .fastmcp_env import ignore_working_folder
    from .session_settings import storage_identity

    env_compat.refuse_process_conflicts(every_setting=True)
    if cloud_cell.cloud_mode_enabled():
        ignore_working_folder()
        env_compat.promote_legacy()
        return
    named = bool(storage_identity(os.environ)[0] or chosen_home(os.environ))
    problem, shared = take_service_store()
    folder = _load_cwd_dotenv(refuse_conflicts=True)
    if not folder and (unused := folder_settings.unused_file()) is not None:
        # Compared with the store in force and never applied: a person who meant that file must not write elsewhere.
        # A line that needs the environment is unknown, so it gets a value that equals no store.
        folder = {name: "${}" if value is None else value
                  for name, value in folder_settings.unread_settings(unused).items()}
    env_compat.promote_legacy()
    remedy = ("The service's session store is unknown. Correct that, or set FASTMCP_HOME to the full path of the "
              "service's fastmcp folder")
    if problem is None and shared[0] and shared != storage_identity(os.environ):
        problem = "the service's service.env names a shared session storage, which this environment does not"
        remedy = ("Set EVERMATTER_OAUTH_STORAGE_URL, its namespace and its token in the environment that starts this "
                  "command, as service.env sets them")
    if problem is not None and not named:
        if writes:
            raise _SessionStoreRefused(f"{problem}. {remedy}")
        print(f"warning: {problem}; the session store comes from this environment alone", file=sys.stderr)
    if (ignored := _ignored_store(folder)) is not None:
        if writes:
            raise _SessionStoreRefused(
                f"{ignored}. To use the store in force, run from another directory. "
                f"{folder_settings.OWN_FOLDER}: to use the folder's store, export its line yourself"
            )
        print(f"warning: {ignored}", file=sys.stderr)


def _ignored_store(folder: dict[str, str]) -> str | None:
    """What to say when the working folder's `.env` names another session store than the one in force, or None."""
    from .agenda_session import chosen_home
    from .session_settings import session_store_name, storage_identity

    storage = storage_identity(folder)
    if storage[0] and storage != storage_identity(os.environ):
        return ("the EVERMATTER_OAUTH_STORAGE_URL line in the working-directory .env is ignored; the session store in "
                f"force is {session_store_name()}")
    home = chosen_home(folder)
    if home is None:
        return None
    if storage_identity(os.environ)[0]:
        # A folder that sets the shared storage itself keeps no sessions under its FASTMCP_HOME.
        same = bool(storage_identity(folder)[0])
    else:
        from fastmcp import settings

        # As text: only the folder names `home`, so nothing asks the system about it.
        in_force = (os.path.abspath(settings.home), os.path.realpath(settings.home))
        same = os.path.normcase(os.path.abspath(home)) in map(os.path.normcase, in_force)
    if same:
        return None
    return (f"the FASTMCP_HOME line in the working-directory .env is ignored; the session store in force is "
            f"{session_store_name()}")


def _build_auth_session_authority(*, writes: bool = False):
    """Load operator configuration and reuse the HTTP auth authority factory.

    Keeping this adapter tiny makes the CLI and HTTP paths share the exact same
    issuer, audience, storage namespace, and local-vs-HA selection without
    importing server auth during unrelated CLI startup.
    """
    _load_session_settings(writes=writes)
    base_url = os.environ.get("EVERMATTER_BASE_URL", "").strip().rstrip("/")
    if not base_url:
        raise ValueError("EVERMATTER_BASE_URL is required for session administration")
    from .server_auth import build_session_authority

    return build_session_authority(base_url=base_url)


def _session_metadata(
    record, *, current_generation: str, binding: object | None = None
) -> dict[str, object]:
    effective_status = record.status
    if effective_status == "active" and record.generation != current_generation:
        effective_status = "generation_revoked"
    # Whether this session's identity is the one the host bound as the owner
    # (EVERMATTER_OWNER_OAUTH_SUBJECT): its requests then act as the owner.
    owner_equivalent = (
        binding is not None
        and record.github_user_id == getattr(binding, "user_id", None)
        and record.issuer == getattr(binding, "issuer", None)
    )
    from .local_ingress import LOCAL_AUDIENCE

    # A local-ingress session always acts as the owner (`owner-local`).
    local = record.audience == LOCAL_AUDIENCE
    return {
        "session_id": record.session_id,
        "client_id": record.client_id,
        "scopes": list(record.scopes),
        "github_login": record.github_login,
        "github_user_id": record.github_user_id,
        "issued_at": record.issued_at,
        "status": effective_status,
        "owner_equivalent": owner_equivalent or local,
        "ingress": "local" if local else "public",
    }


#: A local client's label: it lands in access logs, so it is kept to a short,
#: plain identifier the operator chose.
_LOCAL_CLIENT_LABEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}", re.ASCII)


def _write_private_token(path: Path, bearer: str) -> None:
    """Create `path` exclusively, owner-only, and write the bearer to it."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        os.write(descriptor, f"{bearer}\n".encode("ascii"))
    finally:
        os.close(descriptor)


def _issue_local_main(args: argparse.Namespace) -> int:
    """`evermatter auth issue-local`: mint a local client session into a 0600 file.

    The token is never printed or logged. A file that cannot be written leaves
    no usable session behind: the new session is revoked before returning.
    """
    from .auth_sessions import SessionStoreUnavailable

    output = Path(args.output).expanduser()
    if output.exists() or output.is_symlink():
        print(f"issue-local: {output} already exists; choose a new path", file=sys.stderr)
        return 2
    try:
        _load_session_settings(writes=True)
    except _DotenvConflict as conflict:
        print(_dotenv_conflict_message("auth issue-local", conflict), file=sys.stderr)
        return 2
    except _SessionStoreRefused as refusal:
        print(f"auth issue-local: not run: {refusal}.", file=sys.stderr)
        return 2
    try:
        from .server_auth import build_local_session_authority
        from .session_settings import LOCAL_SCOPES, local_owner_identity

        identity = local_owner_identity()
        authority = build_local_session_authority()
        _say_unused_file()
    except (SessionStoreUnavailable, OSError):
        print(
            "session authority unavailable; check storage configuration and connectivity",
            file=sys.stderr,
        )
        return 1
    except (ValueError, RuntimeError) as error:
        _say_unused_file(error)
        return 2

    async def run():
        bearer, record = await authority.issue(
            client_id=args.client, scopes=LOCAL_SCOPES, identity=identity
        )
        try:
            _write_private_token(output, bearer)
        except OSError:
            await authority.tombstone(record.session_id, reason="issue-local-write-failed")
            raise
        return record

    try:
        record = asyncio.run(run())
    except SessionStoreUnavailable:
        print(
            "session authority unavailable; check storage configuration and connectivity",
            file=sys.stderr,
        )
        return 1
    except OSError as error:
        print(
            f"issue-local: could not write {output}: {error.strerror or error}; "
            "the new session was revoked",
            file=sys.stderr,
        )
        return 1
    result = {
        "session_id": record.session_id,
        "client_id": record.client_id,
        "ingress": "local",
        "output": str(output),
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(
            f"Issued local session {record.session_id} for client {record.client_id}; "
            f"token written to {output}."
        )
    return 0


def _auth_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter auth",
        description="Inspect and revoke durable MCP sessions.",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)
    sessions = subcommands.add_parser("sessions", help="list non-secret session metadata")
    sessions.add_argument("--json", action="store_true", help="emit stable JSON")

    revoke = subcommands.add_parser("revoke", help="revoke one session or every session")
    revoke.add_argument("session_id", nargs="?", help="opaque session ID (not the bearer)")
    revoke.add_argument("--all", action="store_true", dest="revoke_all")
    revoke.add_argument("--reason", default=None, help="operator audit reason")
    revoke.add_argument("--json", action="store_true", help="emit stable JSON")

    issue_local = subcommands.add_parser(
        "issue-local",
        help="mint a revocable token for a same-machine client of the local listener",
    )
    issue_local.add_argument(
        "--client", required=True, help="short label naming the client, such as home"
    )
    issue_local.add_argument(
        "--output", required=True, help="new file to hold the token, created with mode 0600"
    )
    issue_local.add_argument("--json", action="store_true", help="emit stable JSON")

    sign_out = subcommands.add_parser(
        "sign-out",
        help="revoke this command line's sign-in to a personal service and delete its token file",
    )
    sign_out.add_argument("--service", default=None, help="the service's MCP URL (default: your agent client's registration)")
    args = parser.parse_args(argv)

    if args.command == "sign-out":
        # Before the session authority is built: signing out needs no service-host authority.
        return _sign_out_main(args.service)

    if args.command == "issue-local":
        if _LOCAL_CLIENT_LABEL.fullmatch(args.client) is None:
            parser.error("--client must be 1-64 of a-z, 0-9, '.', '_' or '-', starting alphanumeric")
        return _issue_local_main(args)

    if args.command == "revoke":
        if bool(args.session_id) == bool(args.revoke_all):
            parser.error("revoke requires exactly one session ID or --all")
        if args.reason is not None and not args.reason.strip():
            parser.error("--reason must not be empty")

    from .auth_sessions import SessionStoreUnavailable, UnreadableRecord

    try:
        authority = _build_auth_session_authority(writes=args.command == "revoke")
        _say_unused_file()
    except _DotenvConflict as conflict:
        print(_dotenv_conflict_message(f"auth {args.command}", conflict), file=sys.stderr)
        return 2
    except _SessionStoreRefused as refusal:
        print(f"auth {args.command}: not run: {refusal}.", file=sys.stderr)
        return 2
    except (SessionStoreUnavailable, OSError):
        print(
            "session authority unavailable; check storage configuration and connectivity",
            file=sys.stderr,
        )
        return 1
    except (ValueError, RuntimeError) as error:
        _say_unused_file(error)
        return 2

    async def run() -> dict[str, object]:
        if args.command == "sessions":
            from .governance.principal import remote_owner_binding

            records = await authority.list_sessions()
            # Reading the generation creates it, so an empty store is left as it is: a record there would
            # tell `revoke --all` that the store knows this signing key.
            current_generation = await authority.current_generation() if records else ""
            binding = remote_owner_binding()
            return {
                "sessions": [
                    _session_metadata(
                        record,
                        current_generation=current_generation,
                        binding=binding,
                    )
                    for record in records
                ]
            }
        reason = (
            args.reason or ("operator-revoke-all" if args.revoke_all else "operator-revocation")
        ).strip()
        if args.revoke_all:
            try:
                known = await authority.has_generation()
            except UnreadableRecord as error:
                raise _DamagedGeneration(authority.generation_place()) from error
            if not known:
                return {"revoked_all": False}
            await authority.replace_generation()
            return {"revoked_all": True}
        revoked = await authority.tombstone(args.session_id, reason=reason)
        return {"revoked": revoked, "session_id": args.session_id}

    try:
        result = asyncio.run(run())
    except _DamagedGeneration as damage:
        print(
            "auth revoke --all: no session ended. The record that every session is checked against is damaged. "
            f"To repair it, delete {damage}. The service then starts a new record, which ends every session "
            "issued before.",
            file=sys.stderr,
        )
        return 1
    except SessionStoreUnavailable:
        print(
            "session authority unavailable; check storage configuration and connectivity",
            file=sys.stderr,
        )
        return 1

    if args.command == "revoke" and args.revoke_all:
        from .session_settings import session_store_name

        store = session_store_name()
        if not result["revoked_all"]:
            print(
                f"auth revoke --all: no session ended. The session store in force ({store}) holds no record of this "
                "signing key; check EVERMATTER_JWT_SIGNING_KEY and which store the service uses.",
                file=sys.stderr,
            )
            return 1
        if args.json:
            print(f"auth revoke --all: the session store is {store}", file=sys.stderr)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif args.command == "sessions":
        rows = result["sessions"]
        if not rows:
            print("No durable MCP sessions.")
        else:
            for row in rows:
                owner = (
                    "owner-local"
                    if row["ingress"] == "local"
                    else "owner"
                    if row["owner_equivalent"]
                    else "-"
                )
                print(
                    f"{row['session_id']}  {row['status']}  {owner}  {row['client_id']}  "
                    f"{row['github_login']}  {row['issued_at']}"
                )
    elif result.get("revoked_all"):
        print(f"Revoked all durable MCP sessions in {store}.")
    elif result.get("revoked"):
        print(f"Revoked session {result['session_id']}.")
    else:
        print(f"Session {result['session_id']} was not found.")
    return 1 if result.get("revoked") is False else 0


def _sign_out_main(service: str | None) -> int:
    from . import cli_sign_in

    try:
        print(asyncio.run(cli_sign_in.sign_out(service or cli_sign_in.registered_service_url())))
    except cli_sign_in.SignInError as error:
        print(f"Not signed out: {error.message}\nDiagnostics:\n  code: {error.code}", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"Not signed out: the service address is invalid: {error}", file=sys.stderr)
        return 2
    return 0


def _save_main(argv: list[str], *, client_factory=None, upload_transport=None) -> int:
    """`evermatter save <link>`: fetch the media behind a link on this device and keep it as a Source.

    With `--file`, it keeps a media file that the person already holds instead, and makes no request to the link's site.
    """
    parser = argparse.ArgumentParser(
        prog="evermatter save",
        description=(
            "Download the media behind a link on this device, with your browser login when asked, "
            "and keep it as a Source in your personal service. With --file, keep the file you already hold "
            "for the link instead; nothing is downloaded."
        ),
    )
    parser.add_argument("link", help="the post's address")
    parser.add_argument("--note", default="", help="your note, kept with the Source")
    parser.add_argument("--browser", default=None, help="read your login from this browser, as NAME or NAME:PROFILE")
    parser.add_argument("--service", default=None, help="the service's MCP URL (default: your agent client's registration)")
    parser.add_argument("--file", default=None, help="a media file you already hold for this link; nothing is downloaded")
    parser.add_argument("--info", default=None, help="with --file: the metadata JSON that your downloader wrote, with comments if you want them kept")
    parser.add_argument("--kind", default=None, help="with --file: the source kind, as a slug, when the link's provider names none")
    parser.add_argument("--discussion-scope", default=None, help="with --file: the Evidence scope for the comments, instead of the service's")
    parser.add_argument("--discussion-category", default=None, help="with --file: the Evidence category for the comments, instead of the service's")
    args = parser.parse_args(argv)
    needs_file = [flag for flag, value in (
        ("--info", args.info), ("--kind", args.kind), ("--discussion-scope", args.discussion_scope),
        ("--discussion-category", args.discussion_category)) if value]
    if args.file and args.browser:
        conflict = "--browser cannot be used with --file, which makes no request to the link's site; leave out --browser"
    elif needs_file and not args.file:
        conflict = f"{needs_file[0]} is for a file you hold; add --file PATH, or leave out {needs_file[0]}"
    else:
        conflict = None

    try:
        from . import link_save
    except ImportError:
        from .package_skills import release_version

        print(
            "Not saved: the link extra is not installed.\nDiagnostics:\n  code: EXTRA_MISSING\n"
            f"  fix: pip install 'evermatter[link]=={release_version()}'",
            file=sys.stderr,
        )
        return 1
    from . import cli_sign_in

    try:
        if conflict:
            raise link_save.LinkSaveError("OPTION_INVALID", conflict)
        if args.file:
            outcome = asyncio.run(link_save.run_file(
                args.link, media=args.file, info=args.info, kind=args.kind,
                discussion_scope=args.discussion_scope, discussion_category=args.discussion_category,
                note=args.note, service=args.service,
                client_factory=client_factory, upload_transport=upload_transport,
            ))
        else:
            outcome = asyncio.run(link_save.run(
                args.link, note=args.note, browser=args.browser, service=args.service,
                client_factory=client_factory, upload_transport=upload_transport,
            ))
    except link_save.LinkSaveError as error:
        print(f"Not saved: {error.message}\nDiagnostics:\n  code: {error.code}", file=sys.stderr)
        return 1
    except cli_sign_in.SignInError as error:
        print(f"Not saved: {error.message}\nDiagnostics:\n  code: {error.code}", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - a transport or OAuth failure's message can name addresses; its class name does not
        print("Not saved: the service could not be reached or signed in to; check --service and run the command again.\n"
              f"Diagnostics:\n  code: SERVICE_UNREACHABLE\n  cause: {type(error).__name__}", file=sys.stderr)
        return 1
    print(outcome.summary)
    if outcome.diagnostics:
        print("Diagnostics:")
        for line in outcome.diagnostics:
            print(f"  {line}")
    return 0


def _attach_main(argv: list[str], *, transport=None) -> int:
    """`evermatter attach <file>`: send a file's bytes to the local `/upload`.

    Bytes, never a path: the service never reads the caller's filesystem.
    The request goes only to literal loopback, with a local client token, and
    the command prints the handle the service returns. With `--scope` and
    `--category` the bytes are preserved as Evidence at once; without them the
    service holds them and the printed `file` handle is what `preserve_artifacts`
    (or, with `--lane source`, `capture_source`) takes in `files`. A file larger
    than one session part, one the listener refuses as too large, or any file with
    `--resumable` goes through a resumable upload session that the next run of
    the same command continues.

    `--handoff-file` instead uses the calling MCP session's one-use upload
    descriptor. Its bound hash, byte limit and lane apply before any upload.
    """
    import mimetypes

    parser = argparse.ArgumentParser(
        prog="evermatter attach",
        description=(
            "Upload a file to the managed service's local listener with a local "
            "client token, or use --handoff-file from an MCP session, and print the returned handle."
        ),
    )
    parser.add_argument(
        "file", nargs="+",
        help="file whose bytes to send; with a batch --handoff-file, one file per ticket in the order of its tickets",
    )
    parser.add_argument("--scope", default="", help="evidence scope, e.g. a project")
    parser.add_argument("--category", default="", help="evidence category within the scope")
    parser.add_argument("--description", default="", help="optional description")
    parser.add_argument("--filename", default="", help="name to store it under")
    parser.add_argument(
        "--raw-protection",
        action="store_true",
        help="with --scope/--category: keep the original owner-only until a whole-artifact release",
    )
    parser.add_argument(
        "--diarize",
        action=argparse.BooleanOptionalAction,
        help="with --scope/--category: request or skip speaker labels for this recording",
    )
    parser.add_argument(
        "--archive",
        choices=("members",),
        default="",
        help="with --scope/--category: keep a zip as its members, each stored once in the family",
    )
    parser.add_argument(
        "--resumable",
        action="store_true",
        help="with --scope/--category: send the file in resumable parts even under the request cap",
    )
    parser.add_argument(
        "--lane",
        choices=("evidence", "source"),
        default=None,
        help="without --scope/--category: the lane the held file is for "
        "(evidence -> preserve_artifacts, source -> capture_source)",
    )
    parser.add_argument(
        "--token-file", default="", help="local client token file (default $EVERMATTER_LOCAL_TOKEN_FILE)"
    )
    parser.add_argument(
        "--port", default="", help="local listener port (default $EVERMATTER_LOCAL_PORT)"
    )
    parser.add_argument(
        "--handoff-file", default="", help="upload handoff JSON from this MCP session"
    )
    parser.add_argument(
        "--root", default="", help="allowed root for a handoff upload (default current directory)"
    )
    args = parser.parse_args(argv)
    if args.handoff_file:
        if (args.scope or args.category or args.description or args.raw_protection or args.diarize is not None
                or args.archive or args.resumable or args.token_file or args.port):
            parser.error("--handoff-file accepts files, --root, --filename and its bound --lane")
        return _attach_files(args, transport=transport)
    if args.root:
        parser.error("--root requires --handoff-file")
    if len(args.file) > 1:
        parser.error("several files need the handoff of an upload_files call with `uploads`: add --handoff-file, "
                     "or send one file per command")
    args.file = args.file[0]
    args.lane = args.lane or "evidence"

    from .local_transfer_client import LocalListenerUnset, local_listener

    try:
        token, port = local_listener(args.token_file, args.port)
    except LocalListenerUnset as error:
        parser.error(str(error))
    except ValueError as error:
        print(f"attach: {error}", file=sys.stderr)
        return 2
    source = Path(args.file).expanduser()
    if not source.is_file():
        print(f"attach: {source} is not a file", file=sys.stderr)
        return 2
    name = args.filename or source.name
    hold = not args.scope and not args.category
    if not hold and args.lane != "evidence":
        parser.error("--lane applies only without --scope/--category; a direct preserve is Evidence")
    if hold and args.raw_protection:
        parser.error("--raw-protection needs --scope/--category; a held file takes it when redeemed")
    if hold and args.diarize is not None:
        parser.error("--diarize and --no-diarize need --scope/--category; a held file takes the choice when redeemed")
    if hold and (args.archive or args.resumable):
        parser.error("--archive and --resumable need --scope/--category")
    fields = {
        key: value
        for key, value in {
            "scope": args.scope,
            "category": args.category,
            "description": args.description,
            "filename": args.filename,
            "hold": "1" if hold else "",
            "lane": args.lane if hold else "",
            "raw_protection": "1" if args.raw_protection else "",
            "archive": args.archive,
        }.items()
        if value
    }
    if args.diarize is not None:
        fields["diarize"] = "true" if args.diarize else "false"

    import httpx

    from .upload_sessions import MAX_PATCH_BYTES

    base = f"http://127.0.0.1:{port}"
    timeout = httpx.Timeout(30.0, read=300.0, write=300.0)
    if hold or not (args.resumable or source.stat().st_size > MAX_PATCH_BYTES):
        try:
            with httpx.Client(
                transport=transport, trust_env=False, follow_redirects=False, timeout=timeout
            ) as client, source.open("rb") as handle:
                response = client.post(
                    f"{base}/upload",
                    headers={"Authorization": f"Bearer {token}"},
                    files={
                        "file": (
                            name,
                            handle,
                            mimetypes.guess_type(name)[0] or "application/octet-stream",
                        )
                    },
                    data=fields,
                )
        except (httpx.ConnectError, httpx.ConnectTimeout):
            print(f"attach: the local listener on 127.0.0.1:{port} is unreachable", file=sys.stderr)
            return 1
        except httpx.HTTPError:
            # The bytes may have been committed: a direct preserve retried answers ARTIFACT_EXISTS,
            # and a hold retried makes a second hold that expires unused.
            print("attach: the upload was sent but no acknowledgement arrived; check the vault "
                  "before retrying", file=sys.stderr)
            return 1
        # The listener's cap is in the service's environment, which this command cannot read:
        # its 413 is the signal to send the file as a session instead. A hold has no session.
        if hold or response.status_code != 413:
            try:
                payload = response.json()
            except ValueError:
                payload = None
            if response.status_code not in (200, 201) or not isinstance(payload, dict):
                return _attach_refused(response, payload)
            print(json.dumps(payload, ensure_ascii=False))
            return 0
    try:
        with httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, timeout=timeout
        ) as client:
            return _attach_resumable(client, base, token, source, name, fields)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        print(f"attach: the local listener on 127.0.0.1:{port} is unreachable", file=sys.stderr)
        return 1
    except httpx.HTTPError:
        print("attach: the upload was interrupted; run the same command again to resume",
              file=sys.stderr)
        return 1


def _print_receipt(receipt: dict) -> None:
    print(json.dumps(receipt, ensure_ascii=False))


def _read_handoff(path: str) -> object:
    """The JSON of a handoff file, bounded; a malformed or oversized file raises `ValueError` or `OSError`."""
    with Path(path).expanduser().open("rb") as descriptor_file:
        serialized = descriptor_file.read(16 * 1024 + 1)
    if len(serialized) > 16 * 1024:
        raise ValueError("handoff descriptor is too large")
    return json.loads(serialized)


def _attach_files(args, *, transport=None) -> int:
    """Send each file to its own ticket: the tickets of a batch handoff in order, or the one ticket of a single handoff.

    A file that fails leaves the others to send; the exit code is the first failure's.
    """
    from types import SimpleNamespace

    try:
        descriptor = _read_handoff(args.handoff_file)
    except (OSError, ValueError):
        print("attach: invalid handoff or file; use a regular file within --root with the expected SHA-256", file=sys.stderr)
        return 2
    tickets = descriptor.get("tickets") if isinstance(descriptor, dict) else None
    if tickets is None:
        if len(args.file) != 1:
            print(f"attach: this handoff holds one upload; give one file, not {len(args.file)}", file=sys.stderr)
            return 2
        return _attach_handoff(SimpleNamespace(**{**vars(args), "file": args.file[0]}),
                               transport=transport, descriptor=descriptor)
    if not isinstance(tickets, list) or len(tickets) != len(args.file):
        count = len(tickets) if isinstance(tickets, list) else 0
        print(f"attach: this handoff holds {count} files; give {count} files in the order of its tickets, "
              f"not {len(args.file)}", file=sys.stderr)
        return 2
    shared = {key: value for key, value in descriptor.items() if key != "tickets"}
    status = 0
    for number, (ticket, file) in enumerate(zip(tickets, args.file, strict=True), start=1):
        code = _attach_handoff(SimpleNamespace(**{**vars(args), "file": file}), transport=transport,
                               descriptor={**shared, **ticket} if isinstance(ticket, dict) else None)
        if code:
            print(f"attach: file {number} of {len(args.file)} ({file}) was not sent", file=sys.stderr)
            status = status or code
    return status


def _attach_handoff(args, *, transport=None, on_receipt=_print_receipt, descriptor=None) -> int:
    """Read local bytes through retained handles and spend one MCP upload ticket.

    The receipt goes to `on_receipt`, which prints it for `attach`; `evermatter save` passes its own to take the held handle.
    ``descriptor`` is the ticket already read from the handoff file, when the caller read it.
    """
    import hashlib
    import mimetypes

    import httpx

    from . import (
        cloud_origin,
        held_fs,
        held_uploads,
        upload_handoff,
        upload_sessions,
        upload_tokens,
        wire_headers,
    )
    from .source_capture import validate_sha256

    try:
        if descriptor is None:
            descriptor = _read_handoff(args.handoff_file)
        # These are the fields of the upload handoff protocol, not caller-defined vocabulary.
        # Only they are read: after an earlier write, the result also carries `graph_sync`.
        fields = {"token", "upload_url", "ttl_seconds", "hold", "lane", "expected_sha256",
                  "max_bytes", "handoff_status", "committed"}
        if not isinstance(descriptor, dict) or not fields <= set(descriptor):
            raise ValueError("expected an upload handoff descriptor")
        token = descriptor["token"]
        # A Cloud cell's resumable handoff wraps the ticket in the gateway's resumable envelope.
        resumable = (upload_handoff.parse_ticket(token, resumable=True) is not None
                     or cloud_origin.resumable_envelope_nonce(token) is not None)
        # A resumable ticket carries `hold` only when its upload ends as a held file instead of a Source.
        held = resumable and descriptor["hold"] is True
        if (upload_handoff.parse_handoff_token(token) is None
                or descriptor["hold"] is not (held or not resumable) or descriptor["committed"] is not False
                or descriptor["handoff_status"] != "handoff_prepared"
                or descriptor["lane"] not in upload_tokens.UPLOAD_LANES
                or type(descriptor["ttl_seconds"]) is not int
                or not 0 < descriptor["ttl_seconds"] <= upload_tokens.DEFAULT_TTL
                or type(descriptor["max_bytes"]) is not int
                or descriptor["max_bytes"] <= 0
                or (not resumable and descriptor["max_bytes"] > upload_sessions.max_bytes_from_env())):
            raise ValueError("invalid upload handoff descriptor")
        endpoint = upload_handoff.upload_endpoint(descriptor["upload_url"])
        base = endpoint.removesuffix("/upload")
        if resumable:
            transfer = descriptor["resumable"]
            size = descriptor["size_bytes"]
            if (type(size) is not int or size != descriptor["max_bytes"]
                    or transfer["create_url"] != base + upload_sessions.SESSIONS_PATH
                    or transfer["protocol"] != f"tus {upload_sessions.TUS_VERSION}"
                    # A descriptor may name either spelling while writers flip.
                    or str(transfer["resend_header"]).lower()
                    not in {spelling.lower() for spelling in wire_headers.spellings(upload_sessions.SECRET_HEADER)}
                    or not isinstance(transfer["metadata"], list)
                    or sorted(transfer["metadata"]) != sorted(upload_sessions.TICKET_METADATA)
                    or type(transfer["max_part_bytes"]) is not int
                    or not 0 < transfer["max_part_bytes"] <= upload_sessions.MAX_PATCH_BYTES
                    or type(transfer["max_bytes"]) is not int or size > transfer["max_bytes"]):
                raise ValueError("invalid resumable upload descriptor")
        expected = validate_sha256(descriptor["expected_sha256"])
        if args.lane is not None and args.lane != descriptor["lane"]:
            raise ValueError("--lane must match the handoff")
        source = Path(args.file).expanduser()
        root = Path(args.root).expanduser() if args.root else Path.cwd()
        if ".." in source.parts or ".." in root.parts:
            raise ValueError("file paths must not contain traversal")
        root = root.absolute()
        source = source if source.is_absolute() else root / source
        relative = source.relative_to(root)
        declared = descriptor.get("filename")
        if declared is not None and (not isinstance(declared, str) or not declared):
            raise ValueError("invalid upload handoff descriptor")
        # A ticket that declared its file's name accepts only that name.
        name = declared or args.filename or relative.name
        with held_fs.acquire(root).require() as filesystem:
            with filesystem.parent(relative.parent.as_posix()).require() as parent:
                with filesystem.file(parent, relative.name).require() as handle:
                    version = handle.version()
                    if resumable:
                        if version.size != size or not isinstance(handle.descriptor, int):
                            raise ValueError("file does not match the declared size")
                        with os.fdopen(os.dup(handle.descriptor), "rb") as stream:
                            digest = hashlib.file_digest(stream, "sha256").hexdigest()
                            if digest != expected or handle.version() != version:
                                raise ValueError("file does not match the declared SHA-256")
                            try:
                                with httpx.Client(
                                    transport=transport, trust_env=False, follow_redirects=False,
                                    timeout=httpx.Timeout(30.0, read=300.0, write=300.0),
                                ) as client:
                                    return _send_upload_session(
                                        client, base, token, stream, name, {}, digest, size,
                                        max_part_bytes=transfer["max_part_bytes"], delegated=True, as_held=held,
                                        saved=isinstance(descriptor.get("saves_to"), dict),
                                        current=lambda: handle.version() == version,
                                        on_receipt=on_receipt,
                                    )
                            except httpx.HTTPError:
                                print("attach: upload acknowledgement unavailable; use the same handoff to resume",
                                      file=sys.stderr)
                                return 1
                    if version.size > descriptor["max_bytes"] or not isinstance(handle.descriptor, int):
                        raise ValueError("file is larger than the handoff takes")
                    # The request streams the body from the held file, so a file never sits whole in memory.
                    with os.fdopen(os.dup(handle.descriptor), "rb") as body:
                        digest = hashlib.file_digest(body, "sha256").hexdigest()
                        if digest != expected or handle.version() != version:
                            raise ValueError("file bytes do not match expected_sha256")
                        body.seek(0)
                        try:
                            with httpx.Client(
                                transport=transport, trust_env=False, follow_redirects=False,
                                timeout=httpx.Timeout(30.0, read=300.0, write=300.0),
                            ) as client:
                                response = client.post(
                                    endpoint, headers={"Authorization": f"Bearer {token}"},
                                    files={"file": (name, body, mimetypes.guess_type(name)[0] or "application/octet-stream")},
                                    data={"hold": "1", "lane": descriptor["lane"],
                                          **({"filename": name} if "filename" in descriptor else {})},
                                )
                        except httpx.HTTPError:
                            print("attach: upload acknowledgement unavailable; prepare a new handoff before retrying",
                                  file=sys.stderr)
                            return 1
    except (OSError, ValueError, TypeError, KeyError, held_fs.HeldFsError):
        print("attach: invalid handoff or file; use a regular file within --root with the expected SHA-256", file=sys.stderr)
        return 2

    try:
        payload = response.json()
    except ValueError:
        payload = None
    if response.status_code not in (200, 201) or not isinstance(payload, dict):
        return _attach_refused(response, payload)
    # A ticket that names its destination saves on arrival and returns the stored receipt instead of a held handle.
    saved = isinstance(descriptor.get("saves_to"), dict)
    if saved and payload.get("state") == "held" and isinstance(payload.get("save"), dict):
        # The bytes arrived but the save was refused: the held handle stays redeemable, so hand it over.
        print(json.dumps(payload, ensure_ascii=False))
        print(f"attach: the file is held but not saved ({payload['save'].get('code')}); "
              "pass the printed `file` to save_evidence within the hour", file=sys.stderr)
        return 1
    if (payload.get("lane") != descriptor["lane"]
            or payload.get("hash_algorithm") != "sha256" or payload.get("hash") != digest
            or type(payload.get("size")) is not int or payload["size"] != version.size
            or (saved and (payload.get("state") not in ("stored", "already_stored")
                           or not isinstance(payload.get("stored_path"), str)))
            or (not saved and (payload.get("state") != "held"
                               or not isinstance(payload.get("file"), dict)
                               or not held_uploads.is_held_reference(payload["file"].get("download_url"))))):
        print("attach: the upload receipt does not match the file bytes", file=sys.stderr)
        return 1
    on_receipt(payload)
    return 0


def _attach_refused(response, payload: object, *, retained_source: bool = False) -> int:
    if retained_source and response.status_code in (404, 410):
        print("attach: the session is unavailable and the Source outcome is unknown. "
              "Check Source custody before starting another upload", file=sys.stderr)
        return 1
    code = payload.get("code") or payload.get("error") if isinstance(payload, dict) else None
    reason = payload.get("reason") if isinstance(payload, dict) else None
    # A refusal's reason already says whether the upload still works; without one, a spent handoff says to ask again.
    next_step = ". Request a new handoff before trying again" if (
        isinstance(payload, dict) and payload.get("handoff_spent") is True and not reason
    ) else ""
    print(
        f"attach: upload refused (HTTP {response.status_code}{f', {code}' if code else ''}){next_step}",
        file=sys.stderr,
    )
    if isinstance(reason, str) and reason:
        print(f"attach: {reason}", file=sys.stderr)
    return 1


def _matches_source_receipt(receipt: object, sha256: str, size: int) -> bool:
    from pathlib import PurePosixPath

    from .memory_refs import canonical_memory_ref

    if (not isinstance(receipt, dict) or receipt.get("hash_algorithm") != "sha256"
            or receipt.get("hash") != sha256 or type(receipt.get("size")) is not int or receipt["size"] != size):
        return False
    try:
        canonical_memory_ref(receipt.get("ref"))
        page, artifact = receipt.get("path"), receipt.get("artifact_path")
        if not isinstance(page, str) or not isinstance(artifact, str) or page == artifact:
            return False
        paths = (PurePosixPath(page), PurePosixPath(artifact))
        if any(path.is_absolute() or len(path.parts) < 2 or ".." in path.parts or "\\" in path.as_posix()
               for path in paths):
            return False
        return paths[0].parent == paths[1].parent and paths[0].suffix == ".md"
    except ValueError:
        return False


def _matches_held_handle(receipt: object, sha256: str, size: int) -> bool:
    """Whether a committed held session returned the handle of exactly the bytes that were sent."""
    from . import held_uploads

    return (
        isinstance(receipt, dict) and receipt.get("state") == "held" and receipt.get("hash_algorithm") == "sha256"
        and receipt.get("hash") == sha256 and type(receipt.get("size")) is int and receipt["size"] == size
        and isinstance(receipt.get("file"), dict)
        and held_uploads.is_held_reference(receipt["file"].get("download_url"))
    )


def _matches_saved_row(receipt: object, sha256: str, size: int) -> bool:
    """Whether a session that saves on arrival stored exactly the bytes that were sent."""
    return (
        isinstance(receipt, dict) and receipt.get("state") in ("stored", "already_stored")
        and isinstance(receipt.get("stored_path"), str) and receipt.get("hash_algorithm") == "sha256"
        and receipt.get("hash") == sha256 and type(receipt.get("size")) is int and receipt["size"] == size
    )


def _attach_resumable(client, base: str, token: str, source: Path, name: str, fields: dict) -> int:
    """Send an ordinary local upload through the same session client."""
    import hashlib

    with source.open("rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
        return _send_upload_session(client, base, token, handle, name, fields, sha256, size)


def _send_upload_session(
    client, base: str, token: str, handle, name: str, fields: dict, sha256: str, size: int,
    *, max_part_bytes: int | None = None, delegated: bool = False, as_held: bool = False, saved: bool = False,
    current=None,
    on_receipt=_print_receipt,
) -> int:
    """Send a file in bounded parts. The saved session can reconcile the last acknowledged offset."""
    import base64
    import hashlib

    import httpx

    from . import private_state, upload_sessions, wire_headers
    from .state_paths import state_store_root

    part_bytes = max(1, (max_part_bytes or upload_sessions.MAX_PATCH_BYTES) // 2)

    # nosemgrep: ep-word-set -- the session metadata keys that `/upload/sessions` defines.
    destination = {key: fields[key] for key in ("scope", "category", "description",
                                                "raw_protection", "archive", "diarize") if key in fields}
    key = hashlib.sha256(json.dumps(
        {"sha256": sha256, "target": base, "filename": name, **destination,
         **({"handoff": hashlib.sha256(token.encode()).hexdigest()} if delegated else {})}, sort_keys=True
    ).encode()).hexdigest()
    records = state_store_root() / "attach-sessions"
    record_path = records / f"{key}.json"
    tus = {"Tus-Resumable": upload_sessions.TUS_VERSION}
    authorize = {"Authorization": f"Bearer {token}"}
    if not delegated:
        tus.update(authorize)
    prefix = upload_sessions.SESSIONS_PATH + "/"

    def checked_location(path: str, secret: str) -> str:
        session_id = path.removeprefix(prefix)
        if (not path.startswith(prefix) or not upload_sessions.valid_session_id(session_id)
                or upload_sessions.delegated_source(session_id) != delegated
                or not upload_sessions.valid_session_secret(secret)):
            raise ValueError("the service returned an invalid upload session")
        return base + path

    session = None
    offset = 0
    try:
        session = json.loads(record_path.read_text(encoding="utf-8"))
        saved_url, secret = str(session["url"]), str(session["secret"])
        if not saved_url.startswith(base + prefix):
            raise ValueError("the saved upload belongs to another endpoint")
        url = checked_location(saved_url.removeprefix(base), secret)
    except (OSError, ValueError, KeyError, TypeError):
        session = None
    if session is not None:
        # The upload secret stays on one spelling: the Cloud gateway rewrites that header into a capsule-bound
        # value, so a second spelling could carry a different value, and a reader refuses a conflicting pair.
        held = client.head(url, headers={**tus, upload_sessions.SECRET_HEADER: secret})
        if delegated and held.status_code == 410:
            # HEAD also returns 410 for a retained failed record. GET can still give its exact failure.
            offset = size
        elif held.status_code in (404, 410):
            if delegated:
                return _attach_refused(held, None, retained_source=True)
            record_path.unlink(missing_ok=True)
            session = None
        elif held.status_code != 200:
            return _attach_refused(held, None)
        else:
            offset = upload_sessions.header_count(held.headers.get("upload-offset", ""))
            if offset is None or not 0 <= offset <= size:
                print("attach: the service returned an invalid upload offset; retained session is unchanged", file=sys.stderr)
                return 1
    if session is None:
        metadata = {"filename": name, "sha256": sha256, **destination}
        try:
            created = client.post(
                base + upload_sessions.SESSIONS_PATH,
                headers={
                    **tus, **authorize,
                    "Upload-Length": str(size),
                    "Upload-Metadata": ",".join(
                        f"{field} {base64.b64encode(str(value).encode()).decode()}"
                        for field, value in metadata.items()
                    ),
                },
            )
        except httpx.HTTPError:
            if not delegated:
                raise
            print("attach: no session creation acknowledgement; request a new handoff", file=sys.stderr)
            return 1
        if created.status_code != 201:
            try:
                payload = created.json()
            except ValueError:
                payload = None
            return _attach_refused(created, payload)
        # Accepted under the `evermatter-` spelling too; writers flip in a later release.
        secret = wire_headers.read(created.headers.get, upload_sessions.SECRET_HEADER) or ""
        try:
            url = checked_location(created.headers.get("location", ""), secret)
        except ValueError:
            print("attach: the service returned an invalid upload session"
                  + (". Request a new handoff before trying again" if delegated else ""), file=sys.stderr)
            return 1
        records.mkdir(mode=0o700, parents=True, exist_ok=True)
        private_state.write_record(records, key, {"url": url, "secret": secret}, temp_suffix=".tmp", durable=True)
        private_state.sync_directory(records)
    headers = {**tus, upload_sessions.SECRET_HEADER: secret}
    stalls = 0
    while offset < size:
        handle.seek(offset)
        chunk = handle.read(min(part_bytes, size - offset))
        if not chunk or current is not None and not current():
            print("attach: the file changed during upload", file=sys.stderr)
            return 1
        try:
            sent = client.patch(
                url,
                headers={
                    **headers,
                    "Upload-Offset": str(offset),
                    "Content-Type": "application/offset+octet-stream",
                },
                content=chunk,
            )
        except httpx.HTTPError:
            sent = None
        if sent is not None and sent.status_code == 204:
            advanced = upload_sessions.header_count(sent.headers.get("upload-offset", ""))
            if advanced is None or not offset < advanced <= offset + len(chunk):
                print("attach: the service returned an invalid upload offset; run the same command again to reconcile",
                      file=sys.stderr)
                return 1
            offset, stalls = advanced, 0
            continue
        # HTTP timeout/conflict/size refusals and server errors can follow accepted bytes.
        if sent is not None and not (sent.status_code in (408, 409, 413) or 500 <= sent.status_code < 600):
            return _attach_refused(sent, None, retained_source=delegated)
        held = client.head(url, headers=headers)
        if delegated and held.status_code == 410:
            offset = size
            break
        if held.status_code != 200:
            return _attach_refused(held, None, retained_source=delegated)
        advanced = upload_sessions.header_count(held.headers.get("upload-offset", ""))
        if advanced is None or not offset <= advanced <= offset + len(chunk):
            print("attach: the service returned an invalid upload offset; retained session is unchanged", file=sys.stderr)
            return 1
        stalls = stalls + 1 if advanced == offset else 0
        if stalls >= 3:
            print("attach: the upload made no progress; run the same command again to resume", file=sys.stderr)
            return 1
        offset = advanced
        # Smaller requests reduce repeated timeout exposure without discarding accepted bytes.
        part_bytes = max(1, part_bytes // 2)
    deadline = time.monotonic() + 120
    while not delegated or time.monotonic() < deadline:
        state = client.get(url, headers=headers)
        try:
            payload = state.json()
        except ValueError:
            payload = None
        if state.status_code != 200 or not isinstance(payload, dict):
            return _attach_refused(state, payload, retained_source=delegated)
        if payload.get("state") == upload_sessions.COMMITTED:
            receipt = payload.get("receipt")
            if saved and isinstance(receipt, dict) and isinstance(receipt.get("save"), dict):
                # The bytes arrived but the save did not store them; the receipt's `next` says what keeps them.
                print(json.dumps(receipt, ensure_ascii=False))
                print(f"attach: the file arrived but was not saved ({receipt['save'].get('code')}); "
                      f"{receipt.get('next', '')}", file=sys.stderr)
                return 1
            matches = _matches_saved_row if saved else _matches_held_handle if as_held else _matches_source_receipt
            if delegated and not matches(receipt, sha256, size):
                print("attach: the upload receipt does not match the file bytes", file=sys.stderr)
                return 1
            if not delegated:
                record_path.unlink(missing_ok=True)
            # The same command can recover a delegated receipt if stdout closes after commit.
            on_receipt(receipt)
            return 0
        if payload.get("state") == upload_sessions.FAILED:
            record_path.unlink(missing_ok=True)
            print(f"attach: the upload failed ({payload.get('code')})", file=sys.stderr)
            return 1
        if payload.get("state") == upload_sessions.RETRYABLE:
            if delegated and payload.get("code") == upload_sessions.SOURCE_RECEIPT_PENDING:
                time.sleep(0.25)
                continue
            if payload.get("code") == "SOURCE_OUTCOME_UNKNOWN":
                print("attach: the Source outcome is unknown. Run the same command again to check its receipt",
                      file=sys.stderr)
                return 1
            if payload.get("code") == "EVIDENCE_OUTCOME_UNKNOWN":
                # The session record stays, so the same command picks up this session and reads its receipt.
                print("attach: the bytes are held and the Evidence outcome is unknown. Run the same command again "
                      "to check its receipt", file=sys.stderr)
                return 1
            # The service holds every byte; the session record stays so the next run retries the commit.
            print(f"attach: the upload is held but not preserved yet ({payload.get('code')}); "
                  "run the same command again to retry", file=sys.stderr)
            return 1
        time.sleep(0.25)
    print("attach: Source publication is pending; run the same command again to check its receipt", file=sys.stderr)
    return 1


def _serve_parser() -> argparse.ArgumentParser:
    # Static protocol examples keep help independent of optional product imports.
    parser = argparse.ArgumentParser(
        prog="evermatter",
        description="Serve the MCP server by default, or run product commands directly.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Discover the operating contract and available product commands:\n"
            "  evermatter bootstrap --profile compact --json\n\n"
            "Inspect the bootstrap arguments:\n"
            "  evermatter bootstrap --help\n\n"
            "Inspect any product command's arguments:\n"
            "  evermatter <command> --help\n\n"
            "Print the owner's whole agenda from the running service, as one JSON object for a script:\n"
            "  evermatter agenda"
        ),
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "http", "streamable-http"),
        default="http",
        help="MCP transport to serve (default: http). stdio for local Claude Code use.",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Bind address for HTTP transports (default: $EVERMATTER_HOST, else 127.0.0.1; "
        "fronted by Cloudflare Tunnel). Set 0.0.0.0 to also serve a direct Tailscale/LAN route.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Bind port for HTTP transports (default: 8765).",
    )
    return parser


def _serve_main(argv: list[str]) -> int:
    args = _serve_parser().parse_args(argv)

    from . import server
    from .cli_ops import OpError

    try:
        server.run(transport=args.transport, host=args.host, port=args.port)
    except KeyboardInterrupt:
        return 130
    except OpError as error:
        # `str(error)` drops the remedy, and a refusal at start (such as a vault layout that no
        # record settles) is only useful with the change it asks for.
        print(f"evermatter failed: {error}\n{error.remediation}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 — top-level CLI guard: report and exit non-zero
        print(f"evermatter failed: {e}", file=sys.stderr)
        return 1
    return 0


def _studio_main(argv: list[str]) -> int:
    """Print the Review Studio URL and open it only when explicitly requested."""
    import webbrowser
    from urllib.parse import urlsplit, urlunsplit

    parser = argparse.ArgumentParser(
        prog="evermatter studio",
        description="Show the packaged Epistemic Review Studio entry URL.",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("EVERMATTER_BASE_URL", "http://127.0.0.1:8765"),
        help="Evermatter service base URL (default: $EVERMATTER_BASE_URL or http://127.0.0.1:8765)",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="open the Studio in the system browser (never done by default)",
    )
    args = parser.parse_args(argv)
    parsed = urlsplit(args.url.strip())
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path.rstrip("/") not in {"", "/studio"}
    ):
        parser.error("--url must be an http(s) origin or existing /studio/ URL without credentials")
    studio_url = urlunsplit((parsed.scheme, parsed.netloc, "/studio/", "", ""))
    print(studio_url)
    if args.open and not webbrowser.open(studio_url):
        print("Could not open the system browser; use the URL above.", file=sys.stderr)
        return 1
    return 0


def _tui_stdio_is_tty() -> bool:
    """Whether stdin AND stdout are interactive — the TUI needs both."""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _tui_main(argv: list[str]) -> int:
    """`evermatter tui` — the interactive terminal UI over the product commands.

    Guards run before any TUI import so a piped invocation or a lean install
    fails in milliseconds with one actionable line, never a traceback.
    """
    parser = argparse.ArgumentParser(
        prog="evermatter tui",
        description=(
            "Launch the interactive terminal UI: capture, ask, review, adopt, "
            "packs, status, and settings over the same product commands as the "
            "CLI and MCP surfaces. Requires the optional `tui` extra."
        ),
    )
    parser.add_argument(
        "--vault",
        default=None,
        help="vault root override for this session (default: $EVERMATTER_VAULT_PATH)",
    )
    parser.add_argument(
        "--no-mouse",
        action="store_true",
        help=(
            "do not capture the mouse, so the terminal keeps its own click-drag "
            "selection (otherwise selecting text needs shift held down)"
        ),
    )
    args = parser.parse_args(argv)

    if not _tui_stdio_is_tty():
        print(
            "evermatter tui needs an interactive terminal (stdin/stdout is not a TTY).",
            file=sys.stderr,
        )
        return 2
    if not _module_available("textual"):
        print(
            "evermatter tui needs the optional TUI stack: run `uv sync --extra tui` "
            "(source checkout) or `pip install 'evermatter[tui]'`, then retry.",
            file=sys.stderr,
        )
        return 1

    from . import tui as tui_package

    vault = str(Path(args.vault).expanduser()) if args.vault else None
    return tui_package.run(vault=vault, mouse=not args.no_mouse)


def _backfill_media_main(argv: list[str]) -> int:
    import logging

    parser = argparse.ArgumentParser(
        prog="evermatter backfill-media",
        description="Make pre-existing Evidence binaries searchable: write a sidecar if "
        "missing, extract text (OCR/ASR/PDF), and CLIP-embed images. Idempotent; CPU or GPU.",
    )
    parser.add_argument(
        "--vault",
        default=os.environ.get("EVERMATTER_VAULT_PATH"),
        help="vault root (default: $EVERMATTER_VAULT_PATH)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would change; write nothing",
    )
    parser.add_argument(
        "--no-ocr",
        action="store_true",
        help="skip text extraction (sidecar + CLIP only)",
    )
    parser.add_argument("--no-clip", action="store_true", help="skip CLIP image embedding")
    parser.add_argument(
        "--rediarize",
        action="store_true",
        help="add speaker labels to existing unlabeled recordings. An explicit recording choice "
        "takes precedence over EVERMATTER_DIARIZE in this shell.",
    )
    parser.add_argument(
        "--retime",
        action="store_true",
        help="re-extract audio/video transcribed before timed transcripts (extracted_by "
        "without '+timed') so they gain per-segment [m:ss] lines — the substrate for "
        "semantic segments. Requires EVERMATTER_SEMANTIC_SEGMENTS set in this shell (the CLI "
        "does not read .env). One re-extraction serves --retime and --rediarize together. "
        "Re-timing a labeled recording requires an enabled speaker-label choice so it keeps its labels.",
    )
    args = parser.parse_args(argv)
    if not args.vault:
        print("backfill-media: set --vault or EVERMATTER_VAULT_PATH", file=sys.stderr)
        return 2

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from . import backfill, state_migration
    from .vault_store import cli_fence

    # Ordinary CLI entry is a read-only placement gate. Legacy state must be
    # moved by the explicit offline maintenance command before stores open.
    state_migration.require_vault_state_ready(Path(args.vault).expanduser().resolve())
    cli_fence.require("backfill-media", Path(args.vault).expanduser().resolve())

    backfill.backfill_media(
        Path(args.vault).expanduser().resolve(),
        do_ocr=not args.no_ocr,
        do_clip=not args.no_clip,
        rediarize=args.rediarize,
        retime=args.retime,
        dry_run=args.dry_run,
        log_fn=print,
    )
    return 0


def _index_main(argv: list[str]) -> int:
    import logging

    parser = argparse.ArgumentParser(
        prog="evermatter index",
        description="Build/refresh the semantic (bge) vector index INCREMENTALLY: "
        "skip files already up to date, embed new/changed ones in batches, prune "
        "rows for files that are gone. Idempotent; unlike a full audit_fix rebuild "
        "it never wipes the sidecar first. Covers the managed root by default, or "
        "the whole vault with --scope vault (so notes outside it "
        "become semantically searchable).",
    )
    parser.add_argument(
        "--vault",
        default=os.environ.get("EVERMATTER_VAULT_PATH"),
        help="vault root (default: $EVERMATTER_VAULT_PATH)",
    )
    parser.add_argument(
        "--scope",
        choices=("kb", "vault"),
        default=None,
        help="index scope override; default reads EVERMATTER_INDEX_SCOPE (else 'kb'). "
        "'vault' indexes the whole vault, not just the managed root.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=256,
        help="chunks per embedding batch (default: 256)",
    )
    parser.add_argument(
        "--device",
        choices=("auto", "cpu", "gpu"),
        default=None,
        help="embedding device for this run. Default: GPU when a capable one is present "
        "and the mode isn't 'quiet' (this is a short-lived process, so it frees the CUDA "
        "context on exit — safe even on a CPU-default server). 'cpu' forces CPU; 'gpu'/"
        "'auto' opt in with the marginal-VRAM guard.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would be (re)embedded and pruned; write nothing",
    )
    args = parser.parse_args(argv)
    if not args.vault:
        print("index: set --vault or EVERMATTER_VAULT_PATH", file=sys.stderr)
        return 2
    # Refuse BEFORE any graph claim is taken. Two processes contending for the
    # same graph ownership is not slow, it soft-deadlocks: the 2026-08 incident
    # had this CLI holding the claim at 0 CPU while the live service minted
    # ~2,143 receipts in 40 minutes, of which draining re-embedded 3 files.
    # Contending is never the right move, so make it unrepresentable.
    from . import graph_sync as _graph_sync
    from . import state_migration
    from .vault_store import cli_fence

    # Placement must resolve before even the graph-owner probe reads its
    # coordination state.
    state_migration.require_vault_state_ready(Path(args.vault).expanduser().resolve())
    cli_fence.require("index", Path(args.vault).expanduser().resolve())

    owner = _graph_sync.live_graph_owner(Path(args.vault).expanduser().resolve())
    if owner is not None:
        print(
            "index: refusing to start — a live service currently owns graph work "
            f"for this vault (operation={owner.get('operation')!r}, "
            f"held {owner.get('age_seconds')}s). Two processes contending for the "
            "graph claim soft-deadlock rather than sharing it.\n"
            "index: take a stop window — stop the Evermatter service, run this drain "
            "to completion, then restart the service.",
            file=sys.stderr,
        )
        return 2

    # Scope override flows through the env var the whole stack reads, so a single
    # source of truth governs the walk, the drift check, and freshness.
    if args.scope:
        os.environ["EVERMATTER_INDEX_SCOPE"] = args.scope

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from . import accel, embeddings

    # A real run needs the model; --dry-run only walks + reads the sidecar, so it
    # stays fast and works in stripped/embeddings-disabled environments.
    if not args.dry_run:
        if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
            print(
                "index: EVERMATTER_DISABLE_EMBEDDINGS is set; nothing to embed",
                file=sys.stderr,
            )
            return 2
        # Pick the embedding device for THIS one-shot process (accel.bulk_device):
        # explicit --device wins; else GPU when capable and not quiet. A short-lived
        # CLI process frees the CUDA context on exit, so GPU here is safe even on a
        # normal-mode (CPU-default) server — this is how onboarding gets GPU speed
        # without leaving a resident context floor.
        bulk = accel.bulk_device(args.device)
        if bulk:
            os.environ["EVERMATTER_EMBED_DEVICE"] = bulk
        logging.getLogger(__name__).info(
            "index: embedding on %s", accel.select_device(override_env="EVERMATTER_EMBED_DEVICE")
        )
        try:
            embeddings.get_model()
        except Exception as e:  # noqa: BLE001 — surface a clean CLI error
            print(
                f"index: embedding model unavailable ({e}); "
                "install the 'embeddings' extra (uv sync --extra embeddings)",
                file=sys.stderr,
            )
            return 1

    vault_root = Path(args.vault).expanduser().resolve()
    stats = embeddings.index_incremental(
        vault_root,
        batch_size=max(1, args.batch_size),
        dry_run=args.dry_run,
        log_fn=print,
    )
    if not args.dry_run:
        from . import index_sync

        index_sync.drain_deferred_work(vault_root)
        index_sync.clear_deferred_work(vault_root, paths=[], include_full=True)
    print(json.dumps(stats))
    return 0


def _prominence_main(argv: list[str]) -> int:
    """`evermatter prominence [off|light|balanced|maximal]` — how much Evermatter speaks up.

    Orthogonal to `evermatter mode`, which governs machine footprint. Shares the same
    config file so one write can never drop the other's setting. Torch-free, so it
    stays instant.
    """
    from . import prominence as prom_mod

    parser = argparse.ArgumentParser(
        prog="evermatter prominence",
        description="Show or set how much Evermatter participates in a conversation: "
        "off (explicit invocation only) | light (recall when asked, capture on "
        "request) | balanced (recall on topic match, capture durable conclusions) | "
        "maximal (recall before every substantive turn, capture every stepping "
        "stone, and say so). Persisted to the same config file as `evermatter mode`, "
        "read by BOTH the server and the CLI.",
    )
    parser.add_argument(
        "level",
        nargs="?",
        choices=tuple(prom_mod.CANON) + tuple(prom_mod._ALIASES),
        help="level to set; omit to show the current one",
    )
    parser.add_argument("--json", action="store_true", help="emit stable JSON (status only)")
    parser.add_argument(
        "--hook-env",
        action="store_true",
        help="print the hook tunables this level implies, as shell exports",
    )
    args = parser.parse_args(argv)

    if args.level is None:
        policy = prom_mod.resolved()
        policy["config_path"] = str(mode_config_path())
        if args.json:
            print(json.dumps(policy))
        elif args.hook_env:
            # Each tunable is exported once, under its EVERMATTER_ name, and its other
            # spellings are unset, so an earlier export cannot outrank or contradict it.
            for key, value in prom_mod.hook_env().items():
                exported = env_compat.emitted_name(key) if value != "" else None
                print("unset " + " ".join(n for n in env_compat.names_for(key) if n != exported))
                if exported is not None:
                    print(f"export {exported}={value}")
        else:
            contract = policy["contract"]
            print(f"prominence: {policy['level']}  (source: {policy['source']})")
            print(f"  {contract['summary']}")
            print(f"  recall:    {contract['recall']}")
            print(f"  capture:   {contract['capture']}")
            print(f"  narration: {contract['narration']}")
            print(f"  config: {policy['config_path']}")
            print(f"  levels: {', '.join(policy['levels'])}")
        return 0

    try:
        path = prom_mod.write_prominence(args.level)
    except ValueError as e:
        found = getattr(e, "path", None)  # an unreadable config names its file to the owner at the terminal
        print(f"prominence: {e}" + (f" ({found})" if found else ""), file=sys.stderr)
        return 2
    canonical = prom_mod.normalize(args.level)
    print(f"Prominence set to '{canonical}'  ({path})")
    print(f"  {prom_mod.CONTRACTS[canonical].summary}")
    print("A running Evermatter server serves it to new sessions via bootstrap().")
    print("Reinstall hooks (evermatter install-hook) to apply the matching nudge cadence.")
    return 0


def mode_config_path():
    """Shared config path for the `mode`/`prominence` pair (kept torch-free)."""
    from . import mode as mode_mod

    return mode_mod.config_path()


def _mode_main(argv: list[str]) -> int:
    """`evermatter mode [quiet|normal|performance]` — show or set the per-machine compute mode.

    Torch-free (no vault, no model import) so it stays instant. Writing persists to
    the per-machine config file (`mode.config_path()`), which the running server picks up live within ~10s
    and CLI ops read on their next run.
    """
    from . import mode as mode_mod

    parser = argparse.ArgumentParser(
        prog="evermatter mode",
        description="Show or set the compute mode: quiet (CPU, low footprint) | normal "
        "(default, CPU steady-state) | performance (use the GPU; aliases gpu/turbo). "
        "Low-resource aliases resource-saver/low-resource map to quiet. Persisted to "
        "the per-machine config file (~/.evermatter/config.json; ~/.exomem/config.json on a machine set up "
        "before the rename, until `evermatter move-state`), read by BOTH the server and CLI ops.",
    )
    parser.add_argument(
        "mode",
        nargs="?",
        choices=(
            "quiet",
            "normal",
            "performance",
            "gpu",
            "turbo",
            "resource-saver",
            "low-resource",
        ),
        help="mode to set; omit to show the current one",
    )
    parser.add_argument("--json", action="store_true", help="emit stable JSON (status only)")
    args = parser.parse_args(argv)

    if args.mode is None:
        source = (
            "env"
            if os.environ.get("EVERMATTER_MODE")
            else "config"
            if mode_mod.read_config().get("mode")
            else "quiet-alias"
            if os.environ.get("EVERMATTER_QUIET_MODE")
            else "default"
        )
        policy = mode_mod.resolved()
        policy["idle_cpu_cache_release"] = mode_mod.idle_cpu_cache_release()
        policy["preload_reranker"] = mode_mod.preload_reranker()
        policy["source"] = source
        policy["config_path"] = str(mode_mod.config_path())
        if args.json:
            print(json.dumps(policy))
        else:
            print(f"mode: {policy['mode']}  (source: {source})")
            print(f"  preload_models:          {policy['preload_models']}")
            print(f"  preload_reranker:        {policy['preload_reranker']}")
            print(f"  preload_cpu_caches:      {policy['preload_cpu_caches']}")
            print(f"  retain_cpu_caches:       {policy['retain_cpu_caches']}")
            print(f"  idle_cpu_cache_release:  {policy['idle_cpu_cache_release']}")
            print(f"  defer_expensive_indexes: {policy['defer_expensive_indexes']}")
            print(f"  release_when_idle:       {policy['release_when_idle']}")
            print(f"  reap_models_when_idle:   {policy['reap_models_when_idle']}")
            print(f"  bulk_gpu:                {policy['bulk_gpu']}")
            print(f"  config: {policy['config_path']}")
        return 0

    try:
        path = mode_mod.write_mode(args.mode)
    except mode_mod.UnreadableConfig as e:
        print(f"mode: {e} ({e.path})", file=sys.stderr)
        return 2
    except ValueError as e:
        print(f"mode: {e}", file=sys.stderr)
        return 2
    except OSError:
        print(
            f"mode: could not persist {mode_mod.config_path()}; grant Modify permission "
            "to the invoking account or change EVERMATTER_CONFIG_PATH",
            file=sys.stderr,
        )
        return 1
    requested = mode_mod.normalize(args.mode)
    persisted = mode_mod.normalize(mode_mod.read_config().get("mode"))
    if persisted != requested:
        print(
            f"mode: {path} read back {persisted!r} instead of {requested!r}; "
            "stop concurrent config writers, verify the path permissions, and retry",
            file=sys.stderr,
        )
        return 1
    print(f"Compute mode set to '{persisted}'  ({path})")
    print("A running Evermatter server applies it live within ~10s (or restart to apply now).")
    print("CLI ops (evermatter index / warm) use it on their next run.")
    return 0


def _move_state_main(argv: list[str]) -> int:
    """`evermatter move-state` — rename the machine-local state to the new product name (see `state_move`)."""
    from . import state_move

    return state_move.main(argv)


def _save_core_main(argv: list[str]) -> int:
    """`evermatter save-core`: which commands' saves go to the save core (see `save_route`)."""
    from . import save_route

    return save_route.main(argv)


def _dreamer_main(argv: list[str]) -> int:
    """Show or set the dreamer (background upkeep) operator setting.

    There is deliberately no run-once subcommand: a second process driving the
    pass against a live service is exactly what the live-cell rules forbid.
    """
    from . import dreamer

    parser = argparse.ArgumentParser(
        prog="evermatter dreamer",
        description="Show or set the dreamer, the default-off background worker that "
        "proposes bounded upkeep. on | off | pause | resume write the `dreamer` key in "
        "the per-machine config file, which a running server's worker re-reads within one "
        "poll; a server started with the dreamer off starts its worker within one config "
        "poll (about 10s). EVERMATTER_DREAMER in the service environment overrides it.",
    )
    parser.add_argument("action", choices=("status", "on", "off", "pause", "resume"))
    parser.add_argument(
        "--vault",
        default=None,
        help="vault root whose recorded dreamer health to include (status only)",
    )
    parser.add_argument("--json", action="store_true", help="emit stable JSON (status only)")
    args = parser.parse_args(argv)

    if args.action == "status":
        vault_root = Path(args.vault).expanduser().resolve() if args.vault else None
        status = dreamer.status(vault_root)
        if args.json:
            print(json.dumps(status))
        else:
            print(f"dreamer: {status['setting']}  (state: {status['state']})")
            stalled = status["stalled_since"]
            print(f"  stalled since: {stalled if stalled is not None else 'null'}")
            if status.get("waiting_reason"):
                print(f"  waiting: {status['waiting_reason']}")
            if status.get("sidecar") is not None:
                print(f"  recorded health: {json.dumps(status['sidecar'])}")
        return 0
    value = {"on": "on", "off": "off", "pause": "paused", "resume": "on"}[args.action]
    try:
        path = dreamer.write_setting(value)
    except ValueError as error:
        found = getattr(error, "path", None)  # an unreadable config names its file to the owner at the terminal
        print(f"dreamer: {error}" + (f" ({found})" if found else ""), file=sys.stderr)
        return 2
    except OSError:
        from . import mode as mode_mod

        print(
            f"dreamer: could not persist {mode_mod.config_path()}; grant Modify permission "
            "to the invoking account or change EVERMATTER_CONFIG_PATH",
            file=sys.stderr,
        )
        return 1
    effective = dreamer.setting()
    print(f"Dreamer set to '{value}'  ({path})")
    if effective != value:
        print(f"EVERMATTER_DREAMER in this environment overrides it: effective '{effective}'.")
    if value == "on":
        # A running worker re-reads the setting; a server started with the
        # dreamer off starts one from its config poll.
        print(
            "A running Evermatter server whose worker is running applies it within one poll "
            "(about 30s); a server started with the dreamer off starts its worker within "
            "one config poll (about 10s)."
        )
    else:
        print("A running Evermatter server applies it within one poll (about 30s).")
    return 0


def _status_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter status",
        description="Report resource mode, residency, deferred work, and CUDA accounting.",
    )
    parser.add_argument(
        "--resources",
        action="store_true",
        help="report resource posture and residency (default)",
    )
    parser.add_argument(
        "--vault",
        default=os.environ.get("EVERMATTER_VAULT_PATH"),
        help="vault root (default: $EVERMATTER_VAULT_PATH)",
    )
    parser.add_argument("--json", action="store_true", help="emit stable JSON")
    args = parser.parse_args(argv)

    from . import layout_report, resource_status, save_route, state_migration

    vault_root = Path(args.vault).expanduser().resolve() if args.vault else None
    if vault_root is not None:
        state_migration.require_vault_state_ready(vault_root)
    status = resource_status.collect(vault_root)
    if vault_root is not None:
        from .vault_store import mode as store_mode

        # The records' own answer: it opens the store only when the manifest says store mode.
        status["vault_store"] = store_mode.status(vault_root)
        # A layout that cannot be read is a state in the report, so status never refuses on it.
        status["layout"] = layout_report.report(vault_root)
    if args.json:
        print(json.dumps(status))
    else:
        print(f"mode: {status['mode']}  (source: {status['source']})")
        print(f"  config: {status['config_path']}")
        print(f"  models: {status['models']}")
        print(f"  media: {status['media']}")
        print(f"  originals: {status['originals']}")
        if "vault_backup" in status:
            from . import vault_backup_cli

            print(f"  vault_backup: {vault_backup_cli.summary_line(status['vault_backup'])}")
        if status["save_audit"]["state"] != "off":
            print(f"  save_audit: {status['save_audit']['summary']}")
        if status["save_check"]["state"] != "off":
            print(f"  save_check: {status['save_check']['summary']}")
        for line in save_route.lines(status["save_core"]):
            print(f"  save_core {line}")
        for command, rebuild in status.get("save_rebuild", {}).items():
            if isinstance(rebuild, dict):
                ended = rebuild["completed_at"] or rebuild["stopped"]
                print(f"  save_rebuild {command}: {rebuild['state']}" + (f" ({ended})" if ended else ""))
                for name, code in rebuild["skipped"].items():
                    print(f"    left out: {name} ({code})")
            else:
                print(f"  save_rebuild: {rebuild}")
        print(f"  deferred_work: {status['deferred_work']}")
        print(f"  cuda: {status['cuda']}")
        if "vault_store" in status:
            print(f"  vault_store: {status['vault_store']}")
        if "layout" in status:
            print(f"  layout: {status['layout']['outcome']}")
            if status["layout"]["remedy"]:
                print(f"    fix: {status['layout']['remedy']}")
    return 0


def _backup_main(argv: list[str]) -> int:
    from . import vault_backup_cli

    return vault_backup_cli.main(argv)


def _install_info_main(argv: list[str]) -> int:
    """Report where this install came from.

    Answers "what version is deployed, and from which environment" without
    inspecting service-manager config. Unlike the `/health` route, this runs
    locally and so may include the interpreter path — the detail that identifies
    the real deploy target when a service venv sits apart from the checkout.

    Named `install-info` rather than `provenance` deliberately: in this codebase
    provenance already means note/source provenance (see `provenance.py`), and
    reusing the word for install origin would be genuinely ambiguous.
    """
    parser = argparse.ArgumentParser(
        prog="evermatter install-info",
        description="Report install origin: version, source, revision, torch build, extras.",
    )
    parser.add_argument("--json", action="store_true", help="emit stable JSON")
    args = parser.parse_args(argv)

    from . import install_info

    report = install_info.report()

    if args.json:
        print(json.dumps(report, ensure_ascii=False, default=str))
        return 0

    print(f"version:          {report['version']}")
    print(f"install source:   {report['install_source']}")
    print(f"interpreter:      {report['python_executable']}")
    print(f"local profile:    {report['local_profile']}")
    print(f"effective route:  {report['effective_route']}")
    if report["managed_service_version"]:
        print(f"service version:  {report['managed_service_version']}")
        print(f"service profile:  {report['managed_service_profile']}")
        print(f"version match:    {str(report['version_match']).lower()}")
    else:
        print(f"managed manifest: {report['manifest_status']}")
    return 0


def _doctor_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter doctor",
        description="Check an Evermatter install, or remove a retained replica at the owner's request.",
    )
    parser.add_argument(
        "--vault",
        default=None,
        help="vault root (default: $EVERMATTER_VAULT_PATH)",
    )
    parser.add_argument(
        "--profile",
        choices=("lean", "hybrid", "standard", "media", "remote", "ha"),
        default=None,
        help="capability profile to validate (default: infer from EVERMATTER_PROFILE, else lean)",
    )
    parser.add_argument("--json", action="store_true", help="emit stable JSON")
    parser.add_argument(
        "--remove-retained-replica", action="store_true",
        help="remove the verified replica from the previous layout with the service stopped",
    )
    parser.add_argument(
        "--probe",
        action="store_true",
        help="with --profile remote or ha: also verify live endpoints using read-only GETs. "
        "Default is fully offline.",
    )
    parser.add_argument(
        "--canary-observes-another-service",
        action="store_true",
        help="this run checks a service other than the default one; the host's recall canary "
        "observes only the default service, so its failure warns instead of failing",
    )
    args = parser.parse_args(argv)

    from . import env_compat, folder_settings

    # Before the file is looked at to load it: a command that stops prints only why.
    if args.remove_retained_replica and (stopped := folder_settings.replica_removal_refusal()) is not None:
        print(stopped, file=sys.stderr)
        return 2
    _load_cwd_dotenv()
    env_compat.promote_legacy()
    if args.remove_retained_replica:
        from .cli_ops import OpError
        from .collection_store.connection import CollectionStoreError
        from .governance.principal import library_scope
        from .held_fs import HeldFsError
        from .relayout.operation import remove_replica_route

        target = args.vault or os.environ.get("EVERMATTER_VAULT_PATH")
        if not target:
            print("doctor: set --vault or EVERMATTER_VAULT_PATH", file=sys.stderr)
            return 2
        try:
            with library_scope():
                result = remove_replica_route(Path(target))
        except (CollectionStoreError, HeldFsError, OpError, OSError) as error:
            print(error, file=sys.stderr)
            return 1
        print(json.dumps(result) if args.json else result["outcome"])
        return 0
    from . import doctor as doctor_module

    report = doctor_module.doctor(
        vault=args.vault,
        profile=args.profile,
        probe=args.probe,
        canary_observes_another_service=args.canary_observes_another_service,
    )
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, default=str))
    else:
        print(doctor_module.render_human(report))
        # GPU-discoverability: use a non-torch probe so doctor does not create
        # a CUDA context or import model dependencies just to print guidance.
        from . import mode as mode_mod
        from . import resource_status

        gpu = resource_status.gpu_headroom()
        if mode_mod.resolve_mode() != "performance" and gpu.get("usable") is True:
            print(
                "\nA capable idle GPU was detected. Normal mode still avoids "
                "steady-state CUDA residency. For faster explicit indexing, run:\n"
                "    evermatter mode performance"
            )
        print(
            "\nResource controls: evermatter mode quiet | normal | performance; "
            "inspect with evermatter status --resources --json."
        )
    return 0 if report.success else 1


def _relations_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter relations",
        description="Relation-quality tools over the published graph snapshot.",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    census_parser = sub.add_parser(
        "census",
        help="counts-only relation-quality census",
        description=(
            "Counts-only relation-quality census. Asks the running managed service "
            "first, so it reads the live published snapshot; otherwise opens the "
            "local graph sidecar read-only. Reports unavailable, never zero."
        ),
    )
    census_parser.add_argument(
        "--vault",
        default=None,
        help=(
            "vault root; reads its snapshot locally "
            "instead of asking the service (default: the service, else $EVERMATTER_VAULT_PATH)"
        ),
    )
    census_parser.add_argument("--json", action="store_true", help="emit stable JSON")
    census_parser.add_argument(
        "--keys",
        action="store_true",
        help="also name predicate keys, including vault extension keys",
    )
    census_parser.add_argument(
        "--sample",
        type=int,
        default=None,
        metavar="N",
        help=(
            "also write a seeded sample of N specific edges, stratified by family, as "
            "refs only, for an agent to judge (reads the local snapshot)"
        ),
    )
    census_parser.add_argument(
        "--sample-out",
        default=None,
        metavar="FILE",
        help=(
            "where --sample writes its refs (default: relation-census/sample.json in "
            "the vault's machine-local state directory, never the current directory)"
        ),
    )
    census_parser.add_argument(
        "--seed", type=int, default=0, help="sample seed (default: 0)"
    )
    census_parser.add_argument(
        "--judged",
        default=None,
        metavar="FILE",
        help="fold an agent-judged sample into false_precision_judged",
    )
    args = parser.parse_args(argv)

    from . import relation_census
    from .cli_ops import OpError
    from .governance.principal import library_scope

    try:
        judged = None
        if args.judged is not None:
            judged = relation_census.fold_judgments(
                json.loads(Path(args.judged).expanduser().read_text(encoding="utf-8"))
            )
        detail = "keys" if args.keys else "counts"
        # The sample names refs, which only a local read can hand back.
        local_only = args.vault is not None or args.sample is not None
        result = None
        if not local_only:
            try:
                result = relation_census.service_census(detail)
            except relation_census.ServiceKeyRefused as refused:
                print(
                    f"note: {refused}; reading the local snapshot instead",
                    file=sys.stderr,
                )
        served_by = "service"
        sample = None
        sample_out: Path | None = None
        if result is None:
            vault = args.vault or os.environ.get("EVERMATTER_VAULT_PATH")
            if not vault:
                raise ValueError(
                    "VAULT_REQUIRED: no managed service answered; pass --vault or set "
                    "EVERMATTER_VAULT_PATH"
                )
            vault_root = Path(vault).expanduser().resolve()
            served_by = "local-snapshot"
            from .vault_store import cli_fence

            cli_fence.require("relations", vault_root)
            # A terminal on the owner's machine reading its own sidecar is the
            # owner-local caller, the one audience a governed vault serves.
            from .collection_store import ownership

            with ownership.read_scope(vault_root) as ownership_scope, library_scope():
                result = relation_census.census(vault_root, detail=detail)
                if args.sample is not None and result.get("available"):
                    sample = relation_census.sample(
                        vault_root, size=args.sample, seed=args.seed
                    )
                if sample is not None:
                    if args.sample_out is not None:
                        sample_out = Path(args.sample_out).expanduser()
                    else:
                        from . import state_paths

                        sample_out = (
                            state_paths.ensure_vault_state_dir(vault_root)
                            / "relation-census"
                            / "sample.json"
                        )
                        sample_out.parent.mkdir(mode=0o700, exist_ok=True)
                    ownership_scope.finish()
                    sample_out.write_text(
                        json.dumps(sample, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                    )
                ownership_scope.finish()
    except OpError as error:
        print(f"Error [{error.code}]: {error.message} {error.remediation}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    result = {**result, "served_by": served_by}
    if result.get("available"):
        metrics = dict(result["metrics"])
        if judged is not None:
            metrics["false_precision_judged"] = judged
        result["metrics"] = metrics
        if sample is not None and sample.get("kind") == "relation_census_sample":
            result["sample"] = {
                "requested": sample["requested"],
                "drawn": sample["drawn"],
                "strata": sample["strata"],
            }
    if sample_out is not None and result.get("sample"):
        print(
            f"sample: {result['sample']['drawn']} refs written to {sample_out}",
            file=sys.stderr,
        )
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(relation_census.summary_line(result))
        for line in relation_census.links_lines(result):
            print(line)
        print(f"  served by: {served_by}")
    return 0


def _warm_ocr_second_reader() -> bool:
    """Fetch the served artifact that the second OCR reader's enabled scripts need; False when that fails.

    It runs on a lexical-only install too, because the reader does not use the search models.
    Only the served artifact downloads; RapidOCR's own models ship in the extra's wheel.
    """
    from . import ocr_second_reader

    if not ocr_second_reader.configured_setting(ocr_second_reader.load_entry()).names:
        return True
    t0 = time.perf_counter()
    try:
        runnable = ocr_second_reader.fetch_models()
    except Exception as e:  # noqa: BLE001 — warm reports the failure and exits non-zero
        print(f"  second OCR reader models: FAILED ({e})", file=sys.stderr)
        return False
    if runnable is None:
        print("  second OCR reader models: skipped (a Cloud cell does not run the second reader)")
    else:
        print(f"  second OCR reader models: ready ({time.perf_counter() - t0:.1f}s)")
    return True


def _warm_main(argv: list[str]) -> int:
    """`evermatter warm` — pre-download/load the search models on the user's terms.

    The server warms these in the background by default; this command exists
    so a user (or a deploy/provisioning script) can pay the GB-scale first
    download explicitly, with HF progress bars on the TTY, instead of having
    the first server start do it silently behind lexical-only results.
    """
    import logging
    import time

    parser = argparse.ArgumentParser(
        prog="evermatter warm",
        description=(
            "Pre-download and load the search models (bge embedder, reranker, "
            "CLIP when enabled) into the local Hugging Face cache. Optional "
            "--vault also warms that vault's lexical caches. Run once after "
            "install; every later server start then warms from disk in seconds."
        ),
    )
    parser.add_argument(
        "--vault",
        default=None,
        help="also warm this vault's lexical caches (default: models only)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
        print(
            "warm: EVERMATTER_DISABLE_EMBEDDINGS is set — this install runs lexical-only, "
            "so there are no search models to warm. Unset it (and `uv sync --extra embeddings`) "
            "for hybrid search."
        )
        return 0 if _warm_ocr_second_reader() else 1

    from . import embedding_backend, embeddings

    vault_root = Path(args.vault).expanduser().resolve() if args.vault else None
    if vault_root is not None:
        from . import state_migration
        from .vault_store import cli_fence

        state_migration.require_vault_state_ready(vault_root)
        cli_fence.require("warm", vault_root)

    # Which models this install can actually load. The reranker and the torch
    # CLIP are sentence-transformers models, so the `embeddings-onnx` lane
    # withholds both by design. The ONNX image tower also needs Pillow to decode
    # images, so a lane without it skips that tower rather than fetch it. Reporting their absence as a warm failure means a correct ONNX
    # install exits 1 on a successful run, and calls itself "lean" while holding
    # a working embedder.
    try:
        backend = embedding_backend.resolve_backend()
    except ValueError:
        backend = embedding_backend.TORCH
    lane_serves_torch_models = backend != embedding_backend.ONNX

    failed = False
    missing_extra = False
    short_of_memory = False
    optional_unavailable: list[str] = []

    def _step(label: str, fn, *, required: bool = True) -> None:
        nonlocal failed, missing_extra, short_of_memory
        t0 = time.perf_counter()
        try:
            fn()
            print(f"  {label}: ready ({time.perf_counter() - t0:.1f}s)")
        except ImportError as e:
            # A lean install has no ML stack — that's a missing extra, not a
            # download problem, and the remediation must say so. On a lane that
            # never carries this model, the same ImportError is the expected
            # state and must not fail the run.
            if not required:
                optional_unavailable.append(label)
                print(f"  {label}: unavailable on the {backend} lane (skipped)")
                return
            failed = True
            missing_extra = True
            print(f"  {label}: FAILED ({e})", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 — report every model, then exit non-zero
            failed = True
            short_of_memory = short_of_memory or isinstance(e, MemoryError)
            print(f"  {label}: FAILED ({e})", file=sys.stderr)

    print("evermatter warm — downloading/loading search models (first run can take minutes)")
    _step(f"embedding model {embeddings.MODEL_NAME}", embeddings.get_model)
    _step(
        f"reranker {embeddings.RERANKER_NAME}",
        embeddings.get_reranker,
        required=lane_serves_torch_models,
    )
    if embeddings.clip_enabled():
        _step("multilingual image queries", embeddings.get_clip_query_model)
        if lane_serves_torch_models or _module_available("PIL"):
            _step(f"CLIP image model {embeddings.CLIP_MODEL_NAME}", embeddings.get_clip_model)
        else:
            print("  CLIP image model: skipped (Pillow is not installed, so images cannot be decoded)")
    else:
        print("  CLIP: skipped (EVERMATTER_DISABLE_CLIP)")

    if not _warm_ocr_second_reader():
        failed = True

    if vault_root is not None:
        from . import warmup

        t0 = time.perf_counter()
        warmup.warm_caches(vault_root)
        print(f"  lexical caches: warmed ({time.perf_counter() - t0:.1f}s)")

    if failed:
        if missing_extra:
            print(
                "warm: the ML stack is not installed — this is a lean install. "
                "Add it with `uv sync --extra embeddings` (source checkout) or "
                "`pip install 'evermatter[embeddings]'`, then re-run `evermatter warm`.",
                file=sys.stderr,
            )
            return 1
        remedy = "free some memory" if short_of_memory else "check network/proxy"
        print(f"warm: one or more models failed — {remedy} and retry.", file=sys.stderr)
        return 1
    if optional_unavailable:
        print(
            f"warm: done on the {backend} lane. Not carried by this lane: "
            f"{', '.join(optional_unavailable)} — that is the documented "
            "`embeddings-onnx` trade-off, not a failure. Install the `embeddings` "
            "extra if you need reranking or image search."
        )
        return 0
    print("warm: done. Server starts will now warm from disk in seconds.")
    return 0


def _speaker_vault(args) -> Path:
    """Resolve the vault and require completed external-state placement."""
    from . import state_migration
    from .vault import resolve_vault

    root = Path(args.vault).expanduser().resolve() if args.vault else resolve_vault()
    state_migration.require_vault_state_ready(root)
    return root


def _enroll_speaker_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter enroll-speaker",
        description=(
            "Enroll (or extend) a named voice profile for opt-in diarization. The voiceprint is a "
            "192-dim ECAPA embedding stored in the per-machine profile store beside the embedding "
            "sidecar — desk-side admin, never an MCP tool. Re-enrolling the same name running-averages "
            "the centroid over samples. From an audio sample: evermatter enroll-speaker --name Alice --self "
            "alice-sample.wav. From a recording's Source: evermatter enroll-speaker --name Alice "
            f"--recording '{managed_join('Evidence/Audio/talk.m4a')}' --label 'Speaker A' shows the "
            "label's lines and asks before it reads the audio. From a recurring voice in the review queue: "
            "evermatter enroll-speaker --name Alice --voice voice-1a2b3c4d shows its lines, keeps it and "
            "renames it in every recording that holds it."
        ),
    )
    parser.add_argument("audio", nargs="?", help="path to an audio sample of the speaker's voice")
    parser.add_argument("--name", required=True, help="speaker name to attach to matched clusters")
    parser.add_argument("--recording", help="vault path of a recording whose Source page labels the speaker")
    parser.add_argument("--label", help="the speaker label as the recording's page shows it (with --recording)")
    parser.add_argument("--voice", help="the id of a recurring voice from its review item (meta.voice)")
    parser.add_argument("--yes", action="store_true", help="confirm without asking, after the lines are shown")
    parser.add_argument(
        "--cloud", action="store_true",
        help="the recording is in your Cloud: read the original through your signed-in Cloud download "
             "and delete the copy afterwards. Needs --page-file.",
    )
    parser.add_argument("--page-file", type=Path, help="with --cloud: the Source page as saved from your Cloud")
    parser.add_argument(
        "--self",
        dest="is_self",
        action="store_true",
        help="mark this profile as the vault owner's own voice (is_self).",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=None,
        help="your override of the speaker policy's match floor for this profile. Raise it for confusable voices.",
    )
    person = parser.add_mutually_exclusive_group()
    person.add_argument(
        "--person",
        help="the person page this voice belongs to (title, path or ref); a search by its title or alias "
             "then finds what the voice said. Alone, it links an enrolled profile without reading audio.",
    )
    person.add_argument("--no-person", action="store_true", help="remove the profile's link to a person page")
    parser.add_argument(
        "--vault",
        default=os.environ.get("EVERMATTER_VAULT_PATH"),
        help="vault root (default: $EVERMATTER_VAULT_PATH)",
    )
    from .cloud_import_client import add_endpoint_arguments

    add_endpoint_arguments(parser)
    args = parser.parse_args(argv)
    if args.voice is None and args.audio is None and args.recording is None and (args.person is not None or args.no_person):
        return _link_person_main(args)
    if args.no_person:
        parser.error("--no-person takes no audio sample, recording or voice")
    if args.voice is not None:
        if args.audio is not None or args.recording is not None or args.cloud:
            parser.error("--voice takes no audio sample or recording")
        return _keep_voice_main(args)
    if (args.audio is None) == (args.recording is None):
        parser.error("give either an audio sample or --recording with --label")
    if args.recording is not None and args.label is None:
        parser.error("--recording needs --label")
    if args.cloud and (args.recording is None or args.page_file is None):
        parser.error("--cloud needs --recording and --page-file")

    from . import enroll_speaker as enroll_module

    threshold = args.threshold
    try:
        if args.recording is None:
            rec = enroll_module.enroll_speaker(
                args.audio, args.name, is_self=args.is_self, threshold=threshold, person=args.person,
                vault_root=_speaker_vault(args),
            )
        else:
            rec = _enroll_from_recording(args, enroll_module, threshold)
            if rec is None:
                print("Not enrolled: nothing was confirmed, and no audio was read.")
                return 1
    except (enroll_module.EnrollmentError, RuntimeError) as e:
        print(f"evermatter enroll-speaker: {getattr(e, 'code', 'ENROLLMENT_FAILED')}: {e}", file=sys.stderr)
        return 1
    print(
        f"Enrolled {args.name!r} ({rec['samples']} sample(s), "
        f"{_threshold_words(rec.get('threshold'))}, is_self={rec['is_self']}"
        f"{', linked to ' + args.person if rec.get('entity') and args.person else ''})."
    )
    return 0


def _keep_voice_main(args) -> int:
    """`enroll-speaker --voice ID --name N`: show the voice's lines, confirm at a terminal, keep it and relabel."""
    from . import enroll_speaker as enroll_module

    def confirm(sample) -> bool:
        print(f"The voice {sample.label} speaks in {len(sample.spans)} turn(s). Sample lines:")
        for line in sample.lines:
            print(f"  {line}")
        if args.yes:
            return True
        try:
            # nosemgrep: ep-word-set -- the answers of the prompt's own [y/N]: a closed set the prompt states, not a reading of free text.
            return input(f"Keep this voice as {args.name!r}? [y/N] ").strip().lower() in {"y", "yes"}
        except EOFError:
            return False

    try:
        rec = enroll_module.keep_voice(
            args.voice, args.name, confirm=confirm, is_self=args.is_self, threshold=args.threshold,
            person=args.person, vault_root=_speaker_vault(args),
        )
    except (enroll_module.EnrollmentError, RuntimeError) as e:
        print(f"evermatter enroll-speaker: {getattr(e, 'code', 'ENROLLMENT_FAILED')}: {e}", file=sys.stderr)
        return 1
    if rec is None:
        print("Not kept: nothing was confirmed, and the voice stays in the review queue.")
        return 1
    print(f"Kept the voice as {args.name!r} ({rec['samples']} sample(s)); renamed it in {len(rec['relabelled'])} recording(s).")
    for missed in rec["not_relabelled"]:
        print(f"  Not renamed in {missed['recording']}: {missed['reason']}")
    return 0 if not rec["not_relabelled"] else 1


def _link_person_main(args) -> int:
    """`enroll-speaker --name N --person P` (or `--no-person`) with no sample: change the profile's link only."""
    from . import enroll_speaker as enroll_module

    try:
        enroll_module.link_person(args.name, None if args.no_person else args.person, _speaker_vault(args))
    except (enroll_module.EnrollmentError, RuntimeError) as e:
        print(f"evermatter enroll-speaker: {getattr(e, 'code', 'LINK_FAILED')}: {e}", file=sys.stderr)
        return 1
    print(f"Removed the person link of {args.name!r}." if args.no_person else f"Linked {args.name!r} to {args.person}.")
    return 0


def _threshold_words(threshold: float | None) -> str:
    """The profile's floor as the owner reads it: their override, or the speaker policy's."""
    return f"threshold {threshold} (your override)" if threshold is not None else "threshold from the speaker policy"


def _enroll_from_recording(args, enroll_module, threshold: float | None):
    """The recording form of `enroll-speaker`: show the label's lines, confirm, then embed its spans."""
    root = _speaker_vault(args)
    if args.cloud:
        from .cloud_import_client import CloudImportClientConfig

        text, recorded = enroll_module.saved_page(args.page_file)
        config = CloudImportClientConfig(args.mcp_url, args.api_base_url, args.oauth_client_id)
        original = enroll_module.cloud_original(config, args.recording)
    else:
        text, recorded = enroll_module.local_page(root, args.recording)
        original = enroll_module.local_original(root, args.recording)

    def confirm(sample) -> bool:
        print(f"{sample.label!r} speaks in {len(sample.spans)} span(s) of {args.recording}. Sample lines:")
        for line in sample.lines:
            print(f"  {line}")
        if args.yes:
            return True
        try:
            # nosemgrep: ep-word-set -- the answers of the prompt's own [y/N]: a closed set the prompt states, not a reading of free text.
            return input(f"Keep this voice as {args.name!r}? [y/N] ").strip().lower() in {"y", "yes"}
        except EOFError:
            return False

    return enroll_module.enroll_from_recording(
        text, recorded, args.label, args.name,
        original=original, confirm=confirm, is_self=args.is_self, threshold=threshold, person=args.person,
        vault_root=root,
    )


def _list_speakers_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter list-speakers",
        description="List the enrolled voice profiles used for named diarization.",
    )
    parser.add_argument(
        "--vault",
        default=os.environ.get("EVERMATTER_VAULT_PATH"),
        help="vault root (default: $EVERMATTER_VAULT_PATH)",
    )
    args = parser.parse_args(argv)

    from . import enroll_speaker as enroll_module

    try:
        profiles = enroll_module.list_speakers(_speaker_vault(args))
    except RuntimeError as e:
        print(f"evermatter list-speakers: {e}", file=sys.stderr)
        return 1
    if not profiles:
        print("No voice profiles enrolled.")
        return 0
    for p in profiles:
        flag = " (self)" if p["is_self"] else ""
        person = f", linked to {p['person']}" if p.get("person") else ""
        print(f"  {p['name']}{flag}: {p['samples']} sample(s), {_threshold_words(p['threshold'])}{person}")
    return 0


def _remove_speaker_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter remove-speaker",
        description="Delete an enrolled voice profile; that voice then labels anonymously again.",
    )
    parser.add_argument("--name", required=True, help="profile name to remove")
    parser.add_argument(
        "--vault",
        default=os.environ.get("EVERMATTER_VAULT_PATH"),
        help="vault root (default: $EVERMATTER_VAULT_PATH)",
    )
    args = parser.parse_args(argv)

    from . import enroll_speaker as enroll_module

    try:
        removed = enroll_module.remove_speaker(args.name, _speaker_vault(args))
    except RuntimeError as e:
        print(f"evermatter remove-speaker: {e}", file=sys.stderr)
        return 1
    print(f"Removed {args.name!r}." if removed else f"No profile named {args.name!r}.")
    return 0


def _trace_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter trace",
        description=(
            "Join the server log, the call ledger, queries/writes/reads.jsonl, "
            "and mutations.jsonl for one request id into a single time-ordered "
            "report."
        ),
    )
    parser.add_argument("request_id", help="the request ID to trace")
    parser.add_argument("--json", action="store_true", help="emit stable JSON")
    args = parser.parse_args(argv)

    from . import obs_cli

    records = obs_cli.trace(args.request_id)
    if args.json:
        print(json.dumps({"request_id": args.request_id, "records": records}, ensure_ascii=False))
        return 0
    if not records:
        print(f"No records found for request id {args.request_id!r}.")
        return 0
    for record in records:
        ts = record.get("ts_utc") or record.get("ts") or "?"
        source = record.get("_source", "?")
        event = record.get("event") or record.get("tool") or record.get("outcome") or ""
        print(f"[{ts}] ({source}) {event} {json.dumps(record, ensure_ascii=False)}")
    return 0


def _logs_main(argv: list[str]) -> int:
    from . import obs_cli

    # One list, so the CLI's `choices` cannot drift from what
    # `resolve_log_file` accepts.
    choices = obs_cli.file_aliases()
    parser = argparse.ArgumentParser(
        prog="evermatter logs",
        description="Tail, grep, or verify the per-process JSONL log files, or close a latency item of the call ledger.",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    tail = subcommands.add_parser("tail", help="print the last N lines of a log file")
    tail.add_argument("--file", required=True, choices=choices)
    tail.add_argument("-n", "--lines", type=int, default=20)
    tail.add_argument("-f", "--follow", action="store_true", help="keep following new lines")

    grep = subcommands.add_parser("grep", help="print lines matching a pattern")
    grep.add_argument("--file", required=True, choices=choices)
    grep.add_argument("pattern", help="regular expression to match")

    subcommands.add_parser(
        "verify",
        help="check the call ledger's hash chain for dropped, reordered, or edited rows",
    )
    close = subcommands.add_parser(
        "close-item",
        help="close the open latency item of a name when no call decides about it any more",
    )
    close.add_argument("name", help="the name as `evermatter doctor` shows it, with ` (deep)` for a deep search")

    args = parser.parse_args(argv)

    if args.command == "verify":
        problems = obs_cli.verify_ledger()
        if not problems:
            print("call ledger intact: no dropped, reordered, or edited rows.")
            return 0
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1

    if args.command == "close-item":
        from . import latency_watch

        closed, told = latency_watch.close_item(args.name)
        print(told, file=sys.stdout if closed else sys.stderr)
        return 0 if closed else 1

    path = obs_cli.resolve_log_file(args.file)
    if args.command == "tail":
        for line in obs_cli.tail_lines(path, args.lines):
            print(line)
        if args.follow:
            try:
                for line in obs_cli.follow_lines(path):
                    print(line)
            except KeyboardInterrupt:
                pass
        return 0
    for line in obs_cli.grep_lines(path, args.pattern):
        print(line)
    return 0


def _lease_print_error(message: str, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps({"error": message}))
    else:
        print(message, file=sys.stderr)


def _lease_status_main(config, *, as_json: bool) -> int:  # noqa: ANN001
    from . import writer_lease

    manager = writer_lease.LeaseManager(config)
    status = manager.status()
    if as_json:
        print(json.dumps(status, default=str))
        return 0
    print(f"role: {status['role']}")
    print(f"replica_id: {status['replica_id']}")
    print(f"holder: {status['holder']}")
    print(f"fencing_token: {status['fencing_token']}")
    print(f"coordinator_healthy: {status['coordinator_healthy']}")
    print(f"ttl_remaining_seconds: {status['ttl_remaining_seconds']}")
    print(f"renewer_alive: {status['renewer_alive']}")
    if status.get("last_coordinator_error"):
        print(f"last_coordinator_error: {status['last_coordinator_error']}")
    idempotency = status.get("idempotency") or {}
    print(
        "idempotency: "
        f"pending={idempotency.get('pending')} "
        f"abandoned={idempotency.get('abandoned')} "
        f"oldest_pending_age_seconds={idempotency.get('oldest_pending_age_seconds')}"
    )
    return 0


def _lease_release_main(config, *, confirmed: bool, as_json: bool) -> int:  # noqa: ANN001
    from . import writer_lease

    client = writer_lease.LeaseCoordinatorClient(config)
    try:
        record = client.status()
    except writer_lease.OpError as error:
        _lease_print_error(f"{error.code}: {error.message}", as_json=as_json)
        return 1

    if record.holder is None:
        if as_json:
            print(json.dumps({"released": False, "reason": "unheld"}))
        else:
            print("no lease is currently held; nothing to release.")
        return 0

    if not confirmed:
        if as_json:
            print(
                json.dumps(
                    {
                        "released": False,
                        "reason": "confirmation_required",
                        "holder": record.holder,
                        "fencing_token": record.fencing_token,
                        "expires_at": record.expires_at,
                    }
                )
            )
        else:
            print(
                f"lease is held by {record.holder!r} (fencing_token={record.fencing_token}, "
                f"expires_at={record.expires_at}); pass --yes to confirm release.",
                file=sys.stderr,
            )
        return 2

    try:
        result = client.release_holder(record.holder, record.fencing_token)
    except writer_lease.OpError as error:
        _lease_print_error(f"{error.code}: {error.message}", as_json=as_json)
        return 1

    if as_json:
        print(json.dumps({"released": bool(result.granted), "previous_holder": record.holder}))
        return 0
    if result.granted:
        print(f"released the lease previously held by {record.holder!r}.")
    else:
        print(
            "release did not take effect (the lease changed hands concurrently); "
            "rerun 'evermatter lease status'."
        )
    return 0


def _lease_schema_admission_main(
    config, *, schema_version: int, as_json: bool  # noqa: ANN001
) -> int:
    from . import writer_lease

    try:
        operator_token = writer_lease._credential(os.environ, "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN")
    except ValueError as error:
        _lease_print_error(str(error), as_json=as_json)
        return 1
    if operator_token is None:
        _lease_print_error(
            "schema admission requires EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN.",
            as_json=as_json,
        )
        return 1
    try:
        admission = writer_lease.LeaseCoordinatorClient(
            replace(config, token=operator_token)
        ).schema_admission(schema_version)
    except writer_lease.OpError as error:
        _lease_print_error(f"{error.code}: {error.message}", as_json=as_json)
        return 1
    payload = admission.as_dict()
    if as_json:
        print(json.dumps(payload))
    elif admission.admitted:
        print(
            f"schema {schema_version} is admitted by external fence generation "
            f"{admission.schema_fence_generation}."
        )
    else:
        required = admission.required_schema_version
        print(
            f"schema {schema_version} is refused; external fence requires "
            f"{required if required is not None else 'an enrolled schema'}.",
            file=sys.stderr,
        )
    return 0 if admission.admitted else 1


def _collections_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter collections",
        description=(
            "Owner operations on this vault's collection store; "
            "file collections are never read or changed."
        ),
    )
    subcommands = parser.add_subparsers(dest="command", required=True)
    backup = subcommands.add_parser(
        "backup", help="write an integrity-checked single-file snapshot; the live store is never copied"
    )
    target = backup.add_mutually_exclusive_group(required=True)
    target.add_argument("--to", type=Path, help="snapshot file outside the vault; a synced folder only warns")
    target.add_argument("--stdout", action="store_true", help="stream the snapshot to standard output")
    backup.add_argument(
        "--include-derived", action="store_true",
        help="also snapshot derived collections' rows, first, beside --to as <name>.derived; rows rebuild "
        "from the import log without it",
    )
    adopt = subcommands.add_parser(
        "adopt-local",
        help="continue from this host's store past a foreign head or replica, then hold the "
        "other side's changes; preview first",
    )
    adopt.add_argument("--why", required=True, help="reason recorded with the fork point")
    mode = adopt.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="preview the next step; writes nothing")
    mode.add_argument("--preview-id", help="apply exactly the preview with this identity")
    adopt.add_argument(
        "--acknowledge-skipped", action="store_true",
        help="reconcile step only: mark evidence whose changes cannot be held as reconciled, "
        "recording the skipped changes by id and reason",
    )
    create = subcommands.add_parser(
        "create",
        help="create a NEW store collection from a manifest file, enrolling this vault's store "
        "with the coordinator if needed; run with the service stopped and the operator credential",
    )
    create.add_argument("--manifest-path", required=True, help="vault-relative path of the new manifest")
    create.add_argument("--manifest-file", type=Path, required=True, help="file holding the manifest text")
    create.add_argument("--why", required=True, help="reason recorded with the creation")
    create.add_argument(
        "--request-id", help="identity of this create; a retry with the same one completes it once "
        "(default: derived from the manifest path and text)",
    )
    rollback = subcommands.add_parser(
        "rollback", help="disable summary access and jobs for this vault; stop the service first"
    )
    migrate = subcommands.add_parser(
        "migrate",
        help="move this vault's file Records and Planning collections into the store after proving "
        "each round trip; vault files are never rewritten",
    )
    step = migrate.add_mutually_exclusive_group(required=True)
    step.add_argument("--dry-run", action="store_true", help="run the read-only preflight; writes nothing")
    step.add_argument(
        "--prepare", action="store_true",
        help="import and prove into private staging beside a running service, for a faster apply",
    )
    step.add_argument(
        "--apply", action="store_true",
        help="migrate, with the service stopped and EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN set",
    )
    export = subcommands.add_parser(
        "export",
        help="return this vault's store collections to file-canonical files, then retire the store; "
        "preview first",
    )
    export_step = export.add_mutually_exclusive_group(required=True)
    export_step.add_argument("--dry-run", action="store_true", help="preview the export; writes nothing")
    export_step.add_argument(
        "--plan-id",
        help="apply exactly the preview with this identity, with the service stopped and "
        "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN set",
    )
    export_step.add_argument(
        "--retire-local", action="store_true",
        help="on another host, once the exported vault reached it: retire this host's stale store",
    )
    export.add_argument("--why", help="reason recorded with each collection's checkpoint (required with --plan-id)")
    export.add_argument(
        "--abandon", action="store_true",
        help="with --plan-id: give up that unfinished export, which keeps every row in the store and the vault "
        "routed to it; no vault file changes",
    )
    cutover = subcommands.add_parser(
        "cutover",
        help="move every structured collection to SQLite-only storage: back up, migrate the file collections, "
        "convert the rest and check each one's rows; preview first",
    )
    cutover_step = cutover.add_mutually_exclusive_group(required=True)
    cutover_step.add_argument("--dry-run", action="store_true", help="preview each collection's steps; writes nothing")
    cutover_step.add_argument(
        "--plan-id",
        help="apply, resume or repeat exactly the preview with this identity, with the service stopped and "
        "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN set",
    )
    cutover.add_argument("--why", help="reason recorded with each conversion (required with --plan-id)")
    cutover.add_argument("--backup-to", type=Path,
                         help="new snapshot file outside the vault, written and verified before any step; "
                         "a resume names another new file")
    for command in (backup, adopt, create, rollback, migrate, export, cutover):
        command.add_argument(
            "--vault",
            default=os.environ.get("EVERMATTER_VAULT_PATH"),
            help="vault root (default: $EVERMATTER_VAULT_PATH)",
        )
    args = parser.parse_args(argv)
    if not args.vault:
        print("collections: set --vault or EVERMATTER_VAULT_PATH", file=sys.stderr)
        return 2

    from . import writer_lease
    from .cli_ops import OpError
    from .collection_store import admission, owner
    from .collection_store.connection import CollectionStoreError
    from .governance.principal import library_scope
    from .structured_collections import CollectionError
    from .vault_store import cli_fence

    cli_fence.require(f"collections {args.command}", Path(args.vault))
    try:
        # These take the store's fence for the lease id that the settings name. Their previews change nothing.
        if args.command == "create" or (args.command == "migrate" and not args.dry_run) or (
                args.command == "cutover" and args.plan_id):
            from .vault_store import default_migration

            default_migration.require_own_settings(Path(args.vault).resolve())
        if args.command == "backup":
            result = owner.backup(
                Path(args.vault), destination=args.to, stream=sys.stdout.buffer if args.stdout else None,
                include_derived=args.include_derived,
            )
            print(json.dumps(result, sort_keys=True), file=sys.stderr if args.stdout else sys.stdout)
        elif args.command == "rollback":
            with library_scope():
                result = admission.rollback_route(Path(args.vault))
            print(json.dumps(result, sort_keys=True))
        elif args.command == "migrate":
            with library_scope():
                result = admission.migrate_route(
                    Path(args.vault), step="dry-run" if args.dry_run else "prepare" if args.prepare else "apply")
            print(json.dumps(result, sort_keys=True))
            # Unlike create, an apply short of an installed marker exits nonzero, so a script that
            # starts the service after it never serves a half-migrated vault; a vault with nothing
            # to migrate (none left, or none at all) exits 0 under a configured lease, so the script
            # stays idempotent; without one, prepare and apply refuse first (COORDINATION_REQUIRED),
            # while a dry-run still reports nothing_to_migrate.
            if result.get("verdict") == "blocked" or (args.apply and result.get("status") != "marker_admitted"
                                                      and result.get("verdict") != "nothing_to_migrate"):
                return 1
        elif args.command == "export":
            if args.plan_id is not None and not args.why:
                print("collections export: --plan-id needs --why", file=sys.stderr)
                return 2
            if args.abandon and args.plan_id is None:
                print("collections export: --abandon needs --plan-id", file=sys.stderr)
                return 2
            with library_scope():
                result = admission.export_route(Path(args.vault), plan_id=args.plan_id, why=args.why,
                                                retire_local=args.retire_local, abandon=args.abandon)
            print(json.dumps(result, sort_keys=True))
            if result.get("verdict") == "blocked":
                return 1
        elif args.command == "cutover":
            from .collection_store import cutover as collections_cutover

            if args.plan_id is not None and not args.why:
                print("collections cutover: --plan-id needs --why", file=sys.stderr)
                return 2
            with library_scope():
                result = (collections_cutover.preview(Path(args.vault)) if args.dry_run else
                          collections_cutover.apply(Path(args.vault), plan_id=args.plan_id, why=args.why,
                                                    backup_to=args.backup_to))
            print(json.dumps(result, sort_keys=True))
            if result.get("blockers"):
                return 1
        elif args.command == "create":
            import hashlib

            text = args.manifest_file.read_text(encoding="utf-8")
            request_id = args.request_id or "create:" + hashlib.sha256(
                f"{args.manifest_path}\0{text}".encode()).hexdigest()[:32]
            with library_scope():
                result = admission.create_route(Path(args.vault), args.manifest_path, text, why=args.why,
                                                request_id=request_id)
            print(json.dumps(result, sort_keys=True))
        else:
            with library_scope():
                result = admission.adopt_local_route(Path(args.vault), why=args.why, preview_id=args.preview_id,
                                                     acknowledge_skipped=args.acknowledge_skipped)
            print(json.dumps(result, sort_keys=True))
    except (CollectionError, CollectionStoreError, OpError, OSError, writer_lease.LeaseSettingsRefused) as error:
        code, message = getattr(error, "code", type(error).__name__), str(error)
        remedy = f" {error.remediation}" if code == "VAULT_STORE_SETTINGS_OF_ANOTHER_VAULT" else ""
        print((message if message.startswith(f"{code}:") else f"{code}: {message}") + remedy, file=sys.stderr)
        return 1
    return 0


def _store_mode_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter store-mode",
        description=(
            "Owner operations that move this vault's pages, lexical rows and graph rows into the "
            "collection store and back. A managed upgrade on Linux moves a vault by itself when its "
            "conditions hold; the migrate command moves it by hand. Neither rewrites vault files. "
            "`relayout --plan` reads the vault and writes nothing."
        ),
    )
    subcommands = parser.add_subparsers(dest="command", required=True)
    status = subcommands.add_parser("status", help="report the mode and, in store mode, the store's counts")
    migrate = subcommands.add_parser(
        "migrate",
        help="stage, verify and install the store. Run --apply with the service stopped "
        "and EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN set",
    )
    migrate_step = migrate.add_mutually_exclusive_group(required=True)
    migrate_step.add_argument("--dry-run", action="store_true", help="run the read-only preflight; writes nothing")
    migrate_step.add_argument("--apply", action="store_true", help="migrate")
    migrate.add_argument("--why", help="reason recorded in the audit trail (required with --apply)")
    migrate.add_argument("--aliases-from", type=Path, help="restore unit-aliases.jsonl from an earlier rollback export")
    rollback = subcommands.add_parser(
        "rollback",
        help="return this vault to file mode, exporting the audit trail first; run apply with the "
        "service stopped and EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN set",
    )
    rollback_step = rollback.add_mutually_exclusive_group(required=True)
    rollback_step.add_argument("--dry-run", action="store_true", help="report what a rollback would find; writes nothing")
    rollback_step.add_argument("--apply", action="store_true", help="roll back")
    rollback.add_argument("--export-to", type=Path, help="new or empty directory outside the vault (required with --apply)")
    rollback.add_argument("--why", help="reason recorded in the audit trail (required with --apply)")
    rollback.add_argument(
        "--export-held", action="store_true",
        help="keep each unimported edit in the export, then restore the store's version of its file",
    )
    rollback.add_argument(
        "--export-aliased", action="store_true", help="export alias links that cannot be rewritten",
    )
    release = subcommands.add_parser(
        "release",
        help="decide file mode over another state root's store claim, for a refused root whose "
        "holder is gone; run apply with every service stopped and "
        "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN set",
    )
    release_step = release.add_mutually_exclusive_group(required=True)
    release_step.add_argument(
        "--dry-run",
        action="store_true",
        help="name the claim that a release would override; writes nothing",
    )
    release_step.add_argument("--apply", action="store_true", help="release the claim")
    release.add_argument(
        "--claim", help="the claim id that the refusal or --dry-run names (required with --apply)"
    )
    release.add_argument("--why", help="reason for the release (required with --apply)")
    relayout = subcommands.add_parser(
        "relayout",
        help="plan, apply, verify or revert a vault layout move",
    )
    relayout_action = relayout.add_mutually_exclusive_group(required=True)
    relayout_action.add_argument("--plan", action="store_true", help="print the move without writing")
    relayout_action.add_argument("--apply", action="store_true", help="move to root or resume a committed move with the service stopped")
    relayout_action.add_argument("--verify", action="store_true", help="compare the committed move with its backup and fresh derived rows")
    relayout_action.add_argument("--revert", action="store_true", help="return to nested with the service stopped")
    relayout.add_argument(
        "--backup", type=Path,
        help="separate SQLite backup from before the move. To revert an interrupted apply, give an unused backup filename",
    )
    relayout.add_argument("--why", help="reason recorded in the audit trail")
    relayout.add_argument("--target", type=Layout, choices=tuple(Layout), help="plan this layout (default: root)")
    relayout.add_argument("--preview-digest", help="approve the preview's exact changes to append-only pages")
    relayout.add_argument(
        "--full", action="store_true", help="list every entry instead of the first 20 of each listing"
    )
    for command in (status, migrate, rollback, release, relayout):
        command.add_argument(
            "--vault",
            default=os.environ.get("EVERMATTER_VAULT_PATH"),
            help="vault root (default: $EVERMATTER_VAULT_PATH)",
        )
    args = parser.parse_args(argv)
    if not args.vault:
        print("store-mode: set --vault or EVERMATTER_VAULT_PATH", file=sys.stderr)
        return 2
    applying = getattr(args, "apply", False)
    if applying and not (args.why or "").strip():
        print(f"store-mode {args.command}: --apply needs a non-blank --why", file=sys.stderr)
        return 2
    if args.command == "relayout":
        if args.revert and not (args.why or "").strip():
            print("store-mode relayout: --revert needs a non-blank --why", file=sys.stderr)
            return 2
        if args.verify and args.backup is None:
            print("store-mode relayout: --verify needs the source --backup", file=sys.stderr)
            return 2
        if args.full and not args.plan:
            print("store-mode relayout: --full needs --plan", file=sys.stderr)
            return 2
        if args.target is not None and not args.plan:
            print("store-mode relayout: --target needs --plan", file=sys.stderr)
            return 2
        if args.preview_digest is not None and not (args.apply or args.revert):
            print("store-mode relayout: --preview-digest needs --apply or --revert", file=sys.stderr)
            return 2
    if args.command == "rollback" and applying and args.export_to is None:
        print("store-mode rollback: --apply needs --export-to", file=sys.stderr)
        return 2
    if args.command == "migrate" and args.aliases_from is not None and not applying:
        print("store-mode migrate: --aliases-from needs --apply", file=sys.stderr)
        return 2
    if args.command == "release" and applying and not (args.claim or "").strip():
        print(
            "store-mode release: --apply needs --claim, the id that a refusal or --dry-run names",
            file=sys.stderr,
        )
        return 2

    from . import relayout, state_migration
    from .cli_ops import OpError
    from .collection_store.connection import CollectionStoreError
    from .governance.principal import library_scope
    from .held_fs import HeldFsError
    from .vault_store import default_migration
    from .vault_store import migrate as store_migrate
    from .vault_store import mode as store_mode
    from .vault_store import release as store_release
    from .vault_store import rollback as store_rollback

    root = Path(args.vault)
    try:
        with library_scope():
            if args.command == "status":
                result = store_mode.status(root)
            elif args.command == "migrate":
                result = (
                    default_migration.migrate_for_owner(root, why=args.why, aliases_from=args.aliases_from)
                    if applying else store_migrate.dry_run(root)
                )
            elif args.command == "release":
                result = (
                    store_release.apply_route(root, claim=args.claim, why=args.why)
                    if applying
                    else store_release.dry_run(root)
                )
            elif args.command == "relayout":
                from . import layout
                from .relayout import operation

                if args.plan:
                    result = relayout.render(relayout.plan(root, args.target or layout.Layout.ROOT), full=args.full)
                elif args.verify:
                    result = operation.verify_route(root, args.backup)
                else:
                    target = layout.Layout.NESTED if args.revert else layout.Layout.ROOT
                    result = operation.apply_route(
                        root, target, backup=args.backup, reason=args.why, preview_digest=args.preview_digest,
                    )
            elif applying:
                result = store_rollback.apply_route(
                    root, export_to=args.export_to, why=args.why,
                    export_held=args.export_held, export_aliased=args.export_aliased,
                )
            else:
                result = store_rollback.dry_run(root)
        # A release and a relayout plan lead with their outcome sentence, so their keys keep their order; the rest sort.
        print(json.dumps(result, sort_keys=args.command not in ("release", "relayout")))
    except (
        CollectionStoreError,
        HeldFsError,
        OpError,
        OSError,
        state_migration.StateMigrationManifestError,
        state_migration.StateMigrationOfflineRequired,
    ) as error:
        code, message = getattr(error, "code", type(error).__name__), str(error)
        print(message if message.startswith(f"{code}:") else f"{code}: {message}", file=sys.stderr)
        if args.command == "migrate" and applying:
            try:
                held = default_migration.in_store(root)
            except Exception:  # noqa: BLE001 - the move's own error still leads when its outcome is unreadable
                pass
            else:
                count = held["collections"]
                if not held["pages"] and count:
                    subject = "1 collection is" if count == 1 else f"{count} collections are"
                    print(f"{subject} already in the store. The pages are still in files.", file=sys.stderr)
        # An OpError carries what the owner changes next; a refusal without it leaves a dead end.
        remediation = getattr(error, "remediation", None)
        if remediation:
            print(remediation, file=sys.stderr)
        details = getattr(error, "details", None)
        if details:
            print(json.dumps(details, sort_keys=True, default=str), file=sys.stderr)
        if args.command == "migrate" and (notice := default_migration.unfinished_collections_notice(root)):
            print(notice, file=sys.stderr)
        return 1
    if args.command == "migrate" and not applying and (notice := default_migration.unfinished_collections_notice(root)):
        print(notice, file=sys.stderr)
    return 0


def _intake_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter intake",
        description=(
            "Owner inspection of saves the service queued because the vault was busy, dismissal "
            "of a failed or kept one, and settlement of one whose outcome nobody could confirm. "
            "The service applies queued saves by itself."
        ),
    )
    parser.add_argument(
        "--vault", help="vault root (default: $EVERMATTER_VAULT_PATH, then the service's vault)",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)
    list_parser = subcommands.add_parser("list", help="list queued, applying and failed saves")
    list_parser.add_argument("--limit", type=int, default=50, help="most saves to list, at most 50")
    list_parser.add_argument("--continuation", help="the continuation from the previous page")
    show_parser = subcommands.add_parser("show", help="show one save, with its arguments")
    from . import context_refs

    ref_help = f"the save's {context_refs.SCHEME}://queued-write/<id> ref or its id"
    show_parser.add_argument("ref", help=ref_help)
    dismiss_parser = subcommands.add_parser("dismiss", help="remove failed or kept saves")
    dismiss_parser.add_argument("refs", nargs="+", help=ref_help)
    dismiss_parser.add_argument(
        "--effect-checked", action="store_true",
        help="also remove a save that may have committed, after checking whether its effect landed",
    )
    settle_parser = subcommands.add_parser(
        "settle", help="record whether a save that nobody could confirm landed")
    settle_parser.add_argument("ref", help=ref_help)
    found = settle_parser.add_mutually_exclusive_group(required=True)
    found.add_argument("--landed", dest="outcome", action="store_const", const="landed",
                       help="the save is there: close its entry")
    found.add_argument("--not-landed", dest="outcome", action="store_const", const="not_landed",
                       help="the save is not there: let the agent send it again")
    args = parser.parse_args(argv)

    from . import context_refs, write_intake, write_intake_settle, writer_lease
    from .cli_ops import OpError
    from .vault import resolve_local_vault

    starting = OpError(
        "SERVICE_STARTING", "Evermatter is starting; try again shortly.",
        "Run the same command again in a few seconds.")
    try:
        root = resolve_local_vault(args.vault)
    except RuntimeError as e:
        print(f"evermatter intake: {e}", file=sys.stderr)
        return 1
    if root is None:
        print("evermatter intake: no vault found; pass --vault <vault root> or set "
              "EVERMATTER_VAULT_PATH to the vault the service uses", file=sys.stderr)
        return 1
    if args.command == "dismiss" and len(args.refs) > 1:
        results = []
        failed = False
        for ref in args.refs:
            try:
                result = write_intake.dismiss(root, ref, effect_checked=args.effect_checked)
            except OpError as error:
                result = error.as_public_dict()
                failed = True
            except writer_lease.IdempotencyInitializationBusy:
                result = starting.as_public_dict()
                failed = True
            results.append({"ref": ref, **result})
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return int(failed)
    try:
        if args.command == "list":
            result = write_intake.read(root, limit=args.limit, continuation=args.continuation)
        elif args.command == "show":
            named = context_refs.parse_ref(args.ref, write_intake.NAMESPACE) is not None
            ref = args.ref if named else write_intake.ref_for(args.ref)
            result = write_intake.read(root, ref=ref)
        elif args.command == "settle":
            named = context_refs.parse_ref(args.ref, write_intake.NAMESPACE) is not None
            ref = args.ref if named else write_intake.ref_for(args.ref)
            result = write_intake_settle.settle(root, ref, args.outcome)
        else:
            result = write_intake.dismiss(root, args.refs[0], effect_checked=args.effect_checked)
    except writer_lease.IdempotencyInitializationBusy:
        # The service holds the idempotency store's initialization lock while it restarts, and every open of the
        # intake store waits on it through the identity coordination, so a read cannot skip it. Say so, not a traceback.
        print(json.dumps(starting.as_public_dict(), indent=2, ensure_ascii=False), file=sys.stderr)
        return 1
    except OpError as error:
        print(json.dumps(error.as_public_dict(), indent=2, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _lease_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter lease",
        description=(
            "Ops-only writer-lease inspection, schema admission, and manual release. "
            "Not an MCP or REST product command; 'steal'/'force-acquire' are deliberately "
            "absent — release plus preferred-writer reclaim already hands over within "
            "roughly one lease TTL."
        ),
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    status_parser = subcommands.add_parser(
        "status", help="report coordinator status, local boundary, and idempotency counts"
    )
    status_parser.add_argument("--json", action="store_true", help="emit stable JSON")

    release_parser = subcommands.add_parser(
        "release", help="release the currently held writer lease"
    )
    release_parser.add_argument(
        "--yes", action="store_true", help="confirm the release without prompting"
    )
    release_parser.add_argument("--json", action="store_true", help="emit stable JSON")

    admission_parser = subcommands.add_parser(
        "schema-admission",
        help="fail unless a release schema may join the externally fenced cell",
    )
    admission_parser.add_argument(
        "--schema-version",
        type=int,
        choices=(3, 4),
        required=True,
        help="schema contract declared by the release being admitted",
    )
    admission_parser.add_argument("--json", action="store_true", help="emit stable JSON")

    args = parser.parse_args(argv)

    from . import embedded_lease, writer_lease

    embedded_lease.drop_inherited()  # a shell that an open Evermatter started carries that process's lease
    try:
        config = writer_lease.LeaseConfig.from_env()
    except ValueError as exc:
        # from_env refuses settings only through ValueError, and its message starts with the code.
        _lease_print_error(str(exc), as_json=args.json)
        return 1
    vault = os.environ.get("EVERMATTER_VAULT_PATH", "").strip()
    if not config.enabled and vault and embedded_lease.brings_own_settings(Path(vault)):
        if args.command != "status":
            _lease_print_error(
                "this vault has a lease coordinator of its own, and each process hands its lease back when it ends. "
                "Only `evermatter lease status` applies to it.", as_json=args.json)
            return 1
        embedded_lease.embed_local(Path(vault))
        config = writer_lease.LeaseConfig.from_env()
        if not args.json:  # what an owner needs who runs a coordinator over this database
            print(f"database: {embedded_lease.database_path(Path(vault))}\nvault_id: {config.vault_id}")
    if not config.enabled:
        _lease_print_error(
            "writer-lease coordination is not configured (EVERMATTER_WRITER_LEASE_URL unset).",
            as_json=args.json,
        )
        return 1

    if args.command == "status":
        return _lease_status_main(config, as_json=args.json)
    if args.command == "schema-admission":
        return _lease_schema_admission_main(
            config,
            schema_version=args.schema_version,
            as_json=args.json,
        )
    return _lease_release_main(config, confirmed=args.yes, as_json=args.json)


def _governance_schema_print_error(
    code: str,
    message: str,
    *,
    as_json: bool,
) -> None:
    if as_json:
        print(json.dumps({"error": code, "message": message}))
    else:
        print(f"{code}: {message}", file=sys.stderr)


def _governance_schema_status(vault: Path, *, now: int) -> dict[str, object]:
    from .governance import authorization_custody, store

    custody = authorization_custody.load_authorization_custody(vault, now=now)
    control = custody.control
    membership = custody.serving_membership
    replicas = [] if membership is None else [
        {
            "replica_id": item.replica_id,
            "state": item.state,
            "schema_version": item.schema_version,
            "issuance_stopped": item.issuance_stopped,
            "no_in_flight": item.no_in_flight,
        }
        for item in membership.replicas
    ]
    return {
        "schema_version": store.authorization_session_schema_version_if_readable(vault),
        "governance_enrolled": control.governance_enrolled,
        "logical_vault_id": control.logical_vault_id,
        "activation_store_id": control.activation_store_id,
        "activation_epoch": control.activation_epoch,
        "activation_state_digest": control.activation_state_digest,
        "serving_membership_epoch": control.serving_membership_epoch,
        "replicas": replicas,
    }


def _governance_schema_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter governance-schema",
        description=(
            "Ops-only governance schema inspection, planning, and explicit rollback. "
            "This command is not exposed through MCP, REST, or Hosted agent surfaces."
        ),
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    status_parser = subcommands.add_parser(
        "status",
        help="show the content-free schema, activation, and drain basis",
    )
    status_parser.add_argument("--vault", required=True, help="explicit absolute vault root")
    status_parser.add_argument("--json", action="store_true", help="emit stable JSON")

    plan_parser = subcommands.add_parser(
        "plan-migration",
        help="stage and review an inert exact-v3 to exact-v4 migration target",
    )
    plan_parser.add_argument("--vault", required=True, help="explicit absolute vault root")
    plan_parser.add_argument("--json", action="store_true", help="emit stable JSON")

    stage_parser = subcommands.add_parser(
        "stage-migration",
        help="publish the exact reviewed immutable namespace without activating it",
    )
    stage_parser.add_argument("--vault", required=True, help="explicit absolute vault root")
    stage_parser.add_argument(
        "--expected-plan-digest",
        required=True,
        help="64-character digest copied from the reviewed migration plan",
    )
    stage_parser.add_argument(
        "--yes", action="store_true", help="confirm the reviewed inert publication"
    )
    stage_parser.add_argument("--json", action="store_true", help="emit stable JSON")

    commit_parser = subcommands.add_parser(
        "commit-migration",
        help="back up exact v3 and commit the reviewed staged v4 target",
    )
    commit_parser.add_argument(
        "--vault", required=True, help="explicit absolute vault root"
    )
    commit_parser.add_argument(
        "--expected-plan-digest",
        required=True,
        help="64-character digest copied from the reviewed migration plan",
    )
    commit_parser.add_argument(
        "--yes", action="store_true", help="confirm the irreversible reviewed cutover"
    )
    commit_parser.add_argument("--json", action="store_true", help="emit stable JSON")

    restore_parser = subcommands.add_parser(
        "restore-migration-backup",
        help="restore the exact immediate pre-migration v3 backup under a drained fence",
    )
    restore_parser.add_argument(
        "--vault", required=True, help="explicit absolute vault root"
    )
    restore_parser.add_argument(
        "--expected-plan-digest",
        required=True,
        help="64-character digest copied from the committed migration terminal",
    )
    restore_parser.add_argument(
        "--expected-backup-reference",
        required=True,
        help="private backup reference copied from the committed migration terminal",
    )
    restore_parser.add_argument(
        "--yes", action="store_true", help="confirm the reviewed predecessor restore"
    )
    restore_parser.add_argument("--json", action="store_true", help="emit stable JSON")

    downmigrate_parser = subcommands.add_parser(
        "downmigrate",
        help="restore exact schema v3 after every v4 replica is drained",
    )
    downmigrate_parser.add_argument(
        "--vault", required=True, help="explicit absolute vault root"
    )
    downmigrate_parser.add_argument(
        "--expected-activation-state-digest",
        required=True,
        help="64-character digest copied from the reviewed status output",
    )
    downmigrate_parser.add_argument(
        "--yes", action="store_true", help="confirm the reviewed destructive rollback"
    )
    downmigrate_parser.add_argument("--json", action="store_true", help="emit stable JSON")

    args = parser.parse_args(argv)
    vault = Path(args.vault).expanduser()
    as_json = bool(args.json)
    if not vault.is_absolute() or not vault.is_dir():
        _governance_schema_print_error(
            "GOVERNANCE_SCHEMA_VAULT_INVALID",
            "--vault must name an existing absolute vault root",
            as_json=as_json,
        )
        return 1

    from .vault_store import cli_fence

    try:
        cli_fence.require(f"governance-schema {args.command}", vault)
    except cli_fence.StoreFenceRefusal as refused:
        _governance_schema_print_error(refused.code, refused.reason, as_json=as_json)
        return 1

    from .governance import authorization_custody, schema_downmigration, schema_migration

    moment = int(time.time())
    if args.command == "plan-migration":
        try:
            plan = schema_migration.prepare_forward_migration(vault, now=moment)
            summary = schema_migration.plan_summary(plan)
        except schema_migration.ForwardMigrationUnavailable:
            _governance_schema_print_error(
                "GOVERNANCE_SCHEMA_MIGRATION_UNAVAILABLE",
                "the exact quiesced v3 policy and catalog could not be prepared",
                as_json=as_json,
            )
            return 1
        if as_json:
            print(json.dumps(summary))
        else:
            for key, value in summary.items():
                print(f"{key}: {value}")
        return 0

    if args.command == "stage-migration":
        expected_plan_digest = args.expected_plan_digest
        if not args.yes:
            confirmation = {
                "staged": False,
                "reason": "confirmation_required",
                "plan_digest": expected_plan_digest,
            }
            if as_json:
                print(json.dumps(confirmation))
            else:
                for key, value in confirmation.items():
                    print(f"{key}: {value}")
            return 2
        try:
            terminal = schema_migration.stage_forward_migration(
                vault,
                expected_plan_digest=expected_plan_digest,
                now=moment,
            )
        except schema_migration.ForwardMigrationPlanMismatch:
            _governance_schema_print_error(
                "GOVERNANCE_SCHEMA_PLAN_MISMATCH",
                "the reviewed migration plan changed; no activation was attempted",
                as_json=as_json,
            )
            return 1
        except schema_migration.ForwardMigrationUnavailable:
            _governance_schema_print_error(
                "GOVERNANCE_SCHEMA_MIGRATION_UNAVAILABLE",
                "the exact v3 migration namespace could not be staged",
                as_json=as_json,
            )
            return 1
        result = {
            "staged": True,
            "schema_version": 3,
            "plan_digest": terminal.plan_digest,
            "projection_namespace_id": terminal.projection_namespace_id,
            "projection_rows_digest": terminal.projection_rows_digest,
            "item_count": terminal.item_count,
        }
        if as_json:
            print(json.dumps(result))
        else:
            for key, value in result.items():
                print(f"{key}: {value}")
        return 0

    if args.command == "commit-migration":
        expected_plan_digest = args.expected_plan_digest
        if not args.yes:
            confirmation = {
                "migrated": False,
                "reason": "confirmation_required",
                "plan_digest": expected_plan_digest,
            }
            if as_json:
                print(json.dumps(confirmation))
            else:
                print(
                    "migration cutover requires --yes after reviewing this exact plan: "
                    f"{expected_plan_digest}",
                    file=sys.stderr,
                )
            return 2
        try:
            result = schema_migration.commit_forward_migration(
                vault,
                expected_plan_digest=expected_plan_digest,
                now=moment,
            )
        except schema_migration.ForwardMigrationPlanMismatch:
            _governance_schema_print_error(
                "GOVERNANCE_SCHEMA_PLAN_MISMATCH",
                "the reviewed migration plan changed; no activation was attempted",
                as_json=as_json,
            )
            return 1
        except schema_migration.ForwardMigrationUnavailable:
            _governance_schema_print_error(
                "GOVERNANCE_SCHEMA_MIGRATION_UNAVAILABLE",
                "the verified backup and exact v3-to-v4 cutover could not complete",
                as_json=as_json,
            )
            return 1
        target = result.target
        terminal = {
            "migrated": True,
            "schema_version": result.schema_version,
            "logical_vault_id": target.logical_vault_id,
            "activation_store_id": target.activation_store_id,
            "activation_epoch": target.activation_epoch,
            "activation_state_digest": target.activation_state_digest,
            "policy_generation_id": target.policy_generation_id,
            "policy_fingerprint": target.policy_fingerprint,
            "projector_schema_version": target.projector_schema_version,
            "catalog_generation": target.catalog_generation,
            "projection_namespace_id": target.projection_namespace_id,
            "plan_digest": result.plan_digest,
            "source_store_digest": result.source_store_digest,
            "backup_reference": result.backup_reference,
            "replayed": result.replayed,
        }
        if as_json:
            print(json.dumps(terminal))
        else:
            delivery = "replayed" if result.replayed else "committed"
            print(
                f"schema v4 migration {delivery}; backup {result.backup_reference}"
            )
        return 0

    if args.command == "restore-migration-backup":
        expected_plan_digest = args.expected_plan_digest
        expected_backup_reference = args.expected_backup_reference
        if not args.yes:
            confirmation = {
                "restored": False,
                "reason": "confirmation_required",
                "plan_digest": expected_plan_digest,
                "backup_reference": expected_backup_reference,
            }
            if as_json:
                print(json.dumps(confirmation))
            else:
                print(
                    "pre-migration backup restore requires --yes after reviewing "
                    f"plan {expected_plan_digest} and backup {expected_backup_reference}",
                    file=sys.stderr,
                )
            return 2
        try:
            result = schema_migration.restore_forward_migration_backup(
                vault,
                expected_plan_digest=expected_plan_digest,
                expected_backup_reference=expected_backup_reference,
                now=moment,
            )
        except schema_migration.ForwardMigrationRestoreUnavailable:
            _governance_schema_print_error(
                "GOVERNANCE_SCHEMA_BACKUP_RESTORE_UNAVAILABLE",
                "the immediate predecessor backup could not be restored safely; "
                "use reviewed v4-to-v3 downmigration after later durable changes",
                as_json=as_json,
            )
            return 1
        terminal = {
            "restored": True,
            "schema_version": result.schema_version,
            "plan_digest": result.plan_digest,
            "source_store_digest": result.source_store_digest,
            "backup_reference": result.backup_reference,
            "recovery_event_id": result.recovery_event_id,
            "recovery_plan_digest": result.recovery_plan_digest,
            "replayed": result.replayed,
        }
        if as_json:
            print(json.dumps(terminal))
        else:
            delivery = "replayed" if result.replayed else "committed"
            print(
                f"schema v3 predecessor restore {delivery}; recovery event "
                f"{result.recovery_event_id}"
            )
        return 0

    try:
        status = _governance_schema_status(vault, now=moment)
    except (
        authorization_custody.AuthorizationCustodyUnavailable,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ):
        _governance_schema_print_error(
            "GOVERNANCE_SCHEMA_UNAVAILABLE",
            "the external custody and local schema basis could not be verified",
            as_json=as_json,
        )
        return 1

    if args.command == "status":
        if as_json:
            print(json.dumps(status))
        else:
            for key in (
                "schema_version",
                "governance_enrolled",
                "logical_vault_id",
                "activation_store_id",
                "activation_epoch",
                "activation_state_digest",
                "serving_membership_epoch",
            ):
                print(f"{key}: {status[key]}")
            for replica in status["replicas"]:
                assert isinstance(replica, dict)
                print(
                    "replica: "
                    f"{replica['replica_id']} state={replica['state']} "
                    f"schema={replica['schema_version']} "
                    f"issuance_stopped={replica['issuance_stopped']} "
                    f"no_in_flight={replica['no_in_flight']}"
                )
        return 0

    expected_digest = args.expected_activation_state_digest
    if (
        len(expected_digest) != 64
        or any(character not in "0123456789abcdef" for character in expected_digest)
        or expected_digest != status["activation_state_digest"]
    ):
        _governance_schema_print_error(
            "GOVERNANCE_SCHEMA_TARGET_MISMATCH",
            "the reviewed activation state changed; no downmigration was attempted",
            as_json=as_json,
        )
        return 1
    if status["schema_version"] != 4:
        _governance_schema_print_error(
            "GOVERNANCE_SCHEMA_NOT_V4",
            "the reviewed vault is not an exact schema-v4 downmigration source",
            as_json=as_json,
        )
        return 1
    if not args.yes:
        payload = {
            "downmigrated": False,
            "reason": "confirmation_required",
            "schema_version": status["schema_version"],
            "logical_vault_id": status["logical_vault_id"],
            "activation_state_digest": status["activation_state_digest"],
        }
        if as_json:
            print(json.dumps(payload))
        else:
            print(
                "downmigration requires --yes after reviewing this exact activation "
                f"state: {status['activation_state_digest']}",
                file=sys.stderr,
            )
        return 2

    try:
        result = schema_downmigration.downmigrate_enrolled_v4_store(
            vault,
            now=moment,
        )
    except schema_downmigration.DownmigrationUnavailable:
        _governance_schema_print_error(
            "GOVERNANCE_SCHEMA_DOWNMIGRATION_UNAVAILABLE",
            "the drained schema-v4 rollback basis did not verify; no unsafe recovery was attempted",
            as_json=as_json,
        )
        return 1
    active = result.active
    if (
        result.schema_version != 3
        or active.logical_vault_id != status["logical_vault_id"]
        or active.activation_store_id != status["activation_store_id"]
        or active.activation_epoch != status["activation_epoch"]
        or active.activation_state_digest != status["activation_state_digest"]
    ):
        _governance_schema_print_error(
            "GOVERNANCE_SCHEMA_DOWNMIGRATION_UNAVAILABLE",
            "the durable downmigration terminal did not match the reviewed activation state",
            as_json=as_json,
        )
        return 1
    terminal = {
        "downmigrated": True,
        "schema_version": result.schema_version,
        "logical_vault_id": active.logical_vault_id,
        "activation_store_id": active.activation_store_id,
        "activation_epoch": active.activation_epoch,
        "activation_state_digest": active.activation_state_digest,
        "recovery_event_id": result.recovery_event_id,
        "recovery_plan_digest": result.recovery_plan_digest,
        "recovery_target_digest": result.recovery_target_digest,
        "recovery_terminal_digest": result.recovery_terminal_digest,
        "replayed": result.replayed,
    }
    if as_json:
        print(json.dumps(terminal))
    else:
        delivery = "replayed" if result.replayed else "committed"
        print(
            f"schema v3 downmigration {delivery}; recovery terminal "
            f"{result.recovery_terminal_digest}"
        )
    return 0


def _reclaim_schema_main(argv: list[str]) -> int:
    """Remove the pre-#488 copy of the shipped contract from the note namespace.

    A separate command, and a preview by default, because the alternative is an
    upgrade that silently deletes a few hundred kilobytes from inside a user's
    Obsidian vault. The bytes are reproducible from the package, but the vault is
    the artifact the product promises the user owns, so a deletion inside it is
    something they ask for rather than something they discover.
    """
    parser = argparse.ArgumentParser(
        prog="evermatter reclaim-schema",
        description=(
            f"Remove the superseded copy of the shipped schema from "
            f"{managed_join('_Schema/')} once it has been redeployed to .exomem/schema/."
        ),
    )
    parser.add_argument(
        "--vault",
        help="Vault root (default: $EVERMATTER_VAULT_PATH, else current dir).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete. Without this the command reports what it would do.",
    )
    args = parser.parse_args(argv)

    from . import init as init_module
    from .cli_ops import OpError, one_line
    from .collection_store.connection import CollectionStoreError
    from .vault_store import cli_fence

    vault = Path(args.vault or os.environ.get("EVERMATTER_VAULT_PATH") or ".")
    cli_fence.require("reclaim-schema", vault)
    try:
        report = init_module.reclaim_legacy_shipped_schema(vault, apply=args.apply)
    except OpError as error:
        print(f"evermatter reclaim-schema: {error.message}\n{error.remediation}", file=sys.stderr)
        return 1
    except CollectionStoreError as error:
        print(f"evermatter reclaim-schema: {error}", file=sys.stderr)
        return 1

    if not report["removed"] and not report["declined"]:
        print(f"Nothing to reclaim: {vault} has no superseded schema copy.")
        return 0

    verb = "Removed" if report["applied"] else "Would remove"
    if report.get("in_store"):
        # The store holds the copies, and the service's projector deletes their files afterwards.
        copies = len(report["removed"])
        print(f"{verb} {copies} stored {'copy' if copies == 1 else 'copies'}, {report['reclaimed_kb']} KB:")
    else:
        print(f"{verb} {len(report['removed'])} file(s), {report['reclaimed_kb']} KB:")
    for relative in report["removed"]:
        print(one_line(f"  {managed_join(f'_Schema/{relative}')}"))
    if report["declined"]:
        kept = len(report["declined"])
        print(f"Kept {kept} stored {'copy' if kept == 1 else 'copies'}:" if report.get("in_store") else f"Kept {kept} file(s):")
        for entry in report["declined"]:
            print(one_line(f"  {managed_join('_Schema/')}{entry['path']} — {entry['reason']}"))
    if not report["applied"]:
        print("Re-run with --apply to delete.")
    return 0


def _cell_init_failure_line(error_code: str, step: str) -> None:
    """Exactly one JSON line: `{"ok": false, "step": ..., "error_code": ...}`
    (design D3 "Output"). No traceback and no absolute paths: `step` and
    `error_code` are both fixed vocabulary, never a path or an exception's own
    message.
    """
    print(json.dumps({"ok": False, "step": step, "error_code": error_code}))


def _cell_init_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter cell-init",
        description=(
            "Idempotent Evermatter Cloud cell init-container entrypoint: vault init "
            "when absent, then offline state migration. No governance schema "
            "migration and no custody environment -- a cell runs standalone "
            "governance defaults, like a fresh desktop install."
        ),
    )
    parser.add_argument("--vault", required=True, help="explicit absolute vault root")
    parser.add_argument("--json", action="store_true", help="emit stable JSON on success")
    args = parser.parse_args(argv)
    as_json = bool(args.json)

    vault = Path(args.vault).expanduser()
    if not vault.is_absolute():
        _cell_init_failure_line("CELL_INIT_VAULT_INVALID", "vault_path")
        return 1

    import logging

    from . import cell_init, cell_store, cloud_cell, log_events, privacy_log
    from .vault_store import cli_fence

    # The same content redaction the server installs (design D3 "Output"): a
    # failure below must never let a query- or path-shaped detail escape
    # through a log line this process emits before it exits.
    privacy_log.install_hosted_log_redaction()
    # The store step's events carry their cause in fields, which the default output on stderr leaves out.
    logging.lastResort.setFormatter(log_events.KeyValueFormatter())

    try:
        cli_fence.require("cell-init", vault)
    except cli_fence.StoreFenceRefusal as refused:
        # The refusal's code is a fixed code, and the step names where it stopped.
        _cell_init_failure_line(refused.code, "vault_store")
        return 1

    try:
        # `/data/host` (design D3.1) is enforced only inside a real cloud
        # cell, where the image's `usermod --home /data/host` makes the passwd
        # home resolve there -- never for a bare local/dev invocation, which
        # would otherwise chmod a developer's actual home directory to 0700.
        host_root = cell_init.account_home() if cloud_cell.cloud_mode_enabled() else None
        # Design D5: cellctl puts this key in the cell's Secret once the cell
        # has a recorded backup; the init container reads it optionally.
        backed_up = os.environ.get("EVERMATTER_CLOUD_CELL_BACKED_UP") == "true"
        # cellctl sets this on the init container of a volume that has never served.
        create = host_root is not None and os.environ.get(cell_store.CREATE_ENV) == "1"
        result = cell_init.run_cell_init(vault, host_root=host_root, backed_up=backed_up, create_in_store=create)
        store = None
        if host_root is not None:
            # The upgrade hold's key, once per restore point id; every refusal keeps the mode with a named code.
            store = cell_store.run_in_cell(
                vault, host_root=host_root, key=os.environ.get(cell_store.KEY_ENV), backed_up=backed_up)
    except cell_init.CellInitError as error:
        if error.code == cell_init.EMPTY_VOLUME_REFUSED:
            cell_init.report_refusal(error.code)
        _cell_init_failure_line(error.code, error.step)
        return 1
    except cell_store.CreationRefused as refused:
        _cell_init_failure_line(refused.code, "vault_store")
        return 1
    except cli_fence.StoreFenceRefusal as refused:
        _cell_init_failure_line(refused.code, "vault_store")
        return 1
    except Exception:  # noqa: BLE001 - fail closed: no traceback, no absolute paths
        _cell_init_failure_line("CELL_INIT_FAILED", "unknown")
        return 1

    report = {
        "vault_created": result.vault_created,
    }
    if store is not None:
        report["vault_store"] = store
    if as_json:
        print(json.dumps(report))
    else:
        for key, value in report.items():
            print(f"{key}: {value}")
    return 0


def _init_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter init",
        description="Bootstrap a fresh Evermatter scaffold into a vault.",
    )
    parser.add_argument(
        "--vault",
        help="Vault root to scaffold (default: $EVERMATTER_VAULT_PATH, else current dir).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace the scaffold files in an existing vault.",
    )
    parser.add_argument(
        "--layout",
        choices=[layout.value for layout in Layout],
        help="Layout of a new vault (default: root, the vault root is the managed root). A vault "
        "that exists keeps its layout.",
    )
    args = parser.parse_args(argv)

    from . import init as init_module
    from .cli_ops import OpError
    from .collection_store import admission
    from .collection_store.connection import CollectionStoreError
    from .governance.principal import library_scope
    from .vault_store import cli_fence, default_migration

    vault = Path(args.vault or os.environ.get("EVERMATTER_VAULT_PATH") or ".").resolve()
    cli_fence.require("init", vault)
    try:
        with library_scope():
            report = init_module.init_vault(
                vault, force=args.force, vault_layout=args.layout, own_coordinator=True)
    except FileExistsError as e:
        print(f"evermatter init: {e}", file=sys.stderr)
        if notice := default_migration.unfinished_collections_notice(vault):
            print(notice, file=sys.stderr)
        return 1
    except OpError as error:
        print(f"evermatter init: {error.message}\n{error.remediation}", file=sys.stderr)
        return 1
    except CollectionStoreError as error:
        print(f"evermatter init: {error}", file=sys.stderr)
        return 1
    # In `root` the managed root is the vault root, which has no folder name to print.
    label = "vault" if report["layout"] == Layout.ROOT else managed_root_rel()
    print(f"Initialized {label} at {report['kb']}")
    print(f"  {len(report['created'])} files created + the typed folder tree.")
    if note := admission.pending_publication_note(report.get("lease_reason")):
        print(f"evermatter init: {note}", file=sys.stderr)
    if (storage := report.get("original_storage")) is not None:
        if storage["layout"] == "shared":
            print("  Originals are stored once, however many filings share their bytes.")
        else:
            print(f"  {storage['action']}")
    unfinished = default_migration.unfinished_collections_notice(vault)
    reason = report.get("store_mode_reason")
    if reason is not None and unfinished:
        print(f"  The pages are still in files. The move reported: {reason}")
    elif reason is not None:
        print("  " + (init_module.file_mode_note(report)
                      or f"This vault is in store mode and ready to use. The move reported: {reason}"))
    if unfinished:
        print(f"  {unfinished}")
    print("Next:")
    print("  1. Point Claude Code at this vault (see QUICKSTART.md).")
    print(
        f"  2. Install the Evermatter {label} skill so Claude knows how to use it: "
        "python -m evermatter install-skill"
    )
    print(f"  3. Adapt {managed_join('_Schema/project-keys.yaml')} to your own projects.")
    print(
        "  4. For low-resource mode: evermatter mode quiet; inspect with "
        "evermatter status --resources --json."
    )
    return 0


def _install_skill_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter install-skill",
        description=(
            "Install the Evermatter skills into every agent client on this machine. "
            "The MCP server is the hands; the skills are the brain that tells the agent "
            "when to capture and how to file — without them, the tools sit unused."
        ),
    )
    parser.add_argument(
        "--client",
        default="auto",
        help="Which client(s) to install into: auto (every client detected here), "
        "all (every supported client), claude, or codex. Default: auto.",
    )
    parser.add_argument(
        "--target",
        help="Install into one explicit folder instead (default: ~/.claude/skills/evermatter). "
        "Overrides --client.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing install at the target.",
    )
    parser.add_argument(
        "--link",
        action="store_true",
        help="Symlink instead of copy, so the install tracks repo updates "
        "(falls back to copy if the OS refuses the symlink).",
    )
    args = parser.parse_args(argv)

    from . import install_skill as install_module

    target = Path(args.target) if args.target else None

    def moved(record: dict) -> None:
        # Printed as each move happens, so a later failure still leaves it on the record.
        print(
            f"Moved the previous `{record['skill']}` skill from {record['from']} "
            f"to {record['backup']}. Your edits are in that backup."
        )

    try:
        if target is not None:
            reports = {
                "claude": install_module.install_skill(
                    target, force=args.force, link=args.link, on_moved=moved
                )
            }
        else:
            reports = install_module.install_skills(
                client=args.client, force=args.force, link=args.link, on_moved=moved
            )["clients"]
    except (FileExistsError, FileNotFoundError, ValueError) as e:
        print(f"evermatter install-skill: {e}", file=sys.stderr)
        return 1

    for client, report in reports.items():
        print(
            f"Installed the Evermatter skills for {client} ({report['mode']}, {report['files']} files):"
        )
        print(f"  {report['target']}")
        if report.get("workflow_skills"):
            names = ", ".join(s["name"] for s in report["workflow_skills"])
            print(f"  Workflow skills: {names}")
    # Installing to the default location supersedes any pre-rename `knowledge-base`
    # skill; retire it so Claude Code doesn't load both.
    if target is None:
        removed = install_module.remove_legacy_skill()
        if removed is not None:
            print(f"  Removed the pre-rename skill at {removed}.")
    clients = ", ".join(reports)
    print(f"Restart {clients} to load them. Then just talk - it captures at")
    print('natural stopping points, or say "find my notes on X".')
    return 0


def _package_skills_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter package-skills",
        description=(
            "Build one uploadable .zip per skill for clients that have no filesystem "
            "install path (claude.ai, ChatGPT). Claude Code and Codex should use "
            "`evermatter install-skill` instead."
        ),
    )
    parser.add_argument(
        "--out",
        help="Output directory for the archives (default: ./dist/skills).",
    )
    parser.add_argument(
        "--vault",
        help="Vault root whose real project-keys.yaml to overlay into the core skill. "
        "This is an explicit personalized build; omit for a generic, shareable archive. "
        "Personalized output defaults inside the supplied vault and cannot target public "
        "repository or release paths. A vault that keeps its pages in the store needs --out, "
        "because the default folder holds pages that the store owns.",
    )
    parser.add_argument(
        "--plugin-root",
        help="Instead of archives, regenerate the Claude Code plugin tree at this path "
        "(maintainer task; the committed tree must mirror the packaged sources).",
    )
    args = parser.parse_args(argv)

    from . import package_skills as package_module

    if args.plugin_root:
        report = package_module.sync_plugin(Path(args.plugin_root))
        print(f"Synced plugin v{report['version']} at {report['plugin_root']}")
        print(f"  skills: {', '.join(report['skills'])}")
        return 0

    # Personalized packaging is explicit.  A configured runtime vault must never
    # silently turn the default public package command into a private build.
    vault = Path(args.vault) if args.vault else None
    if vault is not None:
        from .vault_store import cli_fence

        cli_fence.require("package-skills", vault)
    from .collection_store.connection import CollectionStoreError

    try:
        report = package_module.package_skills(
            Path(args.out) if args.out else None,
            vault=vault,
        )
    except (FileNotFoundError, OSError, ValueError, CollectionStoreError) as e:
        print(f"evermatter package-skills: {e}", file=sys.stderr)
        return 1

    print(f"Wrote {report['count']} skill archives to {report['out_dir']}:")
    for archive in report["archives"]:
        print(f"  {Path(archive['path']).name} ({archive['bytes'] // 1024} KB)")
    print()
    print("Upload these in the client's settings:")
    print("  claude.ai  -> Settings > Capabilities > Skills > upload")
    print("  ChatGPT    -> Settings > Skills > upload")
    if report["former_names"]:
        print(f"If you uploaded a skill under an earlier name, remove it there: {', '.join(report['former_names'])}")
    print("Claude Code and Codex do not need these - run `evermatter install-skill`.")
    return 0


def _install_antigravity(args: argparse.Namespace) -> int:
    """`install-hook --client antigravity`: one plugin holds the hooks, the rule, the skills and the connection."""
    from . import antigravity_plugin
    from .env_compat import inherited_environment

    try:
        if args.check:
            report = antigravity_plugin.check()
        else:
            route = antigravity_plugin.connection(
                mcp_url=args.mcp_url, vault=args.vault, environ=dict(inherited_environment()), cwd=Path.cwd()
            )
            report = antigravity_plugin.install(route)
    except (OSError, RuntimeError, ValueError) as e:
        print(f"evermatter install-hook: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report))
        return 0 if report["success"] else 1
    if args.check:
        said = f"[{'ok' if report['success'] else '!!'}] antigravity: {report['installed'] or 'no plugin'}"
        print(said if report["success"] else f"{said}. {report['outcome']}")
        for name in report["differs"][:10]:
            print(f"  differs: {name}")
        if not report["success"]:
            print("Run `evermatter install-hook --client antigravity` to install this package's plugin.")
        return 0 if report["success"] else 1
    print(f"{report['outcome']} It connects to {report['connection']}.")
    if report["server_answered"] is False:
        print("That server did not answer now. Antigravity connects when it runs.")
    print("Remove it with `agy plugin uninstall evermatter`.")
    print(
        "If Antigravity is open, close it now and start it again: until then it goes on with its old server. "
        "Before a later change of the connection, close it first."
    )
    return 0


def _install_hook_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter install-hook",
        description=(
            "Wire the KB capture, retrieval, and local continuation hooks into "
            "Claude Code or Codex: a "
            "Stop hook that captures conclusions at stepping-stones (write), and "
            "a UserPromptSubmit hook that reminds the agent to consult the KB before "
            "answering (read), plus structural PreCompact/SessionStart recovery. "
            "Claude also supports SessionEnd; pinned Codex 0.144.3 does not. "
            "For Antigravity it installs one plugin with the connection, the "
            "skills, the rule and the hooks. "
            "Language-agnostic and cheap (gated + cooldown). "
            "Re-running is idempotent."
        ),
    )
    parser.add_argument(
        "--client",
        choices=("claude", "codex", "antigravity", "all"),
        default=None,
        help=(
            "client hook config to wire/check (default: claude for install; claude and codex for --check, "
            "which `all` means too)"
        ),
    )
    connection = parser.add_mutually_exclusive_group()
    connection.add_argument(
        "--mcp-url",
        help="with --client antigravity: the server that the plugin connects to (default: the one your other clients use)",
    )
    connection.add_argument(
        "--vault", help="with --client antigravity: the vault folder of a server that the plugin starts itself"
    )
    parser.add_argument(
        "--activation-mode",
        choices=("mcp", "working-set"),
        help="profile-bound native MCP activation or direct working-set injection (default: legacy reminders)",
    )
    parser.add_argument(
        "--hook-home",
        help="profile-local hook state home (with --activation-mode; default: client/config directory)",
    )
    parser.add_argument(
        "--refresh-mcp-binding",
        action="append",
        help="explicit memory MCP server name or native tool prefix for checkpoint accounting",
    )
    parser.add_argument(
        "--refresh-max-operations",
        type=int,
        help="associated static-read allowance per native correlation (default: 8)",
    )
    parser.add_argument(
        "--refresh-max-activation-chars",
        type=int,
        help="cumulative reserved compiler characters (default: three compiler defaults)",
    )
    parser.add_argument(
        "--hook-dir",
        help="Where to write the hook scripts (default: ~/.claude/hooks or ~/.codex/hooks).",
    )
    parser.add_argument(
        "--settings",
        help="hook config to wire (default: ~/.claude/settings.json or ~/.codex/hooks.json).",
    )
    parser.add_argument(
        "--print-only",
        action="store_true",
        help="Write the script but don't touch settings.json; print the snippet to add.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Read-only health check for deployed Claude Code/Codex hooks; writes nothing.",
    )
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help=(
            "Remove the entries and scripts this installed, and the learning "
            "instruction `evermatter setup` placed in the client's CLAUDE.md or "
            "AGENTS.md, and nothing else; also edits any yadm alternate sources, "
            "which is what makes the removal survive the next alternate selection."
        ),
    )
    parser.add_argument(
        "--keep-scripts",
        action="store_true",
        help="With --uninstall: unwire the hook config but leave the scripts on disk.",
    )
    parser.add_argument("--json", action="store_true", help="emit stable JSON")
    args = parser.parse_args(argv)
    if (
        args.refresh_mcp_binding
        or args.refresh_max_operations is not None
        or args.refresh_max_activation_chars is not None
    ) and (args.check or args.uninstall or args.client == "all"):
        parser.error("checkpoint selection requires a single-client installation")
    if args.client == "antigravity":
        if args.uninstall:
            parser.error("remove the plugin with `agy plugin uninstall evermatter`")
        known = {"client", "check", "json", *(() if args.check else ("mcp_url", "vault"))}
        if others := sorted(name for name, value in vars(args).items() if value and name not in known):
            parser.error(f"--client antigravity takes no {', '.join('--' + name.replace('_', '-') for name in others)} here")
        return _install_antigravity(args)
    if args.mcp_url or args.vault:
        parser.error("--mcp-url and --vault belong to --client antigravity")

    from . import install_hook as hook_module

    def print_alternates(result: dict) -> None:
        """Name every yadm alternate source, including the ones we skipped.

        A source we could not parse is one the user still has to edit by hand,
        so a run that leaves it unnamed has dropped it silently -- and a source
        we did wire needs committing, or the next alternate selection
        regenerates the deployed file from the committed copy and undoes it.
        """
        rows = result.get("alternates") or []
        for row in rows:
            if row["skipped"]:
                print(f"  ! yadm alternate {row['path']} skipped: {row['error']}")
            elif row["changed"]:
                print(f"  also wired into yadm alternate source {row['path']}")
            else:
                print(f"  yadm alternate source {row['path']} already had them")
        if rows:
            print(
                "Those are yadm alternate sources: commit them, or the next alternate "
                "selection (an ordinary yadm status triggers one) regenerates the "
                "deployed file from the committed copy."
            )

    if args.uninstall:
        if args.activation_mode or args.hook_home:
            parser.error("--activation-mode/--hook-home are install/check options")
        if args.check or args.print_only:
            parser.error("--uninstall cannot be combined with --check or --print-only")
        if args.client == "all":
            if args.hook_dir or args.settings:
                parser.error("--client all cannot be combined with --hook-dir or --settings")
            report = hook_module.uninstall_all_hooks(remove_scripts=not args.keep_scripts)
            if args.json:
                print(json.dumps(report))
            else:
                for row in report["clients"]:
                    if "result" in row:
                        print(hook_module.render_uninstall_human(row["result"]))
                    else:
                        print(
                            f"Failed to uninstall hooks for {row['client']}: {row['error']}",
                            file=sys.stderr,
                        )
            return 0 if report["success"] else 1
        try:
            report = hook_module.uninstall_hook(
                hook_dir=args.hook_dir,
                settings_path=args.settings,
                client=args.client or "claude",
                remove_scripts=not args.keep_scripts,
            )
        except (OSError, RuntimeError, ValueError) as e:
            print(f"evermatter install-hook --uninstall: {e}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(report))
        else:
            print(hook_module.render_uninstall_human(report))
        return 0 if report["success"] else 1

    if args.check:
        if (args.hook_dir or args.settings or args.hook_home) and args.client in {None, "all"}:
            parser.error("--hook-dir/--settings/--hook-home with --check require one explicit client")
        try:
            report = hook_module.check_hooks(
                clients=(
                    (args.client,)
                    if args.client not in {None, "all"}
                    else hook_module.SUPPORTED_CLIENTS
                ),
                hook_dir=Path(args.hook_dir) if args.hook_dir else None,
                settings_path=Path(args.settings) if args.settings else None,
                activation_mode=args.activation_mode,
                hook_home=Path(args.hook_home) if args.hook_home else None,
            )
        except ValueError as e:
            print(f"evermatter install-hook --check: {e}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(report))
        else:
            print(hook_module.render_check_human(report))
        return 0 if report["success"] else 1

    if args.client == "all":
        if args.hook_dir or args.settings or args.hook_home:
            parser.error("--client all cannot be combined with --hook-dir, --settings or --hook-home")
        report = hook_module.install_all_hooks(wire=not args.print_only, activation_mode=args.activation_mode)
        if args.json:
            print(json.dumps(report))
        else:
            for row in report["clients"]:
                if row["success"]:
                    result = row["result"]
                    if result.get("plugin_hooks"):
                        print(result["plugin_hooks"]["outcome"])
                        continue
                    destination = result["settings"] or "print-only output"
                    print(f"Installed hooks for {row['client']} into {destination}.")
                    print_alternates(result)
                    if warning := hook_module.stamp_warning(result):
                        print(f"evermatter install-hook: {warning}", file=sys.stderr)
                else:
                    print(
                        f"Failed to install hooks for {row['client']}: {row['error']}",
                        file=sys.stderr,
                    )
        return 0 if report["success"] else 1

    try:
        report = hook_module.install_hook(
            hook_dir=args.hook_dir,
            settings_path=args.settings,
            wire=not args.print_only,
            client=args.client or "claude",
            activation_mode=args.activation_mode,
            hook_home=Path(args.hook_home) if args.hook_home else None,
            refresh_bindings=tuple(args.refresh_mcp_binding) if args.refresh_mcp_binding else None,
            refresh_max_operations=args.refresh_max_operations,
            refresh_max_activation_chars=args.refresh_max_activation_chars,
        )
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as e:
        print(f"evermatter install-hook: {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report))
        return 0

    if report.get("plugin_hooks"):
        print(report["plugin_hooks"]["outcome"])
        return 0
    client_label = "Codex" if report["client"] == "codex" else "Claude Code"
    print(f"Installed the KB hook scripts for {client_label}:")
    for item in report["installed"]:
        print(f"  {item['event']:<16} {item['script']}")
    if report["wired"]:
        print(f"Wired into {report['settings']}.")
        print_alternates(report)
        if warning := hook_module.stamp_warning(report):
            print(f"evermatter install-hook: {warning}", file=sys.stderr)
        print(f"Restart {client_label} to activate. Triggers log to:")
        home = report["hook_home"] if args.activation_mode else (
            "~/.codex" if report["client"] == "codex" else "~/.claude"
        )
        print(f"  {home}/evermatter-capture-nudge.log   (write / capture)")
        print(f"  {home}/evermatter-retrieve-nudge.log  (read / retrieval)")
    else:
        print("Add this to your hook config (merge into hooks):")
        print(hook_module.snippet(report["installed"]))
    return 0


# --------------------------------------------------------------------------- #
# Simple product actions (friendly CLI aliases over canonical registry commands)
# --------------------------------------------------------------------------- #
def _bind_alias_vault(argv: list[str]) -> list[str]:
    """Pass the alias's --vault to the registry command through its environment."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--vault", default=None)
    chosen, rest = parser.parse_known_args(argv)
    if chosen.vault:
        os.environ["EVERMATTER_VAULT_PATH"] = str(Path(chosen.vault).expanduser())
    return rest


def _faces_main(argv: list[str]) -> int:
    """`evermatter faces on|off|status|set|name|delete ...`: `on` here; the rest through the registry command `manage_faces`."""
    # nosemgrep: ep-word-set -- the help flags this CLI's parsers register.
    if not argv or argv[0] in {"-h", "--help"}:
        print(
            "usage: evermatter faces {on,off,status,set,name,delete} ...\n\n"
            "Search by person. `on` shows what it stores and asks you to confirm; `off` stops it and keeps what\n"
            "is stored; `delete` erases every face, group and name; `status`, `set` and `name` take the options\n"
            "of `evermatter manage_faces --help`."
        )
        return 0 if argv else 2
    head, rest = argv[0], argv[1:]
    if head == "on":
        return _faces_on_main(rest)
    rest = _bind_alias_vault(rest)
    if head == "off":
        return _core_op_main(["manage_faces", "--action", "set", "--state", "off", *rest])
    return _core_op_main(["manage_faces", "--action", head, *rest])


def _voice_prints_main(argv: list[str]) -> int:
    """`evermatter voice-prints on|off|answer ...`: `on` and `off` here; `answer` through the registry command `manage_voice_prints`."""
    # nosemgrep: ep-word-set -- the help flags this CLI's parsers register.
    if not argv or argv[0] in {"-h", "--help"}:
        print(
            "usage: evermatter voice-prints {on,off,answer} ...\n\n"
            "Recurring unknown voices. `on` shows what it stores and asks you to type the confirmation; `off`\n"
            "stops new prints and deletes every stored print; `answer` takes --voice and --answer\n"
            "(not_now, ignore or forget). Name a recurring voice with `evermatter enroll-speaker --voice`."
        )
        return 0 if argv else 2
    head, rest = argv[0], argv[1:]
    if head == "on":
        return _voice_prints_on_main(rest)
    if head == "off":
        return _voice_prints_off_main(rest)
    return _core_op_main(["manage_voice_prints", "--action", head, *_bind_alias_vault(rest)])


def _voice_prints_vault(argv: list[str], prog: str, description: str) -> Path:
    from .vault import resolve_vault

    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument("--vault", default=None, help="vault root (default: $EVERMATTER_VAULT_PATH)")
    args = parser.parse_args(argv)
    return Path(args.vault).expanduser().resolve() if args.vault else resolve_vault()


def _voice_prints_on_main(argv: list[str]) -> int:
    from . import voice_prints

    root = _voice_prints_vault(
        argv, "evermatter voice-prints on",
        "Keep a voiceprint of each unnamed voice in your recordings, so a voice heard again can be named once. "
        "Shows what it stores and asks you to type the confirmation.",
    )
    refusal = voice_prints.deployment_refusal()
    if refusal is not None:
        print(f"Error [VOICE_PRINTS_UNAVAILABLE]: voice prints stay off: {refusal}.", file=sys.stderr)
        return 1
    if voice_prints.consent_at(root) is not None:
        print("Voice prints are already on.")
        return 0
    print(voice_prints.DISCLOSURE)
    # No flag takes the confirmation: a one-line shell call by an agent would then turn prints on.
    if not sys.stdin.isatty():
        print(
            "Error [CONFIRMATION_REQUIRED]: voice prints stay off, because no terminal can take the confirmation. "
            f"The owner runs `{voice_prints.TURN_ON_COMMAND}` in a terminal and types the confirmation.",
            file=sys.stderr,
        )
        return 2
    try:
        typed = input(f'\nType "{voice_prints.CONFIRMATION}" to turn voice prints on: ')
    except EOFError:
        typed = ""
    if typed.strip() != voice_prints.CONFIRMATION:
        print("Voice prints stay off: the confirmation did not match.", file=sys.stderr)
        return 1
    try:
        storing = voice_prints.turn_on(root)
    except PermissionError as error:
        print(f"Error [VOICE_PRINTS_UNAVAILABLE]: voice prints stay off: {error}.", file=sys.stderr)
        return 1
    if storing:
        print("Voice prints are on. Recordings processed from now on keep a print of each unnamed voice.")
    else:
        print(
            "Voice prints are on, but recurring voices wait for calibrated values: the speaker policy has no "
            "print join values yet, so no print is stored until a release adds them."
        )
    return 0


def _voice_prints_off_main(argv: list[str]) -> int:
    from . import voice_prints

    root = _voice_prints_vault(
        argv, "evermatter voice-prints off", "Stop new voice prints and delete every stored print and voice.",
    )
    deleted = voice_prints.turn_off(root)
    if deleted["prints"] is None:
        print("Voice prints are off. The store could not be read, so its files were deleted without a count.")
    else:
        print(f"Voice prints are off. Deleted {deleted['prints']} print(s) of {deleted['voices']} voice(s).")
    if deleted["remaining"]:
        print(
            "Error [VOICE_PRINTS_LEFT]: these files in the state directory could not be deleted: "
            f"{', '.join(deleted['remaining'])}. Delete them by hand.",
            file=sys.stderr,
        )
        return 1
    return 0


def _pack_main(argv: list[str]) -> int:
    """`evermatter pack list|preview|install|upgrade|disable|enable|export ...`: an alias over the registry command `manage_packs`."""
    # nosemgrep: ep-word-set -- the help flags this CLI's parsers register.
    if not argv or argv[0] in {"-h", "--help"}:
        print(
            "usage: evermatter pack {list,preview,install,upgrade,disable,enable,export} [SOURCE|PACK] ...\n\n"
            "Domain packs. `preview` shows what installing or upgrading SOURCE would do, with the plan_id that\n"
            "confirms it; `install` and `upgrade` take --plan-id. SOURCE is a pack folder or zip on this machine,\n"
            "or the vault path of a stored zip. `disable` and `enable` take the installed pack's id. `export` takes\n"
            "the new pack's id, --selection as JSON, and --to for where to write the zip. The other options are\n"
            "those of `evermatter manage_packs --help`."
        )
        return 0 if argv else 2
    action, rest = argv[0], _bind_alias_vault(argv[1:])
    # The one word after the action names what it works on, so a person never writes JSON for it.
    if rest and not rest[0].startswith("-"):
        target, rest = rest[0], rest[1:]
        if action in {"preview", "install", "upgrade"}:  # nosemgrep: ep-word-set, ep-word-membership -- the command schema fixes which pack actions take a source.
            local = Path(target).expanduser()
            rest = ["--source", json.dumps({"path": str(local.resolve())} if local.exists() else {"zip": target}), *rest]
        else:
            rest = ["--pack", target, *rest]
    return _core_op_main(["manage_packs", "--action", action, *rest])


def _faces_on_main(argv: list[str]) -> int:
    from . import face_operations, face_scan, face_store
    from .cli_ops import OpError
    from .vault import resolve_vault

    parser = argparse.ArgumentParser(
        prog="evermatter faces on",
        description=(
            "Turn on search by person for this account. Shows what it stores, asks you to type the "
            "confirmation, then scans the existing pictures and video keyframes. Ctrl-C stops the scan; "
            "the service resumes it at its next start."
        ),
    )
    parser.add_argument("--vault", default=None, help="vault root (default: $EVERMATTER_VAULT_PATH)")
    args = parser.parse_args(argv)
    root = Path(args.vault).expanduser().resolve() if args.vault else resolve_vault()
    refusal = face_store.deployment_refusal()
    if refusal is not None:
        print(f"Error [FACES_UNAVAILABLE]: Faces cannot be turned on here ({refusal}).", file=sys.stderr)
        return 1
    if face_store.enabled(root):
        print("Faces are already on.")
        return 0
    print(face_operations.DISCLOSURE)
    # No flag takes the confirmation: a one-line shell call by an agent would then turn faces on.
    if not sys.stdin.isatty():
        print(
            "Error [CONFIRMATION_REQUIRED]: faces stay off, because no terminal can take the confirmation. "
            "The owner runs `evermatter faces on` in a terminal and types the confirmation.",
            file=sys.stderr,
        )
        return 2
    typed = input(f'\nType "{face_operations.CONFIRMATION}" to turn faces on: ')
    if typed.strip() != face_operations.CONFIRMATION:
        print("Faces stay off: the confirmation did not match.", file=sys.stderr)
        return 1
    try:
        started = face_operations.turn_on(root)
    except OpError as error:
        print(f"Error [{error.code}]: {error.message} {error.remediation}", file=sys.stderr)
        return 1
    print("Faces are on.")
    if not started:
        return 0
    try:
        while face_scan.backfill_running(root):
            progress = face_scan.progress(root)
            total = "unknown" if progress.total is None else progress.total
            # The return to the start of the line is the product's own, so it goes past `_PlainStream`.
            print(end="\r", file=getattr(sys.stdout, "_stream", sys.stdout))
            print(f"Scanned {progress.processed} of {total} pictures.", end="", flush=True)
            time.sleep(2)
    except KeyboardInterrupt:
        face_scan.stop_backfill(root, timeout=30)
        print("\nThe scan stopped. The service resumes it at its next start.")
        return 0
    face_scan.stop_backfill(root, timeout=30)
    setting = face_store.read_setting(root)
    unavailable = face_store.unavailable_reason(setting)
    if unavailable is not None:
        print(f"\nFaces are on but cannot run here: {unavailable}. `evermatter faces status` shows it.")
        return 1
    progress = face_scan.progress(root)
    print(f"\nScanned {progress.processed} pictures. New pictures are scanned as they arrive.")
    return 0


def _activate_main(argv: list[str]) -> int:
    from . import commands as commands_module

    activation = next(command for command in commands_module.PRODUCT_COMMANDS if command.name == "activate_context")
    trigger = next(parameter for parameter in activation.params if parameter.name == "trigger")
    parser = argparse.ArgumentParser(
        prog="evermatter activate",
        description=(
            "Compile durable context for a raw turn. Thin alias over "
            "activate_context; pass the request to find context for, not a keyword query."
        ),
    )
    parser.add_argument("turn", help="the request to find context for")
    parser.add_argument("--trigger", choices=trigger.choices, default=None, help=trigger.help)
    parser.add_argument("--initiator", default=None, help="declared attribution; grants no authority")
    parser.add_argument(
        "--max-chars",
        type=int,
        default=None,
        help="character ceiling for the packet (default 6000, clamped to 500..8000)",
    )
    parser.add_argument("--purpose", default=None, help="declared purpose for this request")
    parser.add_argument(
        "--continuity",
        default=None,
        help="the opaque continuity token a previous packet of this conversation returned",
    )
    parser.add_argument(
        "--anchor",
        default=None,
        help="one canonical ref from a previous ambiguity block, naming the sense you mean",
    )
    parser.add_argument(
        "--timings", action="store_true", help="include per-stage timings"
    )
    parser.add_argument("--client", default=None, help="calling client label, recorded only")
    parser.add_argument(
        "--session", default=None, help="opaque conversation id, recorded only as a hash"
    )
    parser.add_argument(
        "--workspace",
        default=None,
        help="opaque project key, recorded only as a hash; a registered project's key also serves its profiles",
    )
    parser.add_argument(
        "--repository",
        default=None,
        help="key of your repository's origin remote, matched with the repositories that a project lists",
    )
    parser.add_argument(
        "--repositories",
        action="append",
        default=None,
        metavar="REMOTE",
        help="a remote URL of a repository the task works in; repeat up to 4 times, most recent first",
    )
    parser.add_argument(
        "--focus",
        default=None,
        help="one line (at most 240 characters) naming the subjects now in play, "
        "including names read from attachments; never a rewrite of the turn",
    )
    parser.add_argument(
        "--recent-user",
        action=_RecentEntryAction,
        const="user",
        dest="recent",
        metavar="TEXT",
        help="an earlier user turn; repeat, oldest first (kept in the order given)",
    )
    parser.add_argument(
        "--recent-assistant",
        action=_RecentEntryAction,
        const="assistant",
        dest="recent",
        metavar="TEXT",
        help="an earlier assistant turn; repeat, oldest first (kept in the order given)",
    )
    parser.add_argument(
        "--conversation-ref",
        action="append",
        default=None,
        dest="conversation_refs",
        metavar="REF",
        help="a page ref the conversation already read; repeatable",
    )
    parser.add_argument("--json", action="store_true", help="emit the shared JSON envelope")
    args = parser.parse_args(argv)

    core = ["activate_context", args.turn]
    if args.trigger:
        core += ["--trigger", args.trigger]
    if args.initiator:
        core += ["--initiator", args.initiator]
    if args.max_chars is not None:
        core += ["--max-chars", str(args.max_chars)]
    if args.purpose:
        core += ["--purpose", args.purpose]
    if args.continuity:
        core += ["--continuity", args.continuity]
    if args.anchor:
        core += ["--anchor", args.anchor]
    if args.timings:
        core.append("--include-timings")
    if args.client:
        core += ["--client", args.client]
    if args.session:
        core += ["--session", args.session]
    if args.workspace:
        core += ["--workspace", args.workspace]
    if args.repository:
        core += ["--repository", args.repository]
    for remote in args.repositories or ():
        core += ["--repositories", remote]
    conversation: dict[str, object] = {}
    if args.focus:
        conversation["focus"] = args.focus
    if args.recent:
        conversation["recent"] = list(args.recent)
    if args.conversation_refs:
        conversation["refs"] = list(args.conversation_refs)
    if conversation:
        core += ["--conversation", json.dumps(conversation)]
    return _core_op_main(_with_json(core, args.json))


class _RecentEntryAction(argparse.Action):
    """`--recent-user` and `--recent-assistant` share one list, so the entries
    keep the order they were given in across both flags."""

    def __call__(self, parser, namespace, values, option_string=None):  # noqa: ANN001
        entries = list(getattr(namespace, self.dest, None) or [])
        entries.append({"role": self.const, "text": values})
        setattr(namespace, self.dest, entries)


def _simple_cli_action_names() -> frozenset[str]:
    from . import commands as commands_module

    return frozenset(commands_module.simple_action_names())


def _with_json(argv: list[str], enabled: bool) -> list[str]:
    return argv + (["--json"] if enabled else [])


def _append_repeated(argv: list[str], flag: str, values: list[str] | None) -> None:
    for value in values or []:
        argv.extend([flag, value])


def _field(argv: list[str], name: str, value: object | None) -> None:
    if value is None:
        return
    if isinstance(value, list):
        if not value:
            return
        value = ",".join(str(item) for item in value)
    argv.extend(["--field", f"{name}={value}"])


def _simple_action_main(argv: list[str]) -> int:
    action = argv[0]
    rest = argv[1:]
    if action == "ask":
        return _simple_ask_main(rest)
    if action == "remember":
        return _simple_remember_main(rest)
    if action == "capture":
        return _simple_capture_main(rest)
    if action == "review":
        return _simple_review_main(rest)
    if action == "connect":
        return _simple_connect_main(rest)
    if action == "adopt":
        return _simple_adopt_main(rest)
    if action == "maintain":
        return _simple_maintain_main(rest)
    raise AssertionError(f"unhandled simple action: {action}")


def _simple_ask_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter ask",
        description=(
            "Ask Evermatter what it knows. Thin alias over ask_memory with compact recall defaults."
        ),
    )
    parser.add_argument("query", help="question or search phrase")
    parser.add_argument("--deep", action="store_true", help="include a packed reasoning context")
    parser.add_argument(
        "--graph-enrich",
        action="store_true",
        help="with --deep, include typed graph neighborhood data when available",
    )
    parser.add_argument("--limit", type=int, default=15, help="maximum hits to return")
    parser.add_argument(
        "--scope",
        choices=("kb", "vault", "kb-only"),
        default="kb",
        help="search scope (default: kb, which can auto-widen)",
    )
    parser.add_argument(
        "--type",
        dest="types",
        action="append",
        default=None,
        help="page type filter (repeatable)",
    )
    parser.add_argument(
        "--project",
        dest="projects",
        action="append",
        default=None,
        help="project filter (repeatable)",
    )
    parser.add_argument(
        "--tag",
        dest="tags",
        action="append",
        default=None,
        help="tag filter (repeatable)",
    )
    parser.add_argument("--json", action="store_true", help="emit the shared JSON envelope")
    args = parser.parse_args(argv)

    core = [
        "ask_memory",
        args.query,
        "--detail",
        "compact",
        "--no-rerank",
        "--limit",
        str(args.limit),
        "--scope",
        args.scope,
    ]
    _append_repeated(core, "--types", args.types)
    _append_repeated(core, "--projects", args.projects)
    _append_repeated(core, "--tags", args.tags)
    if args.deep or args.graph_enrich:
        core.append("--deep")
    if args.graph_enrich:
        core.append("--graph-enrich")
    return _core_op_main(_with_json(core, args.json))


def _simple_remember_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter remember",
        description="Remember a durable conclusion. Thin alias over remember.",
    )
    parser.add_argument("content", help="compiled note body markdown")
    parser.add_argument("--title", required=True, help="note title")
    parser.add_argument(
        "--type",
        dest="note_type",
        default="insight",
        help="note type (default: insight)",
    )
    parser.add_argument("--project", help="research-note project key")
    parser.add_argument(
        "--project-ref",
        dest="projects",
        action="append",
        default=None,
        help="projects list entry (repeatable)",
    )
    parser.add_argument(
        "--source",
        dest="sources",
        action="append",
        default=None,
        help="source/evidence path (repeatable)",
    )
    parser.add_argument(
        "--tag",
        dest="tags",
        action="append",
        default=None,
        help="tag (repeatable)",
    )
    parser.add_argument("--status", help="status override")
    parser.add_argument("--severity", help="failure severity")
    parser.add_argument("--pattern-type", help="pattern subtype")
    parser.add_argument("--domain", help="experiment domain")
    parser.add_argument("--started", help="experiment start date")
    parser.add_argument("--duration", help="experiment duration")
    parser.add_argument("--medium", help="production-log medium")
    parser.add_argument("--json", action="store_true", help="emit the shared JSON envelope")
    args = parser.parse_args(argv)

    core = [
        "remember",
        "--content",
        args.content,
        "--note-type",
        args.note_type,
        "--title",
        args.title,
    ]
    _field(core, "project", args.project)
    _field(core, "projects", args.projects)
    _field(core, "sources", args.sources)
    _field(core, "tags", args.tags)
    _field(core, "status", args.status)
    _field(core, "severity", args.severity)
    _field(core, "pattern_type", args.pattern_type)
    _field(core, "domain", args.domain)
    _field(core, "started", args.started)
    _field(core, "duration", args.duration)
    _field(core, "medium", args.medium)
    return _core_op_main(_with_json(core, args.json))


def _simple_capture_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter capture",
        description="Capture raw source or proof-bearing text. Thin alias over add/preserve.",
    )
    parser.add_argument("content", help="raw text to capture")
    parser.add_argument(
        "--as",
        dest="capture_kind",
        choices=("source", "evidence"),
        default="source",
    )
    parser.add_argument("--title", help="source title (required for --as source)")
    # No default. Defaulting to the fallback here taught every CLI capture to
    # file clearly classifiable material as unclassified; absent means
    # unclassified, which the product resolves, rather than a claim.
    parser.add_argument(
        "--source-type", help="what the artifact IS; open vocabulary, use the label you mean"
    )
    parser.add_argument(
        "--source-kind", help="preferred name for the same axis as --source-type"
    )
    parser.add_argument(
        "--domain", help="what the artifact is ABOUT, independent of its kind"
    )
    parser.add_argument(
        "--project",
        dest="projects",
        action="append",
        default=None,
        help="project key this source serves (repeatable)",
    )
    parser.add_argument("--url", help="source URL")
    parser.add_argument(
        "--tag",
        dest="tags",
        action="append",
        default=None,
        help="tag (repeatable)",
    )
    parser.add_argument("--why-captured", help="why this source is worth keeping")
    parser.add_argument("--scope", help="evidence scope for --as evidence")
    parser.add_argument("--category", help="evidence category for --as evidence")
    parser.add_argument("--filename", help="evidence filename for --as evidence")
    parser.add_argument("--description", help="evidence sidecar description")
    parser.add_argument("--json", action="store_true", help="emit the shared JSON envelope")
    args = parser.parse_args(argv)

    if args.capture_kind == "source":
        if not args.title:
            parser.error("--title is required when --as source")
        core = [
            "capture_source",
            "--content",
            args.content,
            "--title",
            args.title,
        ]
        if args.source_type:
            core.extend(["--source-type", args.source_type])
        if args.source_kind:
            core.extend(["--source-kind", args.source_kind])
        if args.domain:
            core.extend(["--domain", args.domain])
        _append_repeated(core, "--projects", args.projects)
        if args.url:
            core.extend(["--url", args.url])
        _append_repeated(core, "--tags", args.tags)
        if args.why_captured:
            core.extend(["--why-captured", args.why_captured])
    else:
        missing = [name for name in ("scope", "category", "filename") if not getattr(args, name)]
        if missing:
            parser.error("--as evidence requires " + ", ".join(f"--{name}" for name in missing))
        core = [
            "preserve_evidence",
            "--scope",
            args.scope,
            "--category",
            args.category,
            "--filename",
            args.filename,
            "--content",
            args.content,
        ]
        if args.description:
            core.extend(["--description", args.description])
    return _core_op_main(_with_json(core, args.json))


def _compose_review_why(reason: str | None, why: str | None) -> str | None:
    """Compose `--reason` onto `--why` as the leading colon token the store parses.

    The reason code travels inside the existing free-text `why` rather than as a
    parameter of its own, so the pinned tool input schema does not move and a
    client that only ever sends `why` keeps working unchanged.
    """
    text = (why or "").strip()
    if not reason:
        return text or None
    return f"{reason}: {text}" if text else f"{reason}:"


def _simple_review_main(argv: list[str]) -> int:
    triage_actions = {"dismiss", "snooze", "reopen", "competing"}
    disposition_actions = {"quiet", "off", "normal"}
    if argv and argv[0] in triage_actions | disposition_actions:
        from . import context_refs
        from .review_state import DEFAULT_REASON, REASON_CODES, family_ref

        action = argv[0]
        family = action in disposition_actions
        parser = argparse.ArgumentParser(
            prog=f"evermatter review {action}",
            description=(
                f"Set one signal family's disposition to `{action}`."
                if family
                else f"{action.title()} one Epistemic Inbox item."
            ),
        )
        parser.add_argument(
            "ref",
            help=(
                f"signal family name, or its {context_refs.SCHEME}://review/family/<name> reference"
                if family
                else f"stable {context_refs.SCHEME}://review/<id> reference"
            ),
        )
        if action == "snooze":
            parser.add_argument("--until", required=True, help="snooze through YYYY-MM-DD")
        # `quiet` and `off` refuse `unspecified` in the store, so the CLI must
        # refuse it at the parser. Accepting a value and then failing on it a
        # layer down turns a spelling mistake into a runtime error with a
        # different message, and hides the real vocabulary from `--help`.
        reason_choices = (
            tuple(code for code in REASON_CODES if code != DEFAULT_REASON)
            if action in {"quiet", "off"}
            else REASON_CODES
        )
        parser.add_argument(
            "--reason",
            choices=reason_choices,
            required=action in {"quiet", "off"},
            help=(
                "closed reason code (required)"
                if action in {"quiet", "off"}
                else "closed reason code"
            ),
        )
        parser.add_argument("--why", help="optional review rationale")
        parser.add_argument("--json", action="store_true", help="emit the shared JSON envelope")
        args = parser.parse_args(argv[1:])
        ref = family_ref(args.ref) if family and "://" not in args.ref else args.ref
        core = ["triage_memory", ref, "--action", action]
        if action == "snooze":
            core.extend(["--until", args.until])
        why = _compose_review_why(args.reason, args.why)
        if why:
            core.extend(["--why", why])
        return _core_op_main(_with_json(core, args.json))

    parser = argparse.ArgumentParser(
        prog="evermatter review",
        description="Review the Epistemic Inbox or run the full vault audit.",
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        help="run the full audit report instead of attention queue",
    )
    parser.add_argument(
        "--category",
        dest="categories",
        action="append",
        default=None,
        help="review/audit category (repeatable)",
    )
    parser.add_argument("--limit", type=int, default=25, help="attention item cap")
    parser.add_argument(
        "--state",
        choices=("open", "all", "snoozed", "dismissed", "competing"),
        default="open",
        help="review state view",
    )
    parser.add_argument("--json", action="store_true", help="emit the shared JSON envelope")
    args = parser.parse_args(argv)

    core = (
        ["review_memory", "--mode", "audit"]
        if args.audit
        else [
            "review_memory",
            "--mode",
            "attention",
            "--limit",
            str(args.limit),
            "--state",
            args.state,
        ]
    )
    _append_repeated(core, "--categories", args.categories)
    return _core_op_main(_with_json(core, args.json))


def _simple_connect_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter connect",
        description="Suggest links or typed graph relations. Proposal-only by default.",
    )
    parser.add_argument("--path", help="existing page path")
    parser.add_argument("--draft-title", help="draft title")
    parser.add_argument("--draft-body", help="draft body")
    parser.add_argument(
        "--relations",
        action="store_true",
        help="suggest typed graph relations instead of wikilinks",
    )
    parser.add_argument(
        "--model-suggestions",
        action="store_true",
        help="opt into model-backed relation suggestions",
    )
    parser.add_argument("--limit", type=int, default=8, help="candidate cap")
    parser.add_argument("--json", action="store_true", help="emit the shared JSON envelope")
    args = parser.parse_args(argv)

    operation = "suggest-relations" if args.relations else "suggest-links"
    core = ["connect_memory", "--operation", operation]
    if args.path:
        core.extend(["--path", args.path])
    if args.draft_title:
        core.extend(["--draft-title", args.draft_title])
    if args.draft_body:
        core.extend(["--draft-body", args.draft_body])
    core.extend(["--limit", str(args.limit)])
    if args.relations and args.model_suggestions:
        core.append("--include-model-suggestions")
    return _core_op_main(_with_json(core, args.json))


def _simple_adopt_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter adopt",
        description="Adopt an existing vault safely. Thin alias over adopt_vault.",
    )
    parser.add_argument("path", nargs="?", help="vault subtree to scan")
    parser.add_argument(
        "--mode",
        choices=("scan-only", "save-manifest", "copy-as-sources", "compile-selected"),
        default="scan-only",
        help="adoption mode (default: scan-only)",
    )
    parser.add_argument("--max-depth", type=int, help="folder tree depth cap")
    parser.add_argument(
        "--include-hidden",
        action="store_true",
        help="include hidden files/directories",
    )
    parser.add_argument("--samples", type=int, help="filename sample count per folder")
    parser.add_argument("--pack-limit", type=int, help="maximum suggested knowledge packs")
    parser.add_argument("--manifest-path", help="optional adoption manifest destination")
    parser.add_argument(
        "--selected-path",
        dest="selected_paths",
        action="append",
        default=None,
        help="legacy file to copy/compile (repeatable)",
    )
    parser.add_argument("--json", action="store_true", help="emit the shared JSON envelope")
    args = parser.parse_args(argv)

    core = ["adopt_vault", "--mode", args.mode]
    if args.path:
        core.append(args.path)
    if args.max_depth is not None:
        core.extend(["--max-depth", str(args.max_depth)])
    if args.include_hidden:
        core.append("--include-hidden")
    if args.samples is not None:
        core.extend(["--samples", str(args.samples)])
    if args.pack_limit is not None:
        core.extend(["--pack-limit", str(args.pack_limit)])
    if args.manifest_path:
        core.extend(["--manifest-path", args.manifest_path])
    _append_repeated(core, "--selected-paths", args.selected_paths)
    return _core_op_main(_with_json(core, args.json))


def _offline_vault_root(vault: str | None) -> Path:
    from .vault import resolve_vault

    return Path(vault).expanduser().resolve() if vault is not None else resolve_vault()


def _run_offline_state_migration(
    *,
    vault: str | None,
    adopt: str | None,
    arm_connector_boundary: bool = False,
):
    """Run the sole state-mutating entrypoint under explicit offline authority."""

    from . import state_migration

    vault_root = _offline_vault_root(vault)
    authority = state_migration.assert_offline_migration_authority(
        source="evermatter maintain --migrate-state --offline",
    )
    if arm_connector_boundary:
        return state_migration.arm_connector_boundary_offline(vault_root, authority=authority)
    return state_migration.migrate_vault_state_offline(
        vault_root,
        authority=authority,
        adopt=adopt,
    )


def _simple_maintain_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter maintain",
        description="Check vault health; write-capable fixes require explicit flags.",
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="run audit_fix instead of read-only audit",
    )
    parser.add_argument(
        "--reconcile",
        action="store_true",
        help="run reconcile instead of read-only audit",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="with --fix/--reconcile, report without writing",
    )
    parser.add_argument(
        "--rebuild-embeddings",
        action="store_true",
        help="with --fix, rebuild text embeddings",
    )
    parser.add_argument(
        "--rebuild-graph",
        action="store_true",
        help="with --reconcile, quarantine unavailable graph lineage and rebuild it",
    )
    parser.add_argument(
        "--category",
        dest="categories",
        action="append",
        default=None,
        help="audit category (repeatable)",
    )
    parser.add_argument(
        "--vault",
        help="vault whose machine-local state is being migrated offline",
    )
    parser.add_argument(
        "--migrate-state",
        action="store_true",
        help="run the explicit machine-local state migration",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="assert that every legacy writer has been stopped and proven gone",
    )
    parser.add_argument(
        "--arm-connector-boundary",
        action="store_true",
        help="validate capture namespaces and durably enroll the configured connector ceiling",
    )
    parser.add_argument(
        "--adopt-state",
        dest="adopt_state",
        choices=("vault", "external", "governance-store=vault"),
        default=None,
        help=(
            "resolve a dual machine-local-state conflict by keeping one copy: "
            "'external' removes the in-vault leftovers, 'vault' discards the "
            "external state root before this explicit offline migration; "
            "'governance-store=vault' re-externalizes only a completed v3 "
            "rollback governance store"
        ),
    )
    parser.add_argument(
        "--migrate-collections",
        action="store_true",
        help=(
            "with --migrate-state --offline: also finish the collections migration that a managed "
            "standby pre-imported, as a managed upgrade's migrator; needs the operator credential "
            "and --deadline-monotonic, and fails the upgrade only when the store it left is unsafe to serve"
        ),
    )
    parser.add_argument(
        "--migrate-store-default",
        action="store_true",
        help="with --migrate-state --offline: run the backup-first default vault-store migration",
    )
    parser.add_argument(
        "--cleanup-held-upload-cancellations", action="store_true",
        help="with --migrate-state --offline: finish temporary cancellation markers before downgrading",
    )
    parser.add_argument(
        "--deadline-monotonic",
        type=float,
        help=(
            "with --migrate-collections: the system monotonic clock reading by which a collections "
            "migration not yet sealed is abandoned"
        ),
    )
    parser.add_argument("--json", action="store_true", help="emit the shared JSON envelope")
    args = parser.parse_args(argv)

    if args.fix and args.reconcile:
        parser.error("choose only one of --fix or --reconcile")
    if args.rebuild_graph and not args.reconcile:
        parser.error("--rebuild-graph requires --reconcile")
    if args.offline and not args.migrate_state:
        parser.error("--offline requires --migrate-state")
    if args.vault and not args.migrate_state:
        parser.error("--vault requires --migrate-state --offline")
    if args.adopt_state and not args.migrate_state:
        parser.error("--adopt-state requires --migrate-state --offline")
    if args.arm_connector_boundary and (not args.migrate_state or args.adopt_state):
        parser.error("--arm-connector-boundary requires --migrate-state --offline without --adopt-state")
    if args.migrate_collections and (
        not args.migrate_state or args.adopt_state or args.arm_connector_boundary
        or args.cleanup_held_upload_cancellations or args.migrate_store_default
    ):
        parser.error("--migrate-collections requires --migrate-state --offline without other state steps")
    if args.migrate_store_default and (
        not args.migrate_state or args.adopt_state or args.arm_connector_boundary
        or args.cleanup_held_upload_cancellations
    ):
        parser.error("--migrate-store-default requires --migrate-state --offline without other state steps")
    if args.cleanup_held_upload_cancellations and (
        not args.migrate_state or args.adopt_state or args.arm_connector_boundary or args.migrate_collections
    ):
        parser.error("--cleanup-held-upload-cancellations requires --migrate-state --offline without other state steps")
    if (
        (args.deadline_monotonic is not None and not (args.migrate_collections or args.cleanup_held_upload_cancellations))
        or (args.migrate_collections and args.deadline_monotonic is None)
        or (args.deadline_monotonic is not None
            and not (math.isfinite(args.deadline_monotonic) and args.deadline_monotonic > 0))
    ):
        parser.error("collections migration requires a positive --deadline-monotonic; only it and held-upload cleanup take one")
    if args.migrate_state:
        if not args.offline:
            parser.error("--migrate-state requires --offline")
        if args.fix or args.reconcile:
            parser.error("--migrate-state cannot be combined with --fix or --reconcile")
        if args.cleanup_held_upload_cancellations:
            from . import artifact_lifecycle, state_migration

            try:
                authority = state_migration.assert_offline_migration_authority(
                    source="evermatter maintain --cleanup-held-upload-cancellations --offline",
                )
                # The launcher passes its own deadline; an operator's run gets a bounded default budget.
                deadline = args.deadline_monotonic if args.deadline_monotonic is not None else time.monotonic() + 600
                completed = artifact_lifecycle.cleanup_cancellations(
                    _offline_vault_root(args.vault), authority=authority, deadline=deadline,
                )
            except (OSError, RuntimeError, ValueError, TimeoutError) as error:
                if args.json:
                    print(json.dumps({"success": False, "error": {"message": str(error)}}))
                else:
                    print(f"Error: {error}", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps({"success": True, "data": {"completed": completed}}))
            else:
                print(f"Completed {completed} held-upload cancellations")
            return 0
        try:
            resolution = _run_offline_state_migration(
                vault=args.vault,
                adopt=args.adopt_state,
                arm_connector_boundary=args.arm_connector_boundary,
            )
        except (OSError, RuntimeError, ValueError) as error:
            refusal = {}
            if args.migrate_store_default:
                from .vault_store import default_migration

                refusal = {"message": default_migration.journal_refusal(error), "journal_safe": True}
            if args.json:
                print(json.dumps({"success": False, "error": {"message": str(error), **refusal}}))
            else:
                print(f"Error: {error}", file=sys.stderr)
            return 1
        store_default = None
        if args.migrate_store_default:
            from .governance.principal import library_scope
            from .vault_store import default_migration

            try:
                with library_scope():
                    store_default = default_migration.migrate_by_default(
                        _offline_vault_root(args.vault), why="managed upgrade to store mode"
                    )
            except Exception as error:  # noqa: BLE001 - the handoff needs the refusal's stable text
                # The service's journal gets no page name; the owner's own terminal gets the whole refusal and its remedy.
                if args.json:
                    reason = default_migration.journal_refusal(error)
                    print(json.dumps({"success": False, "error": {"message": reason, "journal_safe": True}}))
                else:
                    remedy = getattr(error, "remediation", None)
                    print("Error:", *filter(None, (str(error) or type(error).__name__, remedy)), file=sys.stderr)
                return 1
        collections, unsafe = None, False
        if args.migrate_collections:
            from .collection_store import migration
            from .governance.principal import library_scope

            try:
                with library_scope():
                    collections = migration.settle_handoff(
                        _offline_vault_root(args.vault), deadline=args.deadline_monotonic
                    )
            except Exception as error:  # noqa: BLE001 - settle_handoff raises only when it cannot read what it left
                failed = {"outcome": migration.UNSAFE}
                if args.json:
                    print(json.dumps({"success": False, "error": {"message": str(error)},
                                      "data": {"collections": failed}}))
                else:
                    print(f"Error: {error}", file=sys.stderr)
                return 1
            unsafe = collections["outcome"] == migration.UNSAFE
        if args.json:
            data = {
                "state_root": str(resolution.state_dir),
                "migrated": resolution.migrated,
                "dual_state": resolution.dual_state,
                "adopted": args.adopt_state,
            }
            if collections is not None:
                data["collections"] = collections
            if store_default is not None:
                data["vault_store"] = store_default
            print(json.dumps({"success": True, "data": data}))
        else:
            print(f"Machine-local state is ready at {resolution.state_dir}")
            if collections is not None:
                print(f"Collections: {collections['outcome']}")
        # Only a store this host cannot serve fails the handoff. A published store that still
        # carries its intent is served, read-only behind a cut fence or in file mode before the
        # cut, until the next handoff or the owner's offline apply finishes it; it is pending.
        return 1 if unsafe else 0
    if args.fix:
        core = ["maintain_memory", "--mode", "fix"]
        if args.dry_run:
            core.append("--dry-run")
        if args.rebuild_embeddings:
            core.append("--rebuild-embeddings")
    elif args.reconcile:
        core = ["maintain_memory", "--mode", "reconcile"]
        if args.dry_run:
            core.append("--dry-run")
        if args.rebuild_graph:
            core.append("--rebuild-graph")
    else:
        core = ["maintain_memory", "--mode", "audit"]
        _append_repeated(core, "--categories", args.categories)
    return _core_op_main(_with_json(core, args.json))


# --------------------------------------------------------------------------- #
# Registry-driven core operations (reads + writes)
# --------------------------------------------------------------------------- #
# `note`/`replace` carry a wide, type-specific signature; rather than dozens of
# flags, their REQUIRED params stay flags and everything else is reachable via a
# repeatable `--field key=value`, so the CLI stays clean.
_FIELD_ESCAPE = frozenset({"remember", "replace_memory"})
_FIELD_ESCAPE_VISIBLE_PARAMS = frozenset({"slug", "response_detail", "title", "content", "by"})
_LEGACY_EDIT_BOOL_FIELDS = frozenset({"replace_all", "overwrite", "allow_curated", "validate_only"})


def _expose_tier2() -> bool:
    return not os.environ.get("EVERMATTER_DISABLE_TIER2")


def _core_op_names(*, expose_tier2: bool | None = None) -> frozenset[str]:
    from . import commands as commands_module

    if expose_tier2 is None:
        expose_tier2 = _expose_tier2()
    return frozenset(
        spelling
        for command in commands_module.product_commands_for("cli", expose_tier2=expose_tier2)
        for name in command.callable_names
        for spelling in (name, name.replace("_", "-"))
    )


class _CLIParser(argparse.ArgumentParser):
    """argparse parser that emits `Error [USAGE]: …` and exits 2 on usage errors."""

    def error(self, message: str):  # noqa: ANN201 — argparse signature
        self.exit(2, f"Error [USAGE]: {message}\n")


def _flag(name: str) -> str:
    return "--" + name.replace("_", "-")


def _add_command_args(sp: argparse.ArgumentParser, cmd) -> None:
    field_escape = cmd.name in _FIELD_ESCAPE
    for p in cmd.params:
        if field_escape and not p.required and p.name not in _FIELD_ESCAPE_VISIBLE_PARAMS:
            continue  # reachable via --field
        if p.cli_positional:
            sp.add_argument(
                p.name,
                nargs=None if p.required else "?",
                default=None,
                metavar="{" + ",".join(p.choices) + "}" if p.choices else None,
                help=p.help or None,
            )
        elif p.type == "bool":
            sp.add_argument(
                _flag(p.name),
                dest=p.name,
                action=argparse.BooleanOptionalAction,
                default=None,
                help=p.help or None,
            )
        elif p.type == "list[str]":
            sp.add_argument(
                _flag(p.name),
                dest=p.name,
                action="append",
                default=None,
                metavar="VALUE",
                help=(p.help or "") + " (repeatable)",
            )
        else:
            sp.add_argument(
                _flag(p.name),
                dest=p.name,
                default=None,
                required=(
                    p.required
                    and not p.cli_positional
                    and not (cmd.name == "edit_memory" and p.name == "operation")
                ),
                metavar="{" + ",".join(p.choices) + "}" if p.choices else None,
                help=p.help or None,
            )
    if field_escape:
        sp.add_argument(
            "--field",
            action="append",
            default=None,
            metavar="KEY=VALUE",
            help="set any other parameter (repeatable), e.g. --field severity=critical",
        )
    if cmd.name == "edit_memory":
        from .edit_operations import LEGACY_EDIT_FIELDS

        primary_names = {p.name for p in cmd.params}
        for name in sorted(LEGACY_EDIT_FIELDS):
            if name in primary_names:
                # Already registered above as a real top-level param (e.g.
                # `validate_only`, promoted out of the legacy-only set) —
                # re-adding it here would collide on the same option string.
                continue
            if name in _LEGACY_EDIT_BOOL_FIELDS:
                sp.add_argument(
                    _flag(name),
                    dest=name,
                    action=argparse.BooleanOptionalAction,
                    default=None,
                    help=argparse.SUPPRESS,
                )
            elif name == "tags":
                sp.add_argument(
                    _flag(name),
                    dest=name,
                    action="append",
                    default=None,
                    help=argparse.SUPPRESS,
                )
            else:
                sp.add_argument(
                    _flag(name),
                    dest=name,
                    default=None,
                    help=argparse.SUPPRESS,
                )


def _collect_raw_args(cmd, args: argparse.Namespace, parser: argparse.ArgumentParser) -> dict:
    field_escape = cmd.name in _FIELD_ESCAPE
    raw: dict = {}
    for p in cmd.params:
        if field_escape and not p.required and p.name not in _FIELD_ESCAPE_VISIBLE_PARAMS:
            continue
        val = getattr(args, p.name, None)
        if val is not None:
            raw[p.name] = val
    if field_escape:
        for item in getattr(args, "field", None) or []:
            key, sep, value = item.partition("=")
            if not sep:
                # Route through argparse's error path → exit 2, consistent with
                # every other usage error (a bare `raise SystemExit(str)` is exit 1).
                parser.error(f"--field expects KEY=VALUE, got {item!r}")
            raw[key.strip()] = value
    if cmd.name == "edit_memory":
        from .edit_operations import LEGACY_EDIT_FIELDS

        for name in LEGACY_EDIT_FIELDS:
            value = getattr(args, name, None)
            if value is not None:
                raw[name] = value
    return raw


def _normalize_cli_edit(cmd, raw: dict, cli_ops) -> dict:  # noqa: ANN001
    from . import edit_operations

    primary_names = {parameter.name for parameter in cmd.params}
    primary_raw = {name: value for name, value in raw.items() if name in primary_names}
    legacy = {name: value for name, value in raw.items() if name not in primary_names}
    primary = cli_ops.coerce(
        cmd.params,
        primary_raw,
        guarded_fields=cmd.guarded_fields,
        tool=cmd.name,
        cli=True,
    )
    if isinstance(legacy.get("edits"), str):
        try:
            legacy["edits"] = json.loads(legacy["edits"])
        except json.JSONDecodeError as error:
            raise cli_ops.OpError("BAD_JSON", f"`edits` must be valid JSON: {error}") from None
    if isinstance(legacy.get("value"), str):
        try:
            legacy["value"] = json.loads(legacy["value"])
        except json.JSONDecodeError:
            pass
    normalized = edit_operations.normalize_edit_surface_arguments({**primary, **legacy})
    return cli_ops.coerce(
        cmd.params,
        normalized,
        guarded_fields=cmd.guarded_fields,
        tool=cmd.name,
        cli=True,
    )


#: The control characters, which a terminal obeys instead of showing them, except the tab and the end of a line.
_TERMINAL_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


#: Those of them that JSON may hold as they are. A terminal obeys them there too.
_JSON_CONTROL = re.compile(r"[\x7f-\x9f]")


class _PlainStream:
    """A text stream that writes a space for each control character."""

    def __init__(self, stream) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        return self._stream.write(self._shown(text))

    def _shown(self, text: str) -> str:
        return _TERMINAL_CONTROL.sub(" ", text)

    def writelines(self, lines: Iterable[str]) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str):
        return getattr(self._stream, name)


class _JsonStream(_PlainStream):
    """A text stream that writes a control character of JSON as its escape, so that a reader gets the same value."""

    def _shown(self, text: str) -> str:
        return _JSON_CONTROL.sub(lambda found: f"\\u{ord(found[0]):04x}", text)


def _json_output() -> contextlib.AbstractContextManager[object]:
    return contextlib.redirect_stdout(_JsonStream(sys.stdout))


@contextlib.contextmanager
def _plain_output(*, as_written: tuple[str, ...] = ()) -> Iterator[None]:
    """What a command prints here for a person to read is plain text, whatever a saved title or path holds.

    `as_written` names the streams that keep every character.
    """
    with contextlib.ExitStack() as streams:
        if "stdout" not in as_written:
            streams.enter_context(contextlib.redirect_stdout(_PlainStream(sys.stdout)))
        if "stderr" not in as_written:
            streams.enter_context(contextlib.redirect_stderr(_PlainStream(sys.stderr)))
        yield


@contextlib.contextmanager
def _plain_command(name: str, argv: list[str]) -> Iterator[None]:
    """`_plain_output` for a whole command, but `_json_output` for its JSON, and neither for the streams that
    `_AS_WRITTEN` names."""
    as_written = _AS_WRITTEN.get(name, ())
    as_json = name in _ONLY_JSON or "--json" in argv
    with _plain_output(as_written=(*as_written, "stdout") if as_json else as_written):
        with _json_output() if as_json and "stdout" not in as_written else contextlib.nullcontext():
            yield


def _print_adopt_human(result: dict) -> None:
    summary = result.get("summary") or {}
    totals = summary.get("totals") or {}
    governance = result.get("governance") or {}

    print("Adoption report")
    print(f"  Mode: {result.get('mode', 'scan-only')}")
    print(
        "  Scan: "
        f"{totals.get('files', 0)} files, "
        f"{totals.get('markdown', 0)} markdown, "
        f"{totals.get('dirs', 0)} folders"
    )
    if governance.get("kb_present"):
        print(f"  Governed layer: {governance.get('governed_path') or managed_root_label()}")
    else:
        print("  Governed layer: not initialized yet")
    print("  Originals: untouched; non-KB files stay read-only input.")

    packs = result.get("pack_suggestions") or []
    print("\nLikely packs")
    if packs:
        for pack in packs[:6]:
            name = pack.get("name") or pack.get("id") or "unknown"
            score = int(pack.get("score") or 0)
            signals = ", ".join(pack.get("matched_signals") or [])
            suffix = f" - {signals}" if signals else " - default starting pack"
            print(f"  - {name} ({score} signal{'s' if score != 1 else ''}){suffix}")
    else:
        print("  - None suggested by the structural scan")

    actions = result.get("next_actions") or []
    print("\nSafe next actions")
    for action in actions:
        print(f"  - {action.get('action')} [{action.get('status')}]: {action.get('description')}")

    if manifest := result.get("manifest"):
        print(f"\nSaved manifest: {manifest.get('path')}")
    if copy := result.get("copy"):
        copied = copy.get("copied_sources") or []
        skipped = copy.get("skipped") or []
        print(f"\nCopied sources: {len(copied)} copied, {len(skipped)} skipped")
        for item in copied[:10]:
            print(f"  - {item.get('original_path')} -> {item.get('source_path')}")

    if plan := result.get("compile_plan"):
        sources = plan.get("sources") or []
        skipped = plan.get("skipped") or []
        status = plan.get("status", "unknown")
        print(f"\nCompile plan: {status} ({len(sources)} source(s), {len(skipped)} skipped)")
        proposal = plan.get("proposal") or {}
        if proposal.get("suggested_title"):
            print(f"  Suggested title: {proposal.get('suggested_title')}")
        if proposal.get("suggested_note_type"):
            print(f"  Suggested type: {proposal.get('suggested_note_type')}")
        if plan.get("proposal_ref"):
            print(f"  Ref: {plan.get('proposal_ref')}")


@_plain_output()
def _print_human(result, *, op: str | None = None) -> None:
    from .cli_ops import one_line

    specialized_op = op in {"adopt", "adopt_vault", "review_memory", "triage_memory"}
    if specialized_op and isinstance(result, dict):
        # A committed write answers with an outcome sentence; its leaf is under `diagnostics`.
        diagnostics = result.get("diagnostics")
        operational = diagnostics.get("operational") if isinstance(diagnostics, dict) else None
        if (
            isinstance(operational, dict)
            and operational.get("ok") is True
            and operational.get("status") == "committed"
            and operational.get("mutated") is True
        ):
            from .mutation_terminal import reply_leaf

            result = dict(reply_leaf(diagnostics))
        elif "user_summary" in result:
            print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
            return
    if op in {"adopt", "adopt_vault"} and isinstance(result, dict):
        _print_adopt_human(one_line(result))
        return
    if op == "review_memory" and isinstance(result, dict) and "items" in result:
        _print_review_human(one_line(result))
        return
    if op == "triage_memory" and isinstance(result, dict):
        _print_triage_human(one_line(result))
        return
    if isinstance(result, dict) and isinstance(result.get("hits"), list) and "user_summary" in result:
        # A search reply: the human view lists the hits and then prints the notice;
        # `--json` keeps the whole reply, summary line included.
        rest = {key: value for key, value in result.items() if key not in {"user_summary", "notice"}}
        _print_human(rest["hits"] if set(rest) == {"hits"} else rest, op=op)
        if isinstance(result.get("notice"), str):
            print(f"note: {one_line(result['notice'])}")
        return
    if (
        isinstance(result, dict)
        and isinstance(result.get("hits"), list)
        and isinstance(result.get("referents"), dict)
        and not (
            set(result)
            - {"hits", "referents", "timings", "pack", "warming", "degraded"}
        )
    ):
        _print_human(result["hits"], op=op)
        referents = one_line(result["referents"])
        resolved = ", ".join(
            str(item.get("title") or item.get("path") or "")
            for item in referents.get("resolved") or []
            if isinstance(item, dict)
        )
        unresolved = referents.get("unresolved_count")
        if not isinstance(unresolved, int):
            unresolved = 0
        print(
            f"referents: {referents.get('status', 'unresolved')}; "
            f"resolved: {resolved or '(none)'}; unresolved: {unresolved}"
        )
        return
    if isinstance(result, list):
        if not result:
            print("(no results)")
            return
        for item in result:
            if isinstance(item, dict) and "path" in item:
                print(one_line(f"{item['path']}  {item.get('title') or ''}").rstrip())
            else:
                print(json.dumps(item, ensure_ascii=False, default=str))
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))


def _print_review_human(result: dict) -> None:
    items = result.get("items") or []
    states = result.get("state_summary") or {}
    total = result.get("total", len(items))
    all_total = result.get("all_total", total)
    shown = result.get("shown", len(items))
    print("Epistemic Inbox")
    if total is None:
        print(f"  {shown} shown, total unknown")
    else:
        print(f"  {shown} shown, {total} in view, {all_total} total")
    hidden = []
    for name in ("snoozed", "dismissed", "competing"):
        if states.get(name):
            hidden.append(f"{states[name]} {name}")
    if hidden:
        print(f"  Hidden: {', '.join(hidden)}")
    if not items and total is not None:
        print("\nNothing needs attention in this view.")
        return

    for index, item in enumerate(items, start=1):
        categories = ", ".join(
            str(category).replace("_", " ") for category in item.get("categories") or []
        )
        severity = str(item.get("severity") or "info").upper()
        print(f"\n{index}. [{severity}] {categories}")
        print(f"   {item.get('path')}")
        reasons = item.get("reasons") or []
        if reasons:
            print(f"   {reasons[0].get('detail', '')}")
            if len(reasons) > 1:
                print(f"   + {len(reasons) - 1} additional reason(s)")
        print(f"   {item.get('ref')}")
    if result.get("note"):
        print(f"\n{result['note']}")


def _print_triage_human(result: dict) -> None:
    if result.get("family"):
        print(f"Signal family {result['family']} set to {result.get('disposition')}")
        if result.get("reason"):
            print(f"  reason: {result['reason']}")
        if result.get("why"):
            print(f"  {result['why']}")
        if result.get("ref"):
            print(f"  {result['ref']}")
        return
    print(f"Review item {result.get('state', 'updated')}")
    if result.get("path"):
        print(f"  {result['path']}")
    if result.get("ref"):
        print(f"  {result['ref']}")


def _core_op_main(argv: list[str], *, local_transfer_transport=None) -> int:
    from . import cli_ops, product_invoke
    from . import commands as commands_module

    if "EVERMATTER_AUTHORIZATION_SESSION_CREDENTIAL" in os.environ or any(
        item == "--authorization-session-credential"
        or item.startswith("--authorization-session-credential=")
        for item in argv
    ):
        error = {
            "code": "AUTHORIZATION_SESSION_UNAVAILABLE",
            "message": "authorization session is unavailable",
            "remediation": None,
        }
        if "--json" in argv:
            print(json.dumps(cli_ops.envelope(False, error=error)))
        else:
            print(
                "Error [AUTHORIZATION_SESSION_UNAVAILABLE]: "
                "authorization session is unavailable",
                file=sys.stderr,
            )
        return 1

    from .governance import credential_carrier

    fd_values: list[str] = []
    for index, item in enumerate(argv):
        if item == "--authorization-session-fd":
            if index + 1 >= len(argv):
                fd_values.append("")
            else:
                fd_values.append(argv[index + 1])
        elif item.startswith("--authorization-session-fd="):
            fd_values.append(item.partition("=")[2])
    if not fd_values:
        authorization_carrier = credential_carrier.CredentialCarrier.absent()
    elif len(fd_values) != 1:
        authorization_carrier = credential_carrier.CredentialCarrier.invalid()
    else:
        authorization_carrier = credential_carrier.read_cli_authorization_fd(
            fd_values[0]
        )
    if authorization_carrier.is_invalid:
        error = {
            "code": "AUTHORIZATION_SESSION_UNAVAILABLE",
            "message": "authorization session is unavailable",
            "remediation": None,
        }
        if "--json" in argv:
            print(json.dumps(cli_ops.envelope(False, error=error)))
        else:
            print(
                "Error [AUTHORIZATION_SESSION_UNAVAILABLE]: "
                "authorization session is unavailable",
                file=sys.stderr,
            )
        return 1

    expose_tier2 = _expose_tier2()
    registered_commands = commands_module.product_commands_for("cli", expose_tier2=expose_tier2)
    from .command_surface import resolve_command

    cmds = {command.public_name: command for command in registered_commands}
    if argv:
        # CLI command tokens support both underscore and hyphen spellings.
        resolved = resolve_command(argv[0].replace("-", "_"), registered_commands)
        if resolved is not None:
            argv = [resolved.public_name, *argv[1:]]

    local_cancellation = False
    if argv and argv[0] in cmds and cmds[argv[0]].name == "transfer_artifact":
        # The closed transfer selector chooses transport before any fresh CLI owner is constructed.
        selector = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
        selector.add_argument("--operation", default="upload")
        selected, _ = selector.parse_known_args(argv[1:])
        local_cancellation = selected.operation == "cancel"
    preverified_root = None
    preverified_admission = None
    if not authorization_carrier.is_absent and argv and argv[0] in cmds and not local_cancellation:
        try:
            preverified_root, preverified_admission = (
                product_invoke.verify_local_authorization_transport(
                    cmds[argv[0]],
                    raw_for_vault={},
                    surface="cli",
                    authorization_carrier=authorization_carrier,
                )
            )
        except (ValueError, TypeError, RuntimeError) as error:
            err = cli_ops.error_dict(error)
            if "--json" in argv:
                print(json.dumps(cli_ops.envelope(False, error=err), default=str))
            else:
                with _plain_output():
                    print(f"Error [{err['code']}]: {err['message']}", file=sys.stderr)
            return 1

    parser = _CLIParser(prog="kb", description="Query and write the local vault.")
    sub = parser.add_subparsers(dest="op", required=True, parser_class=_CLIParser)
    for name in sorted(cmds):
        cmd = cmds[name]
        summary = (cmd.description or name).strip().splitlines()[0]
        detail = (
            f"{summary}\n\n{semantic_authoring.CLI_REST_POINTER}"
            if cmd.name in semantic_authoring.AUTHORING_TOOLS
            else summary
        )
        sp = sub.add_parser(name, help=summary, description=detail)
        sp.add_argument(
            "--json",
            action="store_true",
            help="emit the shared {success, data|error} JSON envelope",
        )
        sp.add_argument(
            "--authorization-session-fd",
            dest="authorization_session_fd",
            default=None,
            metavar="FD|-",
            help=(
                "read one authorization-session bearer from an already-open "
                "protected descriptor or stdin (-)"
            ),
        )
        _add_command_args(sp, cmd)
        if cmd.name == "transfer_artifact":
            sp.add_argument("--token-file", default="", help="holding local client's token file (default EVERMATTER_LOCAL_TOKEN_FILE)")
            sp.add_argument("--port", default="", help="local listener port (default EVERMATTER_LOCAL_PORT)")

    args = parser.parse_args(argv)
    cmd = cmds[args.op]
    as_json = getattr(args, "json", False)
    if cmd.name == "transfer_artifact" and not local_cancellation:
        if getattr(args, "operation", None) == "cancel":
            # The transport selector reads only the full spelling; an abbreviation must not run in-process.
            parser.error("spell --operation cancel in full")
        if args.token_file or args.port:
            parser.error("--token-file and --port apply only to --operation cancel")

    root = principal = None
    try:
        raw = _collect_raw_args(cmd, args, parser)
        if local_cancellation:
            from .local_transfer_client import cancel_uploads

            kwargs = cli_ops.coerce(cmd.params, raw, guarded_fields=cmd.guarded_fields, tool=cmd.name, cli=True)
            result = cancel_uploads(
                kwargs, authorization_carrier=authorization_carrier,
                token_file=args.token_file, port=args.port, transport=local_transfer_transport,
            )
            if as_json:
                print(json.dumps(cli_ops.envelope(True, data=result), ensure_ascii=False, default=str))
            else:
                _print_human(result, op=cmd.name)
            return 1 if result.get("failed") else 0
        if preverified_admission is None:
            root, principal = product_invoke.prepare_local_authorization(
                cmd,
                raw,
                surface="cli",
                authorization_session_fd=getattr(
                    args, "authorization_session_fd", None
                ),
                authorization_carrier=authorization_carrier,
            )
        else:
            root = product_invoke.resolve_vault_for(
                cmd.name,
                raw,
                preverified_root,
            )
            principal = product_invoke.enforce_local_authorization_route(
                cmd,
                raw,
                preverified_admission,
            )
        if cmd.name == "edit_memory":
            kwargs = _normalize_cli_edit(cmd, raw, cli_ops)
        else:
            kwargs = cli_ops.coerce(
                cmd.params, raw, guarded_fields=cmd.guarded_fields, tool=cmd.name, cli=True
            )
        # The invocation itself — coercion aside — is the shared CLI-family
        # seam (`product_invoke`), the same code path the terminal UI drives.
        result = product_invoke.invoke_prepared(
            cmd,
            kwargs,
            vault_root=root,
            principal=principal,
            expose_tier2=expose_tier2,
            idempotency_key=os.environ.get("EVERMATTER_IDEMPOTENCY_KEY") or None,
        )
    except (cli_ops.OpError, ValueError, TypeError, RuntimeError) as e:
        err = cli_ops.error_dict(e)
        if as_json:
            from . import reporting_detail

            reply = cli_ops.envelope(False, error=err)
            if root is not None and principal is not None:
                reply = reporting_detail.with_guidance(reply, reporting_detail.guidance(root, caller=principal))
            print(json.dumps(reply, default=str))
        else:
            with _plain_output():
                print(f"Error [{err['code']}]: {err['message']}", file=sys.stderr)
                # Where a refused save's input is kept, and its reference; without it a person cannot find the save.
                if fate := cli_ops.person_fate(err):
                    print(fate, file=sys.stderr)
                if err.get("remediation"):
                    print(err["remediation"], file=sys.stderr)
        return 1
    finally:
        from . import writer_lease

        writer_lease.hand_back_after_command()

    if as_json:
        from . import reporting_detail

        reply = cli_ops.envelope(True, data=result)
        if reporting_detail.is_outcome(result):
            reply = reporting_detail.with_guidance(reply, reporting_detail.guidance(root, caller=principal))
        print(json.dumps(reply, ensure_ascii=False, default=str))
    else:
        _print_human(result, op=cmd.name)
    return 1 if isinstance(result, dict) and result.get("strict_failed") else 0


def _setup_main(argv: list[str]) -> int:
    from .setup_wizard import setup_main

    return setup_main(argv)


def _personalize_main(argv: list[str]) -> int:
    from .personalize import personalize_main

    return personalize_main(argv)


def _demo_main(argv: list[str]) -> int:
    from .demo import main as demo_main

    return demo_main(argv)


def _project_main(argv: list[str]) -> int:
    """Bind the repository or the folder in the current directory to a registered project, or remove its binding."""
    parser = argparse.ArgumentParser(
        prog="evermatter project",
        description=(
            "List the repository you are in under a project of the project registry, so that a session in any clone "
            "of it is served that project's goals and preferences. Outside a git repository, or in one with no "
            "`origin` remote, it lists the folder instead, which holds on this machine alone. Run it in that "
            "directory. A store-mode vault is bound through the service: see the error it prints."
        ),
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--vault", help="Vault root (default: $EVERMATTER_VAULT_PATH). The command runs in the repository.")
    common.add_argument("--dry-run", action="store_true", help="Report the change and write nothing.")
    actions = parser.add_subparsers(dest="action", required=True)
    bind = actions.add_parser("bind", parents=[common], help="list this repository's origin remote, or this folder, on a project")
    bind.add_argument("project", help="a project key that the registry already holds")
    actions.add_parser("unbind", parents=[common], help="remove this repository's origin remote, or this folder, from every project")
    args = parser.parse_args(argv)

    from . import project_binding, repository_identity
    from .vault import PathGuardError
    from .vault_store import cli_fence

    vault_path = args.vault or os.environ.get("EVERMATTER_VAULT_PATH")
    if not vault_path:
        # The current directory is the repository, never the vault, so there is no default to fall back on.
        print("Error [VAULT_NOT_FOUND]: pass `--vault <path>` or set EVERMATTER_VAULT_PATH to your vault.", file=sys.stderr)
        return 1
    vault = Path(vault_path).expanduser().resolve()
    cli_fence.require(f"project {args.action}", vault)
    # A repository with a network `origin` binds by its remote, so every clone is served; anything else binds by folder.
    remote = repository_identity.origin_remote(os.getcwd())
    target = project_binding.parse_target(remote) if remote else project_binding.folder_target(os.getcwd())
    try:
        plan = (
            project_binding.plan_bind(vault, args.project, target)
            if args.action == "bind"
            else project_binding.plan_unbind(vault, target)
        )
        if not args.dry_run:
            project_binding.apply(vault, plan)
    except project_binding.ProjectBindingError as refused:
        print(f"Error [{refused.code}]: {refused.message}", file=sys.stderr)
        return 1
    except (OSError, PathGuardError) as error:
        print(f"Error [PROJECT_REGISTRY_WRITE]: the registry was not changed ({error}).", file=sys.stderr)
        return 1
    print(project_binding.outcome(args.action, plan, project=getattr(args, "project", None), applied=not args.dry_run)["outcome"])
    return 0


def _import_main(argv: list[str]) -> int:
    from .local_import import main as local_import_main

    return local_import_main(argv)


def _cloud_main(argv: list[str]) -> int:
    if argv[:1] == ["export"]:
        from .cloud_export_client import main as cloud_export_main

        return cloud_export_main(argv[1:])
    if argv[:1] == ["download"]:
        from .cloud_download_client import main as cloud_download_main

        return cloud_download_main(argv[1:])
    from .cloud_import_client import main as cloud_main

    return cloud_main(argv)


def _cell_import_main(argv: list[str]) -> int:
    from .cloud_import_job import main as import_main

    return import_main(argv)


def _cell_export_main(argv: list[str]) -> int:
    from .cloud_export import main as export_main

    return export_main(argv)


def _media_replicas_main(argv: list[str]) -> int:
    """The owner's commands for replica stores and personal eviction."""
    parser = argparse.ArgumentParser(
        prog="evermatter media-replicas",
        description="Declare a replica store, confirm that you exported its key, list the replicas by original, or list "
                    "the replicas that a check found damaged.",
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--vault", default=os.environ.get("EVERMATTER_VAULT_PATH"),
                        help="vault root (default: $EVERMATTER_VAULT_PATH)")
    actions = parser.add_subparsers(dest="action", required=True)
    declare = actions.add_parser("declare-store", parents=[common],
                                 help="write the identity marker into a filesystem store's root")
    declare.add_argument("store", help="the store's name in the vault's media store configuration")
    confirm = actions.add_parser("confirm-key-export", parents=[common],
                                 help="record that you exported the key outside this machine")
    confirm.add_argument("--key-version", help="the key version; default is the vault's current one")
    enable = actions.add_parser("enable-eviction", parents=[common], help="evict idle originals to a declared store")
    enable.add_argument("store", help="the name of a declared filesystem store")
    enable.add_argument("--free-bytes", required=True, type=int, help="vault bytes to keep free before eviction starts")
    enable.add_argument("--margin-bytes", type=int, help="extra vault bytes to free in each pass")
    enable.add_argument("--upload-floor-bytes", type=int, help="minimum free bytes to keep after an upload")
    enable.add_argument("--minimum-idle-seconds", type=int, default=600)
    enable.add_argument("--eviction-settle-seconds", type=int, default=600)
    enable.add_argument("--max-temporary-bytes", type=int)
    enable.add_argument("--max-hydrations", type=int)
    actions.add_parser("disable-eviction", parents=[common], help="stop evicting and restore originals as space allows")
    listing = actions.add_parser("list", parents=[common], help="list originals with replicas, by path")
    listing.add_argument("--after", help="the path that the previous page ended on")
    listing.add_argument("--limit", type=int, default=100)
    found = actions.add_parser("findings", parents=[common], help="list the replicas that a check found damaged")
    found.add_argument("--after-path", help="the path that the previous page ended on")
    found.add_argument("--after-store", default="", help="the store that the previous page ended on")
    found.add_argument("--limit", type=int, default=100)
    args = parser.parse_args(argv)
    if not args.vault:
        print("media-replicas: set --vault or EVERMATTER_VAULT_PATH", file=sys.stderr)
        return 2
    from . import held_fs, media_replicas, media_store, personal_eviction, state_migration
    from .vault_store import cli_fence

    vault = Path(args.vault).expanduser().resolve()
    state_migration.require_vault_state_ready(vault)
    cli_fence.require("media-replicas", vault)
    try:
        if args.action == "declare-store":
            print(f"declared store {args.store} at {media_store.declare_store(vault, args.store)}")
        elif args.action == "confirm-key-export":
            print(f"recorded the export of key version {media_replicas.confirm_key_export(vault, args.key_version)}")
        elif args.action == "enable-eviction":
            personal_eviction.enable(
                vault, args.store, free_bytes=args.free_bytes, margin_bytes=args.margin_bytes,
                upload_floor_bytes=args.upload_floor_bytes, minimum_idle_seconds=args.minimum_idle_seconds,
                eviction_settle_seconds=args.eviction_settle_seconds, max_temporary_bytes=args.max_temporary_bytes,
                max_hydrations=args.max_hydrations,
            )
            print(f"Eviction is enabled for {args.store}.")
            print("Eviction removes plaintext from the vault and its current mirrors. "
                  "Recover an evicted original from the store with its exported decryption key.")
        elif args.action == "disable-eviction":
            print(f"Eviction is disabled for {personal_eviction.disable(vault)}. Originals return as space allows.")
        elif args.action == "findings":
            cursor = None if args.after_path is None else (args.after_path, args.after_store)
            print(json.dumps(media_replicas.findings(vault, after=cursor, limit=args.limit), indent=2))
        else:
            print(json.dumps(media_replicas.page(vault, after=args.after, limit=args.limit), indent=2))
    except (held_fs.HeldFsError, media_store.MediaStoreError, ValueError) as error:
        print(f"Error [{getattr(error, 'code', 'INVALID')}]: {error}", file=sys.stderr)
        return 1
    return 0


def _cell_backup_main(argv: list[str]) -> int:
    from .cell_backup import backup_main

    return backup_main(argv)


def _cell_restore_main(argv: list[str]) -> int:
    from .cell_backup import restore_main

    return restore_main(argv)


def _cell_media_census_main(argv: list[str]) -> int:
    # It reads one file, so it loads no CLI, server framework or native runtime.
    from .cell_media_census import main as census_main

    return census_main(argv)


def _cell_media_storage_main(argv: list[str]) -> int:
    # It reads one file, so it loads no CLI, server framework or native runtime.
    from .cell_media_storage import main as storage_main

    return storage_main(argv)


def _cell_media_manifest_main(argv: list[str]) -> int:
    # It runs on a read-only clone: it reads the vault and the media ledger, nothing more.
    from .media_manifest import main as manifest_main

    return manifest_main(argv)


def _cell_media_collect_main(argv: list[str]) -> int:
    from .media_collect import main as collect_main

    return collect_main(argv)


def _cell_original_offer_main(argv: list[str]) -> int:
    from .cell_original_offer import main as offer_main

    return offer_main(argv)


#: One entry per subcommand that `_dispatch_main` routes before the registry path. `vault_store/cli_fence.py`
#: declares what each one touches, and its handler refuses a store-mode vault where it resolves the vault.
# nosemgrep: ep-word-set -- This CLI's own parser registers these subcommand names.
_COMMANDS: dict[str, Callable[[list[str]], int]] = {
    "setup": _setup_main,
    "init": _init_main,
    "reclaim-schema": _reclaim_schema_main,
    "install-skill": _install_skill_main,
    "package-skills": _package_skills_main,
    "personalize": _personalize_main,
    "install-hook": _install_hook_main,
    "demo": _demo_main,
    "studio": _studio_main,
    "tui": _tui_main,
    "doctor": _doctor_main,
    "install-info": _install_info_main,
    "auth": _auth_main,
    "attach": _attach_main,
    "save": _save_main,
    "status": _status_main,
    "warm": _warm_main,
    "mode": _mode_main,
    "move-state": _move_state_main,
    "dreamer": _dreamer_main,
    "save-core": _save_core_main,
    "prominence": _prominence_main,
    "backfill-media": _backfill_media_main,
    "index": _index_main,
    "enroll-speaker": _enroll_speaker_main,
    "list-speakers": _list_speakers_main,
    "remove-speaker": _remove_speaker_main,
    "trace": _trace_main,
    "logs": _logs_main,
    "lease": _lease_main,
    "intake": _intake_main,
    "governance-schema": _governance_schema_main,
    "relations": _relations_main,
    "collections": _collections_main,
    "store-mode": _store_mode_main,
    "import": _import_main,
    "project": _project_main,
    "backup": _backup_main,
    "cloud": _cloud_main,
    "cell-import": _cell_import_main,
    "cell-export": _cell_export_main,
    "cell-init": _cell_init_main,
    "cell-backup": _cell_backup_main,
    "cell-restore": _cell_restore_main,
    "media-replicas": _media_replicas_main,
    "cell-media-census": _cell_media_census_main,
    "cell-media-storage": _cell_media_storage_main,
    "cell-media-manifest": _cell_media_manifest_main,
    "cell-media-collect": _cell_media_collect_main,
    "cell-original-offer": _cell_original_offer_main,
    # A thin alias over the registry command, so there is exactly one leaf; the long form
    # `evermatter activate_context` keeps working.
    "activate": _activate_main,
    "faces": _faces_main,
    "voice-prints": _voice_prints_main,
    "pack": _pack_main,
}

# The table entries that never configured the one-shot CLI log file: the cloud client, the cell jobs and the
# `activate` alias. Every other entry gets `process="cli"` logging, and `serve` configures its own from `server.run()`.
# nosemgrep: ep-word-set -- This CLI's own parser registers these subcommand names.
_WITHOUT_CLI_LOG: frozenset[str] = frozenset(
    {
        "cloud",
        "cell-import",
        "cell-export",
        "cell-init",
        "cell-backup",
        "cell-restore",
        "cell-media-census",
        "cell-media-storage",
        "cell-media-manifest",
        "cell-media-collect",
        "cell-original-offer",
        "activate",
        # The process holds a browser login while it runs, so it writes no log file.
        "save",
        # The CLI log sits inside the state directory that this command renames.
        "move-state",
    }
)
#: The streams that a table entry writes to a program or moves the cursor on, so `_plain_output` leaves them alone:
#: the progress bars of a download, and a screen. A stream of bytes has no text to change.
# nosemgrep: ep-word-set -- This CLI's own parser registers these subcommand names.
_AS_WRITTEN: dict[str, tuple[str, ...]] = {
    "warm": ("stderr",),
    "tui": ("stdout", "stderr"),
}
#: The table entries whose stdout is JSON without a `--json`.
# nosemgrep: ep-word-set -- This CLI's own parser registers these subcommand names.
_ONLY_JSON: frozenset[str] = frozenset({"attach", "intake"})
# Subcommands `_dispatch_main` routes explicitly, before falling through to `_serve_main`: all of `_COMMANDS`
# but those. `_is_cli_only_invocation` reads it at call time.
_CLI_ONLY_SUBCOMMANDS: frozenset[str] = frozenset(_COMMANDS) - _WITHOUT_CLI_LOG


def _run_command(name: str, argv: list[str], *, unread_layout: Exception | None = None) -> int:
    """Run one table entry, and report a store-mode refusal as one line instead of a traceback.

    `unread_layout` is the failure of the vault binding that `_dispatch_main` attempted, which refuses an entry that
    declares that it reads pages.
    """
    from .vault_store import cli_fence

    with _plain_command(name, argv):
        try:
            if unread_layout is not None:
                cli_fence.refuse_unread_layout([name, *argv], unread_layout)
            return _COMMANDS[name](argv)
        except cli_fence.StoreFenceRefusal as refused:
            print(f"Error [{refused.code}]: {refused.reason}", file=sys.stderr)
            return 1


if __name__ == "__main__":
    sys.exit(main())
