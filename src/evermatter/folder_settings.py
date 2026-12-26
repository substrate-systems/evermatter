"""Whether the `.env` of the folder a process runs in may give it settings.

A command, and a server that an app starts on stdio, run in whatever folder their caller is in, so a `.env` there is
usually another project's. They read it only when the folder is the operator's: the source checkout that this package
is loaded from, the working directory that the installed service records on this machine, or the folder that the caller
names in `EVERMATTER_FOLDER_ENV`. An HTTP server reads it always, because its operator picks the folder it starts in.

A file that is left out is named once on stderr, by a process that would have taken one of its settings: `doctor`,
`auth`, `setup` or a stdio server. Every other command takes its vault from the environment alone, so it says nothing.
`dotenv_guard` asks here after its own check, so a `.env` inside a vault stays refused whatever this module says.

It imports no vault code and no fastmcp.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
from collections.abc import Mapping
from pathlib import Path

from . import env_compat

#: Holds the full path of the folder whose `.env` the caller asks for. Only the process environment counts: the shared
#: reader drops the name from every file.
SETTING = env_compat.FOLDER_SETTING

#: The start of the names that a stdio server takes from the file, and of those that `doctor` and `auth` take.
SERVER_TAKES = (env_compat.CANONICAL_PREFIX, "FASTMCP_")
COMMAND_TAKES = (env_compat.CANONICAL_PREFIX,)

GO_ON = "To go on without the file, change nothing."

#: Stands before every way to use the folder's file, after the safe way.
OWN_FOLDER = "Only if this folder and its file are your own"

_SERVICE_KEY = r"SYSTEM\CurrentControlSet\Services\{}\Parameters"

_http_server = False
_named_vault: str | None = None
_reported: dict[str, str] = {}
_written: Path | None = None


def begin(*, http_server: bool, vault: str | None) -> None:
    """Say what this process is, before its first settings are read: an HTTP server, and the `--vault` it was given."""
    global _http_server, _named_vault
    _http_server, _named_vault = http_server, vault


def serve_http() -> None:
    """Declare this process an HTTP server; its operator picked the folder."""
    global _http_server
    _http_server = True


def wrote(path: Path) -> None:
    """Record that this process wrote the file at `path`, so that no later check calls it unused."""
    global _written
    _written = path


def is_used(folder: Path) -> bool:
    """Whether this process may take settings from the `.env` in `folder`, the folder it runs in."""
    return _http_server or _is_source_checkout(folder) or _is_service_folder(folder) or _is_asked_for(folder)


def _same_folder(folder: Path, other: str | Path) -> bool:
    try:
        return os.path.isabs(other) and os.path.samefile(folder, other)
    except (OSError, ValueError):
        return False


def _is_source_checkout(folder: Path) -> bool:
    # Where this module was loaded from, never what `folder` contains: a clone of the project is not the operator's.
    source = Path(__file__).resolve().parents[1]
    return source.name == "src" and _same_folder(folder, source.parent)


def _is_asked_for(folder: Path) -> bool:
    asked = os.environ.get(SETTING, "").strip()
    return bool(asked) and _same_folder(folder, os.path.expanduser(asked))


def _is_service_folder(folder: Path) -> bool:
    try:
        recorded = _recorded_folder(folder)
    except Exception:  # noqa: BLE001 - a record that cannot be read says nothing, whatever is wrong with it
        return False
    return recorded is not None and _same_folder(folder, recorded)


def _recorded_folder(folder: Path) -> str | None:
    """The working directory in the installed service's own definition, or None when it has none outside `folder`."""
    from . import install_names

    if sys.platform == "win32":
        return _windows_service_folder()
    system = "Darwin" if sys.platform == "darwin" else "Linux"
    unit = install_names.current_posix_install(system, Path.home(), os.environ).unit_path
    real, inside = os.path.realpath(unit), os.path.realpath(folder)
    if not unit.is_absolute() or not os.path.isfile(real) or os.path.commonpath([real, inside]) == inside:
        return None
    data = Path(real).read_bytes()
    if system == "Darwin":
        import plistlib

        recorded = plistlib.loads(data).get("WorkingDirectory")
        return recorded if isinstance(recorded, str) else None
    values = [line.partition("=")[2].strip() for line in data.decode("utf-8").splitlines()
              if line.partition("=")[0].strip() == "WorkingDirectory"]
    return _systemd_path(values[-1]) if values else None


