"""A local install as a person runs one: a real server process on a throwaway memory, and a client that talks to it.

Every process inherits the test's isolated environment, so it has its own state folder and reads no real setting.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from fastmcp import Client
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

#: Long enough for a loaded host to import the server.
START_SECONDS = 120


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def environment(tmp_path: Path, **more: str) -> dict[str, str]:
    """The environment of a local install: no base URL, no sign-in and no upload token."""
    env = {name: value for name, value in os.environ.items() if name not in {
        "EVERMATTER_BASE_URL", "EVERMATTER_HOST", "EVERMATTER_UPLOAD_TOKEN", "EVERMATTER_REST_API_KEY"}}
    return {**env, "EVERMATTER_CONFIG_PATH": str(tmp_path / "config.env"), "EVERMATTER_DISABLE_EMBEDDINGS": "1",
            "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "lease"), **more}


@contextmanager
def http_server(tmp_path: Path, key: str, port: int):
    """`evermatter` on loopback HTTP without a sign-in; yields its address."""
    log = tmp_path / f"server-{time.monotonic_ns()}.log"
    with log.open("wb") as out:
        process = subprocess.Popen(
            [sys.executable, "-m", "evermatter", "--transport", "streamable-http", "--host", "127.0.0.1",
             "--port", str(port)],
            env=environment(tmp_path, EVERMATTER_REST_API_KEY=key), stdout=out, stderr=out, stdin=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + START_SECONDS
            while True:
                assert process.poll() is None and time.monotonic() < deadline, log.read_text()[-3000:]
                try:
                    if httpx.get(f"http://127.0.0.1:{port}/health", timeout=5).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.2)
            yield f"http://127.0.0.1:{port}"
        finally:
            process.terminate()
            process.wait(60)


def http_client(base: str, key: str) -> Client:
    return Client(StreamableHttpTransport(base + "/mcp", auth=key))


def stdio_client(env: dict[str, str]) -> Client:
    """One stdio connection, which is one server process."""
    # A file, because a test that captures the output leaves no standard error that a process can take.
    log = Path(env["EVERMATTER_CONFIG_PATH"]).with_name(f"stdio-{time.monotonic_ns()}.log")
    return Client(StdioTransport(command=sys.executable, args=["-m", "evermatter", "--transport", "stdio"], env=env,
                                 keep_alive=False, log_file=log))


async def call(client: Client, tool: str, arguments: dict) -> dict:
    """The reply of a public tool, with its error flag and text."""
    result = await client.call_tool(tool, arguments, raise_on_error=False)
    body = result.structured_content
    if isinstance(body, dict) and set(body) == {"result"} and isinstance(body["result"], dict):
        body = body["result"]
    text = " ".join(getattr(block, "text", "") for block in result.content)
    return {**(body if isinstance(body, dict) else {}), "is_error": result.is_error, "text": text}


def kept_bytes(vault: Path, payload: bytes) -> list[Path]:
    """Every file of the memory folder whose bytes are `payload`."""
    return [path for path in vault.rglob("*") if path.is_file() and path.stat().st_size == len(payload)
            and path.read_bytes() == payload]
