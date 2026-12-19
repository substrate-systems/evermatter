"""The protected executor service: it serves the restore permission and the serving Pod's import registration
(contain-cloud-controller-compromise D4, "Restore execution" and "Protected import recipients").

A restore worker sends its Kubernetes credential and the name of its operation. The route authenticates that
worker against the writer-fence journal, reads the storage under its data mount from the Kubernetes API, has Substrate
sign the permission, consumes it once in the journal and returns the receipt. The exchange itself is
`cloud_restore_executor`; this module configures it, serves it and keeps its credentials current.

A serving Pod sends its projected token, its reply key and a proof of the key. The registration route, in
`cloud_import_registration`, authenticates the Pod, reads its storage and records the key. Both routes share one
listener and each keeps its own capacity, so a fleet's renewals cannot take a restore worker's slots.

A protected export's pause, upload and pack Pods call the routes of `cloud_export_executor`, which publish the export
through `cloud_export_attempts` and clean up through `cloud_export_sweeper`. They run only when the staging settings
below are set, so an executor without the `executor_staging` key serves the other two routes unchanged.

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
from .cloud_export_attempts import ExportAttempts
from .cloud_export_executor import Outcome as ExportOutcome
from .cloud_export_executor import ProtectedExports
from .cloud_export_protocol import EXPORT_PATH, PHASE_STEPS, PRESIGN_MAX_SECONDS
from .cloud_export_storage import ExportStorage, staging_client
from .cloud_export_sweeper import ExportSweeper, SweepResult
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

URL_ENV = "EVERMATTER_EXECUTOR_URL"
DATABASE_DSN_ENV = "EVERMATTER_EXECUTOR_DATABASE_DSN"
SUBSTRATE_ORIGIN_ENV = "EVERMATTER_EXECUTOR_SUBSTRATE_ORIGIN"
SECRET_ENV = "EVERMATTER_CLOUD_RESTORE_EXECUTOR_SECRET"
NAMESPACE_PREFIX_ENV = "EVERMATTER_EXECUTOR_CELL_NAMESPACE_PREFIX"
# rename-stored-identifiers-to-evermatter D7: the prefix of cells created after the cutover. Optional, so this
# executor still starts under a chart that predates it; a cell namespace under either prefix is then found.
NEW_NAMESPACE_PREFIX_ENV = "EVERMATTER_EXECUTOR_NEW_CELL_NAMESPACE_PREFIX"
TLS_DIR_ENV = "EVERMATTER_EXECUTOR_TLS_DIR"
# The owner exports' staging bucket and the `executor_staging` key, which only this executor holds.
STAGING_ENDPOINT_ENV = "EVERMATTER_EXECUTOR_STAGING_ENDPOINT"
STAGING_BUCKET_ENV = "EVERMATTER_EXECUTOR_STAGING_BUCKET"
STAGING_KEY_ID_ENV = "EVERMATTER_EXECUTOR_STAGING_KEY_ID"
STAGING_KEY_ENV = "EVERMATTER_EXECUTOR_STAGING_APPLICATION_KEY"
# The chart's one `cellctl.exportTtlHours` value reaches the executor under the name that cellctl reads it by.
EXPORT_TTL_ENV = "EVERMATTER_EXPORT_TTL_HOURS"

LISTEN_PORT = 8770
METRICS_PORT = 9090
# Where Kubernetes mounts a Pod's own credential and the cluster CA; fixed by Kubernetes.
SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
# The files that cert-manager writes into a certificate's Secret; the CA name is the file next to the cluster credential.
CERTIFICATE, KEY, CA = "tls.crt", "tls.key", "ca.crt"

# Each route's capacity and the listener's, which is larger than both together so that a route can answer "busy" itself.
_ROUTE_CAPACITY = 16
_REGISTRATION_CAPACITY = 16
# Each export step lane: JSON steps like the other routes, and ranges at four so that their 8 MiB buffers stay at 32 MiB.
_EXPORT_JSON_CAPACITY = 16
_EXPORT_RANGE_CAPACITY = 4
_LISTENER_CONCURRENCY = 64
_REQUEST_BYTES = 1024
_TOKEN_REREAD_SECONDS = 60.0
_CLIENT_TIMEOUT = httpx.Timeout(2.0, connect=1.0)
# Shape checks of fields whose format Kubernetes or the shared secret's definition fixes, not word lists.
# The secret is printable ASCII without whitespace and at least 32 characters; Substrate checks the same shape.
_SECRET_SHAPE = re.compile(r"[\x21-\x7e]{32,}")
# S3 fixes the shape of a bucket name: 3 to 63 lowercase letters, digits, dots and hyphens.
_BUCKET_SHAPE = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
# The chart's closed pair (_cell-namespace.tpl); any other value would widen what counts as a cell namespace.
CELL_NAMESPACE_PREFIXES = ("exo-cell-", "evm-cell-")

logger = logging.getLogger(__name__)


def _https_origin(value: str, name: str) -> str:
    origin = cloud_origin.https_origin(value)
    if origin is None:
        raise ServiceConfigError(f"{name} must be an https origin without a path")
    return origin


def _grant_key(value: str, name: str) -> str:
    try:
        cloud_origin.load_public_key(value, name, cloud_grant.GRANT_KEY_INVALID)
    except cloud_cell.CloudConfigError:
        raise ServiceConfigError(f"{name} must be an Ed25519 public key") from None
    return value


@dataclass(frozen=True, slots=True)
class StagingConfig:
    endpoint: str
    bucket: str
    key_id: str
    key_secret: str
    export_ttl_hours: int
    available: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> StagingConfig | None:
        """The export staging settings, or None when none is set. A partial set stops the process."""
        names = (STAGING_ENDPOINT_ENV, STAGING_BUCKET_ENV, STAGING_KEY_ID_ENV, STAGING_KEY_ENV)
        if not any(env.get(name) for name in names):
            return None
        endpoint = _https_origin(setting(env, STAGING_ENDPOINT_ENV), STAGING_ENDPOINT_ENV)
        bucket = setting(env, STAGING_BUCKET_ENV)
        if not _BUCKET_SHAPE.fullmatch(bucket):
            raise ServiceConfigError(f"{STAGING_BUCKET_ENV} is not a bucket name")
        hours = setting(env, EXPORT_TTL_ENV)
        # The provider's presign maximum is seven days; the chart's guard states the same bound.
        if not (hours.isascii() and hours.isdecimal() and 1 <= int(hours) <= PRESIGN_MAX_SECONDS // 3600):
            raise ServiceConfigError(f"{EXPORT_TTL_ENV} must be a whole number of hours within the presign maximum")
        # The two key fields arrive together from one Secret. When that Secret is absent the executor must still
        # serve restore and registration; the export routes then answer unavailable until the next rollout.
        key_id, key_secret = env.get(STAGING_KEY_ID_ENV, ""), env.get(STAGING_KEY_ENV, "")
        if (key_id == "") != (key_secret == ""):
            raise ServiceConfigError(f"{STAGING_KEY_ID_ENV} and {STAGING_KEY_ENV} must arrive together")
        return cls(endpoint, bucket, key_id, key_secret, int(hours), bool(key_id))


@dataclass(frozen=True, slots=True)
class ExecutorConfig:
    url: str
    database_dsn: str
    substrate_origin: str
    secret: str
    grant_public_key: str
    grant_next_public_key: str
    namespace_prefixes: tuple[str, ...]
    tls_dir: Path
    kubernetes_origin: str
    staging: StagingConfig | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> ExecutorConfig:
        # The secret keeps its bytes: trimming it would hide a mismatch with Substrate's copy.
        if not _SECRET_SHAPE.fullmatch(env.get(SECRET_ENV, "")):
            raise ServiceConfigError(f"{SECRET_ENV} must be 32 or more printable ASCII characters without whitespace")
        namespace_prefixes = (setting(env, NAMESPACE_PREFIX_ENV),)
        if namespace_prefixes[0] != CELL_NAMESPACE_PREFIXES[0]:
            raise ServiceConfigError(f"{NAMESPACE_PREFIX_ENV} must be {CELL_NAMESPACE_PREFIXES[0]!r}")
        if new_prefix := env.get(NEW_NAMESPACE_PREFIX_ENV, ""):
            if new_prefix != CELL_NAMESPACE_PREFIXES[1]:
                raise ServiceConfigError(f"{NEW_NAMESPACE_PREFIX_ENV} must be {CELL_NAMESPACE_PREFIXES[1]!r}")
            namespace_prefixes = (*namespace_prefixes, new_prefix)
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
            namespace_prefixes=namespace_prefixes,
            tls_dir=Path(setting(env, TLS_DIR_ENV)),
            kubernetes_origin=f"https://{f'[{host}]' if ':' in host else host}:{kube_port}",
            staging=StagingConfig.from_env(env),
        )

    def cell_namespaces(self, cell_id: str) -> tuple[str, ...]:
        """Every name the cell's namespace may have; Kubernetes holds at most one of them."""
        return tuple(f"{prefix}{cell_id}" for prefix in self.namespace_prefixes)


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
            "evermatter_executor_restore_permission_seconds", "Time to answer a restore permission request.",
            buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.5, 5.5), registry=registry,
        )
        self.outcomes = prometheus_client.Counter(
            "evermatter_executor_restore_permission_total", "Restore permission requests by outcome.", ["outcome"],
            registry=registry,
        )