def _systemd_path(text: str) -> str | None:
    """The path a unit's value names, or None for one that needs systemd's own expansion."""
    # The escapes that systemd documents for a unit's value; the installer writes `\xNN` alone.
    plain = re.sub(r"\\x([0-7][0-9a-fA-F])", lambda code: chr(int(code[1], 16)), text.replace("%%", "\0"))
    return None if "%" in plain else plain.replace("\0", "%")


def _windows_service_folder() -> str | None:
    import winreg

    from . import install_names

    for name in (install_names.NEW, install_names.OLD):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _SERVICE_KEY.format(name)) as key:
                value, _ = winreg.QueryValueEx(key, "AppDirectory")
        except FileNotFoundError:
            continue
        return value if isinstance(value, str) and "%" not in value else None
    return None


def unread_settings(path: Path) -> dict[str, str | None]:
    """The settings of this product and of fastmcp that `path` holds, to compare and never to apply.

    A line that needs the environment has the value None. A file inside a vault holds nothing here either.
    """
    from .dotenv_guard import dotenv_load_guard

    try:
        guarded = dotenv_load_guard(path)
        values = {} if guarded is None else env_compat.compared_settings(guarded)
    except (OSError, UnicodeDecodeError):
        return {}
    # Each value in a tuple: the renaming drops an older name whose value is None.
    renamed, _ = env_compat.rename_settings({name: (value,) for name, value in values.items()})
    return {name: value for name, (value,) in renamed.items() if _starts(name, SERVER_TAKES)}


def _starts(name: str, takes: tuple[str, ...]) -> bool:
    return (name.upper() if env_compat.is_fastmcp_setting(name) else name).startswith(takes)


def notice(path: Path, *, takes: tuple[str, ...] = SERVER_TAKES, without: str | None = None) -> str | None:
    """What to say about the file at `path` that is not used; None when it holds no setting that starts as in `takes`.

    `without` is the safe way, which stands before the way to use the file.
    """
    settings = {name: value for name, value in unread_settings(path).items() if _starts(name, takes)}
    if not settings:
        return None
    if without is None:
        vault = "EVERMATTER_VAULT_PATH"
        without = GO_ON if _in_use(vault) or not vault.startswith(takes) else (
            f"{vault} is not set here. Set it in the environment that starts this process, if it needs one."
        )
    return (
        f"the settings file {shown(path)} is not used: a command, or a server that an app starts, takes no settings "
        f"from the folder it runs in.{_other_places(settings)} {without} "
        f"{OWN_FOLDER}: to use the file, {_asking(path.parent)}"
    )


def _asking(folder: Path) -> str:
    return f"set {SETTING} to {shown(folder)} in the environment that starts it"


def asking_line(folder: Path) -> str | None:
    """The shell line that asks for the file in `folder`: for PowerShell on Windows, else for a POSIX shell.

    None when a terminal does not paste the path as it stands, or when another shell of the system reads it otherwise.
    """
    windows = os.name == "nt"
    if not str(folder).isprintable() or set(str(folder)) & set("&^%" if windows else "\\"):
        return None
    if windows:
        # PowerShell ends a quoted text at each of these five characters, and reads two of them as one.
        doubled = re.sub("([\u0027\u2018\u2019\u201a\u201b])", r"\1\1", str(folder))
        return f"$env:{SETTING} = '{doubled}'"
    return f"export {SETTING}={shlex.quote(str(folder))}"


