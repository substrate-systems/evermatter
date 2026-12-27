"""FastMCP adapter for durable Evermatter-owned OAuth sessions."""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.cimd import (
    CIMDDocument,
    CIMDFetcher,
    CIMDFetchError,
    CIMDValidationError,
)
from fastmcp.server.auth.oauth_proxy import OAuthProxy
from fastmcp.server.auth.oauth_proxy.consent import _consent_state_base_name
from fastmcp.server.auth.oauth_proxy.models import (
    DEFAULT_AUTH_CODE_EXPIRY_SECONDS,
    HTTP_TIMEOUT_SECONDS,
    ClientCode,
    ConsentCSRFToken,
    _hash_token,
)
from fastmcp.server.auth.oauth_proxy.ui import create_error_html
from fastmcp.server.auth.redirect_validation import build_client_redirect
from fastmcp.server.auth.ssrf import SSRFFetchError
from fastmcp.server.dependencies import get_http_request
from key_value.aio.adapters.pydantic import PydanticAdapter
from mcp.server.auth.provider import AuthorizationCode, RefreshToken, TokenError
from mcp.server.auth.routes import create_protected_resource_routes
from mcp.server.auth.settings import RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import BaseModel, PrivateAttr
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route
from typing_extensions import override

from . import local_ingress, write_intake_confirmation, write_intake_settle
from .auth_sessions import (
    ACCESS_TOKEN_TTL_SECONDS,
    READ_SCOPE,
    WRITE_SCOPE,
    InvalidRefreshToken,
    SessionAuthority,
    SessionIdentity,
    SessionStoreUnavailable,
    defer_validation_cache,
)
from .cli_ops import OpError
from .governance.principal import (
    OriginSessionBinding,
    owner_principal,
    remote_owner_binding,
    request_scope,
)

logger = logging.getLogger(__name__)

OAUTH_AUTHORIZATION_SCOPES = ("offline_access", READ_SCOPE, WRITE_SCOPE)
OAUTH_RESOURCE_SCOPES = (READ_SCOPE, WRITE_SCOPE)
# A colon is outside the connector transaction ID's URL-safe alphabet.
_REVIEW_STATE_PREFIX = "kept-save:"


class _ReviewTransaction(BaseModel):
    """One browser login and its continuation for a specific prepared decision."""

    link: str
    consent_token: str
    verifier: str
    expires_at: float
    owner_id: int | None = None


class EvermatterSessionAccessToken(AccessToken):
    """An access token this install's durable session authority validated.

    The marker is the token's provenance: only `load_access_token` below
    returns this type, so principal resolution can tell a verified session
    from a raw bearer header, another verifier, or copied claims.
    """

    EVERMATTER_SESSION_PROVENANCE: ClassVar[bool] = True
    origin_session: OriginSessionBinding | None = None
    # The authority that verified this bearer, so the request revalidates its
    # origin through the same store and stale-grace cache. Never serialized.
    _verifier: Any = PrivateAttr(default=None)
    _login_family: str | None = PrivateAttr(default=None)
    # Whether the person approved this session for writes too (`load_access_token`).
    _may_write: bool = PrivateAttr(default=True)


class ClientDocumentUnavailable(RuntimeError):
    """The document that describes an app could not be read just now, and no copy is kept."""


# How long an app's last valid document stands in after its cache period ends,
# when its host cannot be reached.
CLIENT_DOCUMENT_KEEP_SECONDS = 24 * 3600
# How long a request waits for a newer document while a kept one can stand in.
# Clients give up on a token request after about 30 seconds.
CLIENT_DOCUMENT_REFRESH_WAIT_SECONDS = 3.0
_PASSING_STATUS = re.compile(r"HTTP (?:408|425|429|5\d\d) fetching ")
_LASTING_FAILURE = re.compile(r"(?:HTTP \d+ fetching |Response too large)")


def _document_out_of_reach(error: Exception) -> bool:
    """Whether a failed read says nothing about the app: a timeout, a lost connection, a busy host.

    A document that is gone, moved, too large or invalid is an answer about the app.
    """
    cause = error.__cause__
    if isinstance(cause, SSRFFetchError):
        message = str(cause)
        return _LASTING_FAILURE.match(message) is None or _PASSING_STATUS.match(message) is not None
    # A failed name lookup arrives as a refused address whose own cause is the socket error.
    return isinstance(getattr(cause, "__cause__", None), OSError)


