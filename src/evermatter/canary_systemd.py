"""Install the independent read-only observer and inspect its local evidence."""

from __future__ import annotations

import argparse
import hashlib
import importlib.resources
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import install_info
from .env_compat import is_module_command
from .recall_canary import _canary_cases, argument_parser, validate_target
from .service_manager import private_directory

# These names belong to this adapter's fixed systemd protocol, not vault vocabulary.
SERVICE = "exomem-recall-canary.service"
TIMER = "exomem-recall-canary.timer"
UNITS = (SERVICE, TIMER)
# The names that a later release gives a first install. An installed unit keeps the name it has.
# nosemgrep: ep-word-set -- the two fixed unit names of this adapter, not vault vocabulary.
RENAMED_UNITS = ("evermatter-recall-canary.service", "evermatter-recall-canary.timer")
BUS = "org.freedesktop.systemd1"
MANAGER = "/org/freedesktop/systemd1"
DELIVERY_REACH = "local-unit-journal-doctor-only"
# Offline inspection reads only bounded configuration and the last observer report.
MAX_OFFLINE_BYTES = 1024 * 1024
# UnitFileState is systemd's documented closed code; both spellings mean the timer is enabled.
ENABLED_FILE_STATES = ("enabled", "enabled-runtime")
# An observer environment is named for its release, so this format keeps the name one path component.
RELEASE_FORMAT = re.compile(r"[0-9][0-9A-Za-z.+!_-]*")
# Building an observer environment fetches a release; its final refresh only talks to systemd.
BUILD_TIMEOUT = 600
REFRESH_TIMEOUT = 120
# Proving and removing old environments stops here, well inside the refresh limit; the next update goes on.
RETENTION_SECONDS = 45
# An environment takes this name before its files go, so one that a stopped run left half removed is known.
REMOVING_PREFIX = ".removing-"


class _Refusal(ValueError):
    """A refusal whose text this adapter fixes, so output may name it without private values."""


def _refusal_of(error: BaseException) -> str:
    """Name what refused for status and the doctor, never a path, argument or stderr line.

    An adapter refusal gives its fixed text and a failed program gives its name and exit; any other
    error gives its operating-system reason or its class, as retention reports a failed removal.
    """
    if isinstance(error, _Refusal):
        return str(error)
    if isinstance(error, subprocess.CalledProcessError):
        return f"{Path(str(error.cmd[0])).name} exited {error.returncode}"
    if isinstance(error, subprocess.TimeoutExpired):
        return f"{Path(str(error.cmd[0])).name} timed out"
    return getattr(error, "strerror", None) or type(error).__name__


def unit_directory() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"


def _installed_pairs(directory: Path) -> list[tuple[str, str]]:
    """Each pair of unit names with a file here, the old name first."""
    return [names for names in (UNITS, RENAMED_UNITS) if any((directory / name).exists() for name in names)]


def _unit_names(directory: Path) -> tuple[str, str]:
    """The service and timer installed here: the old names while either exists, else the renamed pair.

    With neither installed, this release still uses the old names for a first install.
    """
    return next(iter(_installed_pairs(directory)), UNITS)


def _private_file(path: Path) -> None:
    # A wrong refusal leaves this observer unconfigured; admission and runtime stay untouched.
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise _Refusal("owner-only regular file required")


def _checked_target(url: str | None) -> None:
    # The URL parser's own message quotes the part it rejected, which may be private.
    try:
        validate_target(url)
    except ValueError:
        raise _Refusal("invalid observer target") from None


def _quote(value) -> str:
    # systemd.syntax accepts these JSON C-style string escapes; %% escapes its specifiers.
    # ExecStart's ':' prefix disables environment expansion, so '$' remains literal.
    return json.dumps(str(value).replace("%", "%%"), ensure_ascii=False)


