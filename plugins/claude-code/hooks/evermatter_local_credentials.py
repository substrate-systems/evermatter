"""Local-service credentials for self-hosted hooks, never shipped in Cloud archives.

The local installer deploys this module beside the canonical hook scripts. The
retrieve and capture hooks load it for their REST and loopback transports. In
every activation mode, native MCP included, the retrieve hook also loads it for the
one credential-free `/health` read of its stale-hooks check. A missing copy reads
as "no credential configured" and that check stays silent.

This module owns every read of a credential from the user's machine and every
request that carries one, plus `get`, the one request that carries none. A hook
receives a `Lane`, an opaque route that sends the authenticated request for a URL
and body, and never holds the secret or opens a connection itself.

Sources, in the order a lane resolves them:

- `EVERMATTER_LOCAL_TOKEN_FILE` names a local client token (`evermatter auth
  issue-local`). With a local port (`EVERMATTER_LOCAL_PORT`, else the managed
  install's `service.env`) it yields the `local` lane: the managed service's
  local listener on `127.0.0.1`.
- `EVERMATTER_REST_API_KEY` in the environment, else the same name in the managed
  install's `service.env` (`EVERMATTER_SERVICE_ENV` overrides its path), yields the
  `rest` lane against the hook's configured REST origin.

A key read from `service.env` travels only to loopback: an `EVERMATTER_HOST` that
points anywhere else yields no `rest` lane for it, so the hook cannot become the
primitive that posts a key it lifted off disk, plus the prompt, to another host.
A key the user exported into the environment keeps its configured host, since
the user placed both variables.
"""

from __future__ import annotations

import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator, Mapping, MutableMapping
from pathlib import Path

# The loopback spellings fixed by the network standards, not a vocabulary a user extends.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open_request(request: urllib.request.Request, timeout: float):
    """Open `request` with no proxy and no redirect, so the credential reaches only its own URL."""
    handlers: list[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({}), _NoRedirect()]
    if request.type == "http":
        # The opener reads the machine's certificates even for an address without TLS, which costs part of the short
        # wait before a prompt. This context trusts none, so it could only refuse a TLS address.
        handlers.append(urllib.request.HTTPSHandler(context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def get(url: str, timeout: float, max_bytes: int) -> tuple[int, bytes]:
    """One GET that carries no credential, with no redirect, for the unauthenticated `/health`.

    It lives here because this is the one hook-side module that opens a network connection, and
    the one the Cloud archive omits. An HTTP error status returns with an empty body; a
    transport failure raises.
    """
    # Bot filters in front of a service commonly refuse urllib's default user agent, so the request names its client.
    request = urllib.request.Request(url, headers={"User-Agent": "evermatter-hooks"})
    try:
        # A loopback service goes direct, as an environment proxy cannot reach it; a remote one keeps that proxy.
        handlers = [urllib.request.ProxyHandler({})] if urllib.parse.urlsplit(url).hostname in LOOPBACK_HOSTS else []
        with urllib.request.build_opener(*handlers, _NoRedirect()).open(request, timeout=timeout) as response:
            return response.getcode(), response.read(max_bytes)
    except urllib.error.HTTPError as error:
        return error.code, b""


class Lane:
    """One credentialed route to the managed service.

    `origin` is the base URL the lane fixes (`local`), or `None` when the hook's
    configured REST origin applies (`rest`).
    """

    __slots__ = ("name", "origin", "_token")

    def __init__(self, name: str, origin: str | None, token: str) -> None:
        self.name = name
        self.origin = origin
        self._token = token

    def __repr__(self) -> str:
        return f"Lane({self.name!r})"  # never the token: tracebacks and logs print this

    def request(self, url: str, body: bytes, headers: Mapping[str, str] | None = None) -> urllib.request.Request:
        """The authenticated JSON POST for `url`, with any `headers` the call names added.

        The credential and content type are set last, so a caller's header cannot replace them.
        """
        return urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                **(headers or {}),
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._token}",
            },
        )

    def post(
        self, url: str, body: bytes, timeout: float, headers: Mapping[str, str] | None = None
    ) -> tuple[int, bytes]:
        """Send the authenticated JSON POST and return its status and body.

        An HTTP error status returns with an empty body; a transport failure raises.
        """
        try:
            with _open_request(self.request(url, body, headers), timeout=timeout) as response:
                return response.getcode(), response.read()
        except urllib.error.HTTPError as error:
            return error.code, b""


