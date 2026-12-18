"""contain-cloud-controller-compromise D8: the platform chart's release verifier, the CronJob that appends a
release's cell image to the qualification record after it checks the release's signed proof."""

from __future__ import annotations

import json
import re

import pytest
from keycustodian.cells import LEGACY_NAMESPACE_PREFIX

from .test_key_custodian_chart import _namespace_pattern, _scope_rule
from .test_platform_chart_headers import (
    HELM,
    PLATFORM_CHART,
    _find,
    _helm_template,
    _helm_template_result,
)

pytestmark = pytest.mark.skipif(HELM is None, reason="helm binary not on PATH")

VERIFIER_IMAGE = "ghcr.io/substrate-systems/evermatter-release-verifier@sha256:" + "d" * 64
VERIFIER = ("--set", "releaseVerifier.enabled=true", "--set", f"releaseVerifier.image={VERIFIER_IMAGE}")
NAMESPACE = "exomem-release-policy"


def _cron_job(*extra: str) -> dict:
    return _find(_helm_template(*VERIFIER, *extra), "CronJob", "release-verifier")


def _pod(job: dict) -> dict:
    return job["spec"]["jobTemplate"]["spec"]["template"]["spec"]


def test_the_verifier_renders_nothing_until_it_is_switched_on() -> None:
    documents = _helm_template()

    assert not [d for d in documents if d["metadata"].get("namespace") == NAMESPACE]
    assert not [d for d in documents if d["metadata"]["name"] == "release-verifier"]


def test_the_verifier_takes_the_repository_pairs_the_workflow_and_the_family_from_the_values_the_cluster_admits() -> None:
    """Defect: the verifier checks a list of its own, so it qualifies images that the cell admission refuses or skips one it admits."""
    profile = json.loads((PLATFORM_CHART / "files/image-admission-v1.json").read_text(encoding="utf-8"))
    pairs = [{"repository": "ghcr.io/example/cell", "builder": "example/cell"},
             {"repository": "ghcr.io/example/older", "builder": "Example/older"}]
    job = _cron_job("--set-json", f"cellctl.cellImageRepositories={json.dumps(pairs)}",
                    "--set", "operatorDeploy.workflow=.github/workflows/ship.yml",
                    "--set", "operatorDeploy.cellFamily=runtime")

    assert _pod(job)["containers"][0]["args"] == [
        "--repository=ghcr.io/example/cell=example/cell",
        "--repository=ghcr.io/example/older=Example/older",
        "--workflow=.github/workflows/ship.yml",
        "--family=runtime",
        # Last: an older verifier image keeps only the last one, and the signer emits that type.
        *(f"--predicate-type={kind}" for kind in profile["acceptedFamilyPredicateTypes"]),
        "--deadline-seconds=240",
    ]


def test_a_run_ends_before_the_next_starts_and_a_failed_run_is_not_retried_inside_its_period() -> None:
    """Defect: two runs race to append one release, or a hung run holds the next period's slot."""
    job = _cron_job()
    spec = job["spec"]

    assert (spec["schedule"], spec["concurrencyPolicy"]) == ("*/5 * * * *", "Forbid")
    assert spec["jobTemplate"]["spec"]["backoffLimit"] == 0
    deadline = spec["jobTemplate"]["spec"]["activeDeadlineSeconds"]
    assert deadline < 5 * 60
    # The run's own time slicing shares the one bound, so a slow candidate cannot hold the next release.
    deadline_arg = next(arg for arg in _pod(job)["containers"][0]["args"] if arg.startswith("--deadline-seconds="))
    assert int(deadline_arg.removeprefix("--deadline-seconds=")) == deadline


