from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from evermatter import doctor as doctor_module
from evermatter.lease_coordinator import create_app

# Every auth-probe test stubs the coordinator transport, so no process listens on this origin.
_COORDINATOR = "http://127.0.0.1:8766"


def _set_ha_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TOPOLOGY", "single-host")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", _COORDINATOR)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_VAULT_ID", "main")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_REPLICA_ID", "desktop")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TOKEN", "secret")
    monkeypatch.setenv("EVERMATTER_LEASE_COORDINATOR_TOKEN", "secret")
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_URL", _COORDINATOR)
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_NAMESPACE", "main")
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_TOKEN", "secret")
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", "1234")
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://kb.example.com")
    monkeypatch.setenv("EVERMATTER_JWT_SIGNING_KEY", "stable-signing-root")
    monkeypatch.setattr(
        doctor_module,
        "_probe_state",
        lambda _url, _namespace, token: (401, {}) if token is None else (200, {"result": None}),
    )


def test_ha_profile_is_offline_by_default(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_ha_env(monkeypatch)

    def fail_network(url: str):  # noqa: ANN202
        raise AssertionError(f"HA doctor made an unexpected network call: {url}")

    monkeypatch.setattr(doctor_module, "_probe_get", fail_network)
    report = doctor_module.doctor(vault=str(vault), profile="ha")

    assert report.profile == "ha"
    checks = {check.id: check for check in report.checks}
    assert checks["ha.env.EVERMATTER_WRITER_LEASE_URL"].status == "pass"


@pytest.mark.parametrize("coordinator_token", ["", "secret"])
def test_single_host_doctor_checks_the_lease_without_requiring_ha_services(
    vault: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, coordinator_token: str,
) -> None:
    """Reachable native authority must reject anonymous requests before doctor approves it."""
    _set_ha_env(monkeypatch)
    for key in ("EVERMATTER_OAUTH_STORAGE_URL", "EVERMATTER_OAUTH_STORAGE_TOKEN",
                "EVERMATTER_OAUTH_STORAGE_NAMESPACE", "EVERMATTER_LEASE_COORDINATOR_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", f"http://127.0.0.1:{listener.getsockname()[1]}")
    server = uvicorn.Server(uvicorn.Config(
        create_app(database=tmp_path / "coordinator.sqlite", bearer_token=coordinator_token,
                   operator_token="distinct-operator-secret"),
        log_level="error", ws="none", lifespan="off", access_log=False,
    ))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "the coordinator did not start"
            time.sleep(0.01)
        report = doctor_module.doctor(vault=str(vault), profile="ha", probe=True)
        checks = {check.id: check for check in report.checks}
        assert checks["writer_lease.lease_ttl"].status == "pass"
        assert checks["writer_lease.coordinator"].status == "pass"
        assert checks["writer_lease.anonymous_rejected"].status == ("pass" if coordinator_token else "fail")
        assert not any(check_id.startswith("ha.auth.") for check_id in checks)
        assert report.success is bool(coordinator_token)
    finally:
        server.should_exit = True
        thread.join(10)
        listener.close()
        assert not thread.is_alive()
    if coordinator_token:
        checks = {check.id: check for check in doctor_module.doctor(vault=str(vault), profile="ha", probe=True).checks}
        assert checks["writer_lease.coordinator"].status == "fail"
        assert checks["writer_lease.anonymous_rejected"].status == "fail"


def test_single_host_doctor_reports_invalid_topology_without_probing(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TOPOLOGY", "single-host")
    monkeypatch.delenv("EVERMATTER_WRITER_LEASE_URL", raising=False)
    report = doctor_module.doctor(vault=str(vault), profile="lean", probe=True)
    check = next(c for c in report.checks if c.id == "writer_lease.config")
    assert check.status == "fail" and "loopback" in check.message


def test_ha_profile_reports_missing_coordination_configuration(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in (
        "EVERMATTER_BASE_URL",
        "EVERMATTER_JWT_SIGNING_KEY",
        "EVERMATTER_WRITER_LEASE_URL",
        "EVERMATTER_WRITER_LEASE_VAULT_ID",
        "EVERMATTER_WRITER_LEASE_REPLICA_ID",
        "EVERMATTER_WRITER_LEASE_TOKEN",
        "EVERMATTER_OAUTH_STORAGE_URL",
        "EVERMATTER_OAUTH_STORAGE_NAMESPACE",
        "EVERMATTER_OAUTH_STORAGE_TOKEN",
        "EVERMATTER_LEASE_COORDINATOR_TOKEN",
        "EVERMATTER_GITHUB_USER_ID",
    ):
        monkeypatch.delenv(key, raising=False)
    report = doctor_module.doctor(vault=str(vault), profile="ha")
    checks = {check.id: check for check in report.checks}

    assert checks["ha.env.EVERMATTER_WRITER_LEASE_URL"].status == "fail"
    assert checks["ha.env.EVERMATTER_WRITER_LEASE_VAULT_ID"].status == "fail"
    assert checks["ha.env.EVERMATTER_WRITER_LEASE_REPLICA_ID"].status == "fail"
    # Shared sign-in storage is opt-in, so its absence is not a failure.
    assert "ha.env.EVERMATTER_OAUTH_STORAGE_URL" not in checks
    assert checks["ha.env.EVERMATTER_GITHUB_USER_ID"].status == "fail"
    assert checks["ha.env.EVERMATTER_BASE_URL"].status == "fail"
    assert checks["ha.env.EVERMATTER_JWT_SIGNING_KEY"].status == "fail"


@pytest.mark.parametrize("setting", ["EVERMATTER_OAUTH_STORAGE_TOKEN", "EVERMATTER_OAUTH_STORAGE_NAMESPACE"])
def test_ha_profile_needs_no_shared_storage_that_the_service_would_not_use(
    vault: Path, monkeypatch: pytest.MonkeyPatch, setting: str,
) -> None:
    """Without the storage URL the service keeps local sign-in storage, so doctor must not fail shared-storage checks."""
    _set_ha_env(monkeypatch)
    for key in ("EVERMATTER_OAUTH_STORAGE_URL", "EVERMATTER_OAUTH_STORAGE_TOKEN",
                "EVERMATTER_OAUTH_STORAGE_NAMESPACE", "EVERMATTER_LEASE_COORDINATOR_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(setting, "set-without-url")

    checks = {check.id: check for check in doctor_module.doctor(vault=str(vault), profile="ha").checks}

    failed = sorted(check_id for check_id, check in checks.items() if check.status == "fail")
    assert not [check_id for check_id in failed if "OAUTH_STORAGE" in check_id or check_id.startswith("ha.auth.")
                or check_id == "ha.env.EVERMATTER_LEASE_COORDINATOR_TOKEN"], failed


def test_ha_profile_accepts_separate_storage_credentials(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ha_env(monkeypatch)
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_URL", "https://state.example.org")
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_TOKEN", "separate")
    report = doctor_module.doctor(vault=str(vault), profile="ha")
    checks = {check.id: check for check in report.checks}
    assert checks["ha.auth.credentials_match"].status == "pass"


@pytest.mark.parametrize("suffix", ["", "/.", "/prefix/.."])
def test_ha_profile_rejects_mismatched_storage_credentials(
    vault: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    _set_ha_env(monkeypatch)
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_URL", _COORDINATOR + suffix)
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_TOKEN", "different-secret")

    report = doctor_module.doctor(vault=str(vault), profile="ha")
    checks = {check.id: check for check in report.checks}

    assert checks["ha.auth.credentials_match"].status == "fail"
    rendered = doctor_module.render_human(report)
    assert "different-secret" not in rendered
    assert "secret" not in rendered


def test_ha_profile_requires_coordinator_token_even_when_replica_tokens_match(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_ha_env(monkeypatch)
    monkeypatch.delenv("EVERMATTER_LEASE_COORDINATOR_TOKEN")

    checks = {
        check.id: check
        for check in doctor_module.doctor(vault=str(vault), profile="ha").checks
    }

    assert checks["ha.env.EVERMATTER_LEASE_COORDINATOR_TOKEN"].status == "fail"
    assert checks["ha.auth.credentials_match"].status == "fail"


def test_ha_probe_proves_coordinator_requires_and_accepts_auth(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_ha_env(monkeypatch)
    calls: list[tuple[str, str, str | None]] = []

    def probe_state(url: str, namespace: str, token: str | None):
        calls.append((url, namespace, token))
        return (401, {"error": "unauthorized"}) if token is None else (200, {"result": None})

    monkeypatch.setattr(doctor_module, "_probe_state", probe_state, raising=False)
    monkeypatch.setattr(doctor_module, "_check_writer_lease", lambda **_kwargs: [])

    report = doctor_module.doctor(
        vault=str(vault),
        profile="ha",
        probe=True,
    )
    checks = {check.id: check for check in report.checks}

    assert checks["ha.auth.anonymous_rejected"].status == "pass"
    assert checks["ha.auth.storage_credential"].status == "pass"
    assert calls == [
        (_COORDINATOR, "main", None),
        (_COORDINATOR, "main", "secret"),
    ]


def test_ha_probe_rejects_anonymous_state_access(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_ha_env(monkeypatch)
    monkeypatch.setattr(
        doctor_module,
        "_probe_state",
        lambda _url, _namespace, token: (200, {"result": None}),
        raising=False,
    )
    monkeypatch.setattr(doctor_module, "_check_writer_lease", lambda **_kwargs: [])

    report = doctor_module.doctor(vault=str(vault), profile="ha", probe=True)

    assert next(
        c for c in report.checks if c.id == "ha.auth.anonymous_rejected"
    ).status == "fail"


def test_ha_probe_requires_absent_sentinel_result(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_ha_env(monkeypatch)
    monkeypatch.setattr(
        doctor_module,
        "_probe_state",
        lambda _url, _namespace, token: (
            (401, {}) if token is None else (200, {"result": {"unexpected": True}})
        ),
    )
    monkeypatch.setattr(doctor_module, "_check_writer_lease", lambda **_kwargs: [])

    report = doctor_module.doctor(vault=str(vault), profile="ha", probe=True)

    assert next(
        c for c in report.checks if c.id == "ha.auth.storage_credential"
    ).status == "fail"


@pytest.mark.parametrize("status", [401, 403])
def test_ha_probe_distinguishes_rejected_storage_credential(
    vault: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    _set_ha_env(monkeypatch)
    monkeypatch.setattr(
        doctor_module,
        "_probe_state",
        lambda _url, _namespace, token: (
            (401, {}) if token is None else (status, {})
        ),
        raising=False,
    )
    monkeypatch.setattr(doctor_module, "_check_writer_lease", lambda **_kwargs: [])

    report = doctor_module.doctor(vault=str(vault), profile="ha", probe=True)
    check = next(c for c in report.checks if c.id == "ha.auth.storage_credential")

    assert check.status == "fail"
    assert "rejected" in check.message.lower()
    assert "secret" not in doctor_module.render_human(report)


@pytest.mark.parametrize("url", ["https://state.example.org/folder#state", "https://discarded@state\uff0fexample.org"])
def test_an_invalid_storage_route_stops_the_client_and_probe(
    vault: Path, monkeypatch: pytest.MonkeyPatch, url: str,
) -> None:
    from evermatter.remote_oauth_storage import RemoteOAuthStorage

    _set_ha_env(monkeypatch)
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_URL", url)
    monkeypatch.setattr(doctor_module, "_probe_state", lambda *_args: pytest.fail("unexpected request"))
    monkeypatch.setattr(doctor_module, "_check_writer_lease", lambda **_kwargs: [])
    report = doctor_module.doctor(vault=str(vault), profile="ha", probe=True)
    assert any(check.id == "ha.auth.storage_credential" and check.status == "fail" for check in report.checks)
    with pytest.raises(ValueError) as caught:
        RemoteOAuthStorage(url=url, namespace="main")
    assert "discarded" not in str(caught.value)
    assert "discarded" not in doctor_module.render_human(report)


def test_ha_probe_distinguishes_storage_outage(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_ha_env(monkeypatch)

    def probe_state(_url: str, _namespace: str, token: str | None):
        if token is None:
            return 401, {}
        raise ConnectionError("offline")

    monkeypatch.setattr(doctor_module, "_probe_state", probe_state, raising=False)
    monkeypatch.setattr(doctor_module, "_check_writer_lease", lambda **_kwargs: [])
    report = doctor_module.doctor(vault=str(vault), profile="ha", probe=True)
    check = next(c for c in report.checks if c.id == "ha.auth.storage_credential")

    assert check.status == "fail"
    assert "reach" in check.message.lower()
