"""What fastmcp may take from a `.env` in the folder a process runs in.

fastmcp reads `.env` in the current folder by itself, once, when it loads, and expands every exported name into its
values. That bypasses the one rule of `env_compat.read_dotenv`, so no process of this package lets it: fastmcp reads
no file, unless the caller exported `FASTMCP_ENV_FILE` with another one. A command takes no fastmcp setting from the
folder. A server takes those that the shared reader accepted.

It imports no vault code, unless it has to read the folder's file: `evermatter agenda` runs through it.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from . import env_compat

FILE_SETTING = "FASTMCP_ENV_FILE"


def ignore_working_folder() -> None:
    """Keep fastmcp from reading a `.env` in the current folder; call it before fastmcp loads.

    A `FASTMCP_ENV_FILE` that is already set stays, as the caller's own choice. When it names the folder's own
    `.env`, the shared reader reads that file in fastmcp's place.
    """
    chosen = os.environ.get(FILE_SETTING, "").strip()
    if chosen and not _is_working_folder_file(chosen):
        return
    if chosen:
        _take_accepted_settings()
    os.environ[FILE_SETTING] = os.devnull


@contextmanager
def server_import() -> Iterator[None]:
    """Give the import of fastmcp in a server the folder's settings that the shared reader accepted, and no file.

    An exported setting still wins over the folder's. The environment is put back afterwards: `initialize_runtime`
    applies the whole file at the start, and a module import must leave no setting behind.
    """
    before = dict(os.environ)
    try:
        from . import cloud_cell

        chosen = os.environ.get(FILE_SETTING, "").strip()
        # A cloud cell reads no `.env` at all.
        if not chosen and not cloud_cell.cloud_mode_enabled():
            _take_accepted_settings()
        ignore_working_folder()
        yield
    finally:
        for name in os.environ.keys() - before.keys():
            if env_compat.is_fastmcp_setting(name):
                del os.environ[name]
        if FILE_SETTING in before:
            os.environ[FILE_SETTING] = before[FILE_SETTING]


def _is_working_folder_file(chosen: str) -> bool:
    try:
        return os.path.samefile(os.path.expanduser(chosen), ".env")
    except OSError:
        return False


def _take_accepted_settings() -> None:
    """Set the folder's fastmcp settings where the environment has none, in any case, as fastmcp ranks the two."""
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
