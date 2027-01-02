"""Gateway-signed login origin for Cloud upload handoffs (bridge-cloud-agent-uploads) and original downloads.

A Cloud cell has no session store and no route to the control plane. The
gateway therefore signs, on every forwarded request, which OAuth login sent
it: tenant, cell, client, grant, login family and resource. A cell configured
with the gateway's public key verifies that proof once, when the request
starts, and binds it to the request. The principal then carries a stable
client binding and origin session, so the existing upload ticket, held file and
capture checks apply unchanged. Without the key, the cell keeps its fixed
owner principal and publishes no upload handoff. A request with no route
capsule is bound the same way and publishes no handoff either.

Every cell receives the key as its proof key; only a cell that serves upload
handoffs also receives it as its upload key, which registers the upload and
download routes.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, fields, replace
from functools import lru_cache
from typing import Any
from urllib.parse import quote, urlsplit

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import cloud_cell, cloud_containment, upload_page, wire_headers

# Version 1 of the protocol; the Substrate gateway signs the same names and formats.
PUBLIC_KEY_ENV = "EVERMATTER_CLOUD_UPLOAD_PUBLIC_KEY"
PROOF_PUBLIC_KEY_ENV = "EVERMATTER_CLOUD_PROOF_PUBLIC_KEY"
PROOF_NEXT_PUBLIC_KEY_ENV = "EVERMATTER_CLOUD_PROOF_NEXT_PUBLIC_KEY"
PROOF_KEY_INVALID = "CLOUD_PROOF_KEY_INVALID"
SERVING_POD_UID_ENV = "EVERMATTER_CLOUD_SERVING_POD_UID"
ORIGIN_HEADER = "x-exomem-cloud-origin"
ROUTE_HEADER = "x-exomem-cloud-upload-route"
TICKET_HEADER = "x-exomem-cloud-upload-ticket"
# add-cloud-upload-sessions D4: an upload cell serves sessions only when the switch is on.
UPLOAD_SESSIONS_ENV = "EVERMATTER_CLOUD_UPLOAD_SESSIONS"
# Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
TOKEN_PREFIX = "exomem-cloud-upload:v1:"
# The same capsule envelope for a resumable handoff; the gateway maps it to the cell's resumable ticket.
RESUMABLE_TOKEN_PREFIX = "exomem-cloud-upload-resumable:v1:"
_ENVELOPE_PREFIXES = (TOKEN_PREFIX, RESUMABLE_TOKEN_PREFIX)
MAX_TOKEN_CHARS = 8 * 1024
# The ticket that fetches one original (fetch-cloud-originals-with-a-ticket, "Wire contract").
DOWNLOAD_KEY_HEADER = "x-evermatter-cloud-download-key"
DOWNLOAD_TICKET_PREFIX = "evermatter-cloud-download:v1:"
MAX_DOWNLOAD_TICKET_CHARS = 2048
# Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
_ORIGIN_AUDIENCE = "exomem-cloud-origin"
_ROUTE_AUDIENCE = "exomem-cloud-upload-route"
# A proof covers one forwarded request; a route covers one handoff's 900 seconds.
_PROOF_LIFETIME = 60
_ROUTE_LIFETIME = 900
# Gateway and cell clocks are separate hosts in one cluster.
_LEEWAY_SECONDS = 5


def https_origin(value: str) -> str | None:
    """`value` as a canonical `https` origin (scheme, host and an optional non-zero port), or None.

    No userinfo, path, query or fragment, and a host of DNS characters or a bracketed IPv6 literal.
    """
    parts = urlsplit(value.strip())
    try:
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname or ""
    if (parts.scheme != "https" or port == 0 or parts.username is not None or parts.password is not None
            or parts.path or parts.query or parts.fragment):
        return None
    # A shape check over the closed set of host characters RFC 3986 allows here, not a reading of meaning.
    if ":" in host:
        if any(c not in "0123456789abcdef:." for c in host):
            return None
        host = f"[{host}]"
    elif not host or any(not (c.isascii() and (c.isalnum() or c in "-.")) for c in host):
        return None
    return f"https://{host}:{port}" if port is not None else f"https://{host}"


@dataclass(frozen=True, slots=True)
class Origin:
    """One OAuth login, as the gateway resolved it for this request."""

    tenant_id: str
    cell_id: str
    client_id: str
    grant_id: str
    family_id: str
    resource: str

    def client_binding(self):
        from .governance.principal import ClientBinding

        return ClientBinding(issuer=self.resource, client_id=self.client_id)

    def session(self):
        from .governance.principal import OriginSessionBinding

        # Refresh keeps a login's family, so this binding is stable across its access tokens.
        return OriginSessionBinding(
            session_id=self.grant_id, generation=self.family_id, audience=self.resource
        )


# Each signed object carries exactly the login's fields, the version and the RFC 7519 claims.
_ORIGIN_FIELDS = tuple(field.name for field in fields(Origin))
_SIGNED_FIELDS = ("v", "iss", "aud", "iat", "exp", "jti")  # nosemgrep: ep-word-set -- RFC 7519 claims and the wire version.
_PROOF_FIELDS = frozenset((*_ORIGIN_FIELDS, *_SIGNED_FIELDS, "purpose"))
_ROUTE_FIELDS = frozenset((*_ORIGIN_FIELDS, *_SIGNED_FIELDS, "upload_url"))


@dataclass(frozen=True, slots=True)
class Route:
    """The routing capsule an upload handoff carries back to the gateway."""

    capsule: str
    upload_url: str
    expires: int


@dataclass(frozen=True, slots=True)
class DownloadKey:
    """The gateway's key for tickets that each open one original of this login."""

    # As sent: the gateway recomputes `secret` from these bytes, so nothing may re-write them.
    payload_hex: str
    secret: bytes = field(repr=False)
    expires: int


