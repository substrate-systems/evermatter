import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from cellctl.exports import (
    PROTECTED_EXPORTS_DISABLED,
    ExportJob,
    ExportRow,
    decide_export,
    settle_step,
)
from cellctl.manifests import RUNTIME_GID
from cellctl.state import CellRow, ClusterObservation

from cloud_rehearsal import platform
from cloud_rehearsal.__main__ import (
    _collect_diagnostics,
    object_storage_shape,
    relay_executor_image,
)
from cloud_rehearsal.relay_throughput import (
    BLOCK_BYTES,
    MARKER,
    MEASUREMENT_SCRIPT,
    executor_values,
    largest_archive_at_deadline,
    measurement_pod,
    parse_measurement_log,
    record_measurement,
    report_line,
    seeded_export,
)


def test_relay_executor_image_is_derived_with_the_rehearsal_ca(monkeypatch, tmp_path):
    """The executor reads the TLS object store with ordinary client roots; production keeps public roots."""
    events = []
    ca = tmp_path / "ca.pem"
    ca.write_text("ca", encoding="ascii")

    def build_image(tag, *, labels):
        events.append(("build", tag))

    def trust(tag, ca_path, workdir, *, run_id):
        events.append(("trust", tag, ca_path, run_id))
        return tag + "-trusted"

    monkeypatch.setattr("cloud_rehearsal.build.build_protected_executor_image", build_image)
    monkeypatch.setattr("cloud_rehearsal.build.trust_rehearsal_ca", trust)

    image = relay_executor_image("run123", tmp_path, ca, tls_storage=True)

    assert events == [
        ("build", "rehearsal.local/exomem-protected-executor:run123"),
        ("trust", "rehearsal.local/exomem-protected-executor:run123", ca, "run123"),
    ]
    assert image == "rehearsal.local/exomem-protected-executor:run123-trusted"


def test_largest_archive_is_the_full_range_blocks_the_measured_rate_projects_into_the_deadline():
    # 10 MiB/s for 120 seconds projects 1200 MiB, which is 150 whole 8 MiB blocks.
    assert largest_archive_at_deadline(10 * 1024**2, 1.0, 120.0) == 150 * BLOCK_BYTES
    # 9.9 MiB in one second projects less than two whole blocks into a two-second deadline.
    assert largest_archive_at_deadline(int(9.9 * 1024**2), 1.0, 2.0) == 2 * BLOCK_BYTES


def test_largest_archive_reports_zero_without_a_successful_range():
    assert largest_archive_at_deadline(0, 10.0, 120.0) == 0
    assert largest_archive_at_deadline(BLOCK_BYTES, 0.0, 120.0) == 0


def test_measurement_log_parser_takes_the_last_whole_report_line_and_rejects_noise():
    first = {"relayed_bytes": 1}
    last = {"relayed_bytes": 2, "throughput_mib_per_second": 3}
    log = f"noise\n{MARKER}{json.dumps(first)}\nmore noise\n{MARKER}{json.dumps(last)}\n"
    assert parse_measurement_log(log) == last
    assert parse_measurement_log(f"{MARKER}{{not-json}}\n") is None
    assert parse_measurement_log("no report\n") is None


def test_measurement_script_is_python_and_reports_the_required_fields():
    compile(MEASUREMENT_SCRIPT, "relay.py", "exec")
    for field in (
        "archive_bytes", "relayed_bytes", "throughput_mib_per_second", "range_block_bytes",
        "deadline_seconds", "largest_archive_bytes_at_deadline", "largest_archive_mib_at_deadline",
        "completed", "ranges", "error",
    ):
        assert field in MEASUREMENT_SCRIPT


def test_measurement_pod_is_one_pack_shaped_pod_with_the_executor_audience_and_ca():
    pod = measurement_pod(
        "cell-test", "export-" + "a" * 32 + "-pack-bcd23", "image@test", "11111111-1111-1111-1111-111111111111",
        64 * 1024**2, 120.0,
    )
    assert pod["kind"] == "Pod" and pod["spec"]["restartPolicy"] == "Never"
    assert pod["spec"]["serviceAccountName"] == "exomem-export-worker"
    container = pod["spec"]["containers"][0]
    assert container["name"] == "export-pack" and len(pod["spec"]["containers"]) == 1
    projected = next(volume for volume in pod["spec"]["volumes"] if volume["name"] == "export-authority")["projected"]
    token = next(source["serviceAccountToken"] for source in projected["sources"] if "serviceAccountToken" in source)
    assert token["audience"].endswith("/internal/v1/export")
    assert any("configMap" in source for source in projected["sources"])
    env = {item["name"]: item["value"] for item in container["env"]}
    assert env["MEASUREMENT_BLOCK_BYTES"] == str(BLOCK_BYTES)
    assert env["MEASUREMENT_ARCHIVE_BYTES"] == str(64 * 1024**2)