def render_units(
    *,
    observer_python: Path,
    environment_file: Path,
    cases: Path,
    mcp_url: str,
    report_file: Path,
    # Release boundary: operators' environment files and units that earlier releases wrote and run name the token EXOMEM_MCP_TOKEN; the D5 removal review flips it.
    token_env: str = "EXOMEM_MCP_TOKEN",
    interval: float = 300,
    call_timeout: float = 30,
    execution_timeout: float = 120,
    names: tuple[str, str] = UNITS,
) -> dict[str, str]:
    if any(
        not math.isfinite(value) or value <= 0
        for value in (interval, call_timeout, execution_timeout)
    ):
        raise _Refusal("finite positive observation bounds required")
    paths = (observer_python, environment_file, cases, report_file)
    if not all(path.is_absolute() for path in paths):
        raise _Refusal("absolute configuration paths required")
    values = {
        name: _quote(value)
        for name, value in {
            "observer_python": observer_python,
            "environment_file": environment_file,
            "cases": cases,
            "mcp_url": mcp_url,
            "report_file": report_file,
            "token_env": token_env,
        }.items()
    }
    # EnvironmentFile consumes one literal path, unlike ExecStart's quoted words.
    environment_path = str(environment_file)
    if (
        environment_path != environment_path.strip()
        or "\n" in environment_path
        or "\r" in environment_path
        or environment_path.endswith("\\")
    ):
        raise _Refusal("environment path cannot be represented by the unit directive")
    values["environment_file"] = environment_path.replace("%", "%%")
    values.update(interval=interval, call_timeout=call_timeout, execution_timeout=execution_timeout)
    # The timer names the service that it starts, so an installed pair keeps both of its names.
    values["service"] = names[0]
    templates = importlib.resources.files("evermatter").joinpath("_service")
    return {
        name: templates.joinpath(template).read_text().format(**values)
        for name, template in zip(names, UNITS, strict=True)
    }


def _run(arguments, *, timeout=10, check=True):
    return subprocess.run(
        arguments, capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=check, timeout=timeout,
    )


def _properties(unit: str, interface: str) -> dict:
    # LoadUnit reads the definition without starting it; installed inactive units may be uncached.
    path = json.loads(
        _run(
            [
                "busctl",
                "--user",
                "--json=short",
                "call",
                BUS,
                MANAGER,
                BUS + ".Manager",
                "LoadUnit",
                "s",
                unit,
            ]
        ).stdout
    )["data"][0]
    reply = json.loads(
        _run(
            [
                "busctl",
                "--user",
                "--json=short",
                "call",
                BUS,
                path,
                "org.freedesktop.DBus.Properties",
                "GetAll",
                "s",
                BUS + "." + interface,
            ]
        ).stdout
    )
    # busctl's typed JSON retains each variant's data; no unit-text grammar is parsed.
    return {key: value["data"] for key, value in reply["data"][0].items()}


def _configuration(service: dict, *, check_cases: bool = True):
    commands = service["ExecStart"]
    if len(commands) != 1:
        raise _Refusal("one observer command required")
    arguments = commands[0][1]
    # This module fixes the installed observer's CLI protocol.
    if arguments[1:2] != ["-I"] or not is_module_command(arguments[2:], "evermatter.recall_canary"):
        raise _Refusal("installed observer command required")
    args, unknown = argument_parser(add_help=False, exit_on_error=False).parse_known_args(
        arguments[4:]
    )
    files = service["EnvironmentFiles"]
    if unknown or len(files) != 1 or files[0][1] or not args.cases or not args.report_file:
        raise _Refusal("observer configuration is incomplete")
    environment = Path(files[0][0])
    _private_file(environment)
    _private_file(args.cases)
    if args.cases.stat().st_size > MAX_OFFLINE_BYTES:
        raise _Refusal("case file exceeds the bounded offline read")
    _checked_target(args.mcp_url)
    if check_cases:
        _canary_cases(args.cases.read_bytes())
    return Path(commands[0][0]), environment, args