@dataclass(frozen=True, slots=True)
class RequestOrigin:
    origin: Origin
    route: Route | None
    download_key: DownloadKey | None = field(default=None, repr=False)
    #: The gateway's pass for a page link, copied into the link unchanged. Without one the cell gives no link.
    page_pass: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ImportRecipientProof:
    cell_id: str
    import_id: str
    pod_uid: str
    storage_binding_id: str
    registration_id: str
    challenge: str


_current: ContextVar[RequestOrigin | None] = ContextVar("exomem_cloud_origin", default=None)


@lru_cache(maxsize=8)
def load_public_key(
    pem: str, env_name: str = PUBLIC_KEY_ENV, code: str = "CLOUD_UPLOAD_KEY_INVALID",
) -> Ed25519PublicKey:
    """The Ed25519 verifying key a variable holds, for every signed object a cell checks.

    `code` names the variable's own error, so a bad grant key does not read as a bad upload key.
    """
    try:
        key = serialization.load_pem_public_key(pem.encode("ascii"))
    except (ValueError, TypeError, UnicodeError):
        key = None
    if not isinstance(key, Ed25519PublicKey):
        # Never echo key material; name only the variable.
        raise cloud_cell.CloudConfigError(code, f"{env_name} must be an Ed25519 public key")
    return key


def _upload_key() -> Ed25519PublicKey | None:
    pem = os.environ.get(PUBLIC_KEY_ENV, "").strip()
    return load_public_key(pem) if pem else None


def _proof_keys() -> tuple[Ed25519PublicKey, ...]:
    """Verify with the current proof key and an explicitly staged next key.

    An older cellctl can supply only the upload key. A configured proof key replaces that fallback.
    """
    pem = os.environ.get(PROOF_PUBLIC_KEY_ENV, "").strip()
    next_pem = os.environ.get(PROOF_NEXT_PUBLIC_KEY_ENV, "").strip()
    if not pem:
        if next_pem:
            raise cloud_cell.CloudConfigError(PROOF_KEY_INVALID, f"{PROOF_PUBLIC_KEY_ENV} is required during rotation")
        legacy = _upload_key()
        return () if legacy is None else (legacy,)
    current = load_public_key(pem, PROOF_PUBLIC_KEY_ENV, PROOF_KEY_INVALID)
    if not next_pem:
        return (current,)
    return current, load_public_key(next_pem, PROOF_NEXT_PUBLIC_KEY_ENV, PROOF_KEY_INVALID)


def verification_enabled() -> bool:
    """Whether this Cloud cell verifies the gateway's proofs, which every cell does once it holds the key."""
    return cloud_cell.cloud_mode_enabled() and bool(_proof_keys())


def upload_enabled() -> bool:
    """Whether this Cloud cell serves gateway upload handoffs, which only the upload key selects."""
    return cloud_cell.cloud_mode_enabled() and _upload_key() is not None


def upload_sessions_enabled() -> bool:
    """Whether this upload cell serves resumable sessions: the upload key plus an explicit switch (D4)."""
    return upload_enabled() and cloud_cell.flag_on(os.environ.get(UPLOAD_SESSIONS_ENV, ""))