class _RegistrationMetrics:
    def __init__(self, registry: prometheus_client.CollectorRegistry) -> None:
        # The buckets end at the route's own 3 s deadline.
        self.latency = prometheus_client.Histogram(
            "evermatter_executor_import_registration_seconds", "Time to answer a serving registration request.",
            buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0), registry=registry,
        )
        self.outcomes = prometheus_client.Counter(
            "evermatter_executor_import_registration_total", "Serving registration requests by outcome.", ["outcome"],
            registry=registry,
        )

    def observe(self, outcome: RegistrationOutcome, seconds: float) -> None:
        self.latency.observe(seconds)
        self.outcomes.labels(outcome=outcome.value).inc()
        # The counter already holds every routine renewal; the log keeps the answers that someone must act on.
        # It is content-free: the outcome names no cell, Pod or key.
        if outcome not in (RegistrationOutcome.INSTALLED, RegistrationOutcome.RENEWED):
            logger.info("import registration %s", outcome.value)


class _ExportMetrics:
    def __init__(self, registry: prometheus_client.CollectorRegistry) -> None:
        # The buckets end at the seal's 30 s completion deadline; a JSON step's own budget is 3 s.
        self.latency = prometheus_client.Histogram(
            "evermatter_executor_export_seconds", "Time to answer a protected export step.", ["step"],
            buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0, 20.0, 30.0), registry=registry,
        )
        self.outcomes = prometheus_client.Counter(
            "evermatter_executor_export_total", "Protected export steps by outcome.", ["step", "outcome"],
            registry=registry,
        )
        self.relayed = prometheus_client.Counter(
            "evermatter_executor_export_relay_bytes_total", "Ciphertext bytes relayed for a pack's readback.",
            registry=registry,
        )
        self.overdue = prometheus_client.Gauge(
            "evermatter_executor_export_cleanup_overdue", "Export cleanup that is overdue, by what is waiting.", ["kind"],
            registry=registry,
        )
        self.swept = prometheus_client.Counter(
            "evermatter_executor_export_sweep_total", "Sweeper work by action.", ["action"], registry=registry,
        )

    def observe(self, step: str, outcome: ExportOutcome, seconds: float, relayed: int) -> None:
        self.latency.labels(step=step).observe(seconds)
        self.outcomes.labels(step=step, outcome=outcome.value).inc()
        self.relayed.inc(relayed)
        # Part and range calls are the bulk; the log keeps the answers that someone must act on. It is content-free.
        if outcome not in (ExportOutcome.OK, ExportOutcome.BUSY, ExportOutcome.SEAL_PENDING):
            logger.info("protected export %s %s", step, outcome.value)

    def swept_pass(self, result: SweepResult) -> None:
        self.overdue.labels(kind="attempts").set(result.overdue_attempts)
        self.overdue.labels(kind="cells").set(result.pending_cells)
        for action, count in (("ended", result.ended), ("removed", result.removed), ("purged", result.purged)):
            self.swept.labels(action=action).inc(count)


