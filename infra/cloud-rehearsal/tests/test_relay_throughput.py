import json

from cloud_rehearsal.relay_throughput import (
    BLOCK_BYTES,
    MARKER,
    MEASUREMENT_SCRIPT,
    largest_archive_at_deadline,
    measurement_pod,
    parse_measurement_log,
)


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


def test_relay_mode_setup_uses_tls_storage_and_a_versioned_bucket():
    """The protected readback refuses HTTP storage and the unversioned object's literal null version."""
    source = open("infra/cloud-rehearsal/src/cloud_rehearsal/__main__.py", encoding="utf-8").read()
    tls_line = next(line for line in source.splitlines() if "tls_storage = " in line)
    assert "args.relay_throughput" in tls_line
    versioning = source[source.index("if native_cli or args.owner_export"):source.index("enable_versioning(stack.object_store)")]
    assert "args.relay_throughput" in versioning
