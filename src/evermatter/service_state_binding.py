"""The state root that a managed service unit pins, read and written in one place.

A managed install pins the service's state root in the unit's environment: the systemd unit's
`EnvironmentFile`, or the launchd plist's `EnvironmentVariables`. `scripts/_service-common.sh`
feeds this file to the service's interpreter as its stdin program (`evermatter_bind_service_state_root`),
so it imports nothing outside the standard library. `evermatter move-state` imports it to read the
pin before it moves anything and to rewrite it afterwards.

Command line: `service_state_binding.py UNIT PLATFORM PREFERRED MODE`, where PLATFORM is `uname -s`
and MODE is `select`, `bind` or `binding-path`. It prints the selected state root, or the binding
file for `binding-path`, and exits non-zero with a message on any failure.
"""

from __future__ import annotations

import os
import plistlib
import re
import sys
from pathlib import Path
from typing import Any

# The binding may be named under any of the state root's names. The rule is
# evermatter_resolve_setting's (read EVERMATTER_, else EXOMEM_, else KB_MCP_; refuse
# EVERMATTER_ against EXOMEM_ with different values), kept in step by
# tests/test_setting_names_in_step.py. The writer below persists the binding as EVERMATTER_STATE_ROOT.
NAMES = ("EVERMATTER_STATE_ROOT", "EXOMEM_STATE_ROOT", "KB_MCP_STATE_ROOT")
EMITTED = NAMES[0]


class BindingError(Exception):
    """The binding could not be read or written; the message says why."""


class Binding:
    """One unit's binding: the file that holds it and the state root it names ("" for none)."""

    def __init__(
        self,
        platform: str,
        path: Path,
        existing: str,
        *,
        payload: dict[str, Any] | None = None,
        lines: list[str] | None = None,
        original: bytes | None = None,
    ) -> None:
        self.platform, self.path, self.existing = platform, path, existing
        self._payload = payload if payload is not None else {}
        self._lines = lines if lines is not None else []
        #: The file's bytes when it was read, for a rollback that must not re-read it mid-transaction.
        self._original = original


def _atomic_write(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_bytes(data)
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def _resolve_existing(found: dict[str, str], source: str) -> str:
    found = {name: value.strip() for name, value in found.items()}
    explicit = found.get(NAMES[0])
    if explicit is not None and NAMES[1] in found and found[NAMES[1]] != explicit:
        raise BindingError(
            f"{NAMES[1]} and {NAMES[0]} are set to different values in {source}, "
            "so it is unclear which to use. Set each value once, under its EVERMATTER_ name, "
            "and remove or unset the other name, then run it again."
        )
    return next((found[name] for name in NAMES if name in found), "")


def _env_values(lines: list[str]) -> dict[str, str]:
    """The state-root settings a dotenv's lines name, each name's last value as python-dotenv gives it."""
    found: dict[str, str] = {}
    for line in lines:
        name, sep, value = line.partition("=")
        if sep and name.strip() in NAMES:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1].replace(r'\"', '"').replace(r"\\", "\\")
            elif len(value) >= 2 and value[0] == value[-1] == "'":
                value = value[1:-1]
            found[name.strip()] = value
    return found


