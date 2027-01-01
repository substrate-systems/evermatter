"""What fastmcp may take from a `.env` in the folder a process runs in.

fastmcp reads `.env` in the current folder by itself, once, when it loads, and knows neither the vault guard nor
`folder_settings`. So this package reads that file in fastmcp's place. A command takes no fastmcp setting from it. A
server takes them when the file counts, with the values that `env_compat.dotenv_settings` gives.

It imports no vault code, unless it has to read the folder's file: `evermatter agenda` runs through it.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import env_compat, folder_settings

FILE_SETTING = "FASTMCP_ENV_FILE"


def ignore_working_folder() -> None:
    """Keep fastmcp from reading a `.env` in the current folder; call it before fastmcp loads.

    A `FASTMCP_ENV_FILE` that the caller exported as a full path stays: fastmcp reads that file. A relative name
    follows the caller into any folder, so it chooses a file only in a folder that counts, and the folder's own `.env`
    is read here. An empty `FASTMCP_HOME` counts as unset.
    """
    _unset_empty_home()
    chosen = os.environ.get(FILE_SETTING, "").strip()
    if os.path.isabs(os.path.expanduser(chosen)):
        return
    if chosen and _is_working_folder_file(chosen):
        _take_accepted_settings()
    elif chosen and folder_settings.is_used(Path.cwd()):
        return
    os.environ[FILE_SETTING] = os.devnull


@contextmanager
def server_import() -> Iterator[None]:
    """Give the import of fastmcp in a server the folder's settings when its file counts, and no file to read.

    An exported setting still wins over the folder's, except an empty `FASTMCP_HOME`, which counts as unset. The
    environment is put back afterwards: `initialize_runtime` applies the whole file at the start, and a module import
    must leave no setting behind.
    """
    _unset_empty_home()
    before = dict(os.environ)
    try:
        if not os.environ.get(FILE_SETTING, "").strip():
            _take_accepted_settings()
        ignore_working_folder()
        yield
    finally:
        for name in os.environ.keys() - before.keys():
            if env_compat.is_fastmcp_setting(name):
                del os.environ[name]
        if FILE_SETTING in before:
            os.environ[FILE_SETTING] = before[FILE_SETTING]


def _unset_empty_home() -> None:
    """Take a `FASTMCP_HOME` that names no folder out of the environment, so that fastmcp uses its default store."""
    for name in [name for name, value in os.environ.items() if name.upper() == "FASTMCP_HOME" and not value.strip()]:
        del os.environ[name]


def _is_working_folder_file(chosen: str) -> bool:
    try:
        return os.path.samefile(os.path.expanduser(chosen), ".env")
    except OSError:
        return False


def _take_accepted_settings() -> None:
    """Set the folder's fastmcp settings where the environment has none, in any case, as fastmcp ranks the two."""
    from . import cloud_cell

    if cloud_cell.cloud_mode_enabled():
        return  # a cloud cell reads no `.env` at all
    from .dotenv_guard import working_directory_dotenv

    path = working_directory_dotenv()
    if path is None or not path.is_file():
        return
    try:
        settings, _ = env_compat.dotenv_settings(path)
    except (OSError, UnicodeDecodeError):
        return  # the reader that needs the file's own settings reports it
    exported = {name.upper() for name in os.environ}
    env_compat.apply_settings(
        {name.upper(): value for name, value in settings.items()
         if env_compat.is_fastmcp_setting(name) and name.upper() not in exported},
        override=False,
    )
