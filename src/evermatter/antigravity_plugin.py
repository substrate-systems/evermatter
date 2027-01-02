"""The self-hosted Antigravity plugin: `evermatter install-hook --client antigravity`.

The generator packages an edition without skills, release and connection, as it does for the self-hosted Claude plugin.
This module adds the three and gives the folder to `agy plugin install`. It never writes a key: a connection that needs
one is refused.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import urlsplit

from . import cloud_address, cloud_plugins, setup_wizard
from ._hooks.evermatter_antigravity import CLOUD_INSTALL
from .client_config import (
    McpRoute,
    claude_registrations,
    codex_config_path,
    codex_mcp_entry,
    default_claude_config_path,
)
from .env_compat import canonical_settings, rename_settings
from .package_skills import RELEASE_PLACEHOLDER, release_version

NAME = "evermatter"
_TEMPLATE = cloud_plugins.PACKAGED_EDITION_DIR / "antigravity-server.zip"
_CONNECTION = "mcp_config.json"
_VAULT = "EVERMATTER_VAULT_PATH"
_LIGHT = "EVERMATTER_DISABLE_EMBEDDINGS"
_BY_HAND = "docs/ai-assistant-guide.md has the steps by hand."


class NeedsKey(ValueError):
    """The connection works only with a key, and the plugin folder holds none."""

    def __init__(self, why: str) -> None:
        super().__init__(f"{why} The plugin folder must hold no key, so nothing was installed. {_BY_HAND}")


def installed_folder() -> Path:
    return Path.home() / ".gemini/config/plugins" / NAME


def connection(
    *,
    mcp_url: str | None,
    vault: str | None,
    environ: dict[str, str],
    cwd: Path,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> McpRoute:
    """The named connection, else the one that Claude Code or Codex holds, else the one that `setup` would give them."""

    def local(path: Path, *, light: bool = False) -> McpRoute:
        if not path.is_dir():
            raise ValueError(f"there is no vault folder at {path}. Nothing was installed.")
        return setup_wizard._resolve_client_route(
            mcp_url=None, force_stdio=True, cwd=cwd, environ=environ, which_fn=which_fn,
            vault_path=path, profile="lean" if light else "",
        )  # fmt: skip

    def http(url: str) -> McpRoute:
        route = McpRoute.http(url)
        if urlsplit(cloud_address.moved(route.url)).hostname == urlsplit(cloud_address.MCP_URL).hostname:
            raise ValueError(
                f"{route.url} is Evermatter Cloud, which has a plugin of its own. Install it with "
                f"`{CLOUD_INSTALL.format(release=release_version())}`. Nothing was installed."
            )
        return route

    if mcp_url is not None:
        return http(mcp_url)
    if vault is not None:
        return local(Path(vault).expanduser().resolve())
    # The plugin is for every folder, so only what counts for every folder is taken from Claude Code.
    config = default_claude_config_path(environ)
    held = claude_registrations(config_path=config, project_dir=cwd).get("user") or codex_mcp_entry(codex_config_path())
    if held is None:
        # No `.env` file is read: the folder that this runs in can come from anybody.
        settings = canonical_settings(environ, source="the process environment")
        url, path = settings.get("EVERMATTER_BASE_URL"), settings.get(_VAULT)
        if not url and not path:
            raise ValueError(
                "found no Evermatter connection in Claude Code or Codex. Name one: `--vault PATH` starts the server "
                "for that folder, `--mcp-url URL` connects to a server that runs."
            )
        return http(url) if url else local(Path(path).expanduser().resolve())
    entry = held[1]
    if "url" in entry:
        route = http(entry["url"])
        # The fields that hold a key, or make one, in Claude Code and in Codex.
        for field in ("headers", "headersHelper", "http_headers", "env_http_headers", "bearer_token_env_var"):
            if entry.get(field):
                raise NeedsKey(f"The connection that your other client holds sends a key (`{field}`).")
        return route
    given = entry.get("env") if isinstance(entry.get("env"), dict) else {}
    settings = rename_settings(given)[0]
    if not settings.get(_VAULT):
        raise ValueError(
            "the connection that your other client holds names no vault. Name one: `--vault PATH`, or `--mcp-url URL`."
        )
    if others := sorted(settings.keys() - {_VAULT, _LIGHT}):
        raise NeedsKey(
            f"The connection that your other client holds also gives the server {', '.join(others)}, which can be a key. "
            "`--vault PATH` leaves it out."
        )
    return local(Path(settings[_VAULT]), light=settings.get(_LIGHT) == "1")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):  # noqa: ANN002, ANN202
        return None


def refuses_without_key(url: str) -> bool | None:
    """Whether the server turns a client without a key away and offers it no sign-in. None: it did not answer."""
    ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    local = urlsplit(url).scheme == "http"  # `normalize_mcp_url` admits it for this machine alone
    opener = urllib.request.build_opener(_NoRedirect, *([urllib.request.ProxyHandler({})] if local else []))
    try:
        with opener.open(urllib.request.Request(url, ping, headers), timeout=5):
            return False
    except urllib.error.HTTPError as error:
        return error.code == 401 and "resource_metadata" not in (error.headers.get("WWW-Authenticate") or "")
    except OSError:
        return None


def write(folder: Path, server: Mapping[str, object]) -> None:
    """The whole plugin, with `server` as its connection."""
    release = release_version()
    with zipfile.ZipFile(_TEMPLATE) as template:
        template.extractall(folder)
        for entry in template.namelist():
            if (script := cloud_plugins.own_script(entry)) is not None:
                (folder / entry).write_bytes(script)
    for name in ("plugin.json", "README.md"):
        path = folder / name
        path.write_text(path.read_text("utf-8").replace(RELEASE_PLACEHOLDER, release), "utf-8", newline="\n")
    config = json.loads((folder / _CONNECTION).read_bytes())
    (held,) = config["mcpServers"].values()
    tools = held["tools"]
    held.clear()
    held.update(server, tools=tools)
    (folder / _CONNECTION).write_bytes(cloud_plugins._json_bytes(config))
    cloud_plugins.write_antigravity_skills(folder / "skills", release)


def _server(route: McpRoute) -> dict[str, object]:
    if route.transport == "http":
        return {"serverUrl": route.url}
    return {"command": route.command[0], "args": list(route.command[1:]), "env": dict(route.env or {})}


def install(route: McpRoute, *, run_fn=subprocess.run, which_fn: Callable[[str], str | None] = shutil.which) -> dict:  # noqa: ANN001
    agy = which_fn("agy")
    if agy is None:
        raise FileNotFoundError("`agy` is not on the PATH. Install the Antigravity CLI first. Nothing was changed.")
    answered = None
    if route.url is not None:
        refused = refuses_without_key(route.url)
        if refused:
            raise NeedsKey(f"The server at {route.url} turns a client without a key away.")
        answered = refused is not None
    with tempfile.TemporaryDirectory(prefix="evermatter-antigravity-") as made:
        folder = Path(made) / NAME
        write(folder, _server(route))
        try:
            done = run_fn(
                [agy, "plugin", "install", str(folder)],
                capture_output=True, text=True, timeout=120, check=False, stdin=subprocess.DEVNULL,
            )  # fmt: skip
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("`agy plugin install` did not end within two minutes.") from error
    report = check()
    if done.returncode or not report["success"]:
        said = (done.stderr or done.stdout or "").strip()[-500:]
        raise RuntimeError(f"`agy plugin install` did not install the plugin. {said or report['outcome']}")
    return {**report, "outcome": f"Installed Evermatter {report['installed']} in Antigravity.", "server_answered": answered}


def check() -> dict:
    """Compare the installed plugin with the one that this package makes. It keeps the installed connection."""
    folder, release = installed_folder(), release_version()
    report = {"client": "antigravity", "plugin": str(folder), "package": release, "installed": None, "differs": []}

    def outcome(text: str) -> dict:
        # nosemgrep: ep-lexical-intent -- `ok` is this function's own closed value, never a person's words.
        return {**report, "success": text == "ok", "outcome": text}

    try:
        manifest = json.loads((folder / "plugin.json").read_bytes())
        config = json.loads((folder / _CONNECTION).read_bytes())
        (server,) = config["mcpServers"].values()
        report["installed"] = manifest["version"]
        report["connection"] = server.get("serverUrl") or rename_settings(server.get("env") or {})[0].get(_VAULT)
        for name in server.keys() - {"tools"}:  # a person can have written a key here: copy it nowhere
            del server[name]
    except FileNotFoundError:
        return outcome("The plugin is not installed.")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return outcome("The plugin's files are damaged.")
    with tempfile.TemporaryDirectory(prefix="evermatter-antigravity-") as made:
        write(Path(made), {})
        for path in sorted(Path(made).rglob("*")):
            name = path.relative_to(made).as_posix()
            if name == _CONNECTION:
                same = json.loads(path.read_bytes()) == config
            else:
                same = path.is_dir() or _same(path, folder / name)
            if not same:
                report["differs"].append(name)
    if "hooks.json" in report["differs"] and "--self-hosted" not in (folder / "hooks.json").read_text("utf-8", "replace"):
        return outcome("Another edition of the plugin is installed, such as the one for Evermatter Cloud.")
    if report["differs"]:
        return outcome(f"{len(report['differs'])} files of the plugin differ from this package.")
    return outcome("ok")


def _same(made: Path, installed: Path) -> bool:
    try:
        return made.read_bytes() == installed.read_bytes()
    except OSError:
        return False
