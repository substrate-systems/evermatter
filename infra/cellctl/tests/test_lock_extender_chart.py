"""lock-cloud-backups-against-deletion D2: the platform chart's lock extender. It runs the key custodian's image
from its own namespace with no Kubernetes permission and its own extend-only credential, and the chart refuses every
configuration that would let a compliance-mode extension go further than the retention allows."""

from __future__ import annotations

import re

import pytest
from keycustodian.cells import LEGACY_NAMESPACE_PREFIX

from .test_key_custodian_chart import CUSTODIAN_IMAGE, _namespace_pattern, _scope_rule
from .test_platform_chart_headers import HELM, _find, _helm_template, _helm_template_result

pytestmark = pytest.mark.skipif(HELM is None, reason="helm binary not on PATH")

EXTENDER = ("--set", "lockExtender.enabled=true", "--set", f"keyCustodian.image={CUSTODIAN_IMAGE}")
NAMESPACE = "exomem-lock-extension"


def _cron_job() -> dict:
    return _find(_helm_template(*EXTENDER), "CronJob", "lock-extender")


def test_the_extender_renders_nothing_until_it_is_switched_on() -> None:
    documents = _helm_template()

    assert not [d for d in documents if d["metadata"].get("namespace") == NAMESPACE]
    assert not [d for d in documents if d["metadata"]["name"] in {"lock-extender", NAMESPACE}]


def test_the_extender_passes_the_partitioned_listing_setting_to_the_job() -> None:
    documents = _helm_template(*EXTENDER, "--set", "lockExtender.parallelListing=true")
    job = _find(documents, "CronJob", "lock-extender")
    container = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    assert "--parallel-listing" in container["args"]


def test_the_extender_runs_daily_in_utc_with_one_run_at_a_time_and_a_hard_deadline() -> None:
    """Defect: two runs race, a hung run blocks the next, or a failed run retries after its window."""
    job = _cron_job()
    spec = job["spec"]
    container = spec["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]

    assert job["metadata"]["namespace"] == NAMESPACE
    assert (spec["timeZone"], spec["schedule"], spec["concurrencyPolicy"]) == ("Etc/UTC", "30 3 * * *", "Forbid")
    assert spec["startingDeadlineSeconds"] == 6 * 3600
    assert spec["jobTemplate"]["spec"]["backoffLimit"] == 0
    assert spec["jobTemplate"]["spec"]["activeDeadlineSeconds"] == 6 * 3600
    assert container["image"] == CUSTODIAN_IMAGE
    assert container["command"] == ["python3", "-m", "keycustodian.lock_extender"]
    assert set(container["args"]) == {
        "--retention-days=30", "--margin-days=23", "--window-hours=6", "--run-at=03:30", "--parallelism=8",
        "--bucket-id=cell-backup-bucket-id-example",
    }


def test_a_long_window_keeps_a_delayed_job_out_of_the_next_schedule() -> None:
    job = _find(_helm_template(*EXTENDER, "--set", "lockExtender.windowHours=23"), "CronJob", "lock-extender")

    start_grace = job["spec"]["startingDeadlineSeconds"]
    lifetime = job["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"]
    assert 10 <= start_grace <= 3600
    assert start_grace + lifetime + 300 < 24 * 3600  # leave room for the provider clock tolerance


@pytest.mark.parametrize(("run_at", "schedule"), [("00:00", "0 0 * * *"), ("08:09", "9 8 * * *"), ("23:59", "59 23 * * *")])
def test_the_schedule_is_the_run_time_with_leading_zeros_read_as_decimal(run_at: str, schedule: str) -> None:
    """Defect: a minute or hour of 08 or 09 reads as a bad octal number and the job runs at the wrong time."""
    job = _find(_helm_template(*EXTENDER, "--set-string", f"lockExtender.runAt={run_at}"), "CronJob", "lock-extender")

    assert job["spec"]["schedule"] == schedule
    assert f"--run-at={run_at}" in job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["args"]


def test_the_extender_pod_is_restricted_has_no_cluster_identity_and_holds_only_its_own_credential() -> None:
    """Defect: the extender reaches the Kubernetes API, the custodian's key or a node it should not run on."""
    documents = _helm_template(*EXTENDER)
    pod = _find(documents, "CronJob", "lock-extender")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    container = pod["containers"][0]
    account = _find(documents, "ServiceAccount", "lock-extender")
    namespace = _find(documents, "Namespace", NAMESPACE)

    assert account["metadata"]["namespace"] == NAMESPACE and account["automountServiceAccountToken"] is False
    assert pod["automountServiceAccountToken"] is False and pod["serviceAccountName"] == "lock-extender"
    assert not [d for d in documents if d["kind"] in {"Role", "RoleBinding", "ClusterRoleBinding"}
                and any(s.get("name") == "lock-extender" for s in d.get("subjects", []))]
    assert "priorityClassName" not in pod
    assert pod["nodeSelector"] == {"node-role.kubernetes.io/control-plane": "true"}
    assert pod["securityContext"]["runAsNonRoot"] is True and pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    assert [name for name, in ((v["name"],) for v in pod["volumes"]) if name != "tmp"] == []  # no Secret volume
    assert {e["name"]: e["valueFrom"]["secretKeyRef"] for e in container["env"]} == {
        "LOCK_EXTENDER_B2_KEY_ID": {"name": "exomem-lock-extender-b2", "key": "keyId"},
        "LOCK_EXTENDER_B2_APPLICATION_KEY": {"name": "exomem-lock-extender-b2", "key": "applicationKey"},
    }


@pytest.mark.parametrize("name", ["true", "123", "null"])
def test_a_secret_name_that_yaml_reads_as_another_type_renders_as_text(name: str) -> None:
    job = _find(_helm_template(*EXTENDER, "--set-string", f"lockExtender.secretName={name}"), "CronJob", "lock-extender")
    container = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]

    assert [entry["valueFrom"]["secretKeyRef"]["name"] for entry in container["env"]] == [name, name]


