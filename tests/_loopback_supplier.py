"""A loopback supplier origin for the tests of the supplier transport and of paid page reads."""

from __future__ import annotations

import http.client
import http.server
import threading
from contextlib import contextmanager

from evermatter import client_artifacts


@contextmanager
def loopback_supplier(monkeypatch, respond):
    """Serve `respond(handler)` on loopback and yield the requests it saw and the addresses pinned."""
    observed = []
    pinned = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            # Other local processes can reach a loopback port. Only the transport names the supplier host.
            if self.headers.get("Host") != "supplier.example":
                self.send_error(404)
                return
            observed.append((self.path, dict(self.headers)))
            respond(self)

        def log_message(self, *_args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as listener:
        worker = threading.Thread(target=lambda: listener.serve_forever(poll_interval=0.01), daemon=True)
        worker.start()

        def connect(address, port, *, server_hostname, timeout):
            pinned.append((address, port, server_hostname))
            return http.client.HTTPConnection("127.0.0.1", listener.server_port, timeout=timeout)

        # Replace DNS and TLS only. The transport's HTTP writer and reader use a real loopback socket.
        monkeypatch.setattr(client_artifacts, "resolve_public_addresses", lambda *_args, **_kwargs: (
            "192.0.2.1", "192.0.2.2",
        ))
        monkeypatch.setattr(client_artifacts, "_PinnedHTTPSConnection", connect)
        try:
            yield observed, pinned
        finally:
            listener.shutdown()
            worker.join()


def reply(handler, body: bytes, status: int = 200) -> None:
    handler.send_response(status)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)