def _latest(path: Path) -> dict:
    _private_file(path)
    if path.stat().st_size > MAX_OFFLINE_BYTES:
        raise _Refusal("observer report exceeds the bounded offline read")
    report = json.loads(path.read_text())
    if not isinstance(report, dict):
        raise _Refusal("invalid observer report")
    return report


def _interval(schedule: dict) -> float:
    """The timer's interval in seconds; the rendered timer sets it as OnUnitInactiveSec."""
    intervals = [
        row[1] / 1_000_000 for row in schedule["TimersMonotonic"] if row[0] == "OnUnitInactiveUSec"
    ]
    if not intervals:
        raise _Refusal("installed timer has no interval")
    return max(intervals)


def _observer_identity(observer_python: Path) -> dict:
    # -I verifies the explicitly selected observer without checkout or user-site imports.
    return json.loads(
        _run(
            [
                str(observer_python),
                "-I",
                "-c",
                # Release boundary: the identity is read in the observer's interpreter, which an earlier release built; the D5 removal review flips it.
                "import json; from exomem.install_info import package_identity; "
                "print(json.dumps(package_identity('installed', role='observer-only')))",
            ]
        ).stdout
    )


def _known_identity(observer_python: Path) -> dict | None:
    """The observer's identity from its own interpreter, or None when it cannot give one."""
    try:
        identity = _observer_identity(observer_python)
    except Exception:  # noqa: BLE001 - an interpreter that cannot identify itself is unknown, not an error
        return None
    return identity if isinstance(identity, dict) else None


def _writer(identity: dict) -> tuple:
    # One observer install: its release and the location of its package.
    return identity.get("version"), identity.get("origin_sha256")


def status(*, unit_dir: Path | None = None, now: float | None = None) -> dict:
    directory = unit_dir or unit_directory()
    base = {
        "state": "unavailable",
        "delivery_reach": DELIVERY_REACH,
        "report_age_seconds": None,
    }
    if not _installed_pairs(directory):
        return {**base, "state": "absent"}
    service_name, timer_name = _unit_names(directory)
    try:
        unit = _properties(service_name, "Unit")
        timer = _properties(timer_name, "Unit")
        service = _properties(service_name, "Service")
        schedule = _properties(timer_name, "Timer")
    except Exception:  # noqa: BLE001 - absent tools/bus and private D-Bus errors stay unavailable
        return base
    try:
        # The installed observer judges its own case file; this package may accept other tools.
        observer_python, _, args = _configuration(service, check_cases=False)
    except Exception as error:  # noqa: BLE001 - names the refusal, never private paths or unit argument values
        return {**base, "state": "unconfigured", "refusal": _refusal_of(error)}
    # The observer's interpreter names its release, as retention proves an environment, and
    # the managed-install manifest names the release that serves. None means unknown.
    observer = _known_identity(observer_python)
    observed = observer.get("version") if observer else None
    serving = install_info.report()["managed_service_version"]
    base.update(observer_release=observed, serving_release=serving)
    # UnitFileState, ActiveState and Result are systemd's documented closed codes.
    if timer.get("UnitFileState") not in ENABLED_FILE_STATES:
        return {**base, "state": "disabled"}
    # An observer of another release reports nothing about the one that serves, pass or fail.
    if observed is not None and serving is not None and observed != serving:
        return {**base, "state": "not-measuring"}
    if timer.get("ActiveState") == "failed":
        return {**base, "state": "failed"}
    if timer.get("ActiveState") != "active":
        return {**base, "state": "stopped"}
    if unit.get("ActiveState") == "activating":
        return {**base, "state": "running"}
    failed = unit.get("ActiveState") == "failed" or service.get("Result") != "success"
    try:
        report = _latest(args.report_file)
        # A report that another observer wrote predates the one installed now, so it judges nothing.
        writer = report.get("observer")
        if observer and isinstance(writer, dict) and _writer(writer) != _writer(observer):
            return {**base, "state": "not-measuring"}
        # missing-token is the canary protocol's explicit configuration outcome.
        if report.get("failure") == "missing-token":
            return {**base, "state": "unconfigured", "refusal": "the observer has no token"}
        # invalid-cases is the canary protocol's outcome for a case file the observer refused to load.
        if report.get("failure") == "invalid-cases":
            return {**base, "state": "invalid-cases"}
        ended = report["ended_at"]
        if type(ended) not in (float, int) or not math.isfinite(ended):
            raise _Refusal("unknown report window")
        age = (time.time() if now is None else now) - ended
        if math.isfinite(age) and age >= 0:
            base["report_age_seconds"] = age
        started = service["ExecMainStartTimestamp"] / 1_000_000
        invocation = bytes(unit["InvocationID"]).hex()
        current = (
            report.get("execution_id_sha256") == hashlib.sha256(invocation.encode()).hexdigest()
        )
        current = current and ended >= started
        current = (
            current
            and report.get("target_sha256") == hashlib.sha256(args.mcp_url.encode()).hexdigest()
        )
        current = (
            current
            and report.get("cases_sha256") == hashlib.sha256(args.cases.read_bytes()).hexdigest()
        )
        successful = (
            report.get("check") == "availability" and report.get("check_verdict") == "passed"
        )
        if failed:
            return {
                **base,
                "state": "old-success-after-failed-execution"
                if successful and not current
                else "failed",
            }
        if not current:
            return {**base, "state": "stale"}
        bound = _interval(schedule) + service["TimeoutStartUSec"] / 1_000_000
        if base["report_age_seconds"] is None or age > bound:
            return {**base, "state": "stale"}
        return {
            **base,
            "state": "healthy-availability" if successful else "failed",
            "report_age_seconds": age,
        }
    except Exception:  # noqa: BLE001 - missing/malformed reports never turn into healthy evidence
        return {**base, "state": "failed" if failed else "stale"}


