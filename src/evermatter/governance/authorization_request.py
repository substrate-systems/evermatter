"""Closed credential routing and bearer-free trusted request context."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Coroutine, Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from .. import request_budget, state_paths
from . import authorization_custody, authorization_session_lifecycle, store
from .principal import OWNER_AUDIENCE, RequestPrincipal


class CredentialRule(StrEnum):
    """How one exact route variant admits authorization-session credentials."""

    FORBIDDEN = "forbidden"
    REQUIRED = "required"
    OPTIONAL = "optional"
    NON_AUTHORIZING = "non_authorizing"


class AuthorizationRouteUnclassified(RuntimeError):
    """A command or finite selector has no credential-matrix row."""

    code = "AUTHORIZATION_ROUTE_UNCLASSIFIED"

    def __init__(self) -> None:
        super().__init__("authorization route is unavailable")


class AuthorizationContextUnavailable(RuntimeError):
    """Content-free refusal for absent, invalid, or unavailable session context."""

    code = "AUTHORIZATION_SESSION_UNAVAILABLE"

    def __init__(self) -> None:
        super().__init__("authorization session is unavailable")

    def as_public_dict(self) -> dict[str, str | None]:
        return {"code": self.code, "message": str(self), "remediation": None}


class AuthorizationContextUnverified(AuthorizationContextUnavailable):
    """The session store or custody could not be read, so the bearer was neither accepted nor refused.

    A subclass, so every caller that refuses an unavailable context refuses this one the same way. An exact
    receipt lookup tells the two apart: it repeats this one and never answers it as a missing receipt.
    """


class AuthorizationCallerUnknown(AuthorizationContextUnavailable):
    """The request names no caller that the service knows, so sending it again cannot help."""

    def __init__(self) -> None:
        RuntimeError.__init__(
            self,
            "authorization session is unavailable: the request names no caller that this service knows. Connect "
            "with the service's own key, EVERMATTER_REST_API_KEY, as the bearer token, or sign in again.",
        )


@dataclass(frozen=True, slots=True)
class WireOrigin:
    """Recheck an authenticated request on the transport's own event loop."""

    loop: asyncio.AbstractEventLoop
    origin_active: Callable[[], Coroutine[Any, Any, bool]]

    def require_current(self) -> None:
        check = request_budget.current_checkpoint()
        if check is None:
            raise AuthorizationContextUnavailable()
        check()
        # The dispatcher can run on the store's own thread. Check the live request
        # origin on its original loop and keep the wait inside the disclosure budget.
        origin = asyncio.run_coroutine_threadsafe(self.origin_active(), self.loop)
        try:
            active = origin.result(timeout=check.remaining())
        except TimeoutError:
            origin.cancel()
            raise request_budget.ReadBudgetExhausted() from None
        if not active:
            raise AuthorizationContextUnavailable()
        check()


_WIRE_ORIGIN: ContextVar[WireOrigin | None] = ContextVar("exomem_wire_origin", default=None)


@contextmanager
def wire_origin_scope(origin: WireOrigin):
    token = _WIRE_ORIGIN.set(origin)
    try:
        yield
    finally:
        _WIRE_ORIGIN.reset(token)


def require_current_wire_origin() -> bool:
    """Revalidate an origin and report whether it required a transport round trip."""
    origin = _WIRE_ORIGIN.get()
    if origin is None:
        return False
    origin.require_current()
    return True


@dataclass
class RecordsRelease:
    """Carry the authenticated transport's release proof to the Records receipt."""

    boundary_view: Callable[[], tuple[tuple, bool]]
    before: tuple[tuple, bool]
    committed: bool = False

    def require_boundary(self, *, same_as: tuple | None = None) -> tuple:
        with state_paths.outside_resolution_scope():
            revision, unrestricted = self.boundary_view()
        if not (unrestricted and self.before[1]) or (same_as is not None and revision != same_as):
            raise AuthorizationContextUnavailable()
        request_budget.checkpoint()
        return revision


_RECORDS_RELEASE: ContextVar[RecordsRelease | None] = ContextVar("exomem_records_release", default=None)


@contextmanager
def records_release_scope(release: RecordsRelease):
    token = _RECORDS_RELEASE.set(release)
    try:
        yield
    finally:
        _RECORDS_RELEASE.reset(token)


def current_records_release() -> RecordsRelease | None:
    return _RECORDS_RELEASE.get()


def records_snapshot_principal(principal: RequestPrincipal) -> bool:
    """Check the stable authority fields before borrowing detached read capacity."""
    return (principal.audience_id == OWNER_AUDIENCE and principal.authorization_session_id is None
            and principal.verified_authorization_session is None)


ABSENT_CREDENTIAL: Final = object()
INVALID_CREDENTIAL: Final = object()

