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

from . import env_compat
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
    declared: list[str] = []
    if vault is not None:
        configured.append(str(vault))
    if candidate.is_file():
        try:
            # The loader that reads the accepted file names each line that it leaves out.
            values, _ = env_compat.read_dotenv(candidate)
            declared = [value for name in _VAULT_PATH_ENV if (value := (values.get(name) or "").strip())]
        except (OSError, UnicodeDecodeError):
            pass
    roots: list[Path] = []
    for raw in configured:
        if raw.strip():
            try:
                roots.append(Path(raw.strip()).expanduser().resolve())
            except (OSError, RuntimeError):
                continue
    for raw in declared:
        # Only the file names this path, so a network address in it is compared as text and never contacted.
        try:
            path = Path(raw).expanduser()
            roots.append(Path(os.path.abspath(path)))
            if not _is_network_path(str(path)):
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
    r"""Whether Windows would look for `path` on another computer: `\\server\share`, with either slash.

    Resolving such a path contacts that server, so the answer comes from the text, and is the same on every system.
    """
    return len(path) > 1 and path[0] in "\\/" and path[1] in "\\/"


def working_directory_dotenv() -> Path | None:
    """`<cwd>/.env`, or None when it would load from inside a vault.

    The convenience form every in-process loader uses: see
    `dotenv_load_guard` for the actual check.
    """
    return dotenv_load_guard(Path.cwd() / ".env")