def _rename_aliases(environ: MutableMapping[str, str]) -> list[str]:
    """Rename each alias name in `environ` into its EVERMATTER_ name and remove the alias names.

    Copy of `evermatter.env_compat.rename_settings` for a hook, which cannot import the
    package; `tests/test_setting_names_in_step.py` keeps the copy in step. EXOMEM_X then
    KB_MCP_X fills EVERMATTER_X only when it is unset. Returns the EXOMEM_ names whose
    value differs from a set EVERMATTER_ name. This hook reads one credential, and a conflict
    over it is unclear which credential to send, so its caller treats every conflict as a refusal.
    """
    conflicts: list[str] = []
    for prefix in ("EXOMEM_", "KB_MCP_"):  # the product's closed naming history
        for name in [name for name in environ if name.startswith(prefix)]:
            value = environ.pop(name)
            canonical = "EVERMATTER_" + name[len(prefix) :]
            if canonical not in environ:
                environ[canonical] = value
            elif prefix == "EXOMEM_" and environ[canonical] != value:
                conflicts.append(name)
    return conflicts


def _posix_install(name: str, platform: str) -> tuple[Path, Path, Path]:
    """Mirror of `evermatter.install_names.posix_install`: unit, config root and default service root."""
    home = Path.home()
    config_text = os.environ.get("XDG_CONFIG_HOME", "").strip()
    data_text = os.environ.get("XDG_DATA_HOME", "").strip()
    config_base = Path(config_text) if config_text else home / ".config"
    data_base = Path(data_text) if data_text else home / ".local" / "share"
    if platform == "Darwin":
        config_root = home / "Library" / "Application Support" / name.capitalize()
        return home / "Library" / "LaunchAgents" / f"com.{name}.plist", config_root, config_root / "service"
    return (
        config_base / "systemd" / "user" / f"{name}.service",
        config_base / name,
        data_base / name / "service",
    )


def _unlinked(path: Path) -> bool:
    return os.path.lexists(path) and not path.is_symlink() and not path.parent.is_symlink()


def _installer_name(platform: str) -> str:
    """Mirror of `evermatter.install_names.posix_name`, anchored on the installed unit."""
    new_unit, _, _ = _posix_install("evermatter", platform)
    old_unit, old_config, old_service = _posix_install("exomem", platform)
    if os.path.lexists(new_unit):
        return "evermatter"
    if os.path.lexists(old_unit):
        return "exomem"
    if _unlinked(old_config / "service.env") or _unlinked(old_service):
        return "exomem"
    return "evermatter"