def test_measurement_pod_carries_the_pack_pods_fsgroup_so_the_projected_files_are_readable():
    # Without fsGroup, the root-owned 0440 export-authority files are unreadable to the runtime user.
    pod = measurement_pod(
        "cell-test", "export-" + "a" * 32 + "-pack-bcd23", "image@test", "11111111-1111-1111-1111-111111111111",
        64 * 1024**2, 120.0,
    )
    assert pod["spec"]["securityContext"]["fsGroup"] == RUNTIME_GID
    assert pod["spec"]["automountServiceAccountToken"] is False


# A measurement line from a pod that could not read its CA file.
PERMISSION_DENIED_LINE = {
    "archive_bytes": 64 * 1024**2, "relayed_bytes": 0, "completed": False, "seconds": 0.5,
    "throughput_bytes_per_second": 0.0, "throughput_mib_per_second": 0.0, "ranges": 0,
    "range_block_bytes": BLOCK_BYTES, "deadline_seconds": 120.0, "largest_archive_bytes_at_deadline": 0,
    "largest_archive_mib_at_deadline": 0.0, "error": "PermissionError: [Errno 13] Permission denied",
}


def test_a_line_with_an_error_is_failed_and_prints_no_throughput_number():
    evidence = {"status": "setup"}
    record_measurement(evidence, dict(PERMISSION_DENIED_LINE), 120.0)

    assert evidence["status"] == "failed"
    assert evidence["error"] == "PermissionError: [Errno 13] Permission denied"
    assert not [key for key in evidence if key.startswith(("throughput", "largest_archive"))]
    assert report_line(evidence) == (
        "[rehearsal] relay throughput: not measured (PermissionError: [Errno 13] Permission denied)")


def test_an_error_after_some_ranges_is_failed_and_keeps_what_the_pod_read():
    evidence = {"status": "setup"}
    line = dict(PERMISSION_DENIED_LINE, relayed_bytes=2 * BLOCK_BYTES, ranges=2, seconds=1.5,
                throughput_mib_per_second=10.7, error="range answered 503: busy")
    record_measurement(evidence, line, 120.0)

    assert evidence["status"] == "failed"
    assert (evidence["relayed_bytes"], evidence["ranges"], evidence["seconds"]) == (2 * BLOCK_BYTES, 2, 1.5)
    assert "throughput_mib_per_second" not in evidence
    assert "MiB/s" not in report_line(evidence)


def test_a_clean_read_that_relayed_nothing_is_failed_not_a_zero_rate():
    evidence = {"status": "setup"}
    record_measurement(evidence, dict(PERMISSION_DENIED_LINE, error=None), 120.0)

    assert evidence["status"] == "failed"
    assert report_line(evidence) == "[rehearsal] relay throughput: not measured (no byte was relayed)"


def test_a_clean_read_that_met_the_deadline_first_is_partial_and_keeps_its_number():
    evidence = {"status": "setup"}
    line = dict(PERMISSION_DENIED_LINE, relayed_bytes=40 * 1024**2, ranges=5, seconds=4.0, error=None,
                throughput_mib_per_second=10.0)
    record_measurement(evidence, line, 120.0)

    assert evidence["status"] == "partial"
    assert evidence["largest_archive_mib_at_deadline"] == 1200.0
    assert report_line(evidence) == (
        "[rehearsal] relay throughput: 10.0 MiB/s, largest at deadline 1200.0 MiB (partial; reporting only)")


def test_a_pod_that_printed_no_line_is_not_measured_and_prints_no_number():
    assert report_line({"status": "no_measurement_line"}) == (
        "[rehearsal] relay throughput: not measured (no_measurement_line)")


CELL = "aaaaaaaaaaaaaaaa"
SEEDED_AT = datetime(2026, 1, 1, 12, tzinfo=UTC)


def _cellctl_reads(seeded: dict) -> tuple[CellRow, ExportRow]:
    row = CellRow(CELL, uuid.uuid4(), 10, 0, "running", None, 1, observed_image="image@test",
                  observed_state="running", ready=True)
    item = ExportRow(
        str(seeded["export_id"]), seeded["cell_id"], "requested", SEEDED_AT, observed_state=seeded["observed_state"],
        archive_bytes=seeded["archive_bytes"], archive_sha256=seeded["archive_sha256"], ready_at=seeded["ready_at"],
        expires_at=seeded["expires_at"], operation_grant=seeded["operation_grant"], recipient=seeded["recipient"])
    return row, item