_SELF_INSPECTION_OPERATIONS = frozenset({"list", "explain", "simulate"})
_OWNER_OPERATIONS = frozenset({"propose", "commit", "suspend", "resume", "undo"})
_VOCABULARY_OPERATIONS = frozenset({"vocabulary-request", "vocabulary-status"})
_SESSION_ACTION_RULES: Mapping[str, CredentialRule] = {
    "open": CredentialRule.FORBIDDEN,
    "status": CredentialRule.REQUIRED,
    "rotate": CredentialRule.REQUIRED,
    "close": CredentialRule.REQUIRED,
}
#: Row 4 of the credential matrix, as a whole command: an owner-only operation that a session
#: credential may accompany but never replaces owner authorization for.
_OWNER_ONLY_COMMANDS = frozenset({"approve_procedure", "manage_faces", "manage_voice_prints", "manage_packs", "read_agenda"})  # nosemgrep: ep-word-set -- closed names of registered commands.
_OPTIONAL_COMMANDS = frozenset(
    {
        "activate_context",
        "add",
        "adopt",
        "adopt_vault",
        "adoption_studio",
        "append_to_file",
        "ask_memory",
        "attention",
        "audit",
        "audit_fix",
        "bootstrap",
        "browse_memory",
        "capture_source",
        "reserve_source_capture",
        "settle_source_capture",
        "inspect_captured_sources",
        "inspect_name_drift",
        "inspect_saved_days",
        "inspect_source_url",
        "inspect_capture_erasure_policy",
        "erase_captured_source",
        "read_guarded_note",
        "create_guarded_note",
        "supersede_guarded_note",
        "session_profile",
        "set_guarded_note_status",
        "compile_source",
        "connect_memory",
        "configure_memory",
        "coordination_status",
        "create_file",
        "delete",
        "edit",
        "edit_memory",
        "episode_memory",
        "evolution",
        "fetch",
        "find",
        "search_public_transcripts",
        "read_public_page",
        "get",
        "get_video_frames",
        "graph_context",
        "link",
        "list_directory",
        "list_inbound_links",
        "list_trash",
        "maintain_memory",
        "manage_memory_file",
        "memory_settings",
        "move_file",
        "note",
        "observe_memory",
        "observe_transfer",  # With transfer_memory: the gateway authorizes these; a cell only refuses them.
        "overview",
        "plan_memory",
        "preserve",
        "preserve_artifacts",
        "preserve_evidence",
        "process_media",
        "propose_compilation",
        "provenance_report",
        "query_data",
        "query_dataset",
        "read_media",
        "read_memory",
        "reconcile",
        "record_memory",
        "recover_from_trash",
        "remember",
        "replace",
        "replace_memory",
        "review_item_context",
        "served_context",
        "review_memory",
        "schema_memory",
        "search",
        "suggest_links",
        "suggest_relations",
        "transfer_artifact",
        "transfer_memory",
        "triage_memory",
        "dismiss_saves",
        "viewer_map",  # The registered graph read uses graph_context's credential rule.
    }
)
_GOVERNANCE_OPERATIONS = frozenset(
    _SELF_INSPECTION_OPERATIONS
    | _OWNER_OPERATIONS
    | _VOCABULARY_OPERATIONS
    | {"grant", "revoke", "declare", "backfill_companion", "session"}
)


@dataclass(frozen=True, slots=True)
class AuthorizationAdmission:
    """Bearer-free result of transport verification before selector validation."""

    principal: RequestPrincipal
    credential_present: bool


def credential_rule(
    command_name: str,
    arguments: Mapping[str, object],
) -> CredentialRule:
    """Return the one closed credential rule for a command selector variant."""

    if command_name != "govern_memory":
        if command_name in _OWNER_ONLY_COMMANDS:
            return CredentialRule.NON_AUTHORIZING
        if command_name in _OPTIONAL_COMMANDS:
            return CredentialRule.OPTIONAL
        raise AuthorizationRouteUnclassified

    operation = arguments.get("operation")
    if not isinstance(operation, str):
        raise AuthorizationRouteUnclassified
    if operation == "session":
        action = arguments.get("session_action")
        if not isinstance(action, str):
            raise AuthorizationRouteUnclassified
        try:
            return _SESSION_ACTION_RULES[action]
        except KeyError:
            raise AuthorizationRouteUnclassified from None
    if operation in {"grant", "revoke"}:
        scope = arguments.get("scope")
        if scope in (None, "session"):
            return CredentialRule.REQUIRED
        if scope == "standing":
            return CredentialRule.NON_AUTHORIZING
        raise AuthorizationRouteUnclassified
    if operation == "declare" or operation in _VOCABULARY_OPERATIONS:
        return CredentialRule.REQUIRED
    if operation in _SELF_INSPECTION_OPERATIONS:
        return CredentialRule.OPTIONAL
    if operation in _OWNER_OPERATIONS:
        return CredentialRule.NON_AUTHORIZING
    if operation == "backfill_companion":
        if arguments.get("backfill_action") in {"preview", "commit"}:
            return CredentialRule.NON_AUTHORIZING
        raise AuthorizationRouteUnclassified
    raise AuthorizationRouteUnclassified


