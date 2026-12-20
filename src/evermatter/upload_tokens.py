"""Short-lived /upload tokens — for pasting a credential into a sandbox chat safely.

The claude.ai web code sandbox can reach the endpoint (once its egress allowlist
includes the host) and the uploaded files land on its disk — but it has no access
to the long-lived `EVERMATTER_UPLOAD_TOKEN`. Pasting that secret into a chat transcript
is the exposure we want to avoid.

So: mint a short-lived token, HMAC-signed with the long-lived secret, carrying only
an expiry. Paste THAT into the chat. `/upload` accepts it alongside the long-lived
token; if the transcript leaks, the minted token is dead within minutes and only ever
granted Evidence writes anyway. The long-lived secret never leaves the desk.

Format: `v1.<exp_unix>.<hmac_sha256_hex>`  (distinguishable from the 64-hex
long-lived token by the `v1.` prefix). Stateless — no server-side store; validity
is just "signature matches AND not past exp".

A download capability also names WHO minted it:
`v2.<exp_unix>.<audience_utf8_hex>.<hmac_sha256_hex>`, the audience signed with
the expiry. `/download` decides every requested path under that audience, so a
caller cannot download more than it could read — the owner's secret signs the
token, but only the owner's own mint carries the owner's audience.

`v3` additionally carries trusted ingress/session provenance and is signed only
with the server-private signing root, never the bearer accepted by the route.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass

PREFIX = "v1."
DEFAULT_TTL = 900  # 15 minutes

#: Longest expiry a token may spell. Twelve digits reach the year 33658; a
#: longer run is not a timestamp, and past 4300 digits `int()` refuses it with
#: a ValueError that would surface as a server error instead of a refusal.
_MAX_EXP_DIGITS = 12


def _parse_exp(exp_str: str) -> int | None:
    # `isascii` first: `str.isdigit` admits superscripts and other scripts'
    # digits, some of which `int()` then refuses.
    if not (exp_str.isascii() and exp_str.isdigit() and len(exp_str) <= _MAX_EXP_DIGITS):
        return None
    return int(exp_str)


def _sig(secret: str, scope: str, exp: int) -> str:
    # The scope is part of the signed message, so an `upload` token can't be
    # replayed against `/download` (and vice-versa) even with the same secret.
    return hmac.new(secret.encode(), f"{scope}:{exp}".encode(), hashlib.sha256).hexdigest()


def mint(secret: str, *, scope: str = "upload", ttl: int = DEFAULT_TTL, now: int | None = None) -> str:
    """Return a short-lived token for `scope`, valid `ttl` seconds, signed with `secret`."""
    exp = int(now if now is not None else time.time()) + ttl
    return f"{PREFIX}{exp}.{_sig(secret, scope, exp)}"


def verify(presented: str | None, secret: str, *, scope: str = "upload", now: int | None = None) -> bool:
    """True iff `presented` is a well-formed, unexpired token for `scope` signed with `secret`."""
    if not presented or not presented.startswith(PREFIX):
        return False
    parts = presented.split(".")
    if len(parts) != 3:
        return False
    _, exp_str, sig = parts
    exp = _parse_exp(exp_str)
    if exp is None:
        return False
    now_i = int(now if now is not None else time.time())
    if now_i > exp:
        return False
    # Bytes, not str: `compare_digest` raises on a non-ASCII str.
    return hmac.compare_digest(sig.encode(), _sig(secret, scope, exp).encode())


#: Prefix of a capability bound to the audience that minted it.
BOUND_PREFIX = "v2."


def _encode_audience(audience: str) -> str:
    # Lower-case hex, like the signature beside it. The handoff crosses the
    # dispatcher's terminal credential scrubber, which rewrites long
    # mixed-case runs; a base64 claim for a principal id is one, so it would
    # reach a non-owner as a dead token.
    return audience.encode("utf-8").hex()


def _decode_audience(claim: str) -> str | None:
    try:
        audience = bytes.fromhex(claim).decode("utf-8")
    except ValueError:  # a bad hex digit and a bad UTF-8 sequence are both ValueErrors
        return None
    # One spelling per audience: a claim that does not re-encode to itself
    # (upper-case digits, whitespace) was not written by `mint_bound`.
    if not audience or _encode_audience(audience) != claim:
        return None
    return audience


def _bound_sig(secret: str, scope: str, exp: int, audience: str) -> str:
    # Version-tagged and NUL-separated: no bound message can equal a `v1`
    # `scope:exp` message, and the audience cannot bleed into scope or expiry.
    message = f"v2\0{scope}\0{exp}\0{audience}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def mint_bound(
    secret: str,
    *,
    audience: str,
    scope: str = "download",
    ttl: int = DEFAULT_TTL,
    now: int | None = None,
) -> str:
    """Return a short-lived token for `scope` that carries `audience`, signed with `secret`."""
    if not audience:
        raise ValueError("a bound token requires an audience")
    exp = int(now if now is not None else time.time()) + ttl
    claim = _encode_audience(audience)
    return f"{BOUND_PREFIX}{exp}.{claim}.{_bound_sig(secret, scope, exp, audience)}"


def bound_audience(
    presented: str | None, secret: str, *, scope: str = "download", now: int | None = None
) -> str | None:
    """The audience a well-formed, unexpired bound token for `scope` carries, else None."""
    if not presented or not presented.startswith(BOUND_PREFIX):
        return None
    parts = presented.split(".")
    if len(parts) != 4:
        return None
    _, exp_str, claim, sig = parts
    exp = _parse_exp(exp_str)
    if exp is None:
        return None
    if int(now if now is not None else time.time()) > exp:
        return None
    audience = _decode_audience(claim)
    if audience is None:
        return None
    expected = _bound_sig(secret, scope, exp, audience)
    if not hmac.compare_digest(sig.encode(), expected.encode()):
        return None
    return audience


def private_signing_root(bearer: str | None, configured: str | None) -> str | None:
    """A credential accepted from clients cannot also attest their ingress."""
    root = (configured or "").strip()
    if not root or bearer is not None and hmac.compare_digest(root.encode(), bearer.encode()):
        return None
    return root


def mint_principal(signing_root: str, principal, *, ttl: int = DEFAULT_TTL) -> str:
    """Carry the trusted ingress binding through a download capability."""
    exp = int(time.time()) + ttl
    claim = json.dumps(asdict(principal), sort_keys=True, separators=(",", ":")).encode().hex()
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    message = f"exomem.transfer-principal/v3\0download\0{exp}\0{claim}"
    signature = hmac.new(signing_root.encode(), message.encode(), hashlib.sha256).hexdigest()
    return f"v3.{exp}.{claim}.{signature}"


def bound_principal(presented: str, signing_root: str | None, *, now: int | None = None):
    if signing_root is None or len(presented) > 16384:
        return None
    parts = presented.split(".")
    if len(parts) != 4 or parts[0] != "v3":
        return None
    _, expires, claim, signature = parts
    exp = _parse_exp(expires)
    if exp is None or int(time.time() if now is None else now) > exp:
        return None
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    message = f"exomem.transfer-principal/v3\0download\0{exp}\0{claim}"
    expected = hmac.new(signing_root.encode(), message.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        return None
    try:
        values = json.loads(bytes.fromhex(claim))
        return _principal_from_values(values)
    except (ValueError, TypeError, AttributeError):
        return None


def _principal_from_values(values):
    from .governance.authorization_session_lifecycle import AuthorizationSessionContext
    from .governance.principal import ClientBinding, OriginSessionBinding, RequestPrincipal

    session = values.get("verified_authorization_session")
    if session is not None:
        values["verified_authorization_session"] = AuthorizationSessionContext(**session)
    client = values.get("client_binding")
    if client is not None:
        values["client_binding"] = ClientBinding(**client)
    origin = values.get("origin_session")
    if origin is not None:
        values["origin_session"] = OriginSessionBinding(**origin)
    # Delegation preserves identity, never local administrative ingress.
    values["administrative_ingress"] = False
    return RequestPrincipal(**values)


#: Destination lanes an upload capability may be minted for. `evidence` signs the
#: bare `upload` scope so every token issued before lanes existed keeps verifying.
UPLOAD_LANES = ("evidence", "source")


def upload_scope(lane: str) -> str:
    """The signed scope for an upload capability bound to `lane`.

    The lane rides *inside* the signature rather than beside it, so the
    destination is fixed when the capability is minted and cannot be swapped by
    whoever posts the bytes. Without that, the out-of-band transport would
    reintroduce the defect this change exists to close: a client that cannot
    expose file handles would have its lane chosen by a form field.
    """
    if lane not in UPLOAD_LANES:
        raise ValueError(f"INVALID_MODE: upload lane must be one of {UPLOAD_LANES}")
    return "upload" if lane == "evidence" else f"upload:{lane}"


def lane_for_token(presented: str | None, secret: str, *, now: int | None = None) -> str | None:
    """The lane a presented upload token is bound to, or None if it verifies for none."""
    for lane in UPLOAD_LANES:
        if verify(presented, secret, scope=upload_scope(lane), now=now):
            return lane
    return None


def mint_for_endpoint(
    secret: str | None,
    base_url: str,
    *,
    scope: str = "upload",
    large_base_url: str | None = None,
    lane: str | None = None,
    audience: str | None = None,
    principal=None,
    signing_root: str | None = None,
) -> dict:
    """Response payload for the `mint_<scope>_token` MCP tools (or raise if off).

    `scope` is "upload" or "download". Returns `{token, ttl_seconds, <scope>_url}`.
    Kept here, not inline in the tool closure, so it's unit-testable without the
    FastMCP machinery. Raising ValueError matches the tool→ValueError convention.

    When `large_base_url` is set (upload scope), also returns `large_upload_url` —
    an alternate endpoint (e.g. a Tailscale Funnel) NOT behind the ~100 MB
    Cloudflare edge cap, for uploads larger than that. The same minted token
    authenticates on both.

    An Evidence upload also returns `resumable`: how to send a larger file in
    parts through an upload session under `base_url`, which the minted token
    opens. Only a server that serves sessions mints here: the hosted runtime
    intercepts `transfer_artifact` and a Cloud cell does not publish it.

    A download token carries `audience`, the canonical audience of the caller
    minting it. Omitted, it carries the fail-closed floor, never the owner: a
    caller that forgot to say who is asking must not be handed the owner's view.
    """
    if secret is None:
        raise ValueError(f"{scope.upper()}_DISABLED: server has no EVERMATTER_UPLOAD_TOKEN configured")
    signing_root = private_signing_root(secret, signing_root)
    # The lane is signed into the scope but never into the URL: both lanes post
    # to the same endpoint, and the server reads the destination off the token.
    signed_scope = upload_scope(lane) if lane is not None and scope == "upload" else scope
    if scope == "download":
        from .governance.principal import MOST_RESTRICTIVE_AUDIENCE

        token = mint_bound(
            secret,
            audience=audience if audience is not None else MOST_RESTRICTIVE_AUDIENCE,
        )
        if principal is not None and signing_root is not None:
            token = mint_principal(signing_root, principal)
    else:
        token = mint(secret, scope=signed_scope)
    out = {
        "token": token,
        "ttl_seconds": DEFAULT_TTL,
        f"{scope}_url": f"{base_url}/{scope}",
    }
    if scope == "upload":
        out["lane"] = lane or "evidence"
        from . import upload_sessions

        # A session preserves into one lane, so a capability for another advertises none.
        out["resumable"] = upload_sessions.handoff(base_url, lane=out["lane"])
    if scope == "download":
        from .governance.raw_protection import is_owner

        out["preserves_ingress_principal"] = principal is not None and signing_root is not None
        # The owner needs no more than the bound owner audience to receive a
        # protected original; a grant recipient needs its session and purpose.
        if not out["preserves_ingress_principal"] and not (principal is not None and is_owner(principal)):
            out["raw_transfer_unavailable_reason"] = "Private signing authority or verified ingress principal is unavailable."
    if large_base_url:
        out["large_upload_url"] = f"{large_base_url}/upload"
    return out


# Fixed protocol audiences keep a native resource grant out of a browser URL.
ARTIFACT_HTTPS = "artifact-https"
ARTIFACT_NATIVE = "artifact-native"


#: The keys every artifact grant carries.
_ARTIFACT_KEYS = frozenset({"principal", "artifact", "deployment"})  # nosemgrep: ep-word-set -- the grant wire format


def _artifact_region(value: object) -> list[float] | None:
    from .image_view import ImageViewError, resolve_region

    # Only JSON numbers: `resolve_region` also parses text, which no minter writes.
    if not isinstance(value, list) or any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
        return None
    try:
        region = resolve_region(value)
    except ImageViewError:
        return None
    return [region.x, region.y, region.width, region.height]


def _artifact_rotation(value: object) -> int | None:
    from .image_view import ROTATIONS

    # Clockwise quarter turns after EXIF upright: the same values `media.image` takes as `rotate`.
    return value if type(value) is int and value in ROTATIONS else None


def _artifact_range(value: object) -> list[float] | None:
    # A time range of the original as [start, end] in seconds. The cap is the ranged route's, so
    # `artifact_range_claim` checks it; this checks only the shape.
    if not isinstance(value, list) or len(value) != 2:
        return None
    # JSON parses NaN and Infinity, and `True` is an int in Python: each is refused, never read as a time.
    if any(type(item) not in (int, float) or not math.isfinite(item) for item in value):
        return None
    start, end = float(value[0]), float(value[1])
    return [start, end] if 0 <= start < end else None


def _artifact_tile(value: object) -> dict | None:
    if not isinstance(value, dict) or set(value) != {"side", "col", "row"}:
        return None
    if any(type(value[key]) is not int for key in value) or value["side"] < 1 or value["col"] < 0 or value["row"] < 0:
        return None
    return {"side": value["side"], "col": value["col"], "row": value["row"]}


@dataclass(frozen=True, slots=True)
class _DerivativeKey:
    """One optional grant key: what its value must be, and what it may not combine with."""

    #: What the key cuts: keys that cut different things (pixels, a time range) never combine.
    cuts: str
    #: The validated value, or None for a value the key refuses.
    check: Callable[[object], object | None]
    #: Keys of the same cut that this key refuses beside it.
    excludes: frozenset[str] = frozenset()


#: The optional keys a download grant may carry beside `_ARTIFACT_KEYS`; absence means the whole file. One table,
#: keyed by name, covers both image boxes and audio excerpts.
#: Every other key is refused, so an older checker refuses a newer key without sending bytes.
DERIVATIVE_KEYS: dict[str, _DerivativeKey] = {
    "region": _DerivativeKey("pixels", _artifact_region),
    "rotation": _DerivativeKey("pixels", _artifact_rotation),
    # A tile is a cell of the whole upright image's grid, so a region beside it has no meaning.
    "tile": _DerivativeKey("pixels", _artifact_tile, excludes=frozenset({"region"})),
    # Only `artifact_range_claim` serves a time cut; every other route refuses a grant that carries one.
    "range": _DerivativeKey("time", _artifact_range),
}

# A minted range is the read's effective range clamped to the cap; this absorbs only float rounding of start + cap.
_RANGE_CAP_SLACK_SECONDS = 1e-6


def _derivative(payload: dict, *, delivery: str) -> dict | None:
    """The validated optional keys of a grant payload, `{}` for a whole file, or None to refuse the grant."""
    optional = set(payload) - _ARTIFACT_KEYS
    if not optional:
        return {}
    # The native route serves whole files only, and an unknown key is a newer grant than this checker reads.
    if delivery == ARTIFACT_NATIVE or not optional <= set(DERIVATIVE_KEYS):
        return None
    keys = {name: DERIVATIVE_KEYS[name] for name in optional}
    if len({key.cuts for key in keys.values()}) > 1 or any(key.excludes & optional for key in keys.values()):
        return None
    derivative = {}
    for name, key in keys.items():
        value = key.check(payload[name])
        if value is None:
            return None
        derivative[name] = value
    return derivative


def image_recipe(value: dict) -> dict | None:
    """Validate exactly one image box with the download protocol's own normalizers."""
    if "tile" not in value and "region" not in value:
        return None
    if not value.keys() <= DERIVATIVE_KEYS.keys():
        return None
    try:
        return _derivative(value, delivery=ARTIFACT_HTTPS)
    except OverflowError:  # A JSON integer can exceed the range of a pixel fraction.
        return None