def test_the_schema_refuses_a_secret_name_longer_than_kubernetes_allows() -> None:
    result = _helm_template_result(*EXTENDER, "--set-string", f"lockExtender.secretName={'a' * 254}")

    assert result.returncode != 0 and "secretName" in result.stderr


def test_the_extender_accepts_no_traffic_and_reaches_only_dns_and_public_https() -> None:
    """Defect: a leaked extender key is used from inside the cluster, or the pod can reach the API server."""
    documents = _helm_template(*EXTENDER)
    policy = _find(documents, "NetworkPolicy", "lock-extender")
    egress = policy["spec"]["egress"]

    assert policy["spec"]["ingress"] == [] and policy["spec"]["policyTypes"] == ["Ingress", "Egress"]
    assert len(egress) == 2
    assert (egress[0]["to"][0]["ipBlock"]["cidr"], {p["port"] for p in egress[0]["ports"]}) == ("0.0.0.0/0", {443})
    assert {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"} <= set(egress[0]["to"][0]["ipBlock"]["except"])
    assert egress[1]["to"][0]["podSelector"]["matchLabels"] == {"k8s-app": "kube-dns"}
    assert {(p["protocol"], p["port"]) for p in egress[1]["ports"]} == {("UDP", 53), ("TCP", 53)}
    assert any(d["kind"] == "NetworkPolicy" and d["metadata"] == {"name": "default-deny", "namespace": NAMESPACE}
               and d["spec"] == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]} for d in documents)


def test_the_extender_namespace_is_outside_every_pattern_that_lets_cellctl_write() -> None:
    """Defect: cellctl's write scope reaches the extender's namespace, where it could swap in a Job or Secret."""
    documents = _helm_template(*EXTENDER)
    writable = _namespace_pattern(_scope_rule(documents, "may write only inside a cell namespace"))

    assert not re.fullmatch(writable, NAMESPACE)
    assert re.fullmatch(writable, f"{LEGACY_NAMESPACE_PREFIX}aaaaaaaaaaaaaaaa")
    assert re.fullmatch(writable, "evm-cell-aaaaaaaaaaaaaaaa")


@pytest.mark.parametrize("image", ["", CUSTODIAN_IMAGE.split("@")[0] + ":1.0.0"])
def test_the_extender_will_not_render_without_a_digest_pinned_custodian_image(image: str) -> None:
    """Defect: the extender is switched on with no image, or with a tag that can move."""
    result = _helm_template_result("--set", "lockExtender.enabled=true", "--set-string", f"keyCustodian.image={image}")

    assert result.returncode != 0 and "keyCustodian" in result.stderr and "image" in result.stderr


def test_the_extender_will_not_render_without_the_backup_bucket_id() -> None:
    result = _helm_template_result(*EXTENDER, "--set-string", "cellData.backupBucketId=")

    assert result.returncode != 0 and "backupBucketId" in result.stderr


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        (("lockExtender.marginDays=29",), "must be less than lockExtender.retentionDays"),  # 29 d + 1 d + 6 h > 30 d
        (("lockExtender.marginDays=29", "lockExtender.windowHours=1"), "must be less than lockExtender.retentionDays"),
        # 29 d + 1 d + 1 h is an hour past 30 d, though 29 d + 1 d alone is not
        (("cellStorage.local.reservationNamespace=exomem-lock-extension",),
         "must differ from cellStorage.local.reservationNamespace"),
    ],
    ids=["a margin that reaches the retention", "a threshold past the retention", "the reservation namespace"],
)
def test_the_chart_refuses_a_threshold_at_or_above_the_retention_and_a_namespace_cellctl_can_write(
    setting: tuple[str, ...], message: str,
) -> None:
    """Defect: every version is due after every run, or cellctl's admission reaches the extender's namespace."""
    result = _helm_template_result(*EXTENDER, *(arg for item in setting for arg in ("--set", item)))

    assert result.returncode != 0 and message in result.stderr


def test_the_chart_renders_a_threshold_one_hour_below_the_retention() -> None:
    """The refusal is exact: 28 d + 1 d + 23 h is under 30 d, so a valid configuration is not refused."""
    job = _find(_helm_template(*EXTENDER, "--set", "lockExtender.marginDays=28", "--set", "lockExtender.windowHours=23"),
                "CronJob", "lock-extender")

    assert job["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"] == 23 * 3600


@pytest.mark.parametrize(
    "setting",
    ["lockExtender.retentionDays=61", "lockExtender.retentionDays=0", "lockExtender.windowHours=24",
     "lockExtender.windowHours=0", "lockExtender.parallelism=65", "lockExtender.parallelism=0",
     "lockExtender.marginDays=0", "lockExtender.namespace=exo-cell-aaaaaaaaaaaaaaaa"],
)
def test_the_schema_bounds_the_retention_the_window_the_parallelism_and_the_namespace(setting: str) -> None:
    result = _helm_template_result(*EXTENDER, "--set", setting)

    assert result.returncode != 0 and "lockExtender" in result.stderr


@pytest.mark.parametrize("run_at", ["24:00", "3:30", "03:60", "0330", ""])
def test_the_schema_refuses_a_run_time_that_is_not_a_utc_time_of_day(run_at: str) -> None:
    result = _helm_template_result(*EXTENDER, "--set-string", f"lockExtender.runAt={run_at}")

    assert result.returncode != 0 and "runAt" in result.stderr