def validate_configuration() -> None:
    """Fail startup on a malformed key instead of on the first request."""
    if cloud_cell.cloud_mode_enabled():
        _upload_key()
        _proof_keys()


def serving_credentials() -> cloud_cell.CloudCellCredentials:
    """Require a configured gateway proof key or bearer for serving and owner replay."""
    credentials = cloud_cell.CloudCellCredentials.from_env()
    validate_configuration()
    if not (credentials.token or credentials.previous_token or verification_enabled()):
        raise cloud_cell.CloudConfigError(
            "CLOUD_CELL_CONFIG_MISSING", "a Cloud cell requires a gateway proof key or a cell bearer"
        )
    return credentials


def signed_claims(
    token: object, *, keys: Sequence[Ed25519PublicKey], cell_id: str | None, audience: str,
    fields: frozenset[str], lifetime: int,
) -> dict | None:
    """The claims of an Ed25519 JWT that this cell may act on, or None.

    Every signed object the cell verifies passes the same checks: the `JWT`
    type, the key, the audience, exactly these fields, integer `iat` and `exp`
    within `lifetime`, and the cell's own `cell_id`. A caller adds the checks
    that belong to its own object. A Job has no bearer, so the caller names
    the cell ID instead of this function reading the serving credentials.
    """
    if not keys or cell_id is None or not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS:
        return None
    try:
        if jwt.get_unverified_header(token).get("typ") != "JWT":
            return None
        for key in keys:
            try:
                claims = jwt.decode(
                    token, key, algorithms=["EdDSA"], audience=audience,
                    options={"require": sorted(fields)}, leeway=_LEEWAY_SECONDS,
                )
            except jwt.InvalidSignatureError:
                continue
            break
        else:
            return None
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
        return None
    if (set(claims) != fields or claims["aud"] != audience
            or type(claims["iat"]) is not int or type(claims["exp"]) is not int
            or not 0 < claims["exp"] - claims["iat"] <= lifetime
            or claims["cell_id"] != cell_id):
        return None
    return claims


def _serving_cell_id() -> str | None:
    try:
        return cloud_cell.configured_cell_id()
    except cloud_cell.CloudConfigError:
        return None


def _claims(token: object, *, audience: str, fields: frozenset[str], lifetime: int) -> dict | None:
    claims = signed_claims(token, keys=_proof_keys(), cell_id=_serving_cell_id(), audience=audience,
                           fields=fields, lifetime=lifetime)
    if (claims is None or claims["v"] != 1 or claims["iss"] != claims["resource"]
            or not all(cloud_cell.canonical_app_id(claims[name]) for name in ("tenant_id", "grant_id", "family_id"))
            or not all(isinstance(claims[name], str) and claims[name] for name in ("client_id", "resource"))):
        return None
    return claims


def _origin(claims: Mapping[str, Any]) -> Origin:
    return Origin(**{name: claims[name] for name in _ORIGIN_FIELDS})


def _lowercase_hex(value: str) -> bytes | None:
    try:
        data = bytes.fromhex(value)
    except ValueError:
        return None
    return data if data.hex() == value else None


