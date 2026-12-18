"""The stamp `install-hook` leaves beside the hook scripts.

A hook is a copy of this package's script, so it only ever knows the release that copied it.
The stamp records that release and how to upgrade this install, per settings file, so the
standalone retrieve hook can tell a session once that the service it talks to has moved on.
`openspec/changes/report-stale-hooks` holds the decisions. The hook reads the file with the
standard library only; its mirror of the names below is pinned by `tests/test_hook_stamp.py`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from . import client_config, install_info

STAMP_NAME = "evermatter-hook-stamp.json"
STAMP_MAX_BYTES = 64 * 1024
SCHEMA_VERSION = 1


def settings_key(settings_path: Path | str) -> str:
    """The absolute settings path an entry is keyed by. The hook computes the same string."""
    return os.path.abspath(os.path.expanduser(str(settings_path)))


def _registration_file(client: str, profile: Path) -> Path:
    """Where this profile's client keeps its MCP registrations.

    Claude Code keeps the default profile's in `~/.claude.json` and any other profile's beside
    its settings. The caller's `CLAUDE_CONFIG_DIR` names the caller's profile, not the one
    `--settings` names, so it is never read here.
    """
    if client == "codex":
        return profile / "config.toml"
    if profile == Path(os.path.abspath(Path.home() / ".claude")):
        return Path.home() / ".claude.json"
    return profile / ".claude.json"


def health_url(client: str, settings_path: Path | str) -> str | None:
    """The `/health` URL of the service this profile's Evermatter registration names, or None.

    None for a profile with no registration, a stdio server, or a URL that `normalize_mcp_url`
    refuses: the hook then has nothing to ask and stays silent.
    """
    profile = Path(settings_key(settings_path)).parent
    try:
        registration = _registration_file(client, profile)
        if client == "codex":
            found = client_config.codex_mcp_entry(registration)
        else:
            found = client_config.server_entry(
                client_config.read_json_object(registration).get("mcpServers")
            )
        if found is None:
            return None
        origin = urlsplit(client_config.normalize_mcp_url(found[1].get("url")))
    except (OSError, RuntimeError, ValueError):
        return None
    return urlunsplit((origin.scheme, origin.netloc, "/health", "", ""))


def _canonical(name: str) -> str:
    return name.lower().replace("_", "-").replace(".", "-")


def _is_this_package(name: object) -> bool:
    return isinstance(name, str) and _canonical(name) in install_info.DISTRIBUTION_NAMES


def _uv_tool_route(prefix: Path) -> dict:
    """A uv tool's route, from its receipt: the tool, its extras and every `--with` requirement.

    Only requirements and entry points can be restated by a plain pinned install. A requirement that
    names a source (git, URL, path), or any other receipt key (a pinned `python`, `[tool.options]`
    such as an index URL, constraints, overrides), gives `unknown` rather than a command that would
    drop it.
    """
    try:
        tool = tomllib.loads((prefix / "uv-receipt.toml").read_text(encoding="utf-8"))["tool"]
        # nosemgrep: ep-word-set -- the receipt keys uv's format fixes that a plain pinned install restates
        if set(tool) - {"requirements", "entrypoints"}:
            return {"kind": "unknown"}
        requirements = tool["requirements"]
        package, extras, extra_requirements = None, [], []
        for requirement in requirements:
            # nosemgrep: ep-word-set -- the requirement keys uv's receipt format fixes that this can restate
            if set(requirement) - {"name", "extras", "specifier"}:
                return {"kind": "unknown"}
            text = (
                requirement["name"]
                + (f"[{','.join(requirement['extras'])}]" if requirement.get("extras") else "")
                + requirement.get("specifier", "")
            )
            if package is None and _is_this_package(requirement["name"]):
                package, extras = requirement["name"], list(requirement.get("extras", []))
            else:
                extra_requirements.append(text)
    except (OSError, ValueError, KeyError, TypeError):
        return {"kind": "unknown"}
    if package is None:
        return {"kind": "unknown"}
    return {"kind": "uv-tool", "package": package, "extras": extras, "with": extra_requirements}


def _pipx_route(prefix: Path) -> dict:
    """A pipx venv's route. Extras, a source or injected packages that `pipx install --force`
    would drop give `unknown`."""
    try:
        metadata = json.loads((prefix / "pipx_metadata.json").read_text(encoding="utf-8"))
        main = metadata["main_package"]
        package = main["package"]
        plain = (
            _is_this_package(package)
            and main["package_or_url"] == package
            and not main.get("pip_args")
            and not metadata.get("injected_packages")
        )
    except (OSError, ValueError, KeyError, TypeError):
        return {"kind": "unknown"}
    return {"kind": "pipx", "package": package} if plain else {"kind": "unknown"}


def detect_route() -> dict:
    """How to upgrade the install this interpreter runs, as the data the hook prints a command from.

    Managed first: a machine that hosts the service is already on the service's release, so its
    refresh is only `install-hook`. No interpreter is recorded: each managed release lives in its
    own `releases/<id>` venv that the next upgrade prunes, and the launcher venv is never
    replaced, so no stored interpreter path keeps naming the current release. The command the
    hook prints, `evermatter install-hook`, is the managed CLI that `scripts/upgrade.sh` keeps at
    the service's release. Then an editable checkout, a uv tool, a pipx venv, a plain wheel in a
    venv that has pip, else unknown.
    """
    identity = install_info.report()
    if identity["manifest_status"] == "ready" and identity["managed_service_version"]:
        return {"kind": "managed"}
    source = install_info._install_source()
    if source == "editable":
        root = install_info.editable_project_root()
        return {
            "kind": "editable",
            "python": sys.executable,
            **({"checkout": str(root)} if root else {}),
        }
    prefix = Path(sys.prefix)
    if (prefix / "uv-receipt.toml").exists():
        return _uv_tool_route(prefix)
    if (prefix / "pipx_metadata.json").exists():
        return _pipx_route(prefix)
    # `pip install --upgrade` is only a safe command in a venv that has pip: outside one it hits
    # the system site (often externally managed), and a venv without pip has no `-m pip`.
    if source == "wheel" and sys.prefix != sys.base_prefix and importlib.util.find_spec("pip"):
        return {
            "kind": "pip",
            "python": sys.executable,
            "package": install_info.installed_distribution().metadata["Name"],
        }
    return {"kind": "unknown"}


def _read_profiles(directory: Path) -> dict:
    """The entries already stamped here. A missing, oversized or foreign-schema file gives none:
    the stamp holds facts the next install re-derives, so it is rewritten, not repaired."""
    from ._hooks import evermatter_continuation_checkpoint as safe

    try:
        document = json.loads(safe.read_nudge_file(directory / STAMP_NAME, STAMP_MAX_BYTES))
    except (FileNotFoundError, ValueError):
        return {}
    if not isinstance(document, dict) or document.get("schema_version") != SCHEMA_VERSION:
        return {}
    profiles = document.get("profiles")
    return dict(profiles) if isinstance(profiles, dict) else {}


def record(
    hook_dir: Path,
    settings_path: Path,
    *,
    client: str,
    activation_mode: str | None,
    hook_home: Path,
) -> dict:
    """Write or merge this install's entry, keyed by its absolute settings path.

    Atomic and private through the hook state writer, like the other hook files. Other
    profiles' entries stay. Raises `OSError` when the directory or file is unsafe; the caller
    turns that into a warning because a missing stamp costs a reminder, never the install.
    """
    from ._hooks import evermatter_continuation_checkpoint as safe

    hook_dir = Path(hook_dir)
    entry: dict = {
        "version": install_info.installed_version(),
        "route": detect_route(),
        "client": client,
        "hook_dir": settings_key(hook_dir),
        "settings": settings_key(settings_path),
    }
    url = health_url(client, settings_path)
    if url:
        entry["health_url"] = url
    # The hook finds its entry by its hook home when `--hook-home` is not the settings file's directory.
    entry["hook_home"] = settings_key(hook_home)
    if activation_mode:
        entry["activation_mode"] = activation_mode
    profiles = _read_profiles(hook_dir)
    profiles[entry["settings"]] = entry
    document = {"schema_version": SCHEMA_VERSION, "profiles": profiles}
    safe.write_nudge_file(
        hook_dir / STAMP_NAME, json.dumps(document, indent=2, sort_keys=True).encode("utf-8")
    )
    return entry
