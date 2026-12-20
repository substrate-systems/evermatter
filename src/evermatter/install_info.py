"""Cheap, non-secret CLI and managed-service install identity.

This module is intentionally dependency-light.  ``evermatter --version`` must work
in a lean uv-tool environment without importing optional model/media packages,
and it must be useful when that lean command fronts a separately managed full
service installation.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import stat
import subprocess
import sys
from importlib.metadata import Distribution, PackageNotFoundError, distribution
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

_MANIFEST_ENV = "EVERMATTER_MANAGED_INSTALL_MANIFEST"
_VALID_PROFILES = frozenset({"lean", "hybrid", "standard", "media"})
_VALID_ROUTES = frozenset({"direct", "service"})
#: The distribution names this package installs under, primary first. One build
#: is published under both names during the rename's compatibility window
#: (openspec rename-to-evermatter D3). Every lookup by distribution name reads
#: this tuple, in-process and in the probes that run in another interpreter.
DISTRIBUTION_NAMES = ("evermatter", "exomem")


def installed_distribution() -> Distribution:
    """The installed distribution of this package, under whichever name installed it.

    Raises ``PackageNotFoundError`` when no name in ``DISTRIBUTION_NAMES`` is installed.
    """
    for name in DISTRIBUTION_NAMES:
        try:
            return distribution(name)
        except PackageNotFoundError:
            continue
    raise PackageNotFoundError(DISTRIBUTION_NAMES[0])


def installed_version() -> str:
    """The installed release; raises ``PackageNotFoundError`` when none is installed."""
    return installed_distribution().version


def distribution_probe(variable: str, lookup: Literal["version", "distribution"] = "version") -> str:
    """Python source that binds ``variable`` in another interpreter, or binds None.

    The target interpreter may run another release, so the probe reads only
    ``importlib.metadata`` and imports nothing from this package.
    """
    return (
        "import importlib.metadata as _metadata\n"
        f"{variable} = None\n"
        f"for _name in {DISTRIBUTION_NAMES!r}:\n"
        "    try:\n"
        f"        {variable} = _metadata.{lookup}(_name)\n"
        "        break\n"
        "    except _metadata.PackageNotFoundError:\n"
        "        continue\n"
    )


def _package_version() -> str:
    try:
        return installed_version()
    except Exception:  # noqa: BLE001 - version reporting must not crash
        return "unknown"


def _install_source() -> str:
    """Classify the distribution without resolving git or importing extras."""
    try:
        dist = installed_distribution()
    except Exception:  # noqa: BLE001 - metadata may be partially installed
        return "unknown"
    try:
        raw = dist.read_text("direct_url.json")
        if raw and json.loads(raw).get("dir_info", {}).get("editable"):
            return "editable"
    except Exception:  # noqa: BLE001 - malformed metadata is non-fatal
        return "unknown"
    return "wheel"


def editable_project_root_status() -> tuple[Path | None, str | None]:
    """Return a validated editable root or the reason editable metadata is unusable."""
    try:
        raw = installed_distribution().read_text("direct_url.json")
    except Exception:  # noqa: BLE001 - missing metadata cannot establish an editable root
        return None, "installation metadata is unavailable"
    if not raw:
        return None, None
    try:
        direct_url = json.loads(raw or "")
    except (TypeError, json.JSONDecodeError):
        return None, "direct_url.json is malformed"
    if not isinstance(direct_url, dict):
        return None, "direct_url.json is malformed"
    dir_info = direct_url.get("dir_info")
    if dir_info is not None and not isinstance(dir_info, dict):
        return None, "direct_url.json has malformed dir_info"
    if not isinstance(dir_info, dict) or not dir_info.get("editable"):
        return None, None
    try:
        parsed = urlsplit(direct_url.get("url", ""))
        if (
            parsed.scheme != "file"
            or parsed.netloc not in {"", "localhost"}
            or parsed.query
            or parsed.fragment
        ):
            return None, "editable direct_url.json does not name a local file URL"
        root = Path(url2pathname(unquote(parsed.path))).resolve()
        required = (root / "pyproject.toml", root / "uv.lock")
        if not root.is_dir() or not all(path.is_file() for path in required):
            return None, "editable project root, pyproject.toml, or uv.lock is unavailable"
        return root, None
    except Exception:  # noqa: BLE001 - metadata is an untrusted diagnostic input
        return None, "editable direct_url.json is invalid"


def editable_project_root() -> Path | None:
    """Return the validated local project root recorded by an editable install."""
    return editable_project_root_status()[0]


def managed_manifest_path() -> Path:
    override = os.environ.get(_MANIFEST_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA", "").strip()
        if root:
            return Path(root) / "Exomem" / "managed-install.json"
        return Path.home() / "AppData" / "Local" / "Exomem" / "managed-install.json"
    # imported here: `--version` stays dependency-light until it needs this path
    machine_paths = importlib.import_module(".machine_paths", __package__)
    install = machine_paths.installer()
    assert install is not None  # the Windows branch returned above
    return install.config_root / "managed-install.json"


def _manifest() -> tuple[dict[str, Any], str]:
    path = managed_manifest_path()
    if not path.is_file():
        return {}, "absent"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}, "invalid"
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        return {}, "unsupported"
    return value, "ready"


def managed_vault_root() -> Path | None:
    """The vault root that the installer recorded for the managed service, if any.

    `report()` never shows it: that surface stays free of vault locations.
    """
    manifest, status = _manifest()
    value = _safe_string(manifest.get("vault_root")) if status == "ready" else None
    return Path(value) if value is not None and Path(value).is_absolute() else None


def configured_local_profile() -> str | None:
    manifest, status = _manifest()
    value = _safe_string(manifest.get("cli_profile")) if status == "ready" else None
    return value if value in _VALID_PROFILES else None


def persist_local_profile(profile: str) -> Path:
    """Atomically merge a selected local profile into a schema-v1 manifest."""
    if profile not in _VALID_PROFILES:
        raise ValueError(f"unknown local profile: {profile!r}")
    path = managed_manifest_path()
    manifest, status = _manifest()
    if status not in {"absent", "ready"}:
        raise ValueError(f"cannot update {path}: existing managed-install manifest is {status}")
    data = dict(manifest) if status == "ready" else {"schema_version": 1}
    data["cli_profile"] = profile
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if path.exists():
        os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
    os.replace(temporary, path)
    return path


def _safe_string(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _safe_service_target(value: Any) -> str | None:
    target = _safe_string(value)
    if target is None:
        return None
    try:
        parsed = urlsplit(target)
        hostname = parsed.hostname
        _ = parsed.port  # Validate a present port before exposing the original value.
    except ValueError:
        return None
    if (
        parsed.geturl() != target
        or parsed.scheme not in {"http", "https"}
        or hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        return None
    return target


def report() -> dict[str, Any]:
    """Return the stable local report, whitelisting every manifest field.

    Unknown manifest fields are ignored so a future installer can never make
    this surface echo credentials, vault locations, or user-authored content.
    """
    package_version = _package_version()
    manifest, status = _manifest()
    service_version = _safe_string(manifest.get("service_version"))
    service_profile = _safe_string(manifest.get("service_profile"))
    if service_profile not in _VALID_PROFILES:
        service_profile = None
    target = _safe_service_target(manifest.get("service_target"))
    local_profile = os.environ.get("EVERMATTER_PROFILE", "").strip()
    if local_profile not in _VALID_PROFILES:
        local_profile = _safe_string(manifest.get("cli_profile")) or "lean"
    if local_profile not in _VALID_PROFILES:
        local_profile = "lean"
    route = _safe_string(manifest.get("cli_route")) or "direct"
    if route not in _VALID_ROUTES:
        route = "direct"
    return {
        "version": package_version,
        "python_executable": sys.executable,
        "install_source": _install_source(),
        "local_profile": local_profile,
        "managed_service_version": service_version,
        "managed_service_profile": service_profile,
        "managed_service_target": target,
        "effective_route": route,
        "version_match": (
            package_version == service_version if service_version is not None else None
        ),
        "manifest_status": status,
    }


def print_version(*, as_json: bool) -> int:
    identity = report()
    if as_json:
        print(json.dumps(identity, ensure_ascii=False))
    else:
        print(f"evermatter {identity['version']}")
    return 0


def package_identity(package_mode: str, *, role: str) -> dict:
    import hashlib
    import subprocess

    try:
        package = importlib.import_module("evermatter")
    except ModuleNotFoundError as error:
        if error.name != "evermatter":
            raise
        package = importlib.import_module("exomem")  # a target from before the rename
    origin = Path(package.__file__).resolve()
    member = f"{origin.parent.name}/__init__.py"
    dist = installed_distribution()
    # An environment can hold metadata under both names; the identity is the one
    # that owns the imported package.
    for name in DISTRIBUTION_NAMES:
        try:
            candidate = distribution(name)
        except PackageNotFoundError:
            continue
        if Path(candidate.locate_file(member)).resolve() == origin:
            dist = candidate
            break
    installed_origin = Path(dist.locate_file(member)).resolve()
    direct_url = json.loads(dist.read_text("direct_url.json") or "{}")
    installed = origin == installed_origin and not direct_url.get("dir_info", {}).get("editable")
    if package_mode == "installed" and not installed:
        raise ValueError("non-editable installed package required")
    revision = direct_url.get("vcs_info", {}).get("commit_id")
    if package_mode == "source":
        result = subprocess.run(
            ["git", "-C", str(origin.parent), "rev-parse", "HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
        revision = result.stdout.strip() if result.returncode == 0 else None
    return {
        "mode": package_mode,
        "version": package.__version__,
        "distribution_version": dist.version,
        "origin": "non-editable-distribution" if installed else "source-tree",
        "origin_sha256": hashlib.sha256(str(origin).encode()).hexdigest(),
        "source_revision": revision,
        "role": role,
    }


def release_lock(profile: str, uv: str = "uv") -> Path | None:
    """Locate the installed profile through RECORD, even before dependencies are present."""
    found: dict[str, Path] = {}
    for entry in installed_distribution().files or ():
        for extension in ("toml", "txt"):
            if entry.name == f"pylock.{profile}.{extension}":
                path = Path(entry.locate())
                if not path.is_file():
                    raise FileNotFoundError(f"reinstall the release to restore {entry.name}")
                found[extension] = path
    # A pylock names download URLs directly, including the pinned CUDA torch, which only
    # its own index serves. The hashed export carries no index, so it suits only an
    # operator's mirror, and only one that actually serves every pin.
    hashed = found.get("txt")
    if hashed is not None and _reads_beyond_pypi(uv):
        if _resolves(uv, hashed):
            return hashed
        # uv's own message can carry an index URL with credentials, and the lock lives in a scratch venv
        # that is gone by the time anyone reads this, so name what to change, not a command to run.
        print(
            "the release's hashed lock does not resolve through the configured package sources; installing"
            " with direct download URLs. To install from the hashed lock, make those sources serve every"
            " file that the release pins.",
            file=sys.stderr,
        )
    return found.get("toml")


def install_native(uv: str, package: str) -> None:
    """Install the optional binary from this index release's installed lock."""
    failure = "Optional native companion installation did not complete."
    try:
        dist = distribution(package)
        # A local artifact or editable checkout carries its own provenance.
        if dist.read_text("direct_url.json") is not None:
            return
        entry = next((
            entry for entry in dist.files or ()
            if entry.as_posix() == "evermatter/_release_lock/pylock.native.txt" and entry.hash is not None
        ), None)
        if entry is None:
            return
        path = Path(entry.locate())
        # The release format permits one exact pin and SHA-256 hashes, with no index options or URLs.
        source = path.read_text(encoding="utf-8").replace("\\\n", " ")
        pins = [line.split() for line in source.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        if len(pins) != 1 or len(pins[0]) < 2 or pins[0][0] != f"evermatter-native=={dist.version}" or any(
            re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", digest) is None for digest in pins[0][1:]
        ):
            print("Optional native companion lock is invalid.", file=sys.stderr)
            return
        # An already installed version cannot prove it came from one of the locked wheels.
        result = subprocess.run(
            [uv, "pip", "install", "--only-binary=:all:", "--no-deps", "--require-hashes",
             "--reinstall-package", "evermatter-native", "-r", str(path), "--python", sys.executable],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=60, check=False,
        )
        if result.returncode:
            print(failure, file=sys.stderr)
    except PackageNotFoundError:
        return
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        print(failure, file=sys.stderr)


def _uv(uv: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    # The probes judge this interpreter, the one the install targets.
    return subprocess.run(
        [uv, "pip", *arguments, "--python", sys.executable], input="", capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False,
    )


def _reads_beyond_pypi(uv: str) -> bool:
    """Whether uv, configured as the install will run it, reads packages from anywhere but PyPI.

    uv reports its effective indexes and find-links from every source it reads (uv.toml,
    UV_INDEX, UV_DEFAULT_INDEX and the rest), so this never re-implements uv's
    configuration. The report reads no network and carries URLs with any credentials, so
    they stay in this process.
    """
    result = _uv(uv, "compile", "-", "--no-deps", "--emit-index-url", "--emit-find-links", "--no-header",
                 "--quiet", "--offline")
    if result.returncode != 0:
        raise RuntimeError("uv could not report its package sources; run `uv pip compile --emit-index-url` to see why")
    # uv writes each source as one requirements-file option line.
    for line in result.stdout.splitlines():
        option, _, value = line.partition(" ")
        if option == "--find-links":
            return True
        if option in {"--index-url", "--extra-index-url"} and urlsplit(value.strip()).hostname != "pypi.org":
            return True
    return False


def _resolves(uv: str, lock: Path) -> bool:
    """Whether every pin of the hashed export resolves through the operator's sources."""
    return _uv(uv, "install", "--dry-run", "--no-deps", "--require-hashes", "--requirements", str(lock)).returncode == 0


if __name__ == "__main__":
    # Run in the target interpreter, which can predate lock support.
    if sys.argv[1] == "install-native":
        install_native(sys.argv[2], sys.argv[3])
    else:
        print(release_lock(sys.argv[1], *sys.argv[2:3]) or "")