async def _body(request: Request) -> bytes | None:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > _REQUEST_BYTES:
            return None
    return bytes(body)


def restore_route(issuer: RestorePermissionIssuer, registry: prometheus_client.CollectorRegistry) -> Route:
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


def executor_app(*routes: Route) -> Starlette:
    """The listener's routes, which the caller builds, and `/healthz`."""

    async def healthz(_request: Request) -> Response:
        # No dependency: this answers whether the process serves, not whether Postgres or Kubernetes do.
        return JSONResponse({"status": "ok"}, headers=_NO_STORE)

    return Starlette(routes=[*routes, Route("/healthz", healthz, methods=["GET"])])


def build_registration_route(
    config: ExecutorConfig, *, pool: asyncpg.Pool, kubernetes_api: httpx.AsyncClient,
    registry: prometheus_client.CollectorRegistry,
) -> Route:
    return protected_import_registration_route(
        api=kubernetes_api, audience=config.url + REGISTRATION_PATH, cell_namespaces=config.cell_namespaces,
        store=ServingRegistrations(pool), concurrency=_REGISTRATION_CAPACITY,
        observe=_RegistrationMetrics(registry).observe,
    )


def build_export_routes(
    config: ExecutorConfig, staging: StagingConfig, *, attempts: ExportAttempts, kubernetes_api: httpx.AsyncClient,
    relay: httpx.AsyncClient, registry: prometheus_client.CollectorRegistry,
) -> tuple[list[Route], ExportSweeper]:
    storage = ExportStorage(
        staging_client(staging.endpoint, staging.key_id, staging.key_secret), staging.bucket,
        key_id=staging.key_id, key_secret=staging.key_secret, endpoint=staging.endpoint,
    )
    metrics = _ExportMetrics(registry)
    exports = ProtectedExports(
        api=kubernetes_api, audience=config.url + EXPORT_PATH, cell_namespaces=config.cell_namespaces,
        grant_env={
            cloud_grant.GRANT_PUBLIC_KEY_ENV: config.grant_public_key,
            cloud_grant.GRANT_NEXT_PUBLIC_KEY_ENV: config.grant_next_public_key,
        },
        store=attempts, storage=storage, relay=relay, link_seconds=staging.export_ttl_hours * 3600,
        observe=metrics.observe, json_capacity=_EXPORT_JSON_CAPACITY, range_capacity=_EXPORT_RANGE_CAPACITY,
    )
    return exports.routes(), ExportSweeper(attempts, storage, report=metrics.swept_pass)