def test_the_verifier_pod_holds_only_the_record_identity_on_the_credential_node() -> None:
    """Defect: the pod runs unprivileged with no API identity (its patch fails), or it mounts a Secret."""
    job = _cron_job()
    pod = _pod(job)
    container = pod["containers"][0]

    assert pod["serviceAccountName"] == "release-verifier" and pod["automountServiceAccountToken"] is True
    assert container["image"] == VERIFIER_IMAGE
    assert pod["nodeSelector"] == {"node-role.kubernetes.io/control-plane": "true"}
    assert pod["securityContext"]["runAsNonRoot"] is True and pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]},
    }
    assert "env" not in container and "envFrom" not in container
    assert [volume["name"] for volume in pod["volumes"]] == ["tmp"] and "emptyDir" in pod["volumes"][0]


def test_the_chart_leaves_the_namespace_the_account_and_the_record_rights_to_the_admission_manifests() -> None:
    """Defect: two owners write the account or its Role, so a chart upgrade undoes the admission manifests' rights."""
    documents = _helm_template(*VERIFIER)
    owned = [d for d in documents if d["kind"] in {"Namespace", "ServiceAccount", "Role", "RoleBinding"}
             and d["metadata"].get("name", "") in {NAMESPACE, "release-verifier"}
             or d["kind"] in {"Role", "RoleBinding"} and d["metadata"].get("namespace") == NAMESPACE]

    assert owned == []


def test_the_verifier_accepts_no_traffic_and_reaches_only_dns_the_api_server_and_public_https() -> None:
    """Defect: a compromised verifier pod reaches a private address, or the Kubernetes API through another route."""
    documents = _helm_template(*VERIFIER)
    policy = _find(documents, "NetworkPolicy", "release-verifier")
    api, public, dns = policy["spec"]["egress"]

    assert policy["spec"]["ingress"] == [] and policy["spec"]["policyTypes"] == ["Ingress", "Egress"]
    assert [rule["ipBlock"]["cidr"] for rule in api["to"]] == ["10.0.1.2/32"]  # edge.apiServerCidrs of the validation values
    assert {(p["protocol"], p["port"]) for p in api["ports"]} == {("TCP", 6443)}
    assert (public["to"][0]["ipBlock"]["cidr"], {p["port"] for p in public["ports"]}) == ("0.0.0.0/0", {443})
    assert {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"} <= set(public["to"][0]["ipBlock"]["except"])
    assert dns["to"][0]["podSelector"]["matchLabels"] == {"k8s-app": "kube-dns"}
    assert any(d["kind"] == "NetworkPolicy" and d["metadata"] == {"name": "default-deny", "namespace": NAMESPACE}
               and d["spec"] == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]} for d in documents)


def test_the_verifier_namespace_is_outside_every_pattern_that_lets_cellctl_write() -> None:
    """Defect: cellctl's admission scope reaches the verifier's namespace, where it holds Job and NetworkPolicy rights."""
    writable = _namespace_pattern(_scope_rule(_helm_template(*VERIFIER), "may write only inside a cell namespace"))

    assert not re.fullmatch(writable, NAMESPACE)
    assert re.fullmatch(writable, f"{LEGACY_NAMESPACE_PREFIX}aaaaaaaaaaaaaaaa")
    assert re.fullmatch(writable, "evm-cell-aaaaaaaaaaaaaaaa")


@pytest.mark.parametrize("image", ["", "ghcr.io/substrate-systems/evermatter-release-verifier:0.228.0"])
def test_the_verifier_will_not_render_without_a_digest_pinned_image(image: str) -> None:
    """Defect: the verifier is switched on with no image, or with a tag that can move."""
    result = _helm_template_result("--set", "releaseVerifier.enabled=true", "--set-string", f"releaseVerifier.image={image}")

    assert result.returncode != 0 and "releaseVerifier" in result.stderr and "image" in result.stderr


def test_the_verifier_will_not_render_with_no_repository_to_check() -> None:
    """Defect: a verifier with an empty list runs green and qualifies nothing."""
    result = _helm_template_result(*VERIFIER, "--set-json", "cellctl.cellImageRepositories=[]")

    assert result.returncode != 0 and "cellImageRepositories" in result.stderr
