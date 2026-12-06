"""The protected executor service: it serves the restore permission and the serving Pod's import registration
(contain-cloud-controller-compromise D4, "Restore execution" and "Protected import recipients").

A restore worker sends its Kubernetes credential and the name of its operation. The route authenticates that
worker against the writer-fence journal, reads the storage under its data mount from the Kubernetes API, has Substrate
sign the permission, consumes it once in the journal and returns the receipt. The exchange itself is
`cloud_restore_executor`; this module configures it, serves it and keeps its credentials current.

A serving Pod sends its projected token, its reply key and a proof of the key. The registration route, in
`cloud_import_registration`, authenticates the Pod, reads its storage and records the key. Both routes share one
listener and each keeps its own capacity, so a fleet's renewals cannot take a restore worker's slots.

A malformed setting stops the process at start: a wrong trust anchor is a wrong state, not a transient one.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import ssl
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import httpx
import prometheus_client
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import cloud_cell, cloud_grant, cloud_origin
from .cloud_binding_store import StorageBindingJournal
from .cloud_executor_db import executor_pool
from .cloud_import_registration import (
    REGISTRATION_PATH,
    RegistrationOutcome,
    protected_import_registration_route,
)
from .cloud_restore_evidence import MountEvidenceReader
from .cloud_restore_executor import (
    SUBSTRATE_PERMISSION_PATH,
    PermissionRefused,
    PermissionRequest,
    PermissionUnavailable,
    RestorePermissionIssuer,
    SubstrateSigner,
)
from .cloud_restore_permission import RESTORE_PERMISSION_PATH
from .cloud_restore_worker import (
    WORKER_CONTAINER,
    WORKER_MOUNT_PATH,
    WORKER_MOUNT_READ_ONLY,
    worker_names,
)
from .cloud_service_config import ServiceConfigError, setting
from .cloud_service_tls import reload_when_rewritten, server, server_context
from .cloud_serving_registration import ServingRegistrations
from .cloud_worker_identity import TOKEN_MAX_BYTES
from .cloud_writer_fence import WriterFenceJournal

URL_ENV = "EXOMEM_EXECUTOR_URL"
DATABASE_DSN_ENV = "EXOMEM_EXECUTOR_DATABASE_DSN"
SUBSTRATE_ORIGIN_ENV = "EXOMEM_EXECUTOR_SUBSTRATE_ORIGIN"
SECRET_ENV = "EXOMEM_CLOUD_RESTORE_EXECUTOR_SECRET"
NAMESPACE_PREFIX_ENV = "EXOMEM_EXECUTOR_CELL_NAMESPACE_PREFIX"
TLS_DIR_ENV = "EXOMEM_EXECUTOR_TLS_DIR"

LISTEN_PORT = 8770
METRICS_PORT = 9090
# Where Kubernetes mounts a Pod's own credential and the cluster CA; fixed by Kubernetes.
SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
# The files that cert-manager writes into a certificate's Secret; the CA name is the file next to the cluster credential.
CERTIFICATE, KEY, CA = "tls.crt", "tls.key", "ca.crt"

# Each route's capacity and the listener's, which is larger than both together so that a route can answer "busy" itself.
_ROUTE_CAPACITY = 16
_REGISTRATION_CAPACITY = 16
_LISTENER_CONCURRENCY = 64
_REQUEST_BYTES = 1024
_TOKEN_REREAD_SECONDS = 60.0
_CLIENT_TIMEOUT = httpx.Timeout(2.0, connect=1.0)
# Shape checks of fields whose format Kubernetes or the shared secret's definition fixes, not word lists.
# The secret is printable ASCII without whitespace and at least 32 characters; Substrate checks the same shape.
_SECRET_SHAPE = re.compile(r"[\x21-\x7e]{32,}")
# A cell namespace is the prefix and a 16-character cell ID, inside the 63-character limit of a name.
_NAMESPACE_PREFIX_SHAPE = re.compile(r"(?=.{1,47}$)[a-z0-9][-a-z0-9]*-")

logger = logging.getLogger(__name__)


def _https_origin(value: str, name: str) -> str:
    parts = urlsplit(value)
    try:
        valid = (parts.scheme == "https" and parts.hostname and parts.username is None and parts.password is None
                 and not parts.path and not parts.query and not parts.fragment and parts.port != 0)
    except ValueError:
        valid = False
    if not valid:
        raise ServiceConfigError(f"{name} must be an https origin without a path")
    return f"https://{parts.netloc}"


def _grant_key(value: str, name: str) -> str:
    try:
        cloud_origin.load_public_key(value, name, cloud_grant.GRANT_KEY_INVALID)
    except cloud_cell.CloudConfigError:
        raise ServiceConfigError(f"{name} must be an Ed25519 public key") from None
    return value


@dataclass(frozen=True, slots=True)
class ExecutorConfig:
    url: str
    database_dsn: str
    substrate_origin: str
    secret: str
    grant_public_key: str
    grant_next_public_key: str
    namespace_prefix: str
    tls_dir: Path
    kubernetes_origin: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> ExecutorConfig:
        # The secret keeps its bytes: trimming it would hide a mismatch with Substrate's copy.
        if not _SECRET_SHAPE.fullmatch(env.get(SECRET_ENV, "")):
            raise ServiceConfigError(f"{SECRET_ENV} must be 32 or more printable ASCII characters without whitespace")
        namespace_prefix = setting(env, NAMESPACE_PREFIX_ENV)
        if not _NAMESPACE_PREFIX_SHAPE.fullmatch(namespace_prefix):
            raise ServiceConfigError(f"{NAMESPACE_PREFIX_ENV} is not a cell namespace prefix")
        host, kube_port = env.get("KUBERNETES_SERVICE_HOST", ""), env.get("KUBERNETES_SERVICE_PORT", "")
        if not host or not (kube_port.isascii() and kube_port.isdecimal()):
            raise ServiceConfigError("the Pod has no in-cluster Kubernetes address")
        grant_next = env.get(cloud_grant.GRANT_NEXT_PUBLIC_KEY_ENV, "").strip()
        return cls(
            url=_https_origin(setting(env, URL_ENV), URL_ENV),
            database_dsn=setting(env, DATABASE_DSN_ENV),
            substrate_origin=_https_origin(setting(env, SUBSTRATE_ORIGIN_ENV), SUBSTRATE_ORIGIN_ENV),
            secret=env[SECRET_ENV],
            grant_public_key=_grant_key(
                setting(env, cloud_grant.GRANT_PUBLIC_KEY_ENV).strip(), cloud_grant.GRANT_PUBLIC_KEY_ENV,
            ),
            grant_next_public_key=_grant_key(grant_next, cloud_grant.GRANT_NEXT_PUBLIC_KEY_ENV) if grant_next else "",
            namespace_prefix=namespace_prefix,
            tls_dir=Path(setting(env, TLS_DIR_ENV)),
            kubernetes_origin=f"https://{f'[{host}]' if ':' in host else host}:{kube_port}",
        )

    def cell_namespace(self, cell_id: str) -> str:
        return f"{self.namespace_prefix}{cell_id}"


class ServiceAccountAuth(httpx.Auth):
    """The executor's own Kubernetes credential. The kubelet rotates the projected token, so it is read again
    at most every minute instead of once at start."""

    def __init__(self, token_file: Path, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._file, self._clock = token_file, clock
        self._token = ""
        self._read_at = 0.0

    def auth_flow(self, request: httpx.Request) -> Iterator[httpx.Request]:
        now = self._clock()
        if not self._token or now - self._read_at >= _TOKEN_REREAD_SECONDS:
            self._token, self._read_at = self._file.read_text(encoding="ascii").strip(), now
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request


class Outcome(StrEnum):
    """What a request ends in. One value drives the status, the event and the metric."""

    GRANTED = "granted"
    REFUSED = "refused"
    UNAVAILABLE = "unavailable"
    MALFORMED = "malformed"
    BUSY = "busy"
    FAILED = "failed"


# The statuses the restore worker's retry contract reads: 429 and 503 are retried, 403 and 400 are final.
_ANSWERS = {
    Outcome.REFUSED: (403, "RESTORE_PERMISSION_REFUSED"),
    Outcome.UNAVAILABLE: (503, "RESTORE_PERMISSION_UNAVAILABLE"),
    Outcome.FAILED: (503, "RESTORE_PERMISSION_UNAVAILABLE"),
    Outcome.MALFORMED: (400, "RESTORE_PERMISSION_MALFORMED"),
    Outcome.BUSY: (429, "RESTORE_PERMISSION_BUSY"),
}
_NO_STORE = {"Cache-Control": "no-store"}


class _Metrics:
    def __init__(self, registry: prometheus_client.CollectorRegistry) -> None:
        # The buckets span the route's own budget: 3.5 s before signing and 2 s to consume.
        self.latency = prometheus_client.Histogram(
            "exomem_executor_restore_permission_seconds", "Time to answer a restore permission request.",
            buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.5, 5.5), registry=registry,
        )
        self.outcomes = prometheus_client.Counter(
            "exomem_executor_restore_permission_total", "Restore permission requests by outcome.", ["outcome"],
            registry=registry,
        )


class _RegistrationMetrics:
    def __init__(self, registry: prometheus_client.CollectorRegistry) -> None:
        # The buckets end at the route's own 3 s deadline.
        self.latency = prometheus_client.Histogram(
            "exomem_executor_import_registration_seconds", "Time to answer a serving registration request.",
            buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0), registry=registry,
        )
        self.outcomes = prometheus_client.Counter(
            "exomem_executor_import_registration_total", "Serving registration requests by outcome.", ["outcome"],
            registry=registry,
        )

    def observe(self, outcome: RegistrationOutcome, seconds: float) -> None:
        self.latency.observe(seconds)
        self.outcomes.labels(outcome=outcome.value).inc()
        # Content-free: the outcome names no cell, Pod or key.
        logger.info("import registration %s", outcome.value)


async def _body(request: Request) -> bytes | None:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > _REQUEST_BYTES:
            return None
    return bytes(body)


def _restore_route(issuer: RestorePermissionIssuer, registry: prometheus_client.CollectorRegistry) -> Route:
    metrics = _Metrics(registry)
    in_flight = 0

    async def decide(request: Request) -> tuple[Outcome, str | None]:
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not values[0].startswith("Bearer ") or len(values[0]) > TOKEN_MAX_BYTES + 7:
            return Outcome.REFUSED, None
        body = await _body(request)
        try:
            permission_request = PermissionRequest.model_validate_json(body) if body is not None else None
        except ValidationError:
            permission_request = None
        if permission_request is None:
            return Outcome.MALFORMED, None
        try:
            return Outcome.GRANTED, await issuer.issue(permission_request, values[0][7:])
        except PermissionRefused:
            return Outcome.REFUSED, None
        except (PermissionUnavailable, TimeoutError, OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
            # A dependency that did not answer, such as a connection dropped while the journal committed. The same
            # worker process asks again and the journal returns the receipt it already holds.
            return Outcome.UNAVAILABLE, None
        except Exception as error:  # noqa: BLE001 -- a defect must still answer 503 so that the worker retries.
            # A defect. The worker may still ask again, because every step before the consume leaves no trace.
            logger.error("restore permission failed: %s", type(error).__name__)
            return Outcome.FAILED, None

    async def restore_permission(request: Request) -> Response:
        nonlocal in_flight
        started = time.monotonic()
        if in_flight >= _ROUTE_CAPACITY:
            outcome, grant = Outcome.BUSY, None
        else:
            in_flight += 1
            try:
                outcome, grant = await decide(request)
            finally:
                in_flight -= 1
        metrics.latency.observe(time.monotonic() - started)
        metrics.outcomes.labels(outcome=outcome.value).inc()
        logger.info("restore permission %s", outcome.value)
        if grant is not None:
            return JSONResponse({"grant": grant}, headers=_NO_STORE)
        status, code = _ANSWERS[outcome]
        retry = {"Retry-After": "1"} if status in (429, 503) else {}
        return JSONResponse({"code": code}, status_code=status, headers={**_NO_STORE, **retry})

    return Route(RESTORE_PERMISSION_PATH, restore_permission, methods=["POST"])


def executor_app(
    issuer: RestorePermissionIssuer, registry: prometheus_client.CollectorRegistry, registration: Route | None = None,
) -> Starlette:
    """The restore route, the serving registration route and `/healthz`. A test of restore alone passes no registration."""

    async def healthz(_request: Request) -> Response:
        # No dependency: this answers whether the process serves, not whether Postgres or Kubernetes do.
        return JSONResponse({"status": "ok"}, headers=_NO_STORE)

    return Starlette(routes=[
        _restore_route(issuer, registry),
        *([registration] if registration is not None else []),
        Route("/healthz", healthz, methods=["GET"]),
    ])


def build_registration_route(
    config: ExecutorConfig, *, pool: asyncpg.Pool, kubernetes_api: httpx.AsyncClient,
    registry: prometheus_client.CollectorRegistry,
) -> Route:
    return protected_import_registration_route(
        api=kubernetes_api, audience=config.url + REGISTRATION_PATH, cell_namespace=config.cell_namespace,
        store=ServingRegistrations(pool), concurrency=_REGISTRATION_CAPACITY,
        observe=_RegistrationMetrics(registry).observe,
    )


def build_issuer(
    config: ExecutorConfig, *, pool: asyncpg.Pool, kubernetes_api: httpx.AsyncClient, substrate: httpx.AsyncClient,
) -> RestorePermissionIssuer:
    def names(fence):
        return worker_names(fence, config.cell_namespace)

    return RestorePermissionIssuer(
        journal=WriterFenceJournal(pool),
        signer=SubstrateSigner(substrate, config.substrate_origin + SUBSTRATE_PERMISSION_PATH, config.secret),
        kubernetes_api=kubernetes_api,
        audience=config.url + RESTORE_PERMISSION_PATH,
        grant_public_key=config.grant_public_key,
        grant_next_public_key=config.grant_next_public_key,
        worker_names=names,
        physical_device_id=MountEvidenceReader(
            kubernetes_api=kubernetes_api, store=StorageBindingJournal(pool), worker_names=names,
            container=WORKER_CONTAINER, mount_path=WORKER_MOUNT_PATH, read_only=WORKER_MOUNT_READ_ONLY,
        ),
    )


async def serve(config: ExecutorConfig) -> None:
    cluster_ca = SERVICE_ACCOUNT_DIR / CA
    own = (config.tls_dir / CERTIFICATE, config.tls_dir / KEY)
    listener_context = server_context(*own)
    kubernetes_api = httpx.AsyncClient(
        base_url=config.kubernetes_origin, verify=ssl.create_default_context(cafile=cluster_ca),
        auth=ServiceAccountAuth(SERVICE_ACCOUNT_DIR / "token"), timeout=_CLIENT_TIMEOUT, trust_env=False,
    )
    substrate = httpx.AsyncClient(
        verify=ssl.create_default_context(), timeout=httpx.Timeout(1.5), trust_env=False,
    )
    pool = await executor_pool(config.database_dsn)
    background: list[asyncio.Task] = []
    try:
        issuer = build_issuer(config, pool=pool, kubernetes_api=kubernetes_api, substrate=substrate)
        registration = build_registration_route(
            config, pool=pool, kubernetes_api=kubernetes_api, registry=prometheus_client.REGISTRY,
        )
        app = executor_app(issuer, prometheus_client.REGISTRY, registration)
        prometheus_client.start_http_server(METRICS_PORT, registry=prometheus_client.REGISTRY)
        # The listener loads its certificate again when cert-manager rewrites the files.
        background = [asyncio.create_task(reload_when_rewritten(own, lambda: listener_context.load_cert_chain(*own)))]
        await server(app, listener_context, port=LISTEN_PORT, concurrency=_LISTENER_CONCURRENCY).serve()
    finally:
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        await asyncio.gather(kubernetes_api.aclose(), substrate.aclose(), pool.close())


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx logs each request line, which names nodes and namespaces.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        config = ExecutorConfig.from_env(os.environ)
    except ServiceConfigError as error:
        sys.exit(f"protected executor: {error}")
    asyncio.run(serve(config))


if __name__ == "__main__":
    main()
