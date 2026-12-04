"""The node observer service: one Pod per node that reports what the node itself shows about a mounted volume
(contain-cloud-controller-compromise D4, "Mounted storage evidence").

It serves `cloud_node_observer.asgi_app` over TLS with the kubelet's serving certificate and requires a client
certificate that chains to the executor's CA, which the executor publishes into a ConfigMap. Until that bundle
first appears, the observer stays not ready and keeps looking; it does not exit, so a first install never
crash-loops. A plain listener answers the readiness probe and binds only once the bundle has loaded, because
the kubelet cannot present a client certificate to the TLS listener.
"""

from __future__ import annotations

import asyncio
import logging
import os
import ssl
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .cloud_node_observer import CrictlRuntime, NodeObserver, asgi_app
from .cloud_service_config import ServiceConfigError, port, setting
from .cloud_service_tls import readiness_server, reload_when_rewritten, server, server_context

NODE_NAME_ENV = "EXOMEM_NODE_OBSERVER_NODE_NAME"
PORT_ENV = "EXOMEM_NODE_OBSERVER_PORT"
HEALTH_PORT_ENV = "EXOMEM_NODE_OBSERVER_HEALTH_PORT"
CERT_FILE_ENV = "EXOMEM_NODE_OBSERVER_CERT_FILE"
KEY_FILE_ENV = "EXOMEM_NODE_OBSERVER_KEY_FILE"
CA_FILE_ENV = "EXOMEM_NODE_OBSERVER_CA_FILE"

# The chart mounts the node's `/dev/disk/by-id` here, read-only; the observer never sees the rest of the host's `/dev`.
HOST_DEV_ROOT = Path("/host/dev")
_CA_POLL_SECONDS = 5.0
_LISTENER_CONCURRENCY = 16
_CONFINEMENT_FILE = Path("/proc/self/attr/current")

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ObserverConfig:
    node_name: str
    port: int
    health_port: int
    cert_file: Path
    key_file: Path
    ca_file: Path

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> ObserverConfig:
        return cls(
            node_name=setting(env, NODE_NAME_ENV), port=port(env, PORT_ENV), health_port=port(env, HEALTH_PORT_ENV),
            cert_file=Path(setting(env, CERT_FILE_ENV)), key_file=Path(setting(env, KEY_FILE_ENV)),
            ca_file=Path(setting(env, CA_FILE_ENV)),
        )


def _confinement() -> str:
    """The profile the observer runs under, so that a claim about what it can read names the profile it was shown on."""
    try:
        return _CONFINEMENT_FILE.read_text(encoding="utf-8").strip() or "none"
    except OSError:
        return "unavailable"


async def _health(scope: dict, receive: Callable, send: Callable[[dict], Awaitable[None]]) -> None:
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"ok"})


async def _context_once_published(config: ObserverConfig) -> ssl.SSLContext:
    """The serving context, as soon as the executor's CA bundle and the kubelet certificate both load."""
    while True:
        try:
            return server_context(config.cert_file, config.key_file, client_ca_file=config.ca_file)
        except (OSError, ssl.SSLError, ValueError) as error:
            logger.warning("the observer is not ready: %s", type(error).__name__)
        await asyncio.sleep(_CA_POLL_SECONDS)


async def serve(config: ObserverConfig) -> None:
    logger.info("node observer confinement: %s", _confinement())
    context = await _context_once_published(config)
    observer = NodeObserver(node_name=config.node_name, runtime=CrictlRuntime(("crictl",)), dev_root=HOST_DEV_ROOT)
    files = (config.cert_file, config.key_file, config.ca_file)

    def reload() -> None:
        context.load_cert_chain(config.cert_file, config.key_file)
        # Verification roots only grow in a live context; a CA withdrawn early needs a restart to leave it.
        context.load_verify_locations(config.ca_file)

    listener = server(asgi_app(observer), context, port=config.port, concurrency=_LISTENER_CONCURRENCY)
    health = readiness_server(_health, port=config.health_port)

    async def serve_health_once_listening() -> None:
        # Ready means the TLS listener is up with its CA loaded, so the probe's port opens only now.
        while not (listener.started or listener.should_exit):
            await asyncio.sleep(0.05)
        if listener.started:
            await health.serve()

    watcher = asyncio.create_task(reload_when_rewritten(files, reload))
    serving = [asyncio.create_task(listener.serve()), asyncio.create_task(serve_health_once_listening())]
    try:
        await asyncio.wait(serving, return_when=asyncio.FIRST_COMPLETED)
    finally:
        listener.should_exit = health.should_exit = True
        watcher.cancel()
        results = await asyncio.gather(watcher, *serving, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
            raise result


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        config = ObserverConfig.from_env(os.environ)
    except ServiceConfigError as error:
        sys.exit(f"node observer: {error}")
    asyncio.run(serve(config))


if __name__ == "__main__":
    main()