def _download_key(value: str | None, origin: Origin) -> DownloadKey | None:
    """The ticket key of this proved login, or None for a header that is absent, malformed, expired or another login's."""
    payload_hex, separator, secret_hex = (value or "").partition(":")
    ticket_chars = len(DOWNLOAD_TICKET_PREFIX) + len(payload_hex) + 1 + 2 * hashlib.sha256().digest_size
    if not separator or ticket_chars > MAX_DOWNLOAD_TICKET_CHARS:
        return None
    payload, secret = _lowercase_hex(payload_hex), _lowercase_hex(secret_hex)
    if payload is None or secret is None or len(secret) != 64:
        return None
    try:
        claims = json.loads(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    expires = claims.get("exp") if isinstance(claims, dict) else None
    login = {"tenant_id": origin.tenant_id, "cell_id": origin.cell_id,
             "grant_id": origin.grant_id, "family_id": origin.family_id}
    if type(expires) is not int or claims != {**login, "exp": expires} or expires <= time.time():
        return None
    return DownloadKey(payload_hex, secret, expires)


def verify_request(
    headers: Mapping[str, str], *, ticket: str | None = None, ticket_purpose: str = "upload",
    download_path: str | None = None, session_id: str | None = None, sender: bool = False,
) -> RequestOrigin | None:
    """Verify the gateway's proof for this request, or None.

    An MCP request needs a proof for MCP. It may also carry the route capsule
    for the same login, which makes the origin publish upload handoffs; a
    capsule that is present must verify and match, or the whole origin is
    refused. The key for download tickets rides beside them: a key that this
    login cannot use is dropped, and the request is served. So is a pass for a
    page link that does not have the contract's form. An upload needs a
    proof that names the exact ticket it carries. The page's status read needs
    one that names its token with a `ticket_purpose` of its own, so no proof
    that travels on that read can spend an upload. A
    download needs a proof that names the exact path it requests; there is no
    ticket, so each GET carries its own proof. A session request needs the
    `upload-session` proof for the session in its path, checked before any body read. The sender's
    read needs the `upload-sender` proof, which binds nothing: the sender is the same for every
    ticket, so no proof that could spend a ticket travels on a read.
    """
    if session_id is not None:
        extra = {"session_id"}
    elif ticket is not None:
        extra = {"ticket_sha256"}
    elif download_path is not None:
        extra = {"target_sha256"}
    else:
        extra = set()
    # Each gateway header is accepted under the `x-evermatter-` spelling too;
    # writers flip in a later release.
    proof = _claims(wire_headers.read(headers.get, ORIGIN_HEADER), audience=_ORIGIN_AUDIENCE,
                    fields=_PROOF_FIELDS | extra, lifetime=_PROOF_LIFETIME)
    if proof is None:
        return None
    if sender:
        return RequestOrigin(_origin(proof), None) if proof["purpose"] == "upload-sender" else None
    if session_id is not None:
        if proof["purpose"] != "upload-session" or proof["session_id"] != session_id:
            return None
        return RequestOrigin(_origin(proof), None)
    if download_path is not None:
        try:
            digest = hashlib.sha256(download_path.encode("utf-8")).hexdigest()
        except UnicodeError:
            return None
        if proof["purpose"] != "download" or proof["target_sha256"] != digest:
            return None
        return RequestOrigin(_origin(proof), None)
    if ticket is not None:
        digest = hashlib.sha256(ticket.encode("utf-8")).hexdigest()
        if proof["purpose"] != ticket_purpose or proof["ticket_sha256"] != digest:
            return None
        return RequestOrigin(_origin(proof), None)
    if proof["purpose"] != "mcp":
        return None
    origin = _origin(proof)
    download_key = _download_key(wire_headers.read(headers.get, DOWNLOAD_KEY_HEADER), origin)
    # One spelling only: the gateway strips this exact header from a client's request, and would pass another one on.
    page_pass = upload_page.valid_pass(headers.get(upload_page.PASS_HEADER.lower()))
    capsule = wire_headers.read(headers.get, ROUTE_HEADER)
    if capsule is None:
        # The gateway signs the proof for every cell and the capsule only for a cell that serves upload handoffs.
        return RequestOrigin(origin, None, download_key, page_pass)
    route = _claims(capsule, audience=_ROUTE_AUDIENCE, fields=_ROUTE_FIELDS, lifetime=_ROUTE_LIFETIME)
    if route is None or _origin(route) != origin or not isinstance(route["upload_url"], str):
        return None
    return RequestOrigin(origin, Route(capsule, route["upload_url"], route["exp"]), download_key, page_pass)


def verify_import_recipient(
    headers: Mapping[str, str], import_id: str,
) -> ImportRecipientProof | None:
    """Return only the signed lookup identity and challenge for this serving Pod."""
    pod_uid = cloud_cell.canonical_app_id(os.environ.get(SERVING_POD_UID_ENV))
    if pod_uid is None or cloud_cell.canonical_app_id(import_id) is None:
        return None
    # Accepted under the `x-evermatter-` spelling too; writers flip in a later release.
    proof = _claims(
        wire_headers.read(headers.get, ORIGIN_HEADER), audience=_ORIGIN_AUDIENCE, lifetime=_PROOF_LIFETIME,
        # nosemgrep: ep-word-set -- The protected recipient request's exact JWT claim set.
        fields=_PROOF_FIELDS | {"target_sha256", "serving_pod_uid", "storage_binding_id", "registration_id"},
    )
    if (proof is None or proof["purpose"] != "import-recipient" or proof["serving_pod_uid"] != pod_uid
            or proof["target_sha256"] != hashlib.sha256(import_id.encode("ascii")).hexdigest()
            or not all(cloud_cell.canonical_app_id(proof[name]) for name in (
                "storage_binding_id", "registration_id", "jti"))):
        return None
    return ImportRecipientProof(
        proof["cell_id"], import_id, pod_uid, proof["storage_binding_id"], proof["registration_id"], proof["jti"],
    )


@contextmanager
def bound(request_origin: RequestOrigin | None) -> Iterator[None]:
    token = _current.set(request_origin)
    try:
        yield
    finally:
        _current.reset(token)


def current() -> RequestOrigin | None:
    return _current.get()


def gives_link() -> bool:
    """Whether the gateway sent with this request what a page link needs: a route for the file, and the page's pass."""
    request_origin = current()
    return request_origin is not None and request_origin.route is not None and request_origin.page_pass is not None


#: The host of the client metadata address with which OpenAI's apps sign in.
_OPENAI_CLIENT_HOST = "chatgpt.com"
#: The names that the gateway gives to OpenAI's apps, for a login whose signed client is no such address.
_OPENAI_CLIENT_NAMES = frozenset({"ChatGPT", "Codex", _OPENAI_CLIENT_HOST})  # nosemgrep: ep-word-set -- the client names that the gateway writes.


def openai_app() -> bool:
    """Whether one of OpenAI's apps sent this Cloud request, so that it gets the tool list made for them.

    The gateway signs the login's client. A login with no signed client is known by the name that the gateway puts
    beside it. What a client says about itself (`clientInfo`, `User-Agent`) is never read, because it can be copied.
    A login of the retired address keeps the full list: the plugin that uses it was published with that list.
    """
    if not cloud_cell.cloud_mode_enabled():
        return False
    from . import cloud_address

    request_origin = _current.get()
    if request_origin is not None:
        login = request_origin.origin
        if cloud_address.moved(login.resource) != login.resource:
            return False
        try:
            client = urlsplit(login.client_id)
            if client.scheme == "https" and client.hostname == _OPENAI_CLIENT_HOST:
                return True
        except ValueError:
            pass
    return _gateway_client() in _OPENAI_CLIENT_NAMES


def _gateway_client() -> str | None:
    """The client name that the gateway wrote on this request, or None outside an HTTP request."""
    from .command_surface import _request_dependencies

    dependencies = _request_dependencies()
    if dependencies is None:
        return None
    try:
        headers = dependencies.get_http_headers(include_all=True)
    except (LookupError, RuntimeError):
        return None
    return wire_headers.read(headers.get, cloud_cell.GATEWAY_CLIENT_HEADER)


def with_origin(who):
    """The Cloud owner principal, bound to this request's verified login when there is one."""
    request_origin = _current.get()
    if request_origin is None or who.issuer_family != cloud_cell.issuer_family(request_origin.origin.cell_id):
        return who
    return replace(
        who,
        client_binding=request_origin.origin.client_binding(),
        origin_session=request_origin.origin.session(),
    )


def matches(who) -> bool:
    """Whether this request's verified login is the one bound to `who`.

    The proof was checked when the request started; the cell cannot observe a
    revocation during a request, so the gateway rechecks around each upload.
    """
    request_origin = _current.get()
    if request_origin is None:
        return False
    origin = request_origin.origin
    return (who.issuer_family == cloud_cell.issuer_family(origin.cell_id)
            and who.client_binding == origin.client_binding()
            and who.origin_session == origin.session())


#: Where the packaged fetch step lives: a place to read, never a command. Without it, an agent that has not loaded the
#: skill writes its own request.
FETCH_PLACE = ('To fetch this file yourself, use "Fetch a saved file" in the Evermatter skill\'s upload-block reference; '
               "load the skill first if it is not loaded. With no shell or no such skill, do not look for one: give the "
               "person `link`. Never show them `url` or `ticket`.")


def fetch_values(path: str) -> dict[str, str] | None:
    """The address and the ticket that open the original at `path` for this request's login, or None without a key."""
    request_origin = _current.get()
    if request_origin is None or request_origin.download_key is None or not upload_enabled():
        return None
    key, resource = request_origin.download_key, urlsplit(request_origin.origin.resource)
    mac = hmac.new(key.secret, path.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "url": f"{resource.scheme}://{resource.netloc}/download?path={quote(path, safe='')}",
        "ticket": f"{DOWNLOAD_TICKET_PREFIX}{key.payload_hex}:{mac}",
        "use": FETCH_PLACE,
    }


def set_fetch_lifetime(reply: dict) -> None:
    """Say how long `fetch` still works, as the reply's last step; drop it when no time is left."""
    request_origin = _current.get()
    key = request_origin.download_key if request_origin is not None else None
    left = key.expires - math.ceil(time.time()) if key is not None else 0
    if left > 0:
        reply["fetch"]["valid_for_seconds"] = left
    else:
        del reply["fetch"]


def handoff_token(route: Route, nonce: str, *, resumable: bool = False) -> str:
    """The additive Cloud token; lowercase hex keeps the capsule intact through output scrubbing."""
    prefix = RESUMABLE_TOKEN_PREFIX if resumable else TOKEN_PREFIX
    return prefix + route.capsule.encode("ascii").hex() + ":" + nonce


def envelope_nonce(value: object) -> str | None:
    """The ticket nonce of a well-formed Cloud token, or None; the gateway verifies the capsule."""
    prefix = None
    if isinstance(value, str) and len(value) <= MAX_TOKEN_CHARS:
        prefix = next((envelope for envelope in _ENVELOPE_PREFIXES if value.startswith(envelope)), None)
    if prefix is None:
        return None
    parts = value[len(prefix):].split(":")
    if len(parts) != 2 or not parts[0] or len(parts[0]) % 2 or len(parts[1]) != 64:
        return None
    try:
        capsule = bytes.fromhex(parts[0])
        if capsule.hex() != parts[0] or not capsule.isascii():
            return None
    except ValueError:
        return None
    nonce = parts[1]
    try:
        if len(nonce) != 64 or bytes.fromhex(nonce).hex() != nonce:
            return None
    except ValueError:
        return None
    return nonce


def resumable_envelope_nonce(value: object) -> str | None:
    """The nonce of a resumable Cloud token, or None; the gateway verifies the capsule."""
    if isinstance(value, str) and value.startswith(RESUMABLE_TOKEN_PREFIX):
        return envelope_nonce(value)
    return None


def _report_request(
    scope, headers: Mapping[str, str], request_origin: RequestOrigin | None, *, enforce: bool
) -> cloud_containment.Verdict:
    from .access_log import ACCESS_REQUEST_ID_SCOPE_KEY
    from .server_auth import CloudCellAccessToken

    if request_origin is not None:
        proof = cloud_containment.Proof.VALID
    elif not verification_enabled():
        proof = cloud_containment.Proof.UNCONFIGURED
    else:
        proof = (cloud_containment.Proof.INVALID if wire_headers.present(headers, ORIGIN_HEADER)
                 else cloud_containment.Proof.ABSENT)
    # FastMCP authenticates the bearer before the request reaches its route.
    bearer_valid = type(getattr(scope.get("user"), "access_token", None)) is CloudCellAccessToken
    return cloud_containment.judge_request(
        bearer_valid=bearer_valid, proof=proof, cell_id=_serving_cell_id(),
        request_id=scope.get(ACCESS_REQUEST_ID_SCOPE_KEY), enforce=enforce,
    )


class CloudOriginMiddleware:
    """Use a signed origin to authenticate one stateless Cloud MCP request."""

    def __init__(self, bearer_gate) -> None:
        from mcp.server.auth.middleware.bearer_auth import RequireAuthMiddleware

        self.bearer_gate = bearer_gate
        self.proof_gate = RequireAuthMiddleware(
            bearer_gate.app, bearer_gate.required_scopes, bearer_gate.resource_metadata_url,
        )
        self.enforce = cloud_containment.ENFORCE

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.bearer_gate(scope, receive, send)
            return

        from mcp.server.auth.middleware.auth_context import auth_context_var
        from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
        from starlette.authentication import AuthCredentials
        from starlette.datastructures import Headers
        from starlette.responses import JSONResponse

        from .server_auth import CloudCellAccessToken

        headers = Headers(scope=scope)
        request_origin = verify_request(headers)
        verdict = _report_request(scope, headers, request_origin, enforce=self.enforce)
        if request_origin is None:
            if verdict is cloud_containment.Verdict.REFUSED:
                await JSONResponse(
                    {"code": "CLOUD_PROOF_REQUIRED", "reason": "this request carries no valid gateway proof"},
                    status_code=401,
                )(scope, receive, send)
            else:
                await self.bearer_gate(scope, receive, send)
            return

        access_token = CloudCellAccessToken.for_cell(request_origin.origin.cell_id)
        user = AuthenticatedUser(access_token)
        verified_scope = {**scope, "user": user, "auth": AuthCredentials(access_token.scopes)}
        user_context = auth_context_var.set(user)
        try:
            with bound(request_origin):
                # The SDK enforces the route's scopes using the verified principal.
                await self.proof_gate(verified_scope, receive, send)
        finally:
            auth_context_var.reset(user_context)