def report(path: Path, *, takes: tuple[str, ...] = SERVER_TAKES) -> None:
    """Name the unused file at `path` on stderr, once per process, as `notice` words it."""
    if str(path) in _reported or (said := notice(path, takes=takes)) is None:
        return
    _reported[str(path)] = said
    print(f"warning: {said}", file=sys.stderr)


def reported() -> list[str]:
    """What `report` has said in this process, for the server's own log."""
    return list(_reported.values())


def unused_file() -> Path | None:
    """The `.env` of the folder this process runs in when it holds back from it, or None.

    A file inside a vault is None too: a remote writer can plant it, so it must not even stop a command.
    """
    from . import cloud_cell

    path = _guarded_file()
    return None if path is None or cloud_cell.cloud_mode_enabled() or is_used(path.parent) else path


def _guarded_file() -> Path | None:
    from .dotenv_guard import dotenv_load_guard

    path = Path.cwd() / ".env"
    return dotenv_load_guard(path) if path.is_file() else None


def current_notice(*, without: str | None = None) -> str | None:
    """`notice` of a command for the folder it runs in, or None when its file is used, absent or its own work."""
    path = unused_file()
    return None if path is None or path == _written else notice(path, takes=COMMAND_TAKES, without=without)


def replica_removal_refusal() -> str | None:
    """Why `doctor --remove-retained-replica` must not run: the unused file may name another vault or state folder.

    It is the one command that takes the vault from the folder's file and then removes something without asking for
    the vault. A caller that names the vault with `--vault` has chosen.
    """
    if _named_vault or (path := unused_file()) is None or not (places := _other_places(unread_settings(path))):
        return None
    return (
        f"doctor --remove-retained-replica: not run, and nothing was removed. The settings file {shown(path)} is not "
        f"used.{places} To choose the vault, name it with --vault. {OWN_FOLDER}: to use the file, "
        f"{_asking(path.parent)}"
    )


def _other_places(settings: Mapping[str, str | None]) -> str:
    """A sentence for each kind of vault or state setting that may name another place than this process uses, or ""."""
    elsewhere, unset, unknown = [], [], []
    for suffix in sorted(env_compat.PLACEMENT_SETTINGS, reverse=True):
        name = env_compat.CANONICAL_PREFIX + suffix
        if name not in settings:
            continue
        value, used = settings[name], _in_use(name)
        if value is None:
            unknown.append(name)
        elif value.strip() and not (used and _same_text(value.strip(), used)):
            (elsewhere if used else unset).append(name)
    said = f" It sets {' and '.join(elsewhere)} to another place than the one in use here." if elsewhere else ""
    if unset:
        said += f" It sets {' and '.join(unset)}, which {'is' if len(unset) == 1 else 'are'} not set here."
    if unknown:
        said += (f" Its {' and '.join(unknown)} {'line needs' if len(unknown) == 1 else 'lines need'} a name from the "
                 "environment, so this process cannot tell which place it means.")
    return said


def _in_use(name: str) -> str | None:
    if name == "EVERMATTER_VAULT_PATH" and _named_vault:
        return _named_vault
    # An older name of the setting counts too: it is renamed only after the file is read.
    values = (os.environ.get(alias, "").strip() for alias in env_compat.names_for(name))
    exported = next((value for value in values if value), None)
    if name == "EVERMATTER_STATE_ROOT":
        from . import state_paths

        try:
            return exported or str(state_paths.state_store_root())
        except (OSError, ValueError, RuntimeError):
            return None
    return exported


def _same_text(value: str, used: str) -> bool:
    # As text: only the file names `value`, so nothing asks the system about it.
    named = os.path.normcase(os.path.abspath(os.path.expanduser(value)))
    used = os.path.expanduser(used)
    return named in (os.path.normcase(os.path.abspath(used)), os.path.normcase(os.path.realpath(used)))


def shown(path: Path) -> str:
    """The path for a message, with every character that is not printable escaped."""
    text = str(path)
    return text if text.isprintable() else ascii(text)