def _install(directory: Path, configuration: dict, *, stop_first: bool) -> dict:
    _private_file(configuration["environment_file"])
    _private_file(configuration["cases"])
    _checked_target(configuration["mcp_url"])
    _canary_cases(configuration["cases"].read_bytes())
    private_directory(configuration["report_file"].parent)
    identity = _observer_identity(configuration["observer_python"])
    service_name, timer_name = names = _unit_names(directory)
    units = render_units(**configuration, names=names)
    # Native verification rejects a unit that could never run. A wrong refusal
    # leaves only this observer unconfigured; it never changes runtime admission.
    with tempfile.TemporaryDirectory(prefix="exomem-canary-unit-") as scratch:
        for name, content in units.items():
            Path(scratch, name).write_text(content)
        _run(
            [
                "systemd-analyze",
                "--user",
                "verify",
                "--recursive-errors=no",
                *(str(Path(scratch, name)) for name in units),
            ]
        )
    if directory.is_symlink():
        raise _Refusal("unit directory must not be a symlink")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # An explicit install leaves the observer stopped; a refresh swaps the units under a running timer.
    if stop_first and any((directory / name).exists() for name in names):
        _run(["systemctl", "--user", "disable", "--now", timer_name])
        _run(["systemctl", "--user", "stop", service_name])
    for name, content in units.items():
        descriptor, temporary = tempfile.mkstemp(prefix=".canary-unit-", dir=directory)
        try:
            with os.fdopen(descriptor, "w") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, directory / name)
        finally:
            Path(temporary).unlink(missing_ok=True)
    _run(["systemctl", "--user", "daemon-reload"])
    return {"state": "disabled", "observer": identity, "credential": "unverified"}


def install(*, unit_dir: Path | None = None, **configuration) -> dict:
    return _install(unit_dir or unit_directory(), configuration, stop_first=True)