class LastKnownDocumentFetcher(CIMDFetcher):
    """Reads app documents, and keeps the last valid one for a limited time while its host is out of reach.

    FastMCP reports a document it could not read as an unknown client. An app that
    is told so deletes its tokens and its registration, so one slow read would end
    a valid sign-in.
    """

    @override
    async def fetch(self, client_id_url: str) -> CIMDDocument:
        kept = self._cache.get(client_id_url)
        now = time.time()
        if kept is not None and (
            kept.must_revalidate or now >= kept.expires_at + CLIENT_DOCUMENT_KEEP_SECONDS
        ):
            kept = None
        wait = CLIENT_DOCUMENT_REFRESH_WAIT_SECONDS if kept is not None else None
        try:
            async with asyncio.timeout(wait):
                return await super().fetch(client_id_url)
        except TimeoutError as error:
            failure: Exception = error
        except (CIMDFetchError, CIMDValidationError) as error:
            if not _document_out_of_reach(error):
                self._remove_cache_entry(client_id_url)
                raise
            failure = error
        if kept is None:
            logger.warning("event=client_document outcome=unavailable")
            raise ClientDocumentUnavailable("the app's document cannot be read") from failure
        logger.warning(
            "event=client_document outcome=kept_copy_used past_cache_seconds=%d",
            max(0, now - kept.expires_at),
        )
        return kept.doc


class SessionStoreUnavailableMiddleware:
    """Map only session-store failures and unreadable app documents to retryable HTTP 503."""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await self.app(scope, receive, send)
        except (SessionStoreUnavailable, ClientDocumentUnavailable) as error:
            if scope.get("type") != "http":
                raise
            if isinstance(error, ClientDocumentUnavailable):
                description = "This app's description cannot be read right now; retry shortly."
            else:
                logger.warning("durable auth session store unavailable")
                description = (
                    "The authentication session store is temporarily unavailable; retry shortly."
                )
            response = JSONResponse(
                {"error": "temporarily_unavailable", "error_description": description},
                status_code=503,
                headers={"Retry-After": "5"},
            )
            await response(scope, receive, send)


