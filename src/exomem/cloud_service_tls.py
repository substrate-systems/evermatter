"""TLS serving for the protected executor, with certificate files replaced in place.

The executor serves over TLS from files that cert-manager rewrites before the old certificate expires. A server
context is loaded again when a file changes, so new handshakes use the new certificate and no process restarts.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import ssl
from collections.abc import Callable, Sequence
from pathlib import Path

import uvicorn

logger = logging.getLogger(__name__)

_RELOAD_POLL_SECONDS = 10.0
_KEEP_ALIVE_SECONDS = 5


def server_context(cert_file: Path, key_file: Path) -> ssl.SSLContext:
    """A TLS 1.3 server context."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(cert_file, key_file)
    return context


def _digest(paths: Sequence[Path]) -> str:
    combined = hashlib.sha256()
    for path in paths:
        combined.update(hashlib.sha256(path.read_bytes()).digest())
    return combined.hexdigest()


async def reload_when_rewritten(
    paths: Sequence[Path], reload: Callable[[], None], *, interval: float = _RELOAD_POLL_SECONDS,
) -> None:
    """Call `reload` at start and whenever the content of any file changes. It never returns; cancel it to stop.

    The first pass reloads what is on disk now, so a rewrite between loading the context and starting this
    watcher is not missed. A reload that fails, such as a certificate read before its key is rewritten, leaves
    the loaded certificate serving and runs again on the next poll.
    """
    seen: str | None = None
    while True:
        try:
            current = _digest(paths)
            if current != seen:
                reload()
                if seen is not None:
                    logger.info("certificate reloaded")
                seen = current
        except (OSError, ssl.SSLError, ValueError) as error:
            logger.warning("certificate reload failed: %s", type(error).__name__)
        await asyncio.sleep(interval)


def server(app: Callable, context: ssl.SSLContext, *, port: int, concurrency: int) -> uvicorn.Server:
    """A direct TLS listener: no forwarded headers, no server banner, bounded concurrency and keep-alive.

    `context` is served as it is, so the caller can reload it in place.
    """
    return uvicorn.Server(_config(app, port=port, concurrency=concurrency, context=context))


def _config(app: Callable, *, port: int, concurrency: int, context: ssl.SSLContext) -> uvicorn.Config:
    return uvicorn.Config(
        app, host="0.0.0.0", port=port, ws="none", proxy_headers=False, server_header=False,
        limit_concurrency=concurrency, timeout_keep_alive=_KEEP_ALIVE_SECONDS, access_log=False, log_config=None,
        ssl_context_factory=lambda _config, _default: context,
    )