def _credential_loads(observer: Path, environment: Path, token_env: str) -> bool:
    # systemd reads its own EnvironmentFile grammar. The child returns presence only,
    # so missing credentials leave monitoring unconfigured without copying a secret.
    # This property is one raw argv value; systemd-run must receive no unit-file quoting.
    try:
        _run(
            [
                "systemd-run",
                "--user",
                "--quiet",
                "--wait",
                "--collect",
                "--pipe",
                "--expand-environment=no",
                "--property=Type=oneshot",
                "--property=TimeoutStartSec=10s",
                "--property=EnvironmentFile=" + str(environment),
                str(observer),
                "-I",
                "-c",
                "import os,sys; sys.exit(0 if os.environ.get(sys.argv[1], '').strip() else 78)",
                token_env,
            ],
            timeout=15,
        )
    except Exception:  # noqa: BLE001 - native credential loading errors can include private paths
        return False
    return True


def enable() -> dict:
    service_name, timer_name = _unit_names(unit_directory())
    observer, environment, args = _configuration(_properties(service_name, "Service"))
    if not _credential_loads(observer, environment, args.token_env):
        return {"state": "unconfigured", "failure": "credential-load-failed"}
    _run(["systemctl", "--user", "enable", "--now", timer_name])
    return {"state": "scheduled", "delivery_reach": DELIVERY_REACH}


def _environment(python: Path) -> Path | None:
    """The virtual environment of a `<environment>/bin/python` interpreter, else None."""
    if python.name == "python" and python.parent.name == "bin":
        return python.parent.parent
    return None


def _private_group(gid: int) -> bool:
    """Whether this user is the only member of a group: systems with a group per user create folders it may write.

    Only accounts that the system lists count. A directory service that lists none can hide another member.
    """
    import grp
    import pwd

    try:
        user = pwd.getpwuid(os.getuid()).pw_name
        members = set(grp.getgrgid(gid).gr_mem) | {entry.pw_name for entry in pwd.getpwall() if entry.pw_gid == gid}
    except (KeyError, OSError):
        return False
    return members == {user}


def _owned_directory(info: os.stat_result) -> bool:
    # A directory that only this user can change. Given an lstat result, a symlink never counts.
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o002:
        return False
    return not info.st_mode & 0o020 or _private_group(info.st_gid)


def _is_observer_environment(path: Path, release: str) -> bool:
    """Prove an environment is an observer install of `release`, never by its name alone."""
    try:
        if not stat.S_ISREG((path / "pyvenv.cfg").lstat().st_mode):
            return False
    except OSError:
        return False
    identity = _known_identity(path / "bin" / "python") or {}
    return (
        identity.get("version") == release and identity.get("origin") == "non-editable-distribution"
    )


def _retain_environments(current_python: Path, previous_python: Path) -> dict:
    """Keep the environments the unit uses now and used before; remove other proven ones.

    Only release-named directories beside them can go, and only when each is an owned
    directory (never a symlink) that proves itself an observer install of its own release.
    Anything else stays and is named. A failure here is reported and never fails the refresh.
    A unit that did not move names no environment it used before, so nothing goes then.
    """
    report: dict = {"removed": [], "kept": {}, "later": [], "failures": [], "skipped": None}
    deadline = time.monotonic() + RETENTION_SECONDS
    try:
        current, previous = _environment(current_python), _environment(previous_python)
        if current is None or previous is None or current.parent != previous.parent:
            report["skipped"] = "the unit's environments are not siblings"
            return report
        if not _owned_directory(current.parent.lstat()):
            report["skipped"] = "the environments directory is not owned by this user alone"
            return report
        in_use = {}
        for reason, path in (("current", current), ("previous", previous)):
            info = path.stat()
            in_use[(info.st_dev, info.st_ino)] = reason
        if len(in_use) == 1:
            report["skipped"] = "the unit already used this environment"
            return report
        for entry in sorted(os.scandir(current.parent), key=lambda entry: entry.name):
            release = entry.name.removeprefix(REMOVING_PREFIX)
            # Names outside the release format (case files, credentials) are never candidates.
            if not RELEASE_FORMAT.fullmatch(release):
                continue
            info = entry.stat(follow_symlinks=False)
            if (info.st_dev, info.st_ino) in in_use:
                report["kept"][entry.name] = in_use[(info.st_dev, info.st_ino)]
            elif not _owned_directory(info):
                report["kept"][entry.name] = "not an owned directory"
            elif time.monotonic() >= deadline:
                report["later"].append(entry.name)
            elif entry.name == release and not _is_observer_environment(Path(entry.path), release):
                report["kept"][entry.name] = "not proved an observer environment"
            else:
                try:
                    leaving = current.parent / f"{REMOVING_PREFIX}{release}"
                    if entry.name == release:
                        os.rename(entry.path, leaving)
                    shutil.rmtree(leaving)
                except Exception as error:  # noqa: BLE001 - a removal failure never fails the refresh
                    reason = getattr(error, "strerror", None) or type(error).__name__
                    report["failures"].append({"environment": entry.name, "error": reason})
                else:
                    report["removed"].append(entry.name)
    except Exception as error:  # noqa: BLE001 - retention is best effort after a completed refresh
        report["skipped"] = getattr(error, "strerror", None) or type(error).__name__
    return report