def service_env_path(platform: str | None = None) -> Path | None:
    explicit = os.environ.get("EVERMATTER_SERVICE_ENV", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    if os.name == "nt":
        return None
    # Release boundary: this hook can be copied by one release while the service installer was written by another.
    platform = platform or ("Darwin" if sys.platform == "darwin" else "Linux")
    _, config_root, _ = _posix_install(_installer_name(platform), platform)
    return config_root / "service.env"


def service_env_value(name: str, path: Path | None) -> str:
    """Read the last dotenv value of each name, as python-dotenv does, keeping the install's quoting.

    The file's EXOMEM_ and KB_MCP_ names fill an unset EVERMATTER_ name. When the file sets
    EXOMEM_X and EVERMATTER_X to different values it returns nothing: it never picks one.
    """
    status, value = service_env_lookup(name, path)
    return value if status == "set" else ""


def service_env_lookup(name: str, path: Path | None) -> tuple[str, str]:
    """`service_env_value` with its outcome: `set`, `absent`, `unreadable` or `conflict`, and the value when set.

    A caller that must fail closed tells an unreadable file and disagreeing spellings apart from
    an absent value; `service_env_value` folds all three into "" for the hooks, which fail softly.
    """
    if path is None:
        return "absent", ""
    try:
        text = path.read_text(encoding="utf-8").lstrip("\ufeff")
    except FileNotFoundError:
        return "absent", ""
    except Exception:  # noqa: BLE001 — hooks must fail softly; the caller decides what unreadable means
        return "unreadable", ""
    found: dict[str, str] = {}
    for candidate in (
        name,
        *(prefix + name[len("EVERMATTER_") :] for prefix in ("EXOMEM_", "KB_MCP_")),
    ):
        for line in text.splitlines():
            match = re.match(rf"^\s*{re.escape(candidate)}\s*=\s*(.*)$", line)
            if not match:
                continue
            value = match.group(1).strip()
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            elif len(value) >= 2 and value[0] == value[-1] == "'":
                value = value[1:-1]
            found[candidate] = value.strip()
    if _rename_aliases(found):
        return "conflict", ""
    return ("set", found[name]) if name in found else ("absent", "")


def rest_key() -> tuple[str, str]:
    """Return the key and its origin without logging either."""
    key = os.environ.get("EVERMATTER_REST_API_KEY", "").strip()
    if key:
        return key, "env"
    key = service_env_value("EVERMATTER_REST_API_KEY", service_env_path())
    return (key, "file") if key else ("", "")


def local_port() -> int | None:
    """The managed service's local listener port: this env, else `service.env`."""
    value = os.environ.get("EVERMATTER_LOCAL_PORT", "").strip() or service_env_value(
        "EVERMATTER_LOCAL_PORT", service_env_path()
    )
    if not value.isascii() or not value.isdigit():
        return None
    port = int(value)
    return port if 1 <= port <= 65535 else None


class LocalMiss:
    """Why no local lane resolved: a `cause` a script can branch on and a `message` that names what to set."""

    __slots__ = ("cause", "message")

    def __init__(self, cause: str, message: str) -> None:
        self.cause = cause
        self.message = message


def local_listener() -> tuple[Lane | None, LocalMiss | None]:
    """The local listener's lane, or None and the cause of the miss.

    It reads the explicitly issued loopback token, never a provider OAuth token.
    """
    path = os.environ.get("EVERMATTER_LOCAL_TOKEN_FILE", "").strip()
    if not path:
        return None, LocalMiss("no_token_file", "EVERMATTER_LOCAL_TOKEN_FILE is not set; "
                               "set it to the file that `evermatter auth issue-local` wrote")
    try:
        token = Path(path).expanduser().read_text(encoding="ascii").strip()
    except Exception:  # noqa: BLE001 — hooks must fail softly
        return None, LocalMiss("token_file_unreadable", "the file that EVERMATTER_LOCAL_TOKEN_FILE names "
                               "cannot be read; check the path and its permissions")
    if not token or any(character.isspace() for character in token):
        return None, LocalMiss("token_empty", "the file that EVERMATTER_LOCAL_TOKEN_FILE names holds no "
                               "token; issue one with `evermatter auth issue-local`")
    origin, miss = listener_origin()
    if origin is None:
        return None, miss
    return Lane("local", origin, token), None


def listener_origin() -> tuple[str | None, LocalMiss | None]:
    """The local listener's base URL, or None and the `no_port` miss."""
    port = local_port()
    if port is None:
        return None, LocalMiss("no_port", "no local listener port is set; set EVERMATTER_LOCAL_PORT, or "
                               "EVERMATTER_LOCAL_PORT in the service's service.env")
    return f"http://127.0.0.1:{port}", None


def local_lane() -> Lane | None:
    return local_listener()[0]


def rest_lane(host: str) -> Lane | None:
    """The key's lane for the REST origin on `host`; none for a disk-read key off loopback."""
    key, source = rest_key()
    if not key or (source == "file" and host not in LOOPBACK_HOSTS):
        return None
    return Lane("rest", None, key)


def lanes(host: str) -> Iterator[Lane]:
    """The local lane, then the key's lane. Each resolves only when asked for it."""
    local = local_lane()
    if local is not None:
        yield local
    rest = rest_lane(host)
    if rest is not None:
        yield rest
