"""The node observer service stays not ready, without exiting, until the executor's CA is published."""

import asyncio
import shutil
import socket
import ssl
from pathlib import Path

import httpx
import pytest

from exomem import cloud_node_observer_service as service
from exomem.cloud_node_observation import OBSERVATION_PATH
from exomem.cloud_restore_evidence import observer_tls_context
from tests.test_cloud_restore_evidence import Pki


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def _accepts(port: int) -> bool:
    try:
        _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    except OSError:
        return False
    writer.close()
    await writer.wait_closed()
    return True


def test_the_observer_waits_for_the_published_ca_then_answers_only_the_executors_certificate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "pki").mkdir()
    (tmp_path / "published").mkdir()
    pki = Pki(tmp_path / "pki")
    kubelet_certificate, kubelet_key = pki.server["node-a"]
    config = service.ObserverConfig(
        node_name="node-a", port=_free_port(), health_port=_free_port(), cert_file=Path(kubelet_certificate),
        key_file=Path(kubelet_key), ca_file=tmp_path / "published" / "ca.pem",
    )
    monkeypatch.setattr(service, "_CA_POLL_SECONDS", 0.05)

    async def run() -> tuple[tuple[bool, bool, bool], int, str]:
        running = asyncio.create_task(service.serve(config))
        try:
            await asyncio.sleep(0.3)
            before_publication = (running.done(), await _accepts(config.health_port), await _accepts(config.port))
            shutil.copy(pki.ca, config.ca_file)
            async with asyncio.timeout(5):
                while not await _accepts(config.health_port):
                    await asyncio.sleep(0.05)
            url = f"https://127.0.0.1:{config.port}{OBSERVATION_PATH}"
            executor = observer_tls_context(ca_file=pki.ca, cert_file=pki.executor[0], key_file=pki.executor[1])
            async with httpx.AsyncClient(verify=executor) as client:
                answered = await client.post(url, content=b"{}", extensions={"sni_hostname": "node-a"})
            anonymous = "answered"
            async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=pki.ca)) as client:
                try:
                    await client.post(url, content=b"{}", extensions={"sni_hostname": "node-a"})
                except httpx.HTTPError:
                    anonymous = "refused"
            return before_publication, answered.status_code, anonymous
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    before_publication, status, anonymous = asyncio.run(run())

    assert before_publication == (False, False, False), "waiting must neither exit nor open a port"
    assert status == 400, "a client with the executor's certificate reaches the route"
    assert anonymous == "refused"