def refresh(*, observer_python: Path, unit_dir: Path | None = None) -> dict:
    """Move the installed observer to another interpreter and keep every other setting.

    The new interpreter proves itself and loads the credential before the unit names it,
    so a refusal leaves the installed observer and its timer exactly as they were.
    """
    directory = unit_dir or unit_directory()
    if not _installed_pairs(directory):
        return {"state": "absent"}
    service_name, timer_name = _unit_names(directory)
    service = _properties(service_name, "Service")
    previous, environment, args = _configuration(service, check_cases=False)
    # An observer that its operator disabled stays disabled; only a scheduled one needs its credential.
    scheduled = _properties(timer_name, "Unit").get("UnitFileState") in ENABLED_FILE_STATES
    if scheduled and not _credential_loads(observer_python, environment, args.token_env):
        return {"state": "unchanged", "failure": "credential-load-failed"}
    installed = _install(
        directory,
        dict(
            observer_python=observer_python,
            environment_file=environment,
            cases=args.cases,
            mcp_url=args.mcp_url,
            report_file=args.report_file,
            token_env=args.token_env,
            interval=_interval(_properties(timer_name, "Timer")),
            call_timeout=args.timeout,
            execution_timeout=service["TimeoutStartUSec"] / 1_000_000,
        ),
        stop_first=False,
    )
    if scheduled:
        installed = {
            "state": "scheduled",
            "delivery_reach": DELIVERY_REACH,
            "observer": installed["observer"],
        }
    return {**installed, "retention": _retain_environments(observer_python, previous)}


def _runs_from(python: Path, service_name: str) -> bool:
    """Whether the unit runs, or may run after its next reload, this interpreter; an unreadable unit counts as yes."""
    try:
        installed, _, _ = _configuration(_properties(service_name, "Service"), check_cases=False)
        # A refresh can write the unit file and fail before systemd reloads it; the next reload runs the file's interpreter.
        reload_pending = bool(_properties(service_name, "Unit").get("NeedDaemonReload", True))
    except Exception:  # noqa: BLE001 - when the unit cannot be read, the environment it may use stays
        return True
    return installed == python or reload_pending


