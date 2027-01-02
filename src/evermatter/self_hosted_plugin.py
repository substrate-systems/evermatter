"""Serve the one-upload Claude plugin for one self-hosted Evermatter server.

claude.ai cannot ask a plugin for a server address, so each self-hosted server
serves its own plugin. The generator packages a server edition whose connection
points at a placeholder origin and whose release is a placeholder; this module
fills in the server's origin and installed release, names the plugin after its
host and adds the installed skills.
"""

from __future__ import annotations

import functools
import io
import json
import zipfile
from urllib.parse import urlsplit

from .cloud_plugins import (
    PACKAGED_EDITION_DIR,
    _json_bytes,
    _validate_claude_manifest,
    own_script,
    server_plugin_name,
    skill_files,
    zip_entry,
)
from .package_skills import release_version

ROUTE = "/claude-plugin.zip"
_TEMPLATE = PACKAGED_EDITION_DIR / "claude-server.zip"
_MANIFEST = ".claude-plugin/plugin.json"
_CONNECTION = ".mcp.json"
_README = "README.md"
_HOOKS = "hooks/hooks.json"


def _origin(base_url: str) -> str:
    origin = base_url.strip().rstrip("/")
    parts = urlsplit(origin)
    if (
        parts.scheme not in ("https", "http")
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise ValueError(
            f"expected the server's public origin, such as https://kb.example.com: {base_url!r}"
        )
    return origin


def archive_filename(base_url: str) -> str:
    return f"{server_plugin_name(_origin(base_url))}.zip"


def build(base_url: str) -> bytes:
    """Return the plugin archive that connects Claude to the server at ``base_url``."""
    stat = _TEMPLATE.stat()
    return _build(_origin(base_url), release_version(), stat.st_mtime_ns, stat.st_size)


# The archive depends on the origin, the release, the installed template and the installed
# skills. An upgrade changes the release. A development server that runs from a checkout serves
# an edited skill only after a restart.
@functools.lru_cache(maxsize=4)
def _build(origin: str, release: str, mtime_ns: int, size: int) -> bytes:  # noqa: ARG001
    host = urlsplit(origin).netloc
    with zipfile.ZipFile(_TEMPLATE) as template:
        connection = json.loads(template.read(_CONNECTION))
        (server,) = connection["mcpServers"].values()
        placeholder = urlsplit(server["url"]).netloc
        server["url"] = f"{origin}/mcp"
        manifest = json.loads(template.read(_MANIFEST))
        template_name = manifest["name"]
        manifest.update(
            name=server_plugin_name(origin),
            version=release,
            description=manifest["description"].replace(placeholder, host),
        )
        _validate_claude_manifest(manifest)
        # The hooks name the plugin's own tools (`cloud_plugins._write_hooks`), and the client builds those from its name.
        hooks = template.read(_HOOKS).decode("utf-8")
        personalised = {
            _HOOKS: hooks.replace(f"mcp__plugin_{template_name}_", f"mcp__plugin_{manifest['name']}_").encode(),
            _CONNECTION: _json_bytes(connection),
            _MANIFEST: _json_bytes(manifest),
            _README: template.read(_README).decode("utf-8").replace(placeholder, host).encode(),
        }
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for info in template.infolist():
                archive.writestr(info, personalised.get(info.filename) or own_script(info.filename) or template.read(info))
            for relative, content in skill_files(release).items():
                archive.writestr(zip_entry(f"skills/{relative}"), content)
    return output.getvalue()
