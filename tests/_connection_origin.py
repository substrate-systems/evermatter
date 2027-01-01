"""A local stand-in for Substrate's address that answers for a connection, over the TLS identity of the `origin` fixture,
and a local socket for the broker that asks it."""

from __future__ import annotations

import contextlib
import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import uvicorn

LIVE_ID, OTHER_ID = "A" * 43, "b-_" + "C" * 40


def live(account: str, cell: str, **changes) -> dict:
    ends = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 300 * 86_400))
    return {"live": True, "provider": "listenbrainz", "account": account, "earlier_account": None, "cell": cell,
            "expires_at": ends, **changes}


class Substrate:
    def __init__(self) -> None:
        #: What each identifier answers; every other one is not live, as an ended or an unknown one is.
        self.connections: dict[str, dict] = {}
        #: While set, the status and body of every answer.
        self.broken: tuple[int, bytes] | None = None
        self.asked: list[dict] = []
        self.headers: list[dict[str, str]] = []
        self.paths: list[str] = []
        self.delay = 0.0
        self.port = 0


@contextlib.contextmanager
def substrate_server(certificate: Path, key: Path):
    served = Substrate()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - http.server's handler name
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            served.asked.append(body)
            served.headers.append(dict(self.headers))
            served.paths.append(self.path)
            time.sleep(served.delay)
            status, payload = served.broken or (
                200, json.dumps(served.connections.get(body["connection"], {"live": False})).encode())
            with contextlib.suppress(OSError):  # the broker may have given up
                self.send_response(status)
                self.send_header("Content-Length", str(len(payload)))
                if 300 <= status < 400:
                    self.send_header("Location", "https://localhost/elsewhere")
                self.end_headers()
                self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    served.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield served
    finally:
        server.shutdown()
        server.server_close()


@contextlib.contextmanager
def broker_server(app):
    """Serve the broker's ASGI app on a local port, and give that port."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "the broker did not start"
    try:
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(5)