def validate_credential_registry(
    command_names: Iterable[str] | None = None,
) -> None:
    """Fail startup when the generated/legacy registry drifts from closed rows."""

    from .. import commands

    if command_names is None:
        names = frozenset(
            command.name
            for command in (*commands.PRODUCT_COMMANDS, *commands.COMMANDS)
        )
    else:
        names = frozenset(command_names)
    if names != _OPTIONAL_COMMANDS | _OWNER_ONLY_COMMANDS | {"govern_memory"}:
        raise AuthorizationRouteUnclassified

    govern = next(
        (command for command in commands.PRODUCT_COMMANDS if command.name == "govern_memory"),
        None,
    )
    if govern is None:
        raise AuthorizationRouteUnclassified
    choices = {
        parameter.name: frozenset(parameter.choices)
        for parameter in govern.params
        if parameter.choices
    }
    if (
        choices.get("operation") != _GOVERNANCE_OPERATIONS
        or choices.get("session_action") != frozenset(_SESSION_ACTION_RULES)
        or choices.get("backfill_action") != frozenset({"preview", "commit"})
    ):
        raise AuthorizationRouteUnclassified


def _without_session(principal: RequestPrincipal) -> RequestPrincipal:
    issuer_family = principal.issuer_family
    if not principal.resolved:
        raise AuthorizationCallerUnknown
    if not isinstance(issuer_family, str) or not issuer_family:
        raise AuthorizationContextUnavailable
    return principal.with_verified_authorization_session(
        None,
        issuer_family=issuer_family,
    )


def verify_authorization_context(
    vault_root: Path,
    *,
    principal: RequestPrincipal,
    credential: object,
    now: int,
) -> AuthorizationAdmission:
    """Verify a consumed bearer before ordinary body or argument validation."""

    has_credential = credential is not ABSENT_CREDENTIAL
    if credential is INVALID_CREDENTIAL:
        raise AuthorizationContextUnavailable

    clean = _without_session(principal)
    if not has_credential:
        return AuthorizationAdmission(clean, False)

    connection: object | None = None
    try:
        custody = authorization_custody.load_authorization_custody(
            Path(vault_root),
            now=now,
        )
        connection = store.open_authorization_session_connection(Path(vault_root))
        context = authorization_session_lifecycle.resume_session(
            connection,  # type: ignore[arg-type]
            custody=custody,
            bearer=credential,
            principal_id=clean.audience_id,
            issuer_family=clean.issuer_family or "",
            now=now,
        )
        return AuthorizationAdmission(
            clean.with_verified_authorization_session(
                context,
                issuer_family=context.issuer_family,
            ),
            True,
        )
    except (
        authorization_custody.AuthorizationCustodyUnreadable,
        authorization_session_lifecycle.AuthorizationSessionUnreadable,
        OSError,
        sqlite3.Error,
        store.UnsupportedGovernanceSchema,
    ):
        raise AuthorizationContextUnverified from None
    except (
        authorization_custody.AuthorizationCustodyUnavailable,
        authorization_session_lifecycle.AuthorizationSessionUnavailable,
        TypeError,
        ValueError,
    ):
        raise AuthorizationContextUnavailable from None
    finally:
        if connection is not None:
            try:
                connection.close()  # type: ignore[attr-defined]
            except (AttributeError, sqlite3.Error):
                pass


def enforce_credential_rule(
    admission: AuthorizationAdmission,
    rule: CredentialRule,
) -> RequestPrincipal:
    """Apply one route's presence rule after transport verification."""

    if rule is CredentialRule.REQUIRED and not admission.credential_present:
        raise AuthorizationContextUnavailable
    if rule is CredentialRule.FORBIDDEN and admission.credential_present:
        raise AuthorizationContextUnavailable
    return admission.principal


def bind_authorization_context(
    vault_root: Path,
    *,
    principal: RequestPrincipal,
    credential: object,
    rule: CredentialRule,
    now: int,
) -> RequestPrincipal:
    """Verify one bearer and enforce one already-classified route."""

    has_credential = credential is not ABSENT_CREDENTIAL
    if rule is CredentialRule.REQUIRED and not has_credential:
        raise AuthorizationContextUnavailable
    if rule is CredentialRule.FORBIDDEN and has_credential:
        raise AuthorizationContextUnavailable

    admission = verify_authorization_context(
        vault_root,
        principal=principal,
        credential=credential,
        now=now,
    )
    return enforce_credential_rule(admission, rule)
