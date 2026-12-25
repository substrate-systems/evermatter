"""Shared guard: never load or write a working-directory `.env` that lives
inside a vault.

Vault content is writable by remote principals through the file tools and
arrives through sync, so a `.env` found there must never become service or
operator configuration (owner binding, signing key, REST key, OAuth storage
URL, ...). Every place in the package that reads or writes a working-directory
`.env` -- the server's own startup, the CLI's `auth`/`doctor` loaders, the
early native-resource preload, the remote setup wizard's read-back and write,
and the local setup wizard's client-route lookup -- routes through
`dotenv_load_guard` (or its `working_directory_dotenv` convenience wrapper) so
the refusal logic lives in exactly one place.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from . import env_compat, folder_settings
from .env_compat import SETTING_PREFIXES
from .vault import _is_vault

log = logging.getLogger(__name__)

_VAULT_PATH_ENV = tuple(prefix + "VAULT_PATH" for prefix in SETTING_PREFIXES)


def dotenv_load_guard(path: Path, *, vault: Path | None = None) -> Path | None:
    """`path`, or None when reading/writing it would touch a vault.

    Both the directory holding `path` (a symlinked working directory, or a
    structural ancestor that is itself a vault) and the directory `path`
    resolves into (a symlinked `.env` may point into a vault) are checked.
    "Inside a vault" is the configured vault (process environment, or the
    vault `path` would itself configure, when it already exists and is
    readable), an explicitly selected vault (even before initialization), or
    any enclosing directory that is structurally a vault.

    A wrong refusal is not free: when the refused file held required settings
    (the vault path, OAuth or signing keys), the caller then fails on the
    missing setting. The log line here says so and names the remedy; the
    ancestor walk is kept because the file it guards can carry service
    secrets.
    """
    directory = path.parent.resolve()
    candidate = directory / path.name
    configured = [os.environ.get(name, "") for name in _VAULT_PATH_ENV]
    declared: list[tuple[str, bool]] = []
    if vault is not None:
        configured.append(str(vault))
    if candidate.is_file():
        try:
            from dotenv import dotenv_values

            compared = env_compat.compared_settings(candidate)
            declared = [(value.strip(), compared.get(name) == value) for name, value in dotenv_values(candidate).items()
                        if name in _VAULT_PATH_ENV and value and value.strip()]
        except (OSError, UnicodeDecodeError):
            pass
    roots: list[Path] = []
    for raw in configured:
        if raw.strip():
            try:
                roots.append(Path(raw.strip()).expanduser().resolve())
            except (OSError, RuntimeError):
                continue
    for raw, without_environment in declared:
        # Only the file names this path. One that holds a network address or an exported value is compared as text.
        try:
            path = Path(raw).expanduser()
            roots.append(Path(os.path.abspath(path)))
            if without_environment and not _is_network_path(str(path)):
                roots.append(path.resolve())
        except (OSError, RuntimeError):
            continue
    try:
        resolved_parent = candidate.resolve().parent
    except (OSError, RuntimeError):
        resolved_parent = directory

    def _inside(check: Path) -> bool:
        return any(check == root or root in check.parents for root in roots) or any(
            _is_vault(ancestor) for ancestor in (check, *check.parents)
        )

    if _inside(directory) or _inside(resolved_parent):
        log.warning(
            "event=dotenv_refused reason=inside_vault path=%s remedy=move the .env out "
            "of the vault, or put the settings in service.env",
            candidate,
        )
        return None
    return candidate


def _is_network_path(path: str) -> bool:
    r"""Whether Windows would look for `path` on another computer: `\\server\share` or `\??\UNC\server\share`.

    Either slash counts, and every other `\??\` path too: that form names an object that text cannot place.

    Compared as text on every system.
    """
    path = path.replace("\\", "/")
    return path.startswith(("//", "/??/"))


def working_directory_dotenv(*, takes: tuple[str, ...] | None = None) -> Path | None:
    """`<cwd>/.env`, or None when it would load from inside a vault or this process may not use the folder's settings.

    The convenience form every in-process loader uses: see `dotenv_load_guard` for the first check and
    `folder_settings` for the second. A process that would take the file's settings gives the start of their names
    in `takes`; a file that it leaves out and that holds one is then named on stderr.
    """
    path = dotenv_load_guard(Path.cwd() / ".env")
    if path is None or not path.is_file() or folder_settings.is_used(path.parent):
        return path
    if takes is not None:
        folder_settings.report(path, takes=takes)
    return None