class EvermatterSessionOAuthProxy(OAuthProxy):
    """Use GitHub once for identity, then issue and validate Evermatter sessions."""

    def __init__(
        self,
        *,
        session_authority: SessionAuthority,
        github_cleanup_transport: httpx.AsyncBaseTransport | None = None,
        local_verifier: Any = None,
        review_vault_root: Path | None = None,
        **kwargs: Any,
    ):
        if kwargs.get("upstream_revocation_endpoint") is not None:
            raise ValueError(
                "durable sessions use local RFC 7009 revocation, not an upstream endpoint"
            )
        kwargs["upstream_revocation_endpoint"] = None
        super().__init__(**kwargs)
        if self._cimd_manager is not None:
            self._cimd_manager._fetcher = LastKnownDocumentFetcher()
        self._session_authority = session_authority
        self._github_cleanup_transport = github_cleanup_transport
        #: Set only on a supervisor-owned worker: arms the local-ingress gate.
        self._local_verifier = local_verifier
        self._review_vault_root = review_vault_root
        # Connector consent and code routes cannot read or rewrite a review transaction.
        self._review_transactions = PydanticAdapter(
            key_value=self._client_storage,
            pydantic_model=_ReviewTransaction,
            default_collection="exomem-kept-save-confirmations",
            raise_on_validation_error=True,
        )
        self.revocation_options = RevocationOptions(enabled=True)

    @override
    async def exchange_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: AuthorizationCode,
    ) -> OAuthToken:
        code_model = await self._code_store.get(key=authorization_code.code)
        if code_model is None:
            raise TokenError("invalid_grant", "Authorization code not found")
        if code_model.client_id != client.client_id:
            raise TokenError("invalid_grant", "Authorization code client mismatch")

        consumed = await self._code_store.delete(key=authorization_code.code)
        if not consumed:
            raise TokenError("invalid_grant", "Authorization code not found")

        proof = code_model.idp_tokens.get("exomem_identity")
        if not isinstance(proof, dict):
            raise TokenError("invalid_grant", "Authorization identity proof is missing")
        try:
            raw_user_id = proof["github_user_id"]
            if isinstance(raw_user_id, bool):
                raise ValueError("boolean identity IDs are invalid")
            identity = SessionIdentity(
                github_user_id=int(raw_user_id),
                github_login=str(proof["github_login"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise TokenError(
                "invalid_grant", "Authorization identity proof is invalid"
            ) from error

        if client.client_id is None:
            raise TokenError("invalid_client", "Client ID is required")
        scopes = list(code_model.scopes)
        refresh_token: str | None = None
        if "offline_access" in scopes:
            bearer, _, refresh_token = await self._session_authority.issue_offline(
                client_id=client.client_id,
                scopes=scopes,
                identity=identity,
            )
            expires_in: int | None = ACCESS_TOKEN_TTL_SECONDS
        else:
            bearer, _ = await self._session_authority.issue(
                client_id=client.client_id,
                scopes=scopes,
                identity=identity,
            )
            expires_in = None
        return OAuthToken(
            access_token=bearer,
            token_type="Bearer",
            expires_in=expires_in,
            scope=" ".join(scopes) or None,
            refresh_token=refresh_token,
        )

    @override
    async def load_access_token(self, token: str) -> AccessToken | None:
        if local_ingress.current_grant() is not None:
            # Local ingress: the gate already verified this request's bearer
            # against the local audience. Only that exact bearer is accepted,
            # so an OAuth session presented there is refused.
            return local_ingress.access_token_for(token)
        # This is the only place a presented credential reaches validation, so
        # its absence from the log is what distinguishes "the client sent a
        # token we rejected" from "the client sent no token at all". Both
        # surface as an identical `POST /mcp 401` in the access log, and they
        # are different problems with different fixes: the first is a session
        # dying server-side, the second is a client that has stopped
        # presenting one. Without this line, silence is ambiguous rather than
        # reassuring.
        with defer_validation_cache():
            record = await self._session_authority.validate(token)
        if record is None:
            if self._presented_on_mcp_path():
                logger.info("event=credential_presented outcome=rejected")
            else:
                # FastMCP's app-wide bearer backend also calls this for the REST
                # API and uploads, whose own keys are checked after it; a
                # rejection there is not a dying session.
                logger.debug("event=credential_presented outcome=not_a_session")
            return None
        logger.debug("event=credential_presented outcome=accepted")
        verified = EvermatterSessionAccessToken(
            token=token,
            client_id=record.client_id,
            origin_session=OriginSessionBinding(
                session_id=record.session_id, generation=record.generation, audience=record.audience,
            ),
            scopes=list(record.scopes),
            expires_at=(
                None if record.expires_at is None else int(record.expires_at)
            ),
            resource=record.audience,
            claims={
                "sub": str(record.github_user_id),
                "github_user_id": record.github_user_id,
                "github_login": record.github_login,
                "iss": record.issuer,
                "aud": record.audience,
            },
        )
        verified._verifier = self._session_authority
        verified._login_family = record.family_id
        verified._may_write = not record.reads_only
        return verified

    def _presented_on_mcp_path(self) -> bool:
        """Whether the bearer under validation came with a request to the MCP endpoint.

        Without a request or a known MCP path, the answer is yes, so the
        rejection stays visible.
        """
        if self._mcp_path is None:
            return True
        try:
            request = get_http_request()
        except RuntimeError:
            return True
        request_path = str(request.scope.get("path") or "").rstrip("/") or "/"
        return request_path == (self._mcp_path.rstrip("/") or "/")

    @override
    async def load_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: str,
    ) -> RefreshToken | None:
        """Load only an Evermatter-owned refresh grant, never FastMCP legacy state."""
        if client.client_id is None:
            return None
        # Whether the client even attempts a refresh is the other half of the
        # picture: a client that re-authorizes from scratch every hour looks
        # the same from the access log as one whose refresh is being refused.
        grant = await self._session_authority.validate_refresh(
            refresh_token,
            client_id=client.client_id,
        )
        if grant is None:
            logger.info("event=refresh_attempted outcome=rejected")
            return None
        logger.info("event=refresh_attempted outcome=accepted")
        return RefreshToken(
            token=refresh_token,
            client_id=grant.client_id,
            scopes=list(grant.scopes),
            expires_at=None,
        )

    @override
    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        """Rotate an Evermatter refresh token through the shared session authority."""
        if client.client_id is None:
            raise TokenError("invalid_client", "Client ID is required")
        normalized_scopes = list(dict.fromkeys(scopes))
        try:
            access, record, next_refresh = await self._session_authority.rotate_refresh(
                refresh_token.token,
                client_id=client.client_id,
                scopes=normalized_scopes,
            )
        except InvalidRefreshToken as error:
            # Rotation refusals name their own cause already; surfacing it here
            # is what tells an operator a refresh loop is failing rather than
            # never being tried.
            logger.info("event=refresh_rotated outcome=refused reason=%s", error)
            raise TokenError("invalid_grant", str(error)) from error
        logger.info("event=refresh_rotated outcome=ok")
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_SECONDS,
            scope=" ".join(record.scopes) or None,
            refresh_token=next_refresh,
        )

    @override
    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        logger.info("event=session_revoked reason=oauth-client-revocation")
        await self._session_authority.revoke_bearer(
            token.token,
            reason="oauth-client-revocation",
        )

    @override
    def get_middleware(self) -> list:
        # The local-ingress gate must run before FastMCP authentication, and
        # this list is the only one FastMCP installs ahead of it.
        local_gate = (
            [
                Middleware(
                    local_ingress.LocalIngressMiddleware, verifier=self._local_verifier
                )
            ]
            if self._local_verifier is not None
            else []
        )
        return [
            *local_gate,
            Middleware(SessionStoreUnavailableMiddleware),
            *super().get_middleware(),
        ]

    @override
    def get_routes(self, mcp_path: str | None = None) -> list[Route]:
        """Keep protocol-only scopes out of protected-resource metadata."""
        routes = super().get_routes(mcp_path)
        if self._review_vault_root is not None:
            routes.append(Route(write_intake_settle.CONFIRM_PATH, self._review_route,
                                methods=["GET", "POST"]))
        if self._resource_url is None or self.issuer_url is None:
            return routes
        resource_routes = create_protected_resource_routes(
            resource_url=self._resource_url,
            authorization_servers=[self.issuer_url],
            scopes_supported=list(OAUTH_RESOURCE_SCOPES),
        )
        replacements = {route.path: route for route in resource_routes}
        return [replacements.get(route.path, route) for route in routes]

    @override
    def _build_upstream_authorize_url(
        self,
        txn_id: str,
        transaction: dict[str, Any],
    ) -> str:
        """Keep Evermatter protocol scopes out of the GitHub identity request."""
        upstream = super()._build_upstream_authorize_url(
            txn_id,
            {**transaction, "scopes": []},
        )
        parts = urlsplit(upstream)
        query = urlencode(
            [(key, value) for key, value in parse_qsl(parts.query) if key != "scope"]
        )
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))

    @override
    def _prepare_scopes_for_token_exchange(self, scopes: list[str]) -> list[str]:
        """GitHub proves identity only; downstream Evermatter scopes stay local."""
        del scopes
        return []

    async def _cleanup_github_token(self, access_token: str) -> None:
        if self._upstream_client_secret is None:
            logger.warning("GitHub OAuth token cleanup skipped: missing application secret")
            return
        endpoint = (
            "https://api.github.com/applications/"
            f"{self._upstream_client_id}/token"
        )
        try:
            async with httpx.AsyncClient(
                timeout=HTTP_TIMEOUT_SECONDS,
                transport=self._github_cleanup_transport,
            ) as client:
                response = await client.request(
                    "DELETE",
                    endpoint,
                    auth=(
                        self._upstream_client_id,
                        self._upstream_client_secret.get_secret_value(),
                    ),
                    json={"access_token": access_token},
                    headers={"Accept": "application/vnd.github+json"},
                )
            if response.status_code in {204, 404}:
                return
            logger.warning(
                "GitHub OAuth token cleanup failed with status %d",
                response.status_code,
            )
        except httpx.HTTPError as error:
            logger.warning(
                "GitHub OAuth token cleanup failed due to %s",
                type(error).__name__,
            )

    @staticmethod
    def _verified_identity_proof(verified: AccessToken | None) -> dict[str, Any] | None:
        if verified is None:
            return None
        claims = verified.claims or {}
        login = str(claims.get("login") or "").strip().casefold()
        raw_user_id = claims.get("sub") or verified.client_id
        if isinstance(raw_user_id, bool):
            return None
        try:
            user_id = int(raw_user_id)
        except (TypeError, ValueError):
            return None
        if not login or user_id <= 0:
            return None
        return {
            "exomem_identity": {
                "github_user_id": user_id,
                "github_login": login,
            }
        }

    @staticmethod
    def _error_response(message: str, *, status_code: int) -> HTMLResponse:
        return HTMLResponse(
            content=create_error_html(
                error_title="OAuth Error",
                error_message=message,
            ),
            status_code=status_code,
        )

    def _review_owner_id(self) -> int | None:
        binding = remote_owner_binding()
        if binding is not None and binding.issuer == str(self.base_url).rstrip("/"):
            return binding.user_id
        return None

    @staticmethod
    def _review_denied() -> HTMLResponse:
        return write_intake_confirmation.page(
            "Owner sign-in required", "Open the confirmation link and sign in as the owner.",
            status_code=403,
        )

    @staticmethod
    def _review_stale(error: OpError) -> HTMLResponse:
        return write_intake_confirmation.page(
            "Confirmation link unavailable", f"{error.message} {error.remediation}",
            status_code=410,
        )

    async def _bound_review(self, request: Request, txn_id: str,
                            key: str) -> _ReviewTransaction | None:
        transaction = await self._review_transactions.get(key=key)
        if transaction is None or transaction.expires_at <= time.time():
            return None
        if not self._verify_consent_binding_cookie(request, txn_id, transaction.consent_token):
            return None
        return transaction

    async def _review_route(self, request: Request) -> HTMLResponse | RedirectResponse:
        vault_root = self._review_vault_root
        owner_id = self._review_owner_id()
        if vault_root is None or owner_id is None or "authorization" in request.headers:
            return self._review_denied()
        if request.method == "POST":
            return await self._confirm_review(request, vault_root, owner_id)
        if request.method != "GET":
            return self._review_denied()
        link = request.query_params.get("link", "")
        try:
            # Validate possession before allocating OAuth state. This reads no stored input.
            await run_in_threadpool(write_intake_settle.preview, vault_root, link, details=False)
        except OpError as error:
            return self._review_stale(error)
        txn_id = _REVIEW_STATE_PREFIX + secrets.token_urlsafe(32)
        verifier, _ = self._generate_pkce_pair()
        ttl = DEFAULT_AUTH_CODE_EXPIRY_SECONDS
        transaction = _ReviewTransaction(
            link=link, consent_token=secrets.token_urlsafe(32), verifier=verifier,
            expires_at=time.time() + ttl,
        )
        await self._review_transactions.put(key=txn_id, value=transaction, ttl=ttl)
        upstream = self._build_upstream_authorize_url(txn_id, {"proxy_code_verifier": verifier})
        response = RedirectResponse(upstream, status_code=302,
                                    headers=write_intake_confirmation.PRIVATE_HEADERS)
        self._set_consent_binding_cookie(request, response, txn_id, transaction.consent_token)
        return response

    async def _review_callback(self, request: Request, txn_id: str,
                               idp_code: str | None) -> HTMLResponse:
        vault_root = self._review_vault_root
        owner_id = self._review_owner_id()
        if (vault_root is None or owner_id is None or not idp_code
                or "authorization" in request.headers):
            return self._review_denied()
        transaction = await self._bound_review(request, txn_id, txn_id)
        if transaction is None or not await self._review_transactions.delete(key=txn_id):
            return self._review_denied()
        proof = await self._exchange_identity(
            idp_code, {"proxy_code_verifier": transaction.verifier},
        )
        if isinstance(proof, HTMLResponse):
            proof.headers.update(write_intake_confirmation.PRIVATE_HEADERS)
            return proof
        proved_owner = proof["exomem_identity"]["github_user_id"]
        if proved_owner != owner_id or self._review_owner_id() != owner_id:
            return self._review_denied()
        try:
            with request_scope(owner_principal(surface="review-confirmation")):
                review = await run_in_threadpool(
                    write_intake_settle.preview, vault_root, transaction.link, details=True,
                )
        except OpError as error:
            return self._review_stale(error)
        now = time.time()
        ttl = transaction.expires_at - now
        if ttl <= 0:
            return self._review_denied()
        csrf = secrets.token_urlsafe(32)
        await self._consent_csrf_store.put(
            key=_hash_token(csrf), value=ConsentCSRFToken(txn_id=txn_id,
                                                        expires_at=transaction.expires_at), ttl=ttl,
        )
        # A late OAuth callback cannot recreate a consumed form. It can only take the login key.
        await self._review_transactions.put(
            key=f"form:{txn_id}", value=transaction.model_copy(update={"owner_id": owner_id}),
            ttl=ttl,
        )
        response = write_intake_confirmation.review_form(review, txn_id, csrf)
        self._set_consent_state_cookie(response, csrf, txn_id, now)
        return response

    async def _confirm_review(
        self, request: Request, vault_root: Path, owner_id: int,
    ) -> HTMLResponse:
        fields = await write_intake_confirmation.form_fields(request)
        if fields is None:
            return self._review_denied()
        txn_id, csrf = fields
        if not txn_id.startswith(_REVIEW_STATE_PREFIX):
            return self._review_denied()
        key = f"form:{txn_id}"
        transaction = await self._bound_review(request, txn_id, key)
        if transaction is None or transaction.owner_id != owner_id:
            return self._review_denied()
        csrf_key = _hash_token(csrf)
        token = await self._consent_csrf_store.get(key=csrf_key)
        cookie_name = self._cookie_name(_consent_state_base_name(csrf))
        cookie = self._read_consent_state_cookies(request).get(cookie_name)
        if (token is None or token.txn_id != txn_id or token.expires_at <= time.time()
                or cookie is None or cookie[0] != txn_id):
            return self._review_denied()
        if not await self._review_transactions.delete(key=key):
            return self._review_denied()
        await self._consent_csrf_store.delete(key=csrf_key)
        try:
            result = await run_in_threadpool(
                write_intake_settle.confirm, vault_root, transaction.link,
            )
            response = write_intake_confirmation.review_result(result)
        except OpError as error:
            response = self._review_stale(error)
        self._clear_consent_state_for_transaction(request, response, txn_id, include_legacy=False)
        self._clear_consent_binding_cookie(request, response, txn_id)
        return response

    async def _exchange_identity(self, idp_code: str,
                                 transaction: dict[str, Any]) -> dict[str, Any] | HTMLResponse:
        """Verify the upstream identity and dispose of the GitHub token before returning."""
        idp_redirect_uri = f"{str(self.base_url).rstrip('/')}{self._redirect_path}"
        token_params: dict[str, Any] = {
            "url": self._upstream_token_endpoint,
            "code": idp_code,
            "redirect_uri": idp_redirect_uri,
        }
        proxy_code_verifier = transaction.get("proxy_code_verifier")
        if proxy_code_verifier:
            token_params["code_verifier"] = proxy_code_verifier
        exchange_scopes = self._prepare_scopes_for_token_exchange(transaction.get("scopes") or [])
        if exchange_scopes:
            token_params["scope"] = " ".join(exchange_scopes)
        token_params.update(self._extra_token_params)
        try:
            async with self._upstream_oauth_client() as oauth_client:
                idp_tokens: dict[str, Any] = await oauth_client.fetch_token(**token_params)
        except Exception as exchange_error:  # noqa: BLE001 - OAuth callback boundary
            logger.error("IdP token exchange failed due to %s", type(exchange_error).__name__)
            return self._error_response("Token exchange with identity provider failed.",
                                        status_code=500)
        raw_access_token = idp_tokens.get("access_token")
        if not isinstance(raw_access_token, str) or not raw_access_token:
            idp_tokens.clear()
            return self._error_response("Identity provider returned no usable access token.",
                                        status_code=403)
        proof: dict[str, Any] | None = None
        try:
            verified = await self._token_validator.verify_token(raw_access_token)
            proof = self._verified_identity_proof(verified)
        except Exception as verification_error:  # noqa: BLE001 - reject verifier failures
            logger.warning("GitHub identity verification failed due to %s",
                           type(verification_error).__name__)
        finally:
            await self._cleanup_github_token(raw_access_token)
            idp_tokens.clear()
        if proof is None:
            return self._error_response("The authorized GitHub identity is not permitted.",
                                        status_code=403)
        return proof

    @override
    async def _handle_idp_callback(
        self, request: Request
    ) -> HTMLResponse | RedirectResponse:
        """Exchange, verify, dispose, and retain only a minimal identity proof."""
        try:
            idp_code = request.query_params.get("code")
            txn_id = request.query_params.get("state")
            error = request.query_params.get("error")

            if txn_id and txn_id.startswith(_REVIEW_STATE_PREFIX):
                return await self._review_callback(request, txn_id, idp_code if not error else None)

            if not idp_code and not error:
                return self._error_response(
                    "Missing authorization code or transaction ID from the identity provider.",
                    status_code=400,
                )

            transaction_model = (
                await self._transaction_store.get(key=txn_id) if txn_id else None
            )

            if error:
                error_description = request.query_params.get("error_description")
                if transaction_model:
                    client_redirect_uri = transaction_model.client_redirect_uri
                    if not self._validate_client_redirect_uri(client_redirect_uri):
                        return self._error_response(
                            "Invalid redirect URI",
                            status_code=400,
                        )
                    error_params: dict[str, str] = {
                        "error": error,
                        "state": transaction_model.client_state,
                    }
                    if error_description:
                        error_params["error_description"] = error_description
                    return RedirectResponse(
                        url=build_client_redirect(
                            client_redirect_uri,
                            error_params,
                            iss=str(self.issuer_url),
                        ),
                        status_code=302,
                    )
                return self._error_response(
                    f"Authentication failed: {error_description or 'Unknown error'}",
                    status_code=400,
                )

            if not txn_id or transaction_model is None:
                return self._error_response(
                    "Invalid or expired authorization transaction. Please try authenticating again.",
                    status_code=400,
                )
            if not self._validate_client_redirect_uri(
                transaction_model.client_redirect_uri
            ):
                return self._error_response("Invalid redirect URI", status_code=400)

            if self._require_authorization_consent in (True, "remember"):
                consent_token = transaction_model.consent_token
                if not consent_token:
                    return self._error_response(
                        "Invalid authorization flow. Please try authenticating again.",
                        status_code=403,
                    )
                if not self._verify_consent_binding_cookie(
                    request, txn_id, consent_token
                ):
                    return self._error_response(
                        "Authorization session mismatch. Please try authenticating again.",
                        status_code=403,
                    )

            transaction = transaction_model.model_dump()
            proof = await self._exchange_identity(idp_code, transaction)
            if isinstance(proof, HTMLResponse):
                return proof

            client_code = secrets.token_urlsafe(32)
            code_expires_at = int(time.time() + DEFAULT_AUTH_CODE_EXPIRY_SECONDS)
            await self._code_store.put(
                key=client_code,
                value=ClientCode(
                    code=client_code,
                    client_id=transaction["client_id"],
                    redirect_uri=transaction["client_redirect_uri"],
                    code_challenge=transaction["code_challenge"],
                    code_challenge_method=transaction["code_challenge_method"],
                    scopes=transaction["scopes"],
                    idp_tokens=proof,
                    expires_at=code_expires_at,
                    created_at=time.time(),
                ),
                ttl=DEFAULT_AUTH_CODE_EXPIRY_SECONDS,
            )
            await self._transaction_store.delete(key=txn_id)

            callback_url = build_client_redirect(
                transaction["client_redirect_uri"],
                {"code": client_code, "state": transaction["client_state"]},
                iss=str(self.issuer_url),
            )
            response = RedirectResponse(url=callback_url, status_code=302)
            self._clear_consent_binding_cookie(request, response, txn_id)
            return response
        except Exception as callback_error:  # noqa: BLE001 - preserve callback error page
            logger.error(
                "OAuth callback processing failed due to %s",
                type(callback_error).__name__,
            )
            return self._error_response(
                "Internal server error during OAuth callback processing. Please try again.",
                status_code=500,
            )
