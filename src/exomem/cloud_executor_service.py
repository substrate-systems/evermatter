"""The protected executor service: it serves the restore permission and nothing else
(contain-cloud-controller-compromise D4, "Restore execution").

A restore worker sends its Kubernetes credential and the name of its operation. The route authenticates that
worker against the writer-fence journal, collects the node's evidence of the mounted storage, has Substrate
sign the permission, consumes it once in the journal and returns the receipt. The exchange itself is
`cloud_restore_executor`; this module configures it, serves it and keeps its credentials current.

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
from .cloud_observer_directory import CaBundlePublisher, ObserverDirectory
from .cloud_restore_evidence import MountEvidenceReader, observer_tls_context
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
from .cloud_service_tls import reload_when_rewritten, server, server_context
from .cloud_storage_binding import BoundMount
from .cloud_worker_identity import TOKEN_MAX_BYTES
from .cloud_writer_fence import WriterFenceJournal

URL_ENV = "EXOMEM_EXECUTOR_URL"
DATABASE_DSN_ENV = "EXOMEM_EXECUTOR_DATABASE_DSN"
SUBSTRATE_ORIGIN_ENV = "EXOMEM_EXECUTOR_SUBSTRATE_ORIGIN"
SECRET_ENV = "EXOMEM_CLOUD_RESTORE_EXECUTOR_SECRET"
NAMESPACE_PREFIX_ENV = "EXOMEM_EXECUTOR_CELL_NAMESPACE_PREFIX"
OBSERVER_NAMESPACE_ENV = "EXOMEM_EXECUTOR_OBSERVER_NAMESPACE"
OBSERVER_PORT_ENV = "EXOMEM_EXECUTOR_OBSERVER_PORT"
TLS_DIR_ENV = "EXOMEM_EXECUTOR_TLS_DIR"
OBSERVER_CLIENT_DIR_ENV = "EXOMEM_EXECUTOR_OBSERVER_CLIENT_DIR"

LISTEN_PORT = 8770
METRICS_PORT = 9090
# Where Kubernetes mounts a Pod's own credential and the cluster CA; fixed by Kubernetes.
SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
# The files that cert-manager writes into a certificate's Secret.
CERTIFICATE, KEY, CA = "tls.crt", "tls.key", "ca.crt"

# The route's capacity and the listener's, which is larger so that the route can answer "busy" itself.
_ROUTE_CAPACITY = 16
_LISTENER_CONCURRENCY = 64
_REQUEST_BYTES = 1024
_TOKEN_REREAD_SECONDS = 60.0
_CLIENT_TIMEOUT = httpx.Timeout(2.0, connect=1.0)
# Shape checks of fields whose format Kubernetes or the shared secret's definition fixes, not word lists.
# The secret is printable ASCII without whitespace and at least 32 characters; Substrate checks the same shape.
_SECRET_SHAPE = re.compile(r"[\x21-\x7e]{32,}")
_NAMESPACE_SHAPE = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")
# A cell namespace is the prefix and a 16-character cell ID, inside the 63-character limit of a name.
_NAMESPACE_PREFIX_SHAPE = re.compile(r"(?=.{1,47}$)[a-z0-9][-a-z0-9]*-")

logger = logging.getLogger(__name__)


class ExecutorConfigError(ValueError):
    """A setting is missing or malformed. The message names the setting, never its value."""


def _setting(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "")
    if not value:
        raise ExecutorConfigError(f"{name} is not set")
    return value


def _https_origin(value: str, name: str) -> str:
    parts = urlsplit(value)
    try:
        valid = (parts.scheme == "https" and parts.hostname and parts.username is None and parts.password is None
                 and not parts.path and not parts.query and not parts.fragment and parts.port != 0)
    except ValueError:
        valid = False
    if not valid:
        raise ExecutorConfigError(f"{name} must be an https origin without a path")
    return f"https://{parts.netloc}"


def _grant_key(value: str, name: str) -> str:
    try:
        cloud_origin.load_public_key(value, name, cloud_grant.GRANT_KEY_INVALID)
    except cloud_cell.CloudConfigError:
        raise ExecutorConfigError(f"{name} must be an Ed25519 public key") from None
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
    observer_namespace: str
    observer_port: int
    tls_dir: Path
    observer_client_dir: Path
    kubernetes_origin: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> ExecutorConfig:
        # The secret keeps its bytes: trimming it would hide a mismatch with Substrate's copy.
        if not _SECRET_SHAPE.fullmatch(env.get(SECRET_ENV, "")):
            raise ExecutorConfigError(f"{SECRET_ENV} must be 32 or more printable ASCII characters without whitespace")
        namespace_prefix = _setting(env, NAMESPACE_PREFIX_ENV)
        observer_namespace = _setting(env, OBSERVER_NAMESPACE_ENV)
        port = _setting(env, OBSERVER_PORT_ENV)
        if not _NAMESPACE_PREFIX_SHAPE.fullmatch(namespace_prefix):
            raise ExecutorConfigError(f"{NAMESPACE_PREFIX_ENV} is not a cell namespace prefix")
        if not _NAMESPACE_SHAPE.fullmatch(observer_namespace):
            raise ExecutorConfigError(f"{OBSERVER_NAMESPACE_ENV} is not a namespace name")
        if not (port.isascii() and port.isdecimal() and 0 < int(port) < 65536):
            raise ExecutorConfigError(f"{OBSERVER_PORT_ENV} is not a port")
        host, kube_port = env.get("KUBERNETES_SERVICE_HOST", ""), env.get("KUBERNETES_SERVICE_PORT", "")
        if not host or not (kube_port.isascii() and kube_port.isdecimal()):
            raise ExecutorConfigError("the Pod has no in-cluster Kubernetes address")
        grant_next = env.get(cloud_grant.GRANT_NEXT_PUBLIC_KEY_ENV, "").strip()
        return cls(
            url=_https_origin(_setting(env, URL_ENV), URL_ENV),
            database_dsn=_setting(env, DATABASE_DSN_ENV),
            substrate_origin=_https_origin(_setting(env, SUBSTRATE_ORIGIN_ENV), SUBSTRATE_ORIGIN_ENV),
            secret=env[SECRET_ENV],
            grant_public_key=_grant_key(
                _setting(env, cloud_grant.GRANT_PUBLIC_KEY_ENV).strip(), cloud_grant.GRANT_PUBLIC_KEY_ENV,
            ),
            grant_next_public_key=_grant_key(grant_next, cloud_grant.GRANT_NEXT_PUBLIC_KEY_ENV) if grant_next else "",
            namespace_prefix=namespace_prefix,
            observer_namespace=observer_namespace,
            observer_port=int(port),
            tls_dir=Path(_setting(env, TLS_DIR_ENV)),
            observer_client_dir=Path(_setting(env, OBSERVER_CLIENT_DIR_ENV)),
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


async def _body(request: Request) -> bytes | None:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > _REQUEST_BYTES:
            return None
    return bytes(body)


def restore_app(issuer: RestorePermissionIssuer, registry: prometheus_client.CollectorRegistry) -> Starlette:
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

    async def healthz(_request: Request) -> Response:
        # No dependency: this answers whether the process serves, not whether Postgres or Kubernetes do.
        return JSONResponse({"status": "ok"}, headers=_NO_STORE)

    return Starlette(routes=[
        Route(RESTORE_PERMISSION_PATH, restore_permission, methods=["POST"]),
        Route("/healthz", healthz, methods=["GET"]),
    ])


def build_issuer(
    config: ExecutorConfig, *, pool: asyncpg.Pool, kubernetes_api: httpx.AsyncClient, observer: httpx.AsyncClient,
    substrate: httpx.AsyncClient,
) -> RestorePermissionIssuer:
    def names(fence):
        return worker_names(fence, config.cell_namespace)

    directory = ObserverDirectory(kubernetes_api, namespace=config.observer_namespace, port=config.observer_port)
    return RestorePermissionIssuer(
        journal=WriterFenceJournal(pool),
        signer=SubstrateSigner(substrate, config.substrate_origin + SUBSTRATE_PERMISSION_PATH, config.secret),
        kubernetes_api=kubernetes_api,
        audience=config.url + RESTORE_PERMISSION_PATH,
        grant_public_key=config.grant_public_key,
        grant_next_public_key=config.grant_next_public_key,
        worker_names=names,
        mount_evidence=MountEvidenceReader(
            kubernetes_api=kubernetes_api, observer=observer, observer_url=directory.url, worker_names=names,
            container=WORKER_CONTAINER,
            expected=BoundMount(StorageBindingJournal(pool), WORKER_MOUNT_PATH, WORKER_MOUNT_READ_ONLY),
        ),
    )


async def serve(config: ExecutorConfig) -> None:
    cluster_ca = SERVICE_ACCOUNT_DIR / CA
    own = (config.tls_dir / CERTIFICATE, config.tls_dir / KEY)
    client = (config.observer_client_dir / CERTIFICATE, config.observer_client_dir / KEY)
    listener_context = server_context(*own)
    observer_context = observer_tls_context(
        ca_file=str(cluster_ca), cert_file=str(client[0]), key_file=str(client[1]),
    )
    kubernetes_api = httpx.AsyncClient(
        base_url=config.kubernetes_origin, verify=ssl.create_default_context(cafile=cluster_ca),
        auth=ServiceAccountAuth(SERVICE_ACCOUNT_DIR / "token"), timeout=_CLIENT_TIMEOUT, trust_env=False,
    )
    observer = httpx.AsyncClient(verify=observer_context, timeout=_CLIENT_TIMEOUT, trust_env=False)
    substrate = httpx.AsyncClient(
        verify=ssl.create_default_context(), timeout=httpx.Timeout(1.5), trust_env=False,
    )
    pool = await executor_pool(config.database_dsn)
    background: list[asyncio.Task] = []
    try:
        issuer = build_issuer(config, pool=pool, kubernetes_api=kubernetes_api, observer=observer, substrate=substrate)
        app = restore_app(issuer, prometheus_client.REGISTRY)
        prometheus_client.start_http_server(METRICS_PORT, registry=prometheus_client.REGISTRY)
        # The listener and the observer client load their certificates again when cert-manager rewrites the files.
        background = [asyncio.create_task(task) for task in (
            CaBundlePublisher(
                kubernetes_api, namespace=config.observer_namespace, ca_file=config.observer_client_dir / CA,
            ).run(),
            reload_when_rewritten(own, lambda: listener_context.load_cert_chain(*own)),
            reload_when_rewritten(client, lambda: observer_context.load_cert_chain(*client)),
        )]
        await server(app, listener_context, port=LISTEN_PORT, concurrency=_LISTENER_CONCURRENCY).serve()
    finally:
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        await asyncio.gather(kubernetes_api.aclose(), observer.aclose(), substrate.aclose(), pool.close())


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx logs each request line, which names nodes and namespaces.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        config = ExecutorConfig.from_env(os.environ)
    except ExecutorConfigError as error:
        sys.exit(f"protected executor: {error}")
    asyncio.run(serve(config))


if __name__ == "__main__":
    main()