def _artifact_signature(signing_root: str, delivery: str, exp: int, claim: str) -> str:
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    message = f"exomem.artifact-recovery/v4\0{delivery}\0{exp}\0{claim}"
    return hmac.new(signing_root.encode(), message.encode(), hashlib.sha256).hexdigest()


def _signed_artifact(signing_root: str, payload: dict, *, delivery: str, exp: int) -> str:
    claim = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode().hex()
    return f"v4.{exp}.{claim}.{_artifact_signature(signing_root, delivery, exp, claim)}"


def mint_artifact(signing_root: str, principal, descriptor: dict, *,
                  deployment: str, delivery: str, ttl: int = DEFAULT_TTL,
                  now: int | None = None, time_range: tuple[float, float] | None = None,
                  derivative: dict | None = None) -> tuple[str, int]:
    """Delegate a stored version, optionally limited to a time range or an image box.

    The image grant carries the same normalized keys that its reader accepts.
    """
    if delivery not in (ARTIFACT_HTTPS, ARTIFACT_NATIVE):
        raise ValueError("invalid artifact delivery audience")
    exp = int(time.time() if now is None else now) + ttl
    payload = {"principal": asdict(principal), "artifact": descriptor, "deployment": deployment}
    if derivative is not None:
        if time_range is not None:
            raise ValueError("an image derivative cannot have a time range")
        checked = image_recipe(derivative) if delivery == ARTIFACT_HTTPS else None
        if not checked:
            raise ValueError("invalid artifact derivative")
        payload.update(checked)
    if time_range is not None:
        payload["range"] = [float(time_range[0]), float(time_range[1])]
    return _signed_artifact(signing_root, payload, delivery=delivery, exp=exp), exp