def read(unit: Path, platform: str) -> Binding:
    """Read the unit's binding. Raise `BindingError` or `OSError` when it cannot be read; never guess."""
    if platform == "Darwin":
        data = unit.read_bytes()
        payload = plistlib.loads(data)
        environment = payload.setdefault("EnvironmentVariables", {})
        existing = _resolve_existing({name: str(environment[name]) for name in NAMES if name in environment}, str(unit))
        return Binding(platform, unit, existing, payload=payload, original=data)
    if platform == "Windows":
        # `unit` is the managed service's dotenv itself: the pin is a line in the NSSM app
        # directory's `.env` (scripts/_service-common.ps1's Get-EvermatterDotenvStateRootBinding).
        if not unit.is_file():
            raise BindingError("the managed service dotenv is missing")
        text = unit.read_text(encoding="utf-8")
        lines = text.splitlines()
        return Binding(
            platform, unit, _resolve_existing(_env_values(lines), str(unit)), lines=lines, original=text.encode("utf-8")
        )
    text = unit.read_text(encoding="utf-8")
    match = re.search(r"(?m)^EnvironmentFile=([^\n]+)$", text)
    if not match:
        raise BindingError("managed systemd unit has no EnvironmentFile")
    encoded = match.group(1).strip().lstrip("-")
    env_path = Path(re.sub(r"\\x([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), encoded))
    return read_env_file(env_path, platform)


def read_env_file(env_path: Path, platform: str) -> Binding:
    """Read the binding one dotenv-style file holds; a missing file reads as an empty binding."""
    env_text = env_path.read_text(encoding="utf-8") if env_path.exists() else None
    lines = env_text.splitlines() if env_text is not None else []
    return Binding(
        platform,
        env_path,
        _resolve_existing(_env_values(lines), str(env_path)),
        lines=lines,
        original=env_text.encode("utf-8") if env_text is not None else None,
    )


def _windows_env_lines(lines: list[str], value: str) -> list[str]:
    """The service dotenv's lines with the binding written `EVERMATTER_STATE_ROOT=value`, unquoted.

    Mirrors `Ensure-EvermatterDotenvStateRootBinding` in scripts/_service-common.ps1: the new binding
    takes the first state-root line's place (and its indentation), the other names for it go, and a
    dotenv without one gains it at the end, so the file never holds two names for the state root.
    """
    kept, written = [], False
    for line in lines:
        if line.partition("=")[0].strip() in NAMES:
            if not written:
                kept.append(f"{line[: len(line) - len(line.lstrip())]}{EMITTED}={value}")
                written = True
            continue
        kept.append(line)
    if not written:
        kept.append(f"{EMITTED}={value}")
    return kept


def write(binding: Binding, value: str) -> None:
    """Persist `value` as the binding, under EVERMATTER_STATE_ROOT, so the file holds one name for the state root."""
    if binding.platform == "Darwin":
        environment = binding._payload.setdefault("EnvironmentVariables", {})
        for name in NAMES:
            environment.pop(name, None)
        environment[EMITTED] = value
        _atomic_write(binding.path, plistlib.dumps(binding._payload, sort_keys=False))
        return
    if binding.platform == "Windows":
        # The dotenv reader is python-dotenv, which takes the line as written: no quoting, unlike the
        # systemd env-file grammar the POSIX branch quotes for.
        binding.path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(binding.path, ("\n".join(_windows_env_lines(binding._lines, value)) + "\n").encode())
        return
    rendered = value.replace("\\", "\\\\").replace('"', r"\"")
    written = False
    kept = []
    for line in binding._lines:
        if line.partition("=")[0] not in NAMES:
            kept.append(line)
        elif not written:
            kept.append(f'{EMITTED}="{rendered}"')
            written = True
    if not written:
        kept.append(f'{EMITTED}="{rendered}"')
    binding.path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(binding.path, ("\n".join(kept) + "\n").encode())


def restore(binding: Binding, original: bytes) -> None:
    """Write `original` back over the binding — the rollback half of a failed all-or-nothing pin change."""
    binding.path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(binding.path, original)


def main(argv: list[str]) -> None:
    unit, platform, preferred, mode = Path(argv[0]), argv[1], argv[2].strip(), argv[3]
    try:
        binding = read(unit, platform)
    except BindingError as error:
        raise SystemExit(str(error)) from None
    if mode == "binding-path":
        print(binding.path.expanduser().resolve(strict=False))
        return
    existing = binding.existing
    resolved_existing = str(Path(existing).expanduser().resolve(strict=False)) if existing else ""
    resolved_preferred = str(Path(preferred).expanduser().resolve(strict=False)) if preferred else ""
    if mode == "bind" and resolved_existing and resolved_preferred and resolved_existing != resolved_preferred:
        raise SystemExit("managed EVERMATTER_STATE_ROOT does not match the durable transition receipt")
    selected = resolved_existing or resolved_preferred
    if not selected or not Path(selected).is_absolute():
        raise SystemExit("managed EVERMATTER_STATE_ROOT must be absolute")
    if mode == "select":
        print(selected)
        return
    if mode != "bind":
        raise SystemExit("invalid state-root binding mode")
    # A binding that this writes is persisted as EVERMATTER_STATE_ROOT. An empty binding under
    # any name is filled in that name's place and the file's other names for it are removed, so
    # the file never holds two names for the state root. A binding that is already set is left
    # as the file wrote it.
    if not existing:
        write(binding, selected)
    print(selected)


if __name__ == "__main__":
    main(sys.argv[1:])
