"""The protected executor service: its refusals at start and the statuses its route gives a restore worker."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import asyncpg
import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from evermatter import cloud_executor_service as service
from evermatter.cloud_restore_executor import PermissionRefused, PermissionUnavailable
from evermatter.cloud_restore_permission import RESTORE_PERMISSION_PATH
from evermatter.cloud_service_config import ServiceConfigError
from evermatter.cloud_worker_identity import WorkerNotAuthenticated, cell_of_namespace
from prometheus_client import CollectorRegistry

KEY = (
    Ed25519PrivateKey.generate().public_key()
    .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
)
SECRET = "s" * 40
CELL, OPERATION, POD, NONCE = "aaaaaaaaaaaaaaaa", *("11111111-1111-4111-8111-111111111111",) * 3
BODY = {"cell_id": CELL, "operation_id": OPERATION, "pod_uid": POD, "process_nonce": NONCE}


def _env(**changes: str) -> dict[str, str]:
    values = {
        service.URL_ENV: "https://executor.example.test:8770",
        service.DATABASE_DSN_ENV: "postgresql://exomem_executor@db.example.test/exomem",
        service.SUBSTRATE_ORIGIN_ENV: "https://substrate.example.test",
        service.SECRET_ENV: SECRET,
        service.cloud_grant.GRANT_PUBLIC_KEY_ENV: KEY,
        service.NAMESPACE_PREFIX_ENV: "exo-cell-",
        service.TLS_DIR_ENV: "/run/executor/tls",
        "KUBERNETES_SERVICE_HOST": "10.43.0.1",
        "KUBERNETES_SERVICE_PORT": "443",
    }
    return values | changes


def test_a_complete_environment_is_accepted() -> None:
    config = service.ExecutorConfig.from_env(_env())

    assert config.cell_namespaces(CELL) == (f"exo-cell-{CELL}",)
    assert config.kubernetes_origin == "https://10.43.0.1:443"


def test_a_cell_namespace_under_either_prefix_is_the_cells() -> None:
    config = service.ExecutorConfig.from_env(_env(**{service.NEW_NAMESPACE_PREFIX_ENV: "evm-cell-"}))

    assert config.cell_namespaces(CELL) == (f"exo-cell-{CELL}", f"evm-cell-{CELL}")
    for prefix in ("exo-cell-", "evm-cell-"):
        assert cell_of_namespace(f"{prefix}{CELL}", config.cell_namespaces) == CELL
    with pytest.raises(WorkerNotAuthenticated):
        cell_of_namespace(f"other-cell-{CELL}", config.cell_namespaces)


@pytest.mark.parametrize("prefix", ["evm-cell-", "other-cell-"])
def test_the_legacy_prefix_must_be_the_charts_closed_value(prefix: str) -> None:
    with pytest.raises(ServiceConfigError, match="CELL_NAMESPACE_PREFIX"):
        service.ExecutorConfig.from_env(_env(**{service.NAMESPACE_PREFIX_ENV: prefix}))


@pytest.mark.parametrize("prefix", ["exo-cell-", "Evm-cell-", "other-cell-"])
def test_the_new_prefix_must_be_the_charts_closed_value(prefix: str) -> None:
    with pytest.raises(ServiceConfigError, match="NEW_CELL_NAMESPACE_PREFIX"):
        service.ExecutorConfig.from_env(_env(**{service.NEW_NAMESPACE_PREFIX_ENV: prefix}))


@pytest.mark.parametrize("name", ["plain http origin", "origin with a path", "short secret", "padded secret",
                                  "secret with a byte-order mark", "secret ending in a newline", "unset database"])
def test_the_service_refuses_to_start_on_a_setting_that_would_move_a_trust_anchor(name: str) -> None:
    changes = {
        "plain http origin": {service.SUBSTRATE_ORIGIN_ENV: "http://substrate.example.test"},
        "origin with a path": {service.SUBSTRATE_ORIGIN_ENV: "https://substrate.example.test/api"},
        "short secret": {service.SECRET_ENV: "s" * 31},
        "padded secret": {service.SECRET_ENV: f" {SECRET}"},
        "secret with a byte-order mark": {service.SECRET_ENV: f"﻿{SECRET}"},
        "secret ending in a newline": {service.SECRET_ENV: f"{SECRET}\n"},
        "unset database": {service.DATABASE_DSN_ENV: ""},
    }[name]

    with pytest.raises(ServiceConfigError):
        service.ExecutorConfig.from_env(_env(**changes))


class Issuer:
    """Answers each request with what the test chose, or waits to hold capacity."""

    def __init__(self, outcome: Callable[[], str] | None = None, *, hold: asyncio.Event | None = None) -> None:
        self.outcome, self.hold = outcome or (lambda: "receipt"), hold

    async def issue(self, _request, _token: str) -> str:
        if self.hold is not None:
            await self.hold.wait()
        return self.outcome()


def _raising(error: Exception) -> Callable[[], str]:
    def outcome() -> str:
        raise error

    return outcome


async def _post(issuer: Issuer, *, headers: dict[str, str] | None = None, content: str | None = None) -> httpx.Response:
    app = service.executor_app(service.restore_route(issuer, CollectorRegistry()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://executor") as client:
        return await client.post(
            RESTORE_PERMISSION_PATH, headers={"authorization": "Bearer worker.token"} | (headers or {}),
            **({"json": BODY} if content is None else {"content": content}),
        )


@pytest.mark.parametrize(
    ("issuer", "status", "retried"),
    [
        (Issuer(), 200, False),
        (Issuer(_raising(PermissionRefused("no"))), 403, False),
        (Issuer(_raising(PermissionUnavailable("later"))), 503, True),
        (Issuer(_raising(TimeoutError())), 503, True),
        (Issuer(_raising(asyncpg.ConnectionDoesNotExistError("closed in the middle of an operation"))), 503, True),
        (Issuer(_raising(RuntimeError("a defect"))), 503, True),
    ],
    ids=["granted", "refused", "unavailable", "timeout", "database connection lost", "defect"],
)
async def test_the_worker_is_told_to_retry_only_what_a_retry_can_change(issuer, status: int, retried: bool) -> None:
    response = await _post(issuer)

    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert ("retry-after" in response.headers) is retried
    if status == 200:
        assert response.json() == {"grant": "receipt"}


@pytest.mark.parametrize(
    ("headers", "content", "status"),
    [
        ({}, "{}", 400),
        ({}, '{"cell_id": "x"}', 400),
        ({}, "x" * 2000, 400),
        ({"authorization": "Basic abc"}, None, 403),
    ],
    ids=["no fields", "bad cell", "oversized", "not a bearer credential"],
)
async def test_a_request_that_is_not_a_permission_request_is_never_retried(headers, content, status: int) -> None:
    response = await _post(Issuer(), headers=headers, content=content)

    assert response.status_code == status
    assert "retry-after" not in response.headers


async def test_a_request_beyond_the_routes_capacity_is_told_to_come_back() -> None:
    hold = asyncio.Event()
    app = service.executor_app(service.restore_route(Issuer(hold=hold), CollectorRegistry()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://executor") as client:
        calls = [
            asyncio.create_task(client.post(RESTORE_PERMISSION_PATH, json=BODY, headers={"authorization": "Bearer t"}))
            for _ in range(service._ROUTE_CAPACITY + 1)
        ]
        await asyncio.sleep(0.2)
        busy = [call.result() for call in calls if call.done()]
        hold.set()
        await asyncio.gather(*calls)

    assert [(reply.status_code, reply.headers["retry-after"]) for reply in busy] == [(429, "1")]


async def test_a_missing_staging_secret_leaves_the_executor_up_and_refuses_only_the_export_steps() -> None:
    config = service.ExecutorConfig.from_env(_env(**{
        service.STAGING_ENDPOINT_ENV: "https://s3.example.test",
        service.STAGING_BUCKET_ENV: "staging-bucket",
        service.EXPORT_TTL_ENV: "24",
    }))

    assert config.staging is not None and not config.staging.available
    app = service.executor_app(*service.unavailable_export_routes(CollectorRegistry()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://executor") as client:
        health = await client.get("/healthz")
        refused = await client.post("/internal/v1/export/admit", json={})

    assert health.status_code == 200
    assert refused.status_code == 503 and refused.json() == {"code": "EXPORT_EXECUTOR_STAGING_UNAVAILABLE"}