def artifact_claim(presented: str, signing_root: str | None, *, deployment: str,
                   delivery: str, now: int | None = None) -> tuple[dict, object, int, dict] | None:
    """Verify the fixed artifact audience before restoring its issuing authority.

    The fourth value holds the grant's validated `DERIVATIVE_KEYS`, empty for a whole file; a route
    that serves whole files refuses a grant whose fourth value is not empty.
    """
    if signing_root is None or not isinstance(presented, str) or len(presented) > 32768:
        return None
    parts = presented.split(".")
    if len(parts) != 4 or parts[0] != "v4":
        return None
    _, expires, claim, signature = parts
    exp = _parse_exp(expires)
    if exp is None or int(time.time() if now is None else now) >= exp:
        return None
    expected = _artifact_signature(signing_root, delivery, exp, claim)
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        return None
    try:
        payload = json.loads(bytes.fromhex(claim))
        if not _ARTIFACT_KEYS <= set(payload) or payload["deployment"] != deployment:
            return None
        derivative = _derivative(payload, delivery=delivery)
        if derivative is None:
            return None
        who = _principal_from_values(payload["principal"])
        descriptor = payload["artifact"]
        if (not isinstance(descriptor, dict)
                or set(descriptor) != {"path", "sha256", "size", "file_name", "mime_type", "mime_type_source"}
                or any(not isinstance(descriptor[key], str) or not descriptor[key]
                       for key in ("path", "sha256", "file_name", "mime_type", "mime_type_source"))
                or type(descriptor["size"]) is not int or descriptor["size"] < 0
                or len(descriptor["sha256"]) != 64
                or bytes.fromhex(descriptor["sha256"]).hex() != descriptor["sha256"]
                or not who.resolved):
            return None
        return descriptor, who, exp, derivative
    except (ValueError, TypeError, AttributeError, KeyError):
        return None


def artifact_range_claim(presented: str, signing_root: str | None, *, deployment: str, delivery: str,
                         range_cap: float, now: int | None = None,
                         ) -> tuple[dict, object, int, tuple[float, float] | None] | None:
    """Verify a grant that may name a time range: (descriptor, principal, expiry, range or None).

    Only the route that decodes a range reads its grant here. It refuses any other derivative, and a range longer
    than `range_cap` seconds.
    """
    found = artifact_claim(presented, signing_root, deployment=deployment, delivery=delivery, now=now)
    if found is None:
        return None
    descriptor, who, exp, derivative = found
    if not derivative:
        return descriptor, who, exp, None
    if set(derivative) != {"range"}:
        return None
    start, end = derivative["range"]
    if end - start > range_cap + _RANGE_CAP_SLACK_SECONDS:
        return None
    return descriptor, who, exp, (start, end)