def unavailable_export_routes(registry: prometheus_client.CollectorRegistry) -> list[Route]:
    """The export protocol's answer while the staging key is absent: a clear retryable refusal on every step."""
    metrics = _ExportMetrics(registry)

    def route(step: str) -> Route:
        async def unavailable(_request: Request) -> Response:
            started = time.monotonic()
            metrics.observe(step, ExportOutcome.UNAVAILABLE, time.monotonic() - started, 0)
            return JSONResponse({"code": "EXPORT_EXECUTOR_STAGING_UNAVAILABLE"}, status_code=503,
                                headers={**_NO_STORE, "Retry-After": "30"})

        return Route(f"{EXPORT_PATH}/{step}", unavailable, methods=["POST"])

    return [route(step) for steps in PHASE_STEPS.values() for step in steps]


def build_issuer(
    config: ExecutorConfig, *, pool: asyncpg.Pool, kubernetes_api: httpx.AsyncClient, substrate: httpx.AsyncClient,
) -> RestorePermissionIssuer:
    async def names(fence):
        return await worker_names(kubernetes_api, fence, config.cell_namespaces)

    return RestorePermissionIssuer(
        journal=WriterFenceJournal(pool),
        signer=SubstrateSigner(substrate, config.substrate_origin + SUBSTRATE_PERMISSION_PATH, config.secret),
        kubernetes_api=kubernetes_api,
        audience=config.url + RESTORE_PERMISSION_PATH,
        grant_public_key=config.grant_public_key,
        grant_next_public_key=config.grant_next_public_key,
        worker_names=names,
        physical_device_id=MountEvidenceReader(
            kubernetes_api=kubernetes_api, store=StorageBindingJournal(pool),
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
    # Ranges are 8 MiB reads from the provider; a read may take the route's own 20 s.
    relay = httpx.AsyncClient(
        verify=ssl.create_default_context(), timeout=httpx.Timeout(20.0, connect=2.0), trust_env=False,
    )
    pool = await executor_pool(config.database_dsn)
    background: list[asyncio.Task] = []
    try:
        issuer = build_issuer(config, pool=pool, kubernetes_api=kubernetes_api, substrate=substrate)
        registration = build_registration_route(
            config, pool=pool, kubernetes_api=kubernetes_api, registry=prometheus_client.REGISTRY,
        )
        routes = [restore_route(issuer, prometheus_client.REGISTRY), registration]
        # The listener loads its certificate again when cert-manager rewrites the files.
        background = [asyncio.create_task(reload_when_rewritten(own, lambda: listener_context.load_cert_chain(*own)))]
        if config.staging is not None:
            if config.staging.available:
                export_routes, sweeper = build_export_routes(
                    config, config.staging, attempts=ExportAttempts(pool), kubernetes_api=kubernetes_api, relay=relay,
                    registry=prometheus_client.REGISTRY,
                )
                background.append(asyncio.create_task(sweeper.run()))
            else:
                export_routes = unavailable_export_routes(prometheus_client.REGISTRY)
            routes += export_routes
        app = executor_app(*routes)
        prometheus_client.start_http_server(METRICS_PORT, registry=prometheus_client.REGISTRY)
        await server(app, listener_context, port=LISTEN_PORT, concurrency=_LISTENER_CONCURRENCY).serve()
    finally:
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        await asyncio.gather(kubernetes_api.aclose(), substrate.aclose(), relay.aclose(), pool.close())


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
