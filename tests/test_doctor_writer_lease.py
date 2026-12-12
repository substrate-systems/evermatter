"""`evermatter doctor`'s writer-lease section: the lease settings and, with --probe, the local coordinator."""

from __future__ import annotations

from pathlib import Path

import pytest

from evermatter import doctor as doctor_module
from evermatter.writer_lease import LeaseCoordinatorClient


def _set_lease_env(monkeypatch: pytest.MonkeyPatch, *, ttl: str | None = None) -> None:
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TOPOLOGY", "single-host")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", "http://127.0.0.1:8766")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_VAULT_ID", "main")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_REPLICA_ID", "desktop")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TOKEN", "secret")
    if ttl is not None:
        monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", ttl)
    else:
        monkeypatch.delenv("EVERMATTER_WRITER_LEASE_TTL", raising=False)


def _checks_by_id(report: doctor_module.DoctorReport) -> dict[str, doctor_module.DoctorCheck]:
    return {c.id: c for c in report.checks}


def test_writer_lease_section_skipped_when_lease_disabled(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EVERMATTER_WRITER_LEASE_URL", raising=False)
    monkeypatch.delenv("EVERMATTER_WRITER_LEASE_TOPOLOGY", raising=False)

    report = doctor_module.doctor(vault=str(vault), profile="lean", probe=True)

    assert not any(c.id.startswith("writer_lease.") for c in report.checks)


def test_writer_lease_is_offline_by_default(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_lease_env(monkeypatch)

    def fail_network(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("writer-lease doctor made an unexpected network call")

    monkeypatch.setattr(LeaseCoordinatorClient, "status", fail_network)
    monkeypatch.setattr(LeaseCoordinatorClient, "anonymous_status_code", fail_network)

    checks = _checks_by_id(doctor_module.doctor(vault=str(vault), profile="lean"))

    assert checks["writer_lease.lease_ttl"].status == "pass"
    assert "writer_lease.coordinator" not in checks


@pytest.mark.parametrize(("ttl", "status"), [("10", "warn"), ("30", "pass")])
def test_writer_lease_ttl_floor(
    vault: Path, monkeypatch: pytest.MonkeyPatch, ttl: str, status: str
) -> None:
    _set_lease_env(monkeypatch, ttl=ttl)

    check = _checks_by_id(doctor_module.doctor(vault=str(vault), profile="lean"))["writer_lease.lease_ttl"]

    assert check.status == status
    assert "30" in check.message


def test_writer_lease_config_error_reports_a_single_failure(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_lease_env(monkeypatch)
    monkeypatch.delenv("EVERMATTER_WRITER_LEASE_VAULT_ID", raising=False)
    monkeypatch.delenv("EVERMATTER_WRITER_LEASE_REPLICA_ID", raising=False)

    report = doctor_module.doctor(vault=str(vault), profile="lean", probe=True)
    lease_checks = [c for c in report.checks if c.id.startswith("writer_lease.")]

    assert [c.id for c in lease_checks] == ["writer_lease.config"]
    assert lease_checks[0].status == "fail"
