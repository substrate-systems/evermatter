"""Durable desktop stop-window receipt contract."""

from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from evermatter import managed_runtime

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "service-transition-receipt.py"


def _base_args(tmp_path: Path) -> list[str]:
    return [
        "--path",
        str(tmp_path / "transition" / "exomem.json"),
        "--service-id",
        "exomem",
        "--binding-path",
        str(tmp_path / "service" / ".env"),
        "--state-root",
        str(tmp_path / "state"),
        "--vault",
        str(tmp_path / "vault"),
        "--target-port",
        "8765",
    ]


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TOOL), *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def test_receipt_create_verify_phase_and_clear_are_durable_and_exact(
    tmp_path: Path,
) -> None:
    base = _base_args(tmp_path)
    created = _run(
        "create",
        *base,
        "--port",
        "8765",
        "--worker-pid",
        "4101",
        "--listener-pid",
        "4101",
        "--listener-pid",
        "4102",
    )
    assert created.returncode == 0, created.stderr
    receipt_path = tmp_path / "transition" / "exomem.json"
    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert payload["phase"] == "captured"
    assert payload["worker_pid"] == 4101
    assert payload["listener_pids"] == [4101, 4102]
    assert payload["captured_pids"] == [4101, 4102]
    if os.name != "nt":
        assert stat_mode(receipt_path) & 0o077 == 0

    verified = _run("verify", *base, "--json")
    assert verified.returncode == 0, verified.stderr
    assert json.loads(verified.stdout)["proof_pids"] == [4101, 4102]

    phased = _run(
        "phase",
        *base,
        "--phase",
        "failed",
        "--observed-pid",
        "4200",
    )
    assert phased.returncode == 0, phased.stderr
    verified = _run("verify", *base, "--json")
    assert json.loads(verified.stdout)["proof_pids"] == [4101, 4102, 4200]

    cleared = _run("clear", *base)
    assert cleared.returncode == 0, cleared.stderr
    assert not receipt_path.exists()


def stat_mode(path: Path) -> int:
    return os.stat(path).st_mode


@pytest.mark.skipif(sys.platform != "linux", reason="launcher recovery is Linux-only")
def test_legacy_adoption_finishes_the_recorded_copy_even_with_a_different_caller_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = _base_args(tmp_path)
    legacy = Path(base[1])
    canonical = tmp_path / "runtime" / managed_runtime.LAUNCHER_REFRESH_RECEIPT
    assert _run("create", *base, "--port", "8765", "--worker-pid", "4101").returncode == 0
    original = legacy.read_bytes()
    base[1] = str(canonical)
    tool = runpy.run_path(str(TOOL))
    parse, run = tool["_parser"]().parse_args, tool["_run"]
    unlink = Path.unlink

    def interrupt_source_removal(path, *args, **kwargs):
        if path == legacy:
            raise OSError("interrupted before removing the source")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(Path, "unlink", interrupt_source_removal)
        with pytest.raises(OSError, match="before removing the source"):
            run(parse(["adopt-legacy", *base, "--legacy-path", str(legacy)]))
    assert canonical.is_file() and legacy.read_bytes() == original

    # A changed source cannot be discarded or revived in place of its canonical copy.
    legacy.write_text(json.dumps({**json.loads(original), "phase": "stopped"}), encoding="utf-8")
    with pytest.raises(tool["ReceiptError"], match="receipts conflict"):
        run(parse(["adopt-legacy", *base, "--legacy-path", str(tmp_path / "another.json")]))
    assert canonical.is_file() and legacy.is_file()

    legacy.write_bytes(original)
    run(parse(["adopt-legacy", *base, "--legacy-path", str(tmp_path / "another.json")]))
    assert not legacy.exists()
    assert _run("verify", *base, "--field", "phase").stdout.strip() == "captured"


@pytest.mark.skipif(sys.platform != "linux", reason="process generation and boot ID come from Linux procfs")
def test_prior_boot_observation_does_not_block_recovery_on_a_reused_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    main = runpy.run_path(str(TOOL))["main"]
    boot = "12345678-0000-0000-0000-000000000001"
    read_text = Path.read_text

    def read_boot(path: Path, *args, **kwargs) -> str:
        if path == Path("/proc/sys/kernel/random/boot_id"):
            return boot
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_boot)

    def invoke(action: str, *args: str) -> None:
        monkeypatch.setattr(sys, "argv", [str(TOOL), action, *_base_args(tmp_path), *args])
        assert main() == 0

    pid = os.getpid()
    invoke(
        "create", "--port", "8765", "--worker-pid", str(pid + 1),
        "--stop-attempt", "a" * 32, "--captured-boot", boot,
    )
    invoke("phase", "--phase", "starting", "--observed-pid", str(pid))
    invoke("phase", "--phase", "failed")
    invoke("verify", "--json")
    before_reboot = json.loads(capsys.readouterr().out)
    assert pid in before_reboot["proof_pids"]
    assert before_reboot["observed_processes"][str(pid)]["started"] is not None

    boot = "12345678-0000-0000-0000-000000000002"
    invoke("verify", "--json")
    after_reboot = json.loads(capsys.readouterr().out)
    assert after_reboot["observed_pids"] == [pid]
    assert after_reboot["proof_pids"] == []

    invoke("phase", "--phase", "starting", "--observed-pid", str(pid))
    invoke("phase", "--phase", "failed")
    invoke("verify", "--json")
    assert json.loads(capsys.readouterr().out)["proof_pids"] == [pid]


def test_receipt_missing_corrupt_or_mismatched_fails_closed(tmp_path: Path) -> None:
    base = _base_args(tmp_path)
    missing = _run("verify", *base, "--json")
    assert missing.returncode != 0
    assert "missing" in missing.stderr.lower()

    receipt_path = tmp_path / "transition" / "exomem.json"
    receipt_path.parent.mkdir(parents=True)
    receipt_path.write_text("{not json", encoding="utf-8")
    corrupt = _run("verify", *base, "--json")
    assert corrupt.returncode != 0
    assert "invalid" in corrupt.stderr.lower()

    receipt_path.unlink()
    created = _run(
        "create",
        *base,
        "--port",
        "8765",
        "--worker-pid",
        "4101",
    )
    assert created.returncode == 0, created.stderr
    mismatched = list(base)
    mismatched[mismatched.index("exomem")] = "exomem-suffixed"
    mismatch = _run("verify", *mismatched, "--json")
    assert mismatch.returncode != 0
    assert "does not match" in mismatch.stderr.lower()


def test_receipt_and_state_root_must_resolve_outside_the_vault(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    base = _base_args(tmp_path)
    base[base.index(str(tmp_path / "transition" / "exomem.json"))] = str(
        vault / ".transition" / "exomem.json"
    )
    refused_receipt = _run(
        "create",
        *base,
        "--port",
        "8765",
        "--worker-pid",
        "4101",
    )
    assert refused_receipt.returncode != 0
    assert "outside the vault" in refused_receipt.stderr.lower()

    base = _base_args(tmp_path)
    base[base.index(str(tmp_path / "state"))] = str(vault / ".machine-local")
    refused_state = _run(
        "create",
        *base,
        "--port",
        "8765",
        "--worker-pid",
        "4101",
    )
    assert refused_state.returncode != 0
    assert "outside the vault" in refused_state.stderr.lower()