def test_cellctl_without_an_executor_leaves_the_seeded_export_open_for_the_executor():
    # The first run past the CA got 409 EXPORT_ATTEMPT_ENDED at once: this rehearsal's cellctl serves no protected
    # exports, so it failed the unobserved row, and the executor does not want a failed export.
    seeded = seeded_export(export_id=uuid.uuid4(), cell_id=CELL, archive_bytes=64 * 1024**2, digest="ab" * 32,
                           now=SEEDED_AT)
    now = datetime(2026, 1, 1, 12, 5, tzinfo=UTC)
    serving = ClusterObservation(statefulset_exists=True, statefulset_image="image@test", statefulset_replicas=1,
                                 pod_exists=True, pod_uses_volume=True, pod_ready=True)

    row, unobserved = _cellctl_reads({**seeded, "observed_state": None})
    failed = decide_export(row, unobserved, serving, ExportJob(), now=now, protected_exports=False)
    assert failed is not None and failed.export_updates["observed_state"] == "failed"
    assert PROTECTED_EXPORTS_DISABLED in failed.export_updates["packing_report"]

    row, as_seeded = _cellctl_reads(seeded)
    assert decide_export(row, as_seeded, serving, ExportJob(), now=now, protected_exports=False) is None
    assert settle_step(row, as_seeded, now=now) is None


class _ObjectStore:
    ip = "172.20.0.10"

    def endpoint(self, *, from_host=False):
        return f"https://{self.ip}"


def _render_context(tmp_path):
    stack = SimpleNamespace(
        workdir=tmp_path, run_id="relayrender", object_store=_ObjectStore(),
        postgres=SimpleNamespace(ip="172.20.0.11"), k3s=SimpleNamespace(ip="172.20.0.12"),
    )
    return SimpleNamespace(
        stack=stack,
        images=SimpleNamespace(
            cellctl="rehearsal.local/exomem-cellctl@sha256:" + "a" * 64,
            gateway="ghcr.io/substrate-systems/substrate-gateway@sha256:" + "b" * 64,
        ),
        substrate=SimpleNamespace(secrets=SimpleNamespace(ingress_source_value="x" * 32)),
    )


def test_executor_values_render_through_the_platform_chart_schema_and_egress_guard(tmp_path):
    """Regression: the relay render failed the cellctl image schema, then the private-range egress guard."""
    ctx = _render_context(tmp_path)
    image = "ghcr.io/substrate-systems/evermatter-protected-executor@sha256:" + "c" * 64
    values = executor_values(ctx, image)

    rendered = platform.render_chart(
        ctx.stack, values, show_only=("templates/protected-executor.yaml",), dependencies=True,
    )

    assert values["cellctl"]["image"].endswith("@sha256:" + "a" * 64)
    assert values["cells"]["jobEgressExcept"] == [
        *platform.CHART_JOB_EGRESS_EXCEPT, platform.K3S_POD_CIDR, platform.K3S_SERVICE_CIDR,
    ]
    deployment = next(doc for _, doc in rendered if doc["kind"] == "Deployment")
    assert deployment["spec"]["template"]["spec"]["containers"][0]["image"] == image
    policy = next(doc for _, doc in rendered if doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == "exomem-protected-executor")
    egress_443 = next(rule for rule in policy["spec"]["egress"] if rule["ports"][0]["port"] == 443)
    assert {"ipBlock": {"cidr": "172.20.0.10/32"}} in egress_443["to"]


def test_relay_mode_setup_uses_tls_storage_and_a_versioned_bucket():
    """The protected readback refuses HTTP storage and the unversioned object's literal null version."""
    args = SimpleNamespace(operator_restore_abort=False, owner_export=False, original_fixity=False, relay_throughput=True,
                           item_removal=False)
    shape = object_storage_shape(args, native_cli=False)
    assert shape.tls and shape.versioned


def test_relay_mode_diagnostics_carry_the_protected_executor_log(tmp_path):
    """A refused range is explained only by the executor's own log, so the bundle must read it in this mode."""
    reads = []

    def kubectl(*command, **_):
        reads.append(command)
        return SimpleNamespace(stdout="executor line\n" if "exomem-protected-executor" in command else "", stderr="")

    stack = SimpleNamespace(k3s=SimpleNamespace(kubectl=kubectl))
    _collect_diagnostics(stack, tmp_path, relay_throughput=True)
    (tmp_path / "other").mkdir()
    _collect_diagnostics(stack, tmp_path / "other", relay_throughput=False)

    executor_reads = [read for read in reads if "deployment/exomem-protected-executor" in read]
    assert len(executor_reads) == 1
    assert "--tail=400" in executor_reads[0]
    assert (tmp_path / "diagnostics" / "protected-executor.txt").read_text(encoding="utf-8") == "executor line\n"
    assert not (tmp_path / "other" / "diagnostics" / "protected-executor.txt").exists()