def upgrade(*, unit_dir: Path | None = None) -> dict:
    """Build an observer environment for this release beside the installed one and move to it."""
    directory = unit_dir or unit_directory()
    if not _installed_pairs(directory):
        return {"state": "absent"}
    service_name, _ = _unit_names(directory)
    # Imported here: only an upgrade needs them, and status must stay light for the doctor.
    from . import __version__ as release
    from .service_upgrade import PYPI_DISTRIBUTION, resolve_uv

    installed, _, _ = _configuration(_properties(service_name, "Service"), check_cases=False)
    current = _environment(installed)
    # Only a virtual environment's own layout is rebuilt; any other layout is the operator's.
    if current is None or not (current / "pyvenv.cfg").is_file():
        raise _Refusal("installed observer is not in a virtual environment")
    if not RELEASE_FORMAT.fullmatch(release):
        raise _Refusal("release cannot name an environment")
    # The previous environment stays: the installed unit runs from it until the refresh succeeds.
    environment = current.parent / release
    python = environment / "bin" / "python"
    # A failed move removes only an environment that this run created.
    created = not os.path.lexists(environment)
    try:
        uv = resolve_uv()
    except RuntimeError:
        # resolve_uv's message is fixed, but only this adapter's own text may reach status output.
        raise _Refusal("uv is not installed") from None
    try:
        # A retry reuses the environment that an interrupted run left; uv pip repairs it.
        _run(
            [uv, "venv", "--allow-existing", "--python", sys.executable, str(environment)],
            timeout=BUILD_TIMEOUT,
        )
        _run(
            [
                uv,
                "pip",
                "install",
                "--refresh-package",
                PYPI_DISTRIBUTION,
                "--python",
                str(python),
                f"{PYPI_DISTRIBUTION}=={release}",
                "--compile-bytecode",
            ],
            timeout=BUILD_TIMEOUT,
        )
        # The new interpreter renders its own units and judges the case file it will run.
        moved = json.loads(
            _run(
                [
                    str(python),
                    "-I",
                    "-m",
                    "evermatter.canary_systemd",
                    "refresh",
                    "--observer-python",
                    str(python),
                ],
                timeout=REFRESH_TIMEOUT,
                check=False,
            ).stdout
        )
        if not isinstance(moved, dict):
            raise _Refusal("refresh gave no result")
    except Exception as error:  # noqa: BLE001 - build and refresh errors can include private paths
        moved = {"state": "unchanged", "failure": "move-failed", "refusal": _refusal_of(error)}
    if created and not _runs_from(python, service_name):
        # The unit does not run from it, so failed moves leave no environments behind.
        try:
            shutil.rmtree(environment)
        except FileNotFoundError:
            pass
        except Exception:  # noqa: BLE001 - a removal failure is reported; the next retry reuses it
            moved["new_environment"] = "removal-failed"
        else:
            moved["new_environment"] = "removed"
    return moved


def uninstall(*, unit_dir: Path | None = None) -> dict:
    directory = unit_dir or unit_directory()
    # An earlier release can have installed the old pair beside the renamed one, so every pair goes.
    for service_name, timer_name in _installed_pairs(directory) or [UNITS]:
        _run(["systemctl", "--user", "disable", "--now", timer_name])
        _run(["systemctl", "--user", "stop", service_name])
        for name in (service_name, timer_name):
            (directory / name).unlink(missing_ok=True)
    _run(["systemctl", "--user", "daemon-reload"])
    return {"state": "absent"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=("install", "refresh", "upgrade", "enable", "status", "uninstall")
    )
    for name in ("observer-python", "environment-file", "cases", "report-file"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--mcp-url")
    # Release boundary: operators' environment files and units that earlier releases wrote and run name the token EXOMEM_MCP_TOKEN; the D5 removal review flips it.
    parser.add_argument("--token-env", default="EXOMEM_MCP_TOKEN")
    parser.add_argument("--interval", type=float, default=300)
    parser.add_argument("--call-timeout", type=float, default=30)
    parser.add_argument("--execution-timeout", type=float, default=120)
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    try:
        if command == "install":
            result = install(**args)
        elif command == "refresh":
            result = refresh(observer_python=args["observer_python"])
        else:
            result = {
                "upgrade": upgrade,
                "enable": enable,
                "status": status,
                "uninstall": uninstall,
            }[command]()
    except Exception as error:  # noqa: BLE001 - configuration, process errors and private values stay local
        result = {
            "state": "unconfigured",
            "failure": "invalid-configuration",
            "refusal": _refusal_of(error),
        }
    print(json.dumps(result, sort_keys=True))
    return (
        # nosemgrep: ep-word-membership -- These are closed observer states, not user vocabulary.
        0 if result["state"] in ("disabled", "scheduled", "healthy-availability", "absent") else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
