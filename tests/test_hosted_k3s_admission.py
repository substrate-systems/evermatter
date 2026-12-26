from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ADMISSION_CONFIG = ROOT / "infra/ansible/roles/k3s/files/admission-config.yaml"
RUNTIME_GATE = ROOT / "infra/contracts/exomem-hosted-runtime-k3s-gate-v1.json"
HELM = Path(os.environ["HELM_BIN"]) if "HELM_BIN" in os.environ else None
RUN_LIVE = os.environ.get("RUN_K3S_ADMISSION_TEST") == "1"
K3S_IMAGE = json.loads(RUNTIME_GATE.read_text(encoding="utf-8"))["k3sImage"]


def _run(
    command: list[str],
    *,
    input_text: str | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        cwd=ROOT,
        input=input_text,
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )
    if check and result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)
    return result


def _yaml(documents: list[dict[str, Any]]) -> str:
    return "---\n".join(yaml.safe_dump(item, sort_keys=False) for item in documents)


def _retain_k3s_logs(name: str, path: Path) -> None:
    logs = _run(["docker", "logs", name], check=False)
    path.write_text(logs.stdout + logs.stderr, encoding="utf-8")
    print(f"Retained exact-K3s failure logs at {path}")


def _docker_labels(name: str) -> tuple[str, str]:
    """The ownership and disposal labels of every container, volume and image this module creates."""
    # The private helper exists on agent hosts. Disposable CI uses its run identity.
    helper = shutil_which("agent-docker-clean")
    label = (
        _run([helper, "--print-label"]).stdout.strip()
        if helper
        else f"exomem.test-run={os.environ.get('GITHUB_RUN_ID', name)}"
    )
    disposable = (
        _run([helper, "--print-disposable-label"]).stdout.strip()
        if helper
        else f"exomem.disposable={os.environ.get('GITHUB_RUN_ID', name)}"
    )
    return label, disposable


def _disposable_k3s(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory, *, local_storage: bool = False
) -> Iterator[str]:
    if not RUN_LIVE:
        pytest.skip("set RUN_K3S_ADMISSION_TEST=1 to run exact K3s tests")
    if HELM is None:
        pytest.skip("set HELM_BIN to run exact K3s API admission tests")
    if not shutil_which("docker"):
        pytest.skip("Docker is required for exact K3s API admission tests")

    name = f"exomem-admission-{uuid.uuid4().hex[:12]}"
    log_path = tmp_path_factory.mktemp("k3s-admission") / f"{name}.log"
    failures_before = request.session.testsfailed
    logs_retained = False
    label, disposable = _docker_labels(name)
    image = _run(["docker", "image", "inspect", K3S_IMAGE], check=False)
    if image.returncode != 0:
        _run(["docker", "pull", K3S_IMAGE])
        image = _run(["docker", "image", "inspect", K3S_IMAGE])
    # Inspect Docker's declared volumes so no image-created anonymous data escapes ownership.
    paths = set(json.loads(image.stdout)[0]["Config"].get("Volumes") or {}) | {
        "/var/lib/rancher/k3s"
    }
    volumes = []
    mounts = []
    try:
        for index, path in enumerate(sorted(paths)):
            volume = f"{name}-{index}"
            _run(["docker", "volume", "create", "--label", label, "--label", disposable, volume])
            volumes.append(volume)
            mounts.extend(["--mount", f"type=volume,src={volume},dst={path}"])
        _run(
            [
                "docker",
                "run",
                "--label",
                label,
                "--label",
                disposable,
                "--memory",
                os.environ.get("K3S_TEST_MEMORY", "3g" if local_storage else "2g"),
                "--cpus",
                "2",
                *mounts,
                "--privileged",
                "--detach",
                "--name",
                name,
                "--publish",
                "127.0.0.1::6443",
                "--volume",
                f"{ADMISSION_CONFIG}:/etc/rancher/k3s/admission-config.yaml:ro",
                K3S_IMAGE,
                "server",
                "--disable=traefik",
                "--disable=servicelb",
                *([] if local_storage else ["--disable=local-storage"]),
                "--write-kubeconfig-mode=600",
                "--kube-apiserver-arg=admission-control-config-file=/etc/rancher/k3s/admission-config.yaml",
            ]
        )
        consecutive_ready = 0
        for _ in range(90):
            ready = _run(
                ["docker", "exec", name, "kubectl", "get", "--raw=/readyz"],
                check=False,
            )
            if ready.returncode == 0 and ready.stdout.strip() == "ok":
                consecutive_ready += 1
                if consecutive_ready == 3:
                    break
            else:
                consecutive_ready = 0
            time.sleep(1)
        else:
            _retain_k3s_logs(name, log_path)
            logs_retained = True
            raise AssertionError(f"K3s did not become ready; logs retained at {log_path}")
        yield name
    except BaseException:
        if not logs_retained:
            _retain_k3s_logs(name, log_path)
            logs_retained = True
        raise
    finally:
        if not logs_retained and request.session.testsfailed > failures_before:
            _retain_k3s_logs(name, log_path)
        _run(["docker", "rm", "--force", name], check=False)
        for volume in volumes:
            _run(["docker", "volume", "rm", volume], check=False)


@pytest.fixture(scope="module")
def k3s(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    yield from _disposable_k3s(request, tmp_path_factory)


@pytest.fixture(scope="module")
def tier_k3s(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[str]:
    """A cluster of its own for the deploy tier, so no other test's RBAC or policy colours its answers."""
    yield from _disposable_k3s(request, tmp_path_factory, local_storage=True)


def shutil_which(command: str) -> str | None:
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(directory) / command
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _kubectl(
    k3s: str,
    arguments: list[str],
    *,
    documents: list[dict[str, Any]] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return _run(
        ["docker", "exec", "--interactive", k3s, "kubectl", *arguments],
        input_text=None if documents is None else _yaml(documents),
        check=check,
    )


def _wait_for_admission_policy(
    k3s: str,
    name: str,
    arguments: list[str],
    *,
    documents: list[dict[str, Any]] | None = None,
) -> None:
    deadline = time.monotonic() + 60
    response = "not attempted; policy type checking is incomplete"
    while True:
        state = _kubectl(
            k3s,
            [
                "get",
                f"validatingadmissionpolicy/{name}",
                f"validatingadmissionpolicybinding/{name}",
                "--output=json",
                "--request-timeout=5s",
            ],
            check=False,
        )
        if state.returncode == 0:
            policy = next(
                item
                for item in json.loads(state.stdout)["items"]
                if item["kind"] == "ValidatingAdmissionPolicy"
            )
            status = policy.get("status", {})
            type_checking = status.get("typeChecking")
            if type_checking is not None:
                assert not type_checking.get("expressionWarnings"), (
                    f"{name} has expression warnings:\n{state.stdout}"
                )
            if (
                type_checking is not None
                and status.get("observedGeneration") == policy["metadata"]["generation"]
            ):
                result = _kubectl(
                    k3s,
                    [*arguments, "--dry-run=server", "--request-timeout=5s"],
                    documents=documents,
                    check=False,
                )
                response = f"returncode={result.returncode}\n{result.stdout}{result.stderr}"
                denied = _denied_by(name, policy["spec"]["validations"][0]["message"], binding=name)
                if denied(result):
                    return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(1, remaining))
    raise AssertionError(
        f"{name} did not become ready within 60s.\n"
        f"Final policy and binding state (returncode={state.returncode}):\n"
        f"{state.stdout}{state.stderr}\n"
        f"Last server dry-run response:\n{response}"
    )


def test_exact_k3s_accepts_only_the_rendered_service_account_token_audience(
    k3s: str,
) -> None:
    namespace = "audience-contract"
    _kubectl(
        k3s,
        ["apply", "--filename=-"],
        documents=[
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace}},
            {
                "apiVersion": "v1",
                "kind": "ServiceAccount",
                "metadata": {"name": "scheduler", "namespace": namespace},
            },
        ],
    )
    audience = "https://kubernetes.default.svc.cluster.local"
    issued = _kubectl(
        k3s,
        [
            "create",
            "token",
            "scheduler",
            "--namespace",
            namespace,
            "--audience",
            audience,
            "--duration",
            "10m",
        ],
    )
    review = _kubectl(
        k3s,
        ["create", "--filename=-", "--output=json"],
        documents=[
            {
                "apiVersion": "authentication.k8s.io/v1",
                "kind": "TokenReview",
                "spec": {"token": issued.stdout.strip(), "audiences": [audience]},
            }
        ],
    )
    reviewed = json.loads(review.stdout)
    assert reviewed["status"]["authenticated"] is True
    assert reviewed["status"]["audiences"] == [audience]

    short_audience_token = _kubectl(
        k3s,
        [
            "create",
            "token",
            "scheduler",
            "--namespace",
            namespace,
            "--audience",
            "https://kubernetes.default.svc",
            "--duration",
            "10m",
        ],
    )
    rejected = _kubectl(
        k3s,
        ["create", "--filename=-", "--output=json"],
        documents=[
            {
                "apiVersion": "authentication.k8s.io/v1",
                "kind": "TokenReview",
                "spec": {
                    "token": short_audience_token.stdout.strip(),
                    "audiences": [audience],
                },
            }
        ],
    )
    rejected_status = json.loads(rejected.stdout)["status"]
    assert rejected_status.get("authenticated") is not True
    assert "audience" in rejected_status.get("error", "").lower()


@pytest.mark.timeout(180)
def test_deploy_cannot_change_commands_or_metadata_and_jobs_use_admitted_image(
    k3s: str, request: pytest.FixtureRequest
) -> None:
    """A deploy cannot inject a command; offline Job admission trusts only its cell StatefulSet."""

    rendered = _run(
        [
            str(HELM),
            "template",
            "exomem-platform",
            "infra/helm/platform",
            "-f",
            "infra/helm/platform/values.validation.yaml",
            "--set",
            "operatorDeploy.enabled=true",
            "--set",
            "operatorDeploy.sourceRepository=example/runtime",
            "--set",
            "operatorDeploy.registryReadSecretName=registry-read",
        ]
    )
    documents = [doc for doc in yaml.safe_load_all(rendered.stdout) if isinstance(doc, dict)]
    names = {"exomem-image-only-deploy", "exomem-cell-job-image"}
    policies = [
        doc
        for doc in documents
        if doc.get("kind") in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")
        and doc["metadata"]["name"] in names
    ]
    _kubectl(k3s, ["apply", "-f", "-"], documents=policies)
    # The Job policy denies every Job in a cloud-cell namespace that has no StatefulSet named `cell`. The tests that
    # follow share this cluster and create such namespaces, so this test removes the policies it installs.
    request.addfinalizer(
        lambda: _kubectl(k3s, ["delete", "-f", "-", "--ignore-not-found"], documents=policies, check=False)
    )
    namespace = "deploy-proof"
    _kubectl(k3s, ["create", "namespace", namespace])
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "controller", "namespace": namespace},
        "spec": {
            "replicas": 0,
            "selector": {"matchLabels": {"app": "controller"}},
            "template": {
                "metadata": {"labels": {"app": "controller"}},
                "spec": {
                    "containers": [
                        {
                            "name": "controller",
                            "image": "unreachable.example/controller@sha256:" + "a" * 64,
                        }
                    ]
                },
            },
        },
    }
    _kubectl(k3s, ["apply", "-f", "-"], documents=[deployment])
    _kubectl(
        k3s,
        [
            "create",
            "clusterrolebinding",
            "deploy-proof-admin",
            "--clusterrole=cluster-admin",
            "--group=exomem:deploy",
        ],
    )
    actor = ["--as=deploy-proof", "--as-group=exomem:deploy", "--as-group=system:authenticated"]
    metadata_patch = [{"op": "add", "path": "/metadata/annotations", "value": {"escape": "yes"}}]
    _wait_for_admission_policy(
        k3s,
        "exomem-image-only-deploy",
        [
            *actor,
            "patch",
            "deployment/controller",
            "-n",
            namespace,
            "--type=json",
            "-p",
            json.dumps(metadata_patch),
        ],
    )
    image_only = _kubectl(
        k3s,
        [
            *actor,
            "patch",
            "deployment/controller",
            "-n",
            namespace,
            "--type=json",
            "-p",
            json.dumps(
                [
                    {
                        "op": "replace",
                        "path": "/spec/template/spec/containers/0/image",
                        "value": "unreachable.example/controller@sha256:" + "b" * 64,
                    }
                ]
            ),
        ],
        check=False,
    )
    assert image_only.returncode == 0, image_only.stderr
    for patch in (
        [
            {
                "op": "add",
                "path": "/spec/template/spec/containers/0/command",
                "value": ["sh", "-c", "read-content"],
            }
        ],
        [{"op": "add", "path": "/spec/template/spec/serviceAccountName", "value": "privileged"}],
        metadata_patch,
        [
            {
                "op": "add",
                "path": "/spec/template/spec/containers/-",
                "value": {"name": "sidecar", "image": "unreachable.example/sidecar"},
            }
        ],
    ):
        refused = _kubectl(
            k3s,
            [
                *actor,
                "patch",
                "deployment/controller",
                "-n",
                namespace,
                "--type=json",
                "-p",
                json.dumps(patch),
            ],
            check=False,
        )
        assert refused.returncode != 0 and "container images only" in refused.stderr, (
            f"patch={patch!r}\n{refused.stdout}{refused.stderr}"
        )
    cell_namespace = "exo-cell-aaaaaaaaaaaaaaaa"
    _kubectl(
        k3s,
        ["apply", "-f", "-"],
        documents=[
            {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": {
                    "name": cell_namespace,
                    "labels": {"exomem.io/cloud-cell": "aaaaaaaaaaaaaaaa"},
                },
            }
        ],
    )
    image = "unreachable.example/cell@sha256:" + "c" * 64
    statefulset = {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": "cell", "namespace": cell_namespace},
        "spec": {
            "serviceName": "cell",
            "replicas": 0,
            "selector": {"matchLabels": {"app": "cell"}},
            "template": {
                "metadata": {"labels": {"app": "cell"}},
                "spec": {"containers": [{"name": "exomem", "image": image}]},
            },
        },
    }
    _kubectl(k3s, ["apply", "-f", "-"], documents=[statefulset])
    # No registry verifier exists on Jobs or Pods. The native parameter is enough offline.
    job = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": "backup", "namespace": cell_namespace},
        "spec": {
            "template": {
                "spec": {
                    "restartPolicy": "Never",
                    "containers": [{"name": "backup", "image": image}],
                    "initContainers": [{"name": "init", "image": image}],
                }
            }
        },
    }
    wrong_image = "unreachable.example/wrong@sha256:" + "d" * 64
    wrong = copy.deepcopy(job)
    wrong["spec"]["template"]["spec"]["containers"][0]["image"] = wrong_image
    _wait_for_admission_policy(
        k3s,
        "exomem-cell-job-image",
        [*actor, "create", "-f", "-"],
        documents=[wrong],
    )
    allowed = _kubectl(
        k3s, [*actor, "create", "--dry-run=server", "-f", "-"], documents=[job], check=False
    )
    assert allowed.returncode == 0, allowed.stderr
    for key in ("containers", "initContainers"):
        wrong = copy.deepcopy(job)
        wrong["spec"]["template"]["spec"][key][0]["image"] = wrong_image
        denied = _kubectl(
            k3s, [*actor, "create", "--dry-run=server", "-f", "-"], documents=[wrong], check=False
        )
        assert denied.returncode != 0 and "admitted cell StatefulSet" in denied.stderr, (
            f"image field={key}\n{denied.stdout}{denied.stderr}"
        )
    missing = copy.deepcopy(job)
    missing["metadata"]["namespace"] = namespace
    assert (
        _kubectl(
            k3s, [*actor, "create", "--dry-run=server", "-f", "-"], documents=[missing], check=False
        ).returncode
        == 0
    )

    # Task 4.9: the Job's own label asks for the release check, so the rule leaves the image to the Job policy
    # (not installed here). A label with another value, or only on the pod template, leaves the Job unlabelled.
    check = json.loads((ROOT / "infra/helm/platform/files/image-admission-v1.json").read_text())["jobImageCheck"]
    release = {check["label"]: check["value"]}

    def other_image_job(*, job_labels: dict[str, str] | None, template_labels: dict[str, str] | None) -> dict:
        other = copy.deepcopy(job)
        other["spec"]["template"]["spec"]["containers"][0]["image"] = wrong_image
        if job_labels is not None:
            other["metadata"]["labels"] = job_labels
        if template_labels is not None:
            other["spec"]["template"]["metadata"] = {"labels": template_labels}
        return other

    labelled = _kubectl(
        k3s,
        [*actor, "create", "--dry-run=server", "-f", "-"],
        documents=[other_image_job(job_labels=release, template_labels=None)],
        check=False,
    )
    assert labelled.returncode == 0, labelled.stderr
    for case, other in {
        "no label": other_image_job(job_labels=None, template_labels=None),
        "another value": other_image_job(job_labels={check["label"]: "other"}, template_labels=None),
        "pod template only, beside another Job label": other_image_job(
            job_labels={"app": "backup"}, template_labels=release
        ),
    }.items():
        denied = _kubectl(
            k3s, [*actor, "create", "--dry-run=server", "-f", "-"], documents=[other], check=False
        )
        assert denied.returncode != 0 and "admitted cell StatefulSet" in denied.stderr, (
            f"case={case}\n{denied.stdout}{denied.stderr}"
        )
    # The API server gives a Job with no labels of its own the labels of its pod template before any
    # admission rule runs. Such a Job is labelled for the rule and for the Job policy alike, so no
    # unverified image runs; the rule and the policy cannot disagree because both read the stored labels.
    defaulted = _kubectl(
        k3s,
        [*actor, "create", "--dry-run=server", "-f", "-"],
        documents=[other_image_job(job_labels=None, template_labels=release)],
        check=False,
    )
    assert defaulted.returncode == 0, defaulted.stderr


def _apply_admission_manifest(k3s: str) -> Callable[[str], None]:
    """`apply(name)` applies one file of infra/image-admission, the way the operator does."""
    def apply(name: str) -> None:
        documents = list(yaml.safe_load_all((ROOT / "infra/image-admission" / name).read_text()))
        _kubectl(k3s, ["apply", "-f", "-"], documents=documents)

    return apply


@pytest.mark.timeout(180)
def test_current_qualification_controls_native_cell_and_scratch_starts(k3s: str) -> None:
    managed, scratch = ("qualification-managed", "qualification-scratch")
    for namespace, label in ((managed, "exomem.io/cloud-cell"), (scratch, "exomem.io/scratch-of")):
        _kubectl(k3s, ["create", "namespace", namespace])
        _kubectl(k3s, ["label", "namespace", namespace, f"{label}=fixture"])

    apply = _apply_admission_manifest(k3s)
    apply("qualification-record.yaml")
    _kubectl(k3s, ["wait", "--for=condition=Established", "crd/cellimagequalifications.release.exomem.io"])
    current, old, updated = (f"ghcr.io/fixture/cell@sha256:{mark * 64}" for mark in "abc")
    record = {
        "apiVersion": "release.exomem.io/v1alpha1",
        "kind": "CellImageQualification",
        "metadata": {"name": "current", "namespace": "exomem-release-policy"},
        "spec": {"floor": "0.223.0", "images": {old: "0.222.0"}},
    }
    _wait_for_admission_policy(k3s, "exomem-cell-image-qualification-record", ["create", "-f", "-"],
                               documents=[record])
    record["spec"]["images"] = {current: "0.223.0"}
    _kubectl(k3s, ["create", "-f", "-"], documents=[record])
    publisher = [
        "--as=system:serviceaccount:exomem-release-policy:release-verifier",
        "-n", "exomem-release-policy", "patch", "cellimagequalification/current", "--type=merge",
    ]
    for images, reason in (
        ({old: "0.222.0"}, "stable release at or above the floor"),
        ({current: "0.224.0"}, "can append images"),
        ({current: None, updated: "0.224.0"}, "can append images"),
    ):
        result = _kubectl(k3s, [*publisher, "-p", json.dumps({"spec": {"images": images}})], check=False)
        assert result.returncode and reason in result.stderr, result.stderr
    # A raised floor passes the other two rules only when every recorded image meets it, so an operator first
    # records the current image at 0.224.0. Then only the verifier rule can refuse the verifier's floor patch.
    _kubectl(k3s, ["-n", "exomem-release-policy", "patch", "cellimagequalification/current", "--type=merge",
                   "-p", json.dumps({"spec": {"images": {current: "0.224.0"}}})])
    result = _kubectl(k3s, [*publisher, "-p", json.dumps({"spec": {"floor": "0.224.0"}})], check=False)
    assert result.returncode and "can append images" in result.stderr, result.stderr
    _kubectl(k3s, [*publisher, "-p", json.dumps({"spec": {"images": {updated: "0.224.0"}}})])
    remaining = {f"ghcr.io/fixture/cell@sha256:{index:064x}": "0.224.0" for index in range(1022)}
    _kubectl(k3s, [*publisher, "-p", json.dumps({"spec": {"images": remaining}})])

    stale = {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": "cell", "namespace": managed},
        "spec": {
            "serviceName": "cell", "replicas": 0, "selector": {"matchLabels": {"app": "cell"}},
            "template": {"metadata": {"labels": {"app": "cell"}},
                         "spec": {"containers": [{"name": "cell", "image": old}]}},
        },
    }
    _kubectl(k3s, ["create", "-f", "-"], documents=[stale])
    apply("workload-qualification.yaml")
    apply("workload-qualification-bindings.yaml")
    try:
        def pod(image: str, namespace: str) -> dict:
            return {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "cell", "namespace": namespace},
                    "spec": {"containers": [{"name": "cell", "image": image}]}}

        _wait_for_admission_policy(k3s, "exomem-qualified-cell-image", ["create", "-f", "-"],
                                   documents=[pod(old, managed)])
        scale = _kubectl(
            k3s, ["patch", "statefulset/cell", "-n", managed, "--dry-run=server", "--type=merge", "-p",
                  '{"spec":{"replicas":1}}'], check=False,
        )
        assert scale.returncode and "qualified by the current cell release floor" in scale.stderr
        _kubectl(k3s, ["annotate", "statefulset/cell", "-n", managed, "--dry-run=server", "fixture=retired"])
        running = pod(current, managed)
        running["metadata"]["name"] = "existing-cell"
        running["spec"].update(
            schedulerName="unassigned-fixture", initContainers=[{"name": "init", "image": current}],
        )
        _kubectl(k3s, ["create", "-f", "-"], documents=[running])
        for container in ("cell", "init"):
            result = _kubectl(k3s, ["set", "image", "pod/existing-cell", "-n", managed, f"{container}={old}",
                                   "--dry-run=server"], check=False)
            assert result.returncode and "qualified by the current cell release floor" in result.stderr
        _kubectl(k3s, ["set", "image", "pod/existing-cell", "-n", managed, f"cell={updated}", "--dry-run=server"])
        for namespace in (managed, scratch):
            for image in (current, old):
                request = pod(image, namespace)
                job = {"apiVersion": "batch/v1", "kind": "Job", "metadata": request["metadata"],
                       "spec": {"template": {"spec": {**request["spec"], "restartPolicy": "Never"}}}}
                for resource in (request, job):
                    result = _kubectl(k3s, ["create", "-f", "-", "--dry-run=server"],
                                      documents=[resource], check=False)
                    if image == old:
                        assert result.returncode and "qualified by the current cell release floor" in result.stderr
                    else:
                        assert result.returncode == 0, result.stderr

        _kubectl(k3s, ["patch", "validatingadmissionpolicybinding", "exomem-qualified-cell-image", "--type=merge",
                       "-p", '{"spec":{"paramRef":{"name":"missing"}}}'])
        deadline = time.monotonic() + 15
        while True:
            denied = _kubectl(k3s, ["create", "-f", "-", "--dry-run=server", "--request-timeout=5s"],
                              documents=[pod(current, managed)], check=False)
            if denied.returncode and "exomem-qualified-cell-image" in denied.stderr:
                break
            assert time.monotonic() < deadline, denied.stderr
            time.sleep(0.25)
        _kubectl(k3s, ["scale", "statefulset/cell", "-n", managed, "--replicas=0", "--dry-run=server"])
    finally:
        _kubectl(k3s, ["delete", "validatingadmissionpolicybinding", "exomem-qualified-cell-image",
                       "exomem-qualify-scratch-cell-images", "--ignore-not-found"], check=False)


RELEASE_POLICY = "exomem-release-policy"
RECORD_POLICY = "exomem-cell-image-qualification-record"
IMAGE_POLICY = "exomem-qualified-cell-image"
UNQUALIFIED_REFUSAL = "The workload needs an image qualified by the current cell release floor."
FLOOR_REFUSAL = "Under the backup retention floor, a container that holds the repository credential may run only"
SHARED_PROCESS_REFUSAL = "Under the backup retention floor, a pod that holds the repository credential cannot share"
EPHEMERAL_REFUSAL = "Under the backup retention floor, an ephemeral container cannot target a container that holds"
EXEC_REFUSAL = "Under the backup retention floor, a lifecycle hook or probe on a container that holds the repository credential"
FLOOR_HOLD_STARTED_AT = "2026-01-01T02:00:00+00:00"


def _script_module(name: str) -> Any:
    """An operator script under infra/scripts, loaded as the operator runs it."""
    spec = importlib.util.spec_from_file_location(name, ROOT / f"infra/scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclass resolves annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def _restore_tool() -> Any:
    """The operator restore tools' renderers."""
    return _script_module("cloud_restore_manifests")


def _floor_jobs(cellctl: Any, tool: Any, image: str, stored_key_id: str) -> dict[str, dict[str, Any]]:
    """Every Job that holds the repository credential, as the real renderers write it with closed pod templates:
    cellctl's backup, clone restore and verification Jobs, and the restore tools' restore and original-offer Jobs."""

    def spec(hold: str | None = None) -> Any:
        return cellctl.CellManifestSpec(
            cell_id=CELLCTL_CELL_ID, image=image, replicas=0, read_only=False, enforce_pod_templates=True,
            hold_kind=hold, hold_started_at=FLOOR_HOLD_STARTED_AT if hold else None, b2_key_id=stored_key_id)

    store = {"bucket_name": BACKUP_BUCKET, "endpoint": BACKUP_ENDPOINT}
    settings = tool.PlatformSettings(
        object_storage_bucket=BACKUP_BUCKET, object_storage_endpoint=BACKUP_ENDPOINT,
        cell_data_backup_bucket=BACKUP_BUCKET, cell_data_endpoint=BACKUP_ENDPOINT, job_egress_except=(),
        enforce_pod_templates=True)
    statefulset = {"spec": {"template": {"spec": {"containers": [{"name": "exomem", "image": image}]}}}}
    snapshot = "a" * 64
    jobs = {
        f"backup-{retention}": cellctl.render_backup_job(spec("backup"), **store, retention=retention)
        for retention in ("daily", "hourly", "none")
    }
    jobs["clone-restore"] = cellctl.render_clone_restore_job(spec("restore"), snapshot_claim="cell-clone")
    jobs["restore"] = cellctl.render_restore_job(spec("restore"), **store, snapshot_id=snapshot)
    jobs["verify"] = cellctl.render_restic_verify_job(
        spec(), **store, attempt_id="attempt", part=1, total=10, download_kib_per_second=1024,
        deadline_seconds=300, start_before=4102444800, statefulset_uid="uid")
    jobs["tool-restore"] = tool.in_place_job(
        cell_id=CELLCTL_CELL_ID, namespace=f"exo-cell-{CELLCTL_CELL_ID}", statefulset=statefulset, snapshot=snapshot,
        settings=settings, started_at=FLOOR_HOLD_STARTED_AT, stored_key_id=stored_key_id)
    jobs["tool-offer"] = tool.original_offer_documents(
        cell_id=CELLCTL_CELL_ID, namespace=f"exo-cell-{CELLCTL_CELL_ID}", statefulset=statefulset, settings=settings,
        stored_key_id=stored_key_id,
        request={"snapshot": snapshot, "path": "Vault/photo.bin", "kind": "file", "sha256": "f" * 64})[-1]
    if stored_key_id:
        scratch = tool.scratch_documents(
            cell_id=CELLCTL_CELL_ID, scratch=f"exo-scratch-{CELLCTL_CELL_ID}-0123abcd", snapshot=snapshot,
            image=image, storage_gib=10, settings=settings, started_at=FLOOR_HOLD_STARTED_AT,
            storage_class="exomem-cloud-encrypted",
            credential={"backup-password": "p", "b2-key-id": stored_key_id, "b2-key-secret": "s"})
        jobs["tool-scratch-restore"] = scratch[-1]
    # The restore Job as a restore tool without the setting renders it: the legacy shell fallback.
    legacy = replace(spec("restore"), enforce_pod_templates=False)
    jobs["restore-with-fallback"] = cellctl.render_restore_job(legacy, **store, snapshot_id=snapshot)
    return jobs


def _in_namespace(job: dict[str, Any], namespace: str, image: str) -> dict[str, Any]:
    """A rendered Job moved into the fixture namespace and onto the qualified image; its pod stays as rendered."""
    moved = copy.deepcopy(job)
    moved["metadata"] = {"name": "floor-fixture", "namespace": namespace}
    pod = moved["spec"]["template"]["spec"]
    for container in (*pod["containers"], *pod.get("initContainers", [])):
        container["image"] = image
    return moved


def _secret_env(secret: str, key: str) -> list[dict[str, Any]]:
    return [{"name": "REPOSITORY_CREDENTIAL", "valueFrom": {"secretKeyRef": {"name": secret, "key": key}}}]


@pytest.mark.timeout(300)
def test_the_backup_retention_floor_pins_credential_holders_and_cannot_be_lowered(
    k3s: str, cellctl_manifests: Any
) -> None:
    """One ordered story, because the floor cannot be unset: no floor, the floor set, then the floor held."""
    namespace = "floor-cell"
    apply = _apply_admission_manifest(k3s)
    _kubectl(k3s, ["create", "namespace", namespace])
    _kubectl(k3s, ["label", "namespace", namespace, "exomem.io/cloud-cell=fixture"])
    apply("qualification-record.yaml")
    _kubectl(k3s, ["wait", "--for=condition=Established", "crd/cellimagequalifications.release.exomem.io"])
    fixture_image = f"ghcr.io/fixture/cell@sha256:{'d' * 64}"
    record = {
        "apiVersion": "release.exomem.io/v1alpha1", "kind": "CellImageQualification",
        "metadata": {"name": "current", "namespace": RELEASE_POLICY},
        "spec": {"floor": "0.223.0", "images": {fixture_image: "0.223.0"}},
    }
    below_floor = {**record, "spec": {"floor": "0.223.0", "images": {fixture_image: "0.222.0"}}}
    _wait_for_admission_policy(k3s, RECORD_POLICY, ["create", "-f", "-"], documents=[below_floor])
    # The qualification test above may have made the record already; a second record is refused as a duplicate.
    existing = _kubectl(k3s, ["get", "cellimagequalification/current", "-n", RELEASE_POLICY, "--output=json"],
                        check=False)
    if existing.returncode == 0:
        image = next(iter(json.loads(existing.stdout)["spec"]["images"]))
    else:
        image = fixture_image
        _kubectl(k3s, ["create", "-f", "-"], documents=[record])

    def workload(kind: str, containers: list[dict[str, Any]], init: list[dict[str, Any]] | None = None,
                 volumes: list[dict[str, Any]] | None = None, **pod: Any) -> dict[str, Any]:
        spec: dict[str, Any] = {"containers": containers, **pod}
        if init:
            spec["initContainers"] = init
        if volumes:
            spec["volumes"] = volumes
        metadata = {"name": "floor-fixture", "namespace": namespace}
        if kind == "Pod":
            return {"apiVersion": "v1", "kind": "Pod", "metadata": metadata, "spec": spec}
        return {"apiVersion": "batch/v1", "kind": "Job", "metadata": metadata,
                "spec": {"template": {"spec": {**spec, "restartPolicy": "Never"}}}}

    def holder(command: list[str], *, args: list[str] | None = None, env: list[dict[str, Any]] | None = None,
               **extra: Any) -> dict[str, Any]:
        container = {"name": "main", "image": image, "command": command,
                     "env": env if env is not None else _secret_env("cell-object-store-key", "applicationKey")}
        return {**container, **({"args": args} if args else {}), **extra}

    def create(resource: dict[str, Any]) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s, ["create", "-f", "-", "--dry-run=server"], documents=[resource], check=False)

    def refused(resource: dict[str, Any], message: str = FLOOR_REFUSAL) -> None:
        result = create(resource)
        assert _denied_by(IMAGE_POLICY, message, binding=IMAGE_POLICY)(result), _errors(result)

    def admitted(resource: dict[str, Any]) -> None:
        result = create(resource)
        assert result.returncode == 0, _errors(result)

    def patch(spec: dict[str, Any], *, verifier: bool = False) -> subprocess.CompletedProcess[str]:
        who = ["--as=system:serviceaccount:exomem-release-policy:release-verifier"] if verifier else []
        return _kubectl(k3s, [*who, "-n", RELEASE_POLICY, "patch", "cellimagequalification/current",
                              "--type=merge", "-p", json.dumps({"spec": spec})], check=False)

    def record_refusal(result: subprocess.CompletedProcess[str], message: str) -> None:
        assert _denied_by(RECORD_POLICY, message, binding=RECORD_POLICY)(result), _errors(result)

    # The Jobs the platform really renders, for a cell with a custodian key and for a cell with a stored key.
    real = {stored: {name: _in_namespace(job, namespace, image)
                     for name, job in _floor_jobs(cellctl_manifests, _restore_tool(), image, stored).items()}
            for stored in ("", "stored-id")}
    hourly = real[""]["backup-hourly"]["spec"]["template"]["spec"]["containers"][0]["command"]
    assert hourly[4:7] == ["exomem", "cell-backup", "--retention"], hourly  # the indexes below follow this layout

    apply("workload-qualification.yaml")
    apply("workload-qualification-bindings.yaml")
    try:
        _wait_for_admission_policy(k3s, IMAGE_POLICY, ["create", "-f", "-"], documents=[
            workload("Job", [{"name": "main", "image": f"ghcr.io/fixture/cell@sha256:{'e' * 64}"}])])

        # Without the floor, the commands the floor refuses are admitted.
        admitted(real[""]["backup-daily"])
        admitted(workload("Job", [holder(["sh", "-c", "restic snapshots"])]))
        # The release verifier cannot set the floor: it is a spec field outside images.
        record_refusal(patch({"backupRetentionFloor": "hourly"}, verifier=True),
                       "The release verifier can append images to the existing record.")

        assert patch({"backupRetentionFloor": "hourly"}).returncode == 0
        floor_in_force = _settled(lambda: create(workload("Job", [holder([*hourly[:7], "daily", *hourly[8:]])])),
                                  lambda result: result.returncode != 0)
        assert _denied_by(IMAGE_POLICY, FLOOR_REFUSAL, binding=IMAGE_POLICY)(floor_in_force), _errors(floor_in_force)

        # Refused under the floor: a holder's command other than the four fixed ones, and a second command that runs
        # in or beside a holder. Environment and mount overrides stay with the chart's closed templates.
        for jobs in real.values():
            refused(jobs["backup-daily"])
            # A restore Job that keeps cellctl's shell fallback is the one an operator tool without closed templates
            # would render.
            refused(jobs["restore-with-fallback"])
        daily = [*hourly[:7], "daily", *hourly[8:]]
        refused(workload("Job", [holder(daily)]))
        refused(workload("Job", [holder([*hourly[:6], "--retention=daily", *hourly[8:]])]))
        refused(workload("Job", [holder(hourly[:7], args=["daily", *hourly[8:]])]))
        refused(workload("Job", [holder([*hourly, "--extra"])]))
        refused(workload("Job", [holder(["sh", "-c", "restic forget --keep-last 1 --prune"])]))
        refused(workload("Job", [{"name": "main", "image": image}],
                         init=[holder(["sh", "-c", "restic forget --keep-last 1 --prune"], name="init")]))
        refused(workload("Job", [holder(["sh", "-c", "restic forget --prune"], env=[],
                                        envFrom=[{"secretRef": {"name": "cell-object-store-key"}}])]))
        refused(workload("Job", [holder(["sh", "-c", "restic forget --prune"], env=[],
                                        volumeMounts=[{"name": "key", "mountPath": "/key"}])],
                         volumes=[{"name": "key", "secret": {"secretName": "cell-object-store-key"}}]))
        refused(workload("Job", [holder(["sh", "-c", "restic forget --prune"],
                                        env=_secret_env("cell-credentials", "b2-key-secret"))]))
        refused(workload("Pod", [holder(daily)]))
        # Cell processes do not set PR_SET_DUMPABLE, so a second container in a shared process namespace could read
        # the key from /proc.
        refused(workload("Job", [holder(hourly), {"name": "sidecar", "image": image, "command": ["sleep", "1"]}],
                         shareProcessNamespace=True), SHARED_PROCESS_REFUSAL)

        # An exec hook or exec probe on a holder runs another command in it. An HTTP handler runs none.
        exec_handler = {"exec": {"command": ["restic", "forget", "--prune"]}}
        for field, handler in (("livenessProbe", exec_handler), ("readinessProbe", exec_handler), ("startupProbe", exec_handler),
                               ("lifecycle", {"postStart": exec_handler}), ("lifecycle", {"preStop": exec_handler})):
            refused(workload("Job", [holder(hourly, **{field: handler})]), EXEC_REFUSAL)

        # Admitted under the floor: the Jobs the platform renders, and containers that hold no repository credential.
        for jobs in real.values():
            for name, job in jobs.items():
                if name not in ("backup-daily", "restore-with-fallback"):
                    admitted(job)
        admitted(workload("Pod", [holder(hourly)]))
        admitted(workload("Pod", [holder(hourly, livenessProbe={"httpGet": {"path": "/health", "port": 8080}},
                                         lifecycle={"preStop": {"httpGet": {"path": "/stop", "port": 8080}}})]))
        admitted(workload("Job", [holder(hourly), {"name": "sidecar", "image": image, "command": ["sleep", "1"],
                                                   "livenessProbe": exec_handler}]))
        admitted(workload("Job", [holder(hourly), {"name": "sidecar", "image": image, "command": ["sh", "-c", "sleep 1"]}]))
        admitted(workload("Job", [{"name": "main", "image": image, "command": ["sleep", "1"]}], shareProcessNamespace=True))
        admitted(workload("Job", [holder(["sh", "-c", "run"], env=_secret_env("cell-credentials", "backup-password"))]))

        # An ephemeral container shares the process namespace of the container that it targets. The update needs a
        # stored Pod; the image never starts here because the node cannot pull it.
        sidecar = {"name": "sidecar", "image": image, "command": ["sleep", "1"]}
        _kubectl(k3s, ["create", "-f", "-"], documents=[workload("Pod", [holder(hourly), sidecar])])

        def ephemeral(target: str) -> subprocess.CompletedProcess[str]:
            added = {"spec": {"ephemeralContainers": [{"name": "debugger", "image": image, "command": ["sleep", "1"],
                                                       "targetContainerName": target}]}}
            return _kubectl(k3s, ["-n", namespace, "patch", "pod", "floor-fixture", "--subresource=ephemeralcontainers",
                                  "--type=strategic", "--patch", json.dumps(added), "--dry-run=server"], check=False)

        targets_holder = ephemeral("main")
        assert _denied_by(IMAGE_POLICY, EPHEMERAL_REFUSAL, binding=IMAGE_POLICY)(targets_holder), _errors(targets_holder)
        targets_other = ephemeral("sidecar")
        assert targets_other.returncode == 0, _errors(targets_other)

        # The floor holds: neither the operator's record nor the verifier can clear or change it.
        record_refusal(patch({"backupRetentionFloor": None}), "The backup retention floor cannot be removed once set.")
        record_refusal(patch({"backupRetentionFloor": None}, verifier=True),
                       "The backup retention floor cannot be removed once set.")
        unsupported = patch({"backupRetentionFloor": "daily"})
        assert unsupported.returncode and 'Unsupported value: "daily"' in unsupported.stderr, _errors(unsupported)
    finally:
        _kubectl(k3s, ["-n", namespace, "delete", "pod", "floor-fixture", "--ignore-not-found", "--wait=false"], check=False)
        _kubectl(k3s, ["delete", "validatingadmissionpolicybinding", IMAGE_POLICY, "exomem-qualify-scratch-cell-images",
                       "--ignore-not-found"], check=False)


def _floor_raise_tool() -> Any:
    """The floor-raise command, loaded from the script as the operator runs it."""
    path = ROOT / "infra/scripts/raise_cell_image_floor.py"
    spec = importlib.util.spec_from_file_location("raise_cell_image_floor_k3s", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


@pytest.mark.timeout(300)
def test_the_floor_raise_refuses_a_needed_image_and_confirms_enforcement_after_the_raise(
    k3s: str, cellctl_manifests: Any
) -> None:
    """The command runs against the live API server: the review, the census, the merge patch and the admission poll."""
    tool = _floor_raise_tool()
    completed = sys.modules["platform_upgrade"].Completed
    # They sort before any namespace that another case leaves, and the command probes the first namespace of each binding.
    managed, scratch = "a-raise-cell", "a-raise-scratch"
    old, kept = (f"ghcr.io/fixture/cell@sha256:{mark * 64}" for mark in "78")
    for namespace, label in ((managed, "exomem.io/cloud-cell"), (scratch, "exomem.io/scratch-of")):
        _kubectl(k3s, ["apply", "-f", "-"], documents=[{
            "apiVersion": "v1", "kind": "Namespace",
            "metadata": {"name": namespace, "labels": {
                label: "fixture", "pod-security.kubernetes.io/enforce": "restricted",
                "pod-security.kubernetes.io/enforce-version": cellctl_manifests.POD_SECURITY_VERSION}}}])
    apply = _apply_admission_manifest(k3s)
    apply("qualification-record.yaml")
    _kubectl(k3s, ["wait", "--for=condition=Established", "crd/cellimagequalifications.release.exomem.io"])
    record = {
        "apiVersion": "release.exomem.io/v1alpha1", "kind": "CellImageQualification",
        "metadata": {"name": "current", "namespace": RELEASE_POLICY},
        "spec": {"floor": "0.223.0", "images": {old: "0.223.0", kept: "0.224.0"}},
    }
    _wait_for_admission_policy(k3s, RECORD_POLICY, ["create", "-f", "-"], documents=[
        {**record, "spec": {"floor": "0.223.0", "images": {old: "0.222.0"}}}])
    # Another case may have left the record. A cluster-admin's delete is the break-glass that the runbook names.
    _kubectl(k3s, ["delete", "cellimagequalification/current", "-n", RELEASE_POLICY, "--ignore-not-found"])
    _kubectl(k3s, ["create", "-f", "-"], documents=[record])

    calls: list[list[str]] = []

    def runner(argv: list[str], cwd: Path | None, stdin: str | None) -> Any:
        if argv[0] == "helm":
            # The platform chart is not installed here: this is the minimum its cellctl Deployment carries.
            return completed(0, yaml.safe_dump({
                "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "cellctl", "namespace": "exomem-cloud"},
                "spec": {"template": {"spec": {"containers": [{"name": "cellctl", "env": [
                    {"name": "CELLCTL_MINIMUM_QUALIFIED_RELEASE", "value": "0.223.0"}]}]}}}}))
        calls.append(argv)
        result = subprocess.run(["docker", "exec", "--interactive", k3s, *argv], input=stdin, text=True,
                                capture_output=True, check=False)
        return completed(result.returncode, result.stdout, result.stderr)

    def current_record() -> dict[str, Any]:
        stored = _kubectl(k3s, ["get", "cellimagequalification/current", "-n", RELEASE_POLICY, "--output=json"])
        return json.loads(stored.stdout)["spec"]

    apply("workload-qualification.yaml")
    apply("workload-qualification-bindings.yaml")
    try:
        # The Pod that reads the control database copies the live cellctl Deployment's pod template. The API server
        # must accept the Pod built from a Deployment as the server stores it, under Pod Security restricted. It runs
        # at replicas 0 here, as in the runbook's escalation. The Deployment goes before the raise, which would
        # otherwise wait on a Pod whose image this node cannot pull.
        platform = "exomem-cloud"
        _kubectl(k3s, ["apply", "-f", "-"], documents=[
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": platform, "labels": {
                "pod-security.kubernetes.io/enforce": "restricted",
                "pod-security.kubernetes.io/enforce-version": cellctl_manifests.POD_SECURITY_VERSION}}},
            {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "cellctl", "namespace": platform}},
            {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "cellctl", "namespace": platform},
             "spec": {"replicas": 0, "selector": {"matchLabels": {"app.kubernetes.io/name": "cellctl"}}, "template": {
                 "metadata": {"labels": {"app.kubernetes.io/name": "cellctl"}},
                 "spec": {**cellctl_manifests._pod_security_fields(), "serviceAccountName": "cellctl", "containers": [{
                     "name": "cellctl", "image": kept, "args": ["serve"],
                     "env": [{"name": "CELLCTL_DATABASE_DSN", "valueFrom": {"secretKeyRef": {"name": "cellctl-db", "key": "dsn"}}}],
                     "ports": [{"name": "http", "containerPort": 8080}],
                     "readinessProbe": {"httpGet": {"path": "/ready", "port": "http"}},
                     "securityContext": cellctl_manifests._container_security_context()}]}}}}])
        stored = json.loads(_kubectl(k3s, ["-n", platform, "get", "deployment", "cellctl", "-o", "json"]).stdout)
        reader = _kubectl(k3s, ["create", "--dry-run=server", "-f", "-"], documents=[tool.targets_pod(stored, [kept])], check=False)
        assert reader.returncode == 0, _errors(reader)
        _kubectl(k3s, ["-n", platform, "delete", "deployment/cellctl"])

        _wait_for_admission_policy(k3s, IMAGE_POLICY, ["create", "-f", "-"], documents=[
            _statefulset("probe", managed, f"ghcr.io/fixture/cell@sha256:{'9' * 64}")])
        # The census reads every admitted namespace, and a rerun at the held floor counts any image that no record
        # holds as removed. Earlier cases in this module leave workloads in such namespaces, so start from none.
        for label in ("exomem.io/cloud-cell", "exomem.io/scratch-of"):
            for namespace in _kubectl(k3s, ["get", "namespaces", "-l", label, "-o", "name"]).stdout.split():
                _kubectl(k3s, ["delete", "statefulsets,jobs", "--all", "-n", namespace.split("/")[1], "--wait=false"], check=False)
        # Everything below is created while the old image is still qualified. A stopped cell, a suspended scratch Job
        # and a cell on a kept image whose upgrade hold names the old one as its rollback image each still need it.
        annotated = _statefulset("annotated", managed, kept)
        annotated["metadata"]["annotations"] = {"exomem.io/previous-image": old}
        suspended = {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "scratch-restore", "namespace": scratch},
                     "spec": {"suspend": True, "template": {"spec": {
                         "restartPolicy": "Never", "containers": [{"name": "restore", "image": old}]}}}}
        _kubectl(k3s, ["create", "-f", "-"], documents=[
            _statefulset("stopped", managed, old), annotated, suspended, _statefulset("serving", managed, kept)])

        with pytest.raises(tool.Refused) as refused:
            tool.raise_floor(["0.224.0"], runner)
        listed = "\n".join(refused.value.details)
        for owner in ("a-raise-cell StatefulSet stopped", "a-raise-cell StatefulSet annotated",
                      "a-raise-scratch Job scratch-restore"):
            assert owner in listed, listed
        assert current_record() == record["spec"], "a refusal must leave the record unchanged"

        _kubectl(k3s, ["delete", "statefulset/stopped", "-n", managed])
        _kubectl(k3s, ["delete", "job/scratch-restore", "-n", scratch])
        _kubectl(k3s, ["annotate", "statefulset/annotated", "-n", managed, "exomem.io/previous-image-"])
        calls.clear()
        code, lines = tool.raise_floor(["0.224.0"], runner)
        assert code == 0, lines
        assert lines[0] == ("Raised the cell image floor from 0.223.0 to 0.224.0 and removed 1 images. Admission refuses the "
                            "removed images and admits the kept ones. No workload or recovery names a removed image."), lines
        assert f"probed with dry-run Pods in: {managed}, {scratch}" in lines
        # The report runs only after the probe was refused by the image policy.
        last_probe = max(index for index, call in enumerate(calls) if "create" in call)
        assert last_probe < max(index for index, call in enumerate(calls) if "statefulsets" in call)
        assert current_record() == {"floor": "0.224.0", "images": {kept: "0.224.0"}}

        # The record now refuses the old image and admits the kept one, and the probes stored nothing.
        scale = ["patch", "statefulset/serving", "-n", managed, "--dry-run=server", "--type=merge", "-p",
                 '{"spec":{"replicas":1}}']
        assert _kubectl(k3s, scale, check=False).returncode == 0
        restricted = {**cellctl_manifests._pod_security_fields(),
                      "containers": [{"name": "cell", "image": old,
                                      "securityContext": cellctl_manifests._container_security_context()}]}
        old_pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "cell", "namespace": managed}, "spec": restricted}
        denied = _kubectl(k3s, ["create", "-f", "-", "--dry-run=server"], documents=[old_pod], check=False)
        assert _denied_by(IMAGE_POLICY, UNQUALIFIED_REFUSAL, binding=IMAGE_POLICY)(denied), _errors(denied)
        pods = _kubectl(k3s, ["get", "pods", "--all-namespaces", "--output=name"])
        assert "cell-image-floor-probe" not in pods.stdout
        # Pod Security enforces here: the probe passed it only because it carries cellctl's restricted fields.
        bare = {**old_pod, "spec": {"containers": [{"name": "cell", "image": kept}]}}
        bare_result = _kubectl(k3s, ["create", "-f", "-", "--dry-run=server"], documents=[bare], check=False)
        assert bare_result.returncode and "violates PodSecurity" in bare_result.stderr, _errors(bare_result)
        # A rerun at the held floor proves admission only with a removed image. Nothing names one now, so it claims
        # nothing and asks for --probe; with the old image, the real policy refuses it and the rerun exits 0.
        rerun_code, rerun = tool.raise_floor(["0.224.0"], runner)
        assert rerun_code == 2 and rerun[0].startswith("Record raised, enforcement of the removed set unconfirmed"), rerun
        probe_code, probed = tool.raise_floor(["0.224.0", "--probe", old], runner)
        assert probe_code == 0 and probed[0] == ("The floor is 0.224.0. Admission refuses the removed images and admits the "
                                                 "kept ones. No workload or recovery names a removed image."), probed
    finally:
        _kubectl(k3s, ["delete", "validatingadmissionpolicybinding", IMAGE_POLICY, "exomem-qualify-scratch-cell-images",
                       "--ignore-not-found"], check=False)
        _kubectl(k3s, ["delete", "cellimagequalification/current", "-n", RELEASE_POLICY, "--ignore-not-found"], check=False)
        _kubectl(k3s, ["delete", "namespace", managed, scratch, "exomem-cloud", "--wait=false", "--ignore-not-found"], check=False)


@pytest.mark.timeout(120)
def test_a_cell_workload_with_evermatter_names_needs_a_release_that_reads_them(k3s: str) -> None:
    """The failure: cellctl names a cell's settings EVERMATTER_ for an image whose release reads only EXOMEM_, and the
    cell starts outside Cloud mode. The release that the verifier recorded for the image decides, not cellctl."""
    namespace = "settings-release-cell"
    _kubectl(k3s, ["create", "namespace", namespace])
    _kubectl(k3s, ["label", "namespace", namespace, "exomem.io/cloud-cell=fixture"])
    apply = _apply_admission_manifest(k3s)
    apply("qualification-record.yaml")
    _kubectl(k3s, ["wait", "--for=condition=Established", "crd/cellimagequalifications.release.exomem.io"])
    older, reader = (f"ghcr.io/fixture/cell@sha256:{mark * 64}" for mark in "56")
    record = {
        "apiVersion": "release.exomem.io/v1alpha1", "kind": "CellImageQualification",
        "metadata": {"name": "current", "namespace": RELEASE_POLICY},
        "spec": {"floor": "0.205.0", "images": {older: "0.205.9", reader: "0.206.0"}},
    }
    _wait_for_admission_policy(k3s, RECORD_POLICY, ["create", "-f", "-"], documents=[
        {**record, "spec": {"floor": "0.205.0", "images": {older: "0.204.0"}}}])
    # Another case may have left the record. A cluster-admin's delete is the break-glass that the runbook names.
    _kubectl(k3s, ["delete", "cellimagequalification/current", "-n", RELEASE_POLICY, "--ignore-not-found"])
    _kubectl(k3s, ["create", "-f", "-"], documents=[record])
    apply("workload-qualification.yaml")
    apply("workload-qualification-bindings.yaml")

    def workload(kind: str, image: str, cell_id_name: str, init_image: str | None = None) -> dict[str, Any]:
        spec: dict[str, Any] = {
            "containers": [{"name": "cell", "image": image, "env": [{"name": cell_id_name, "value": "fixture"}]}]}
        if init_image:
            spec["initContainers"] = [{"name": "cell-init", "image": init_image,
                                       "env": [{"name": cell_id_name, "value": "fixture"}]}]
        metadata = {"name": "settings-fixture", "namespace": namespace}
        if kind == "Pod":
            return {"apiVersion": "v1", "kind": "Pod", "metadata": metadata, "spec": spec}
        return {"apiVersion": "batch/v1", "kind": "Job", "metadata": metadata,
                "spec": {"template": {"spec": {**spec, "restartPolicy": "Never"}}}}

    def create(resource: dict[str, Any]) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s, ["create", "-f", "-", "--dry-run=server"], documents=[resource], check=False)

    refusal = "A cell workload that names its settings EVERMATTER_ needs an image qualified at release 0.206.0 or later."
    try:
        unlisted = f"ghcr.io/fixture/cell@sha256:{'7' * 64}"
        _wait_for_admission_policy(k3s, IMAGE_POLICY, ["create", "-f", "-"],
                                   documents=[workload("Pod", unlisted, "EXOMEM_CLOUD_CELL_ID")])
        for kind in ("Pod", "Job"):
            result = create(workload(kind, older, "EVERMATTER_CLOUD_CELL_ID"))
            assert _denied_by(IMAGE_POLICY, refusal, binding=IMAGE_POLICY)(result), _errors(result)
            # An older cell-init beside a reader serving container would start outside Cloud mode the same way.
            result = create(workload(kind, reader, "EVERMATTER_CLOUD_CELL_ID", init_image=older))
            assert _denied_by(IMAGE_POLICY, refusal, binding=IMAGE_POLICY)(result), _errors(result)
            result = create(workload(kind, reader, "EVERMATTER_CLOUD_CELL_ID", init_image=reader))
            assert result.returncode == 0, _errors(result)
            for image, cell_id_name in ((older, "EXOMEM_CLOUD_CELL_ID"), (reader, "EVERMATTER_CLOUD_CELL_ID"),
                                        (reader, "EXOMEM_CLOUD_CELL_ID")):
                result = create(workload(kind, image, cell_id_name))
                assert result.returncode == 0, _errors(result)
    finally:
        _kubectl(k3s, ["delete", "validatingadmissionpolicybinding", IMAGE_POLICY, "exomem-qualify-scratch-cell-images",
                       "--ignore-not-found"], check=False)
        _kubectl(k3s, ["delete", "cellimagequalification/current", "-n", RELEASE_POLICY, "--ignore-not-found"], check=False)
        _kubectl(k3s, ["delete", "namespace", namespace, "--wait=false", "--ignore-not-found"], check=False)


# Task 4.10: the deploy tier on a cluster of its own, with a verifier that reaches real registries.
# These are the cloud and cellctl images of one published release and their release family assertions,
# which the verifier reads from the public registry and checks against Sigstore's public log. Another
# release serves as well: replace both digests together.
RELEASE_CLOUD_IMAGE = "ghcr.io/substrate-systems/evermatter@sha256:bf3563b7cb469287b562f1588c0411f493c839dc42fd7a73d9d8c8f666d3be96"
RELEASE_VERSION = "0.249.0"
# An earlier release with the same signed family and repository isolates the version check.
PREVIOUS_CLOUD_IMAGE = "ghcr.io/substrate-systems/evermatter@sha256:2ae4b87b4e646b097ae96b42a77096294233104256e836add569befe1013a2d0"
# v0.215.0 writes the previous catalogue schema. The target must build a new catalogue on its claim.
PREVIOUS_CATALOGUE_IMAGE = (
    "ghcr.io/substrate-systems/evermatter"
    "@sha256:09baa0aef785213d743f22b7ff995d834648a4d5ff48f9ff2f9020ee0aa93848"
)
RELEASE_CELLCTL_IMAGE = (
    "ghcr.io/substrate-systems/evermatter-cellctl"
    "@sha256:83ae58c7308146db4aef80d7d32c3effb9991895678f8882e72341b7ed23e6f0"
)
RELEASE_BUILDER = "substrate-systems/evermatter"
# The registry that holds an unsigned image, reached over the Docker bridge (distribution 3.0.0).
REGISTRY_IMAGE = "ghcr.io/distribution/distribution@sha256:4ba3adf47f5c866e9a29288c758c5328ef03396cb8f5f6454463655fa8bc83e2"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
requires_admission_runtime = pytest.mark.skipif(
    os.environ.get("RUN_IMAGE_ADMISSION_RUNTIME_TEST") != "1",
    reason="dedicated disposable admission runtime job",
)
KYVERNO_RESOURCE_WEBHOOK = "kyverno-resource-validating-webhook-cfg"
IMAGE_ADMISSION_PROFILE = ROOT / "infra/helm/platform/files/image-admission-v1.json"


@dataclass(frozen=True)
class DeployTier:
    """The chart's deploy tier with Kyverno installed, and the identities that act on it."""

    k3s: str
    namespace: str
    repositories: list[dict[str, str]]
    documents: list[dict[str, Any]]
    selected: list[dict[str, Any]]
    cellctl: list[str]
    cellctl_subject: dict[str, str]
    deployer: list[str]


@pytest.fixture(scope="module")
def release_network() -> None:
    """The evidence reads the public registry and Sigstore's log; only a host with no route to them skips it."""
    # The release verifier also reads GitHub's tag list and the Sigstore trust-root CDN that gh fetches.
    for url in (
        "https://ghcr.io/v2/", "https://rekor.sigstore.dev/api/v1/log", "https://github.com/",
        "https://tuf-repo-cdn.sigstore.dev/",
    ):
        try:
            urllib.request.urlopen(url, timeout=10).close()
        except urllib.error.HTTPError:
            continue  # An answer, even a refusal, proves the route.
        except OSError as error:
            pytest.skip(f"no network route to {url}: {error}")


def _registry_request(
    url: str, method: str, *, data: bytes | None = None, content_type: str | None = None
) -> Any:
    request = urllib.request.Request(url, data=data, method=method)
    if content_type:
        request.add_header("Content-Type", content_type)
    return urllib.request.urlopen(request, timeout=10)


def _push_unsigned_image(base: str, repository: str) -> str:
    """Push an image with no layers and no signature to a plain-HTTP registry; return its digest."""
    config = json.dumps(
        {"architecture": "amd64", "os": "linux", "rootfs": {"type": "layers", "diff_ids": []}}
    ).encode()
    config_digest = f"sha256:{hashlib.sha256(config).hexdigest()}"
    with _registry_request(f"{base}/v2/{repository}/blobs/uploads/", "POST") as started:
        upload = urllib.parse.urljoin(base, started.headers["Location"])
    separator = "&" if "?" in upload else "?"
    _registry_request(
        f"{upload}{separator}digest={config_digest}",
        "PUT",
        data=config,
        # Without a type, urllib sends a form encoding, which the registry reads as a form, not as the blob.
        content_type="application/octet-stream",
    ).close()
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": OCI_MANIFEST,
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "digest": config_digest,
                "size": len(config),
            },
            "layers": [],
        }
    ).encode()
    _registry_request(
        f"{base}/v2/{repository}/manifests/proof", "PUT", data=manifest, content_type=OCI_MANIFEST
    ).close()
    return f"sha256:{hashlib.sha256(manifest).hexdigest()}"


@pytest.fixture(scope="module")
def unsigned_image(release_network: None) -> Iterator[str]:
    """A digest with no attestation, in a local registry that the cluster reaches over the Docker bridge."""
    name = f"exomem-admission-registry-{uuid.uuid4().hex[:12]}"
    label, disposable = _docker_labels(name)
    try:
        _run(
            [
                "docker",
                "run",
                "--detach",
                "--label",
                label,
                "--label",
                disposable,
                "--memory",
                "256m",
                # The image declares a volume at this path; tmpfs keeps its data off a volume nobody removes.
                "--tmpfs",
                "/var/lib/registry",
                "--name",
                name,
                "--publish",
                "127.0.0.1::5000",
                REGISTRY_IMAGE,
            ]
        )
        host_port = (
            _run(["docker", "port", name, "5000/tcp"]).stdout.splitlines()[0].rsplit(":", 1)[1]
        )
        # The K3s container sits on the same default bridge, so its pods reach this address.
        address = _run(
            [
                "docker",
                "inspect",
                "--format",
                '{{(index .NetworkSettings.Networks "bridge").IPAddress}}',
                name,
            ]
        ).stdout.strip()
        deadline = time.monotonic() + 30
        while True:
            try:
                _registry_request(f"http://127.0.0.1:{host_port}/v2/", "GET").close()
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        digest = _push_unsigned_image(f"http://127.0.0.1:{host_port}", "proof/unsigned")
        yield f"{address}:5000/proof/unsigned@{digest}"
    finally:
        _run(["docker", "rm", "--force", "--volumes", name], check=False)


@pytest.fixture(scope="module")
def deploy_tier(unsigned_image: str, tier_k3s: str) -> DeployTier:
    """Install the deploy tier as the chart renders it, with each registry the evidence reads configured."""
    # Each pair is a repository that the cell policy admits and the repository of the workflow that built it.
    repositories = [
        {"repository": "127.0.0.1:1/runtime", "builder": "example/runtime"},
        {"repository": RELEASE_CLOUD_IMAGE.split("@")[0], "builder": RELEASE_BUILDER},
        {"repository": RELEASE_CELLCTL_IMAGE.split("@")[0], "builder": RELEASE_BUILDER},
        {"repository": unsigned_image.split("@")[0], "builder": RELEASE_BUILDER},
    ]
    return install_deploy_tier(tier_k3s, str(HELM), repositories)


def render_deploy_tier(
    helm: str,
    repositories: list[dict[str, str]],
    namespace: str,
    *,
    minimum_release: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Render the chart and pick the documents the deploy tier installs: all documents, then the selection.
    A `minimum_release` renders the qualified mode, which drops the cell policies of the legacy mode."""
    profile = json.loads(IMAGE_ADMISSION_PROFILE.read_text())
    rendered = _run(
        [
            helm,
            "template",
            "exomem-platform",
            "infra/helm/platform",
            "-f",
            "infra/helm/platform/values.validation.yaml",
            "--include-crds",
            "--set",
            "operatorDeploy.enabled=true",
            "--set",
            f"operatorDeploy.sourceRepository={RELEASE_BUILDER}",
            "--set",
            "operatorDeploy.registryReadSecretName=registry-read",
            "--set-json",
            f"cellctl.cellImageRepositories={json.dumps(repositories)}",
            *(["--set", f"operatorDeploy.minimumRelease={minimum_release}"] if minimum_release else []),
        ]
    )
    all_docs = [doc for doc in yaml.safe_load_all(rendered.stdout) if isinstance(doc, dict)]
    own_names = {hook["name"] for hook in profile["webhooks"]}
    selected = [
        doc
        for doc in all_docs
        if (
            doc.get("metadata", {}).get("namespace") == namespace
            or doc.get("kind") == "Namespace"
            and doc["metadata"]["name"] == namespace
            or doc.get("metadata", {}).get("name") == "exomem-image-admission"
            or doc.get("metadata", {}).get("name") == "exomem-image-deploy-cellctl"
            or doc.get("metadata", {}).get("name") in own_names
            or doc.get("kind") == "ImageValidatingPolicy"
            or doc.get("kind") in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")
            and doc["metadata"]["name"] in ("exomem-cell-job-image", "exomem-image-only-deploy")
            or doc.get("kind") == "ClusterIssuer"
            and doc["metadata"]["name"] == "kyverno-selfsigned-issuer"
        )
    ]
    return all_docs, selected


def install_deploy_tier(k3s: str, helm: str, repositories: list[dict[str, str]]) -> DeployTier:
    """Install real image admission on a disposable K3s from either integration suite."""
    namespace = "exomem-admission"
    all_docs, selected = render_deploy_tier(helm, repositories, namespace)
    # These groups are the selected vendor's versioned CRD API, not tenant vocabulary.
    crds = [
        doc
        for doc in all_docs
        if doc.get("kind") == "CustomResourceDefinition"
        and doc["spec"]["group"]
        in ("kyverno.io", "policies.kyverno.io", "reports.kyverno.io", "wgpolicyk8s.io")
    ]
    _kubectl(k3s, ["apply", "--server-side", "-f", "-"], documents=crds)
    cert_chart = next((ROOT / "infra/helm/platform/charts").glob("cert-manager-*.tgz"))
    certificates = _run(
        [
            helm,
            "template",
            "proof-certs",
            str(cert_chart),
            "--namespace",
            "proof-certs",
            "--include-crds",
            "--set",
            "crds.enabled=true",
            "--set",
            "startupapicheck.enabled=false",
            "--set",
            "global.leaderElection.namespace=proof-certs",
        ]
    )
    cert_docs = [doc for doc in yaml.safe_load_all(certificates.stdout) if isinstance(doc, dict)]
    _kubectl(k3s, ["create", "namespace", "proof-certs"])
    _kubectl(k3s, ["apply", "--server-side", "-f", "-"], documents=cert_docs)
    deadline = time.monotonic() + 180
    for deployment in (doc for doc in cert_docs if doc["kind"] == "Deployment"):
        _kubectl(
            k3s,
            [
                "rollout",
                "status",
                f"deployment/{deployment['metadata']['name']}",
                "-n",
                "proof-certs",
                f"--timeout={max(1, int(deadline - time.monotonic()))}s",
            ],
        )
    namespaces = [doc for doc in selected if doc["kind"] == "Namespace"]
    # A Role's namespace that the chart's other templates create gets a bare Namespace here. A bare copy of a
    # namespace that the selection already declares would strip its pod-security labels, so skip those.
    declared = {doc["metadata"]["name"] for doc in namespaces}
    for role in (doc for doc in selected if doc["kind"] == "Role"):
        if role["metadata"]["namespace"] not in declared:
            declared.add(role["metadata"]["namespace"])
            namespaces.append(
                {
                    "apiVersion": "v1",
                    "kind": "Namespace",
                    "metadata": {"name": role["metadata"]["namespace"]},
                }
            )
    _kubectl(k3s, ["apply", "-f", "-"], documents=namespaces)
    # Kyverno's pods start under the pod-security level that the chart sets on their namespace.
    chart_namespace = next(doc for doc in namespaces if doc["metadata"]["name"] == namespace)
    live_namespace = json.loads(
        _kubectl(k3s, ["get", "namespace", namespace, "--output=json"]).stdout
    )
    chart_labels = chart_namespace["metadata"]["labels"]
    live_labels = live_namespace["metadata"]["labels"]
    assert chart_labels["pod-security.kubernetes.io/enforce"] == "restricted"
    assert chart_labels.items() <= live_labels.items(), (chart_labels, live_labels)
    _kubectl(
        k3s,
        ["apply", "-f", "-"],
        documents=[
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {"name": "registry-read", "namespace": namespace},
                "type": "kubernetes.io/dockerconfigjson",
                "stringData": {".dockerconfigjson": '{"auths":{}}'},
            }
        ],
    )
    _kubectl(
        k3s,
        ["apply", "--server-side", "-f", "-"],
        documents=[doc for doc in selected if doc["kind"] != "Namespace"],
    )
    rollout = _kubectl(
        k3s,
        [
            "rollout",
            "status",
            "deployment/kyverno-admission-controller",
            "-n",
            namespace,
            "--timeout=180s",
        ],
        check=False,
    )
    if rollout.returncode != 0:
        for arguments in (
            ["get", "pods", "-n", namespace, "-o", "wide"],
            ["describe", "pods", "-n", namespace],
            ["get", "events", "-n", namespace, "--sort-by=.metadata.creationTimestamp"],
            [
                "logs",
                "deployment/kyverno-admission-controller",
                "-n",
                namespace,
                "--all-containers=true",
                "--tail=100",
                "--prefix=true",
            ],
            [
                "logs",
                "deployment/kyverno-admission-controller",
                "-n",
                namespace,
                "--all-containers=true",
                "--previous=true",
                "--tail=100",
                "--prefix=true",
            ],
        ):
            diagnostic = _kubectl(k3s, [*arguments, "--request-timeout=10s"], check=False)
            print("kubectl " + " ".join(arguments) + "\n" + diagnostic.stdout + diagnostic.stderr)
    assert rollout.returncode == 0, rollout.stdout + rollout.stderr
    controller = next(
        doc
        for doc in all_docs
        if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "cellctl"
    )
    producer_account = controller["spec"]["template"]["spec"]["serviceAccountName"]
    return DeployTier(
        k3s=k3s,
        namespace=namespace,
        repositories=repositories,
        documents=all_docs,
        selected=selected,
        cellctl=[
            f"--as=system:serviceaccount:{controller['metadata']['namespace']}:{producer_account}",
            "--as-group=system:authenticated",
        ],
        cellctl_subject={
            "kind": "ServiceAccount",
            "name": producer_account,
            "namespace": controller["metadata"]["namespace"],
        },
        deployer=[
            "--as=deploy-proof",
            "--as-group=exomem:deploy",
            "--as-group=system:authenticated",
        ],
    )


def _seed_cell(
    tier: DeployTier, cell_id: str, image: str, *, statefulset: dict[str, Any] | None = None
) -> str:
    """As an administrator would: a cell namespace, cellctl's rights in it and a StatefulSet on `image`.
    A caller that needs the StatefulSet cellctl renders passes it, since server-side apply over another
    shape would meet its immutable selector."""
    cell_namespace = f"exo-cell-{cell_id}"
    _kubectl(
        tier.k3s,
        ["apply", "-f", "-"],
        documents=[
            {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": {"name": cell_namespace, "labels": {"exomem.io/cloud-cell": cell_id}},
            },
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "Role",
                "metadata": {"name": "cellctl-proof", "namespace": cell_namespace},
                "rules": [
                    {
                        "apiGroups": ["apps"],
                        "resources": ["statefulsets"],
                        "verbs": ["get", "patch", "create"],
                    },
                    {"apiGroups": ["batch"], "resources": ["jobs"], "verbs": ["create"]},
                ],
            },
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "RoleBinding",
                "metadata": {"name": "cellctl-proof", "namespace": cell_namespace},
                "roleRef": {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "Role",
                    "name": "cellctl-proof",
                },
                "subjects": [tier.cellctl_subject],
            },
            statefulset or _statefulset("cell", cell_namespace, image),
        ],
    )
    return cell_namespace


def _statefulset(name: str, namespace: str, image: str) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": name, "namespace": namespace},
        "spec": {
            "serviceName": name,
            "replicas": 0,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {"labels": {"app": name}},
                "spec": {"containers": [{"name": "exomem", "image": image}]},
            },
        },
    }


# How long Kyverno may take to register its webhooks after its rollout reports ready.
ADMISSION_SETTLE_SECONDS = 120
PLACEHOLDER_DIGEST = "sha256:" + "a" * 64


def _settled(
    attempt: Callable[[], subprocess.CompletedProcess[str]],
    done: Callable[[subprocess.CompletedProcess[str]], bool],
) -> subprocess.CompletedProcess[str]:
    """Repeat `attempt` until `done` accepts its answer; return the last answer when time runs out."""
    deadline = time.monotonic() + ADMISSION_SETTLE_SECONDS
    result = attempt()
    while not done(result) and time.monotonic() < deadline:
        time.sleep(3)
        result = attempt()
    return result


def _errors(result: subprocess.CompletedProcess[str]) -> str:
    """What kubectl refused with, without the pod-security warnings that precede it."""
    lines = [line for line in result.stderr.splitlines() if not line.startswith("Warning:")]
    return f"exit {result.returncode}: " + " ".join(lines)


def _admitted(result: subprocess.CompletedProcess[str]) -> bool:
    return result.returncode == 0


def _admission_of_a_live_policy(
    live: Callable[[], subprocess.CompletedProcess[str]],
    refusal: Callable[[subprocess.CompletedProcess[str]], bool],
    admission: Callable[[], subprocess.CompletedProcess[str]],
) -> subprocess.CompletedProcess[str]:
    """A cluster whose webhook is not registered yet, or whose policy is gone, admits every image too.
    So an admission counts only after the same policy has refused a known image: wait for that refusal,
    then return the admission of the image under test."""
    refused = _settled(live, refusal)
    assert refusal(refused), _errors(refused)
    return _settled(admission, _admitted)


def _denied_by(
    policy: str, message: str, *, binding: str | None = None,
) -> Callable[[subprocess.CompletedProcess[str]], bool]:
    """Match the policy and the failing rule in the admission response."""
    if binding is None:
        denial = f"Policy {policy} failed: {message}"
    else:
        denial = f"ValidatingAdmissionPolicy '{policy}' with binding '{binding}' denied request: {message}"

    def denied(result: subprocess.CompletedProcess[str]) -> bool:
        return result.returncode != 0 and denial in result.stderr

    return denied


def _validation_messages(tier: DeployTier, policy: str) -> tuple[str, ...]:
    """The messages rendered in release policy order."""
    document = next(
        doc
        for doc in tier.documents
        if doc["kind"] == "ImageValidatingPolicy" and doc["metadata"]["name"] == policy
    )
    return tuple(item["message"] for item in document["spec"]["validations"])


def _native_message(tier: DeployTier, policy: str) -> str:
    document = next(
        doc
        for doc in tier.documents
        if doc["kind"] == "ValidatingAdmissionPolicy" and doc["metadata"]["name"] == policy
    )
    (validation,) = document["spec"]["validations"]
    return validation["message"]


def _cellctl_creates(
    tier: DeployTier, document: dict[str, Any]
) -> subprocess.CompletedProcess[str]:
    """Server-side admission of a create by cellctl's identity; the dry run changes nothing."""
    return _kubectl(
        tier.k3s,
        [*tier.cellctl, "create", "--dry-run=server", "-f", "-"],
        documents=[document],
        check=False,
    )


def _deployer_patches(
    tier: DeployTier, operations: list[dict[str, Any]]
) -> subprocess.CompletedProcess[str]:
    """Server-side admission of a JSON patch to the platform workload by the deploy identity."""
    return _kubectl(
        tier.k3s,
        [
            *tier.deployer,
            "patch",
            "deployment/cellctl",
            "-n",
            tier.cellctl_subject["namespace"],
            "--dry-run=server",
            "--type=json",
            "-p",
            json.dumps(operations),
        ],
        check=False,
    )


def _set_image(image: str) -> list[dict[str, Any]]:
    return [{"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": image}]


def _cellctl_applies(
    tier: DeployTier, document: dict[str, Any], *, dry_run: bool = False
) -> subprocess.CompletedProcess[str]:
    """One of cellctl's own writes: server-side apply as field manager `cellctl`, forcing conflicts."""
    return _kubectl(
        tier.k3s,
        [
            *tier.cellctl,
            "apply",
            "--server-side",
            "--force-conflicts",
            "--field-manager=cellctl",
            *(["--dry-run=server"] if dry_run else []),
            "-f",
            "-",
        ],
        documents=[document],
        check=False,
    )


def _wait_for_job_completion(tier: DeployTier, job: dict[str, Any]) -> None:
    name = job["metadata"]["name"]
    namespace = job["metadata"]["namespace"]
    complete = _kubectl(
        tier.k3s,
        ["wait", "--for=condition=complete", f"job/{name}", "-n", namespace, "--timeout=600s"],
        check=False,
    )
    if complete.returncode != 0:
        for arguments in (["describe", "job", name], ["get", "events", "--sort-by=.metadata.creationTimestamp"]):
            diagnostic = _kubectl(tier.k3s, [*arguments, "-n", namespace], check=False)
            print("kubectl " + " ".join(arguments) + "\n" + diagnostic.stdout + diagnostic.stderr)
    assert complete.returncode == 0, _errors(complete)


def stop_image_admission(
    tier: DeployTier, probe: Callable[[], subprocess.CompletedProcess[str]], resource: str
) -> None:
    """Scale Kyverno to zero. Its webhooks stay registered, with no endpoint behind them. `resource` names
    the fail-closed webhook rule that must exist first, and `probe` is one write to that resource, which must
    then fail because its webhook is unavailable."""
    def resource_webhook_registered(webhooks: subprocess.CompletedProcess[str]) -> bool:
        if webhooks.returncode != 0:
            return False
        return any(
            hook.get("failurePolicy") == "Fail"
            and any(resource in rule["resources"] and "CREATE" in rule["operations"] for rule in hook.get("rules", []))
            for hook in json.loads(webhooks.stdout)["webhooks"]
        )

    registered = _settled(
        lambda: _kubectl(
            tier.k3s, ["get", f"validatingwebhookconfiguration/{KYVERNO_RESOURCE_WEBHOOK}", "-o", "json"],
            check=False,
        ),
        resource_webhook_registered,
    )
    assert resource_webhook_registered(registered), f"Kyverno did not register the fail-closed {resource} webhook"
    _kubectl(
        tier.k3s,
        ["scale", "deployment/kyverno-admission-controller", "-n", tier.namespace, "--replicas=0"],
    )
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        replicas = _kubectl(
            tier.k3s,
            [
                "get",
                "deployment/kyverno-admission-controller",
                "-n",
                tier.namespace,
                "--output=jsonpath={.status.replicas}",
            ],
        ).stdout.strip()
        if replicas in ("", "0"):
            break
        time.sleep(1)
    assert replicas in ("", "0"), f"the admission controller still reports {replicas} replicas"

    def webhook_unavailable(result: subprocess.CompletedProcess[str]) -> bool:
        return (
            result.returncode != 0
            and "Error from server (InternalError)" in result.stderr
            and "failed calling webhook" in result.stderr
        )

    denied = _settled(probe, webhook_unavailable)
    assert webhook_unavailable(denied), _errors(denied)


def _assert_admission_during_verifier_outage(tier: DeployTier, cell: CellctlCell) -> None:
    """Kyverno is at zero: the unchanged-image apply and backup are admitted."""
    # The cell's every-pass apply names the image it already runs, so no verification is asked of Kyverno.
    unchanged = _cellctl_applies(tier, cell.statefulset(cell.seeded_image))
    assert unchanged.returncode == 0, _errors(unchanged)
    # A backup Job carries no label, so the native rule alone admits it on the cell's own image.
    backup = _cellctl_applies(tier, cell.backup_job(cell.seeded_image), dry_run=True)
    assert backup.returncode == 0, _errors(backup)


@pytest.fixture(scope="module")
def evidence_cell(deploy_tier: DeployTier) -> str:
    """A cell namespace whose StatefulSet runs an image that no evidence case uses."""
    return _seed_cell(deploy_tier, "cccccccccccccccc", f"127.0.0.1:1/runtime@{PLACEHOLDER_DIGEST}")


@pytest.fixture(scope="module")
def platform_workload(deploy_tier: DeployTier) -> None:
    """The named platform workload, on an image that no evidence case uses so each patch changes it."""
    repository = RELEASE_CELLCTL_IMAGE.split("@")[0]
    _kubectl(
        deploy_tier.k3s,
        ["apply", "-f", "-"],
        documents=[
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {
                    "name": "cellctl",
                    "namespace": deploy_tier.cellctl_subject["namespace"],
                },
                "spec": {
                    "replicas": 0,
                    "selector": {"matchLabels": {"app": "cellctl"}},
                    "template": {
                        "metadata": {"labels": {"app": "cellctl"}},
                        "spec": {
                            "containers": [
                                {"name": "cellctl", "image": f"{repository}@{PLACEHOLDER_DIGEST}"}
                            ]
                        },
                    },
                },
            }
        ],
    )


# Task 4.9: cellctl's own Jobs reach the tier through its renderers, so the evidence imports them as
# tests/test_catalogue_prewarm.py does, and acts as the identity that the chart binds to cellctl's own role.
CELLCTL_CELL_ID = "dddddddddddddddd"
BACKUP_BUCKET = "proof-backups"
BACKUP_ENDPOINT = "https://object-storage.example"


@pytest.fixture(scope="module")
def cellctl_manifests() -> Iterator[Any]:
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(ROOT / "infra/cellctl/src"))
        patch.syspath_prepend(str(ROOT / "infra/key-custodian/src"))
        from cellctl import manifests

        yield manifests


@pytest.fixture(scope="module")
def cellctl_role(deploy_tier: DeployTier) -> None:
    """The chart's ClusterRole and binding of cellctl, so that the identity holds the rights it holds in production."""
    documents = [
        doc
        for doc in deploy_tier.documents
        if doc["kind"] in ("ClusterRole", "ClusterRoleBinding") and doc["metadata"]["name"] == "cellctl"
    ]
    assert sorted(doc["kind"] for doc in documents) == ["ClusterRole", "ClusterRoleBinding"]
    _kubectl(deploy_tier.k3s, ["apply", "-f", "-"], documents=documents)


@dataclass(frozen=True)
class CellctlCell:
    """A cell that an administrator seeded on another digest, and what cellctl renders for it."""

    manifests: Any
    namespace: str
    node: str
    seeded_image: str

    def spec(self, image: str, *, replicas: int = 0) -> Any:
        return self.manifests.CellManifestSpec(
            cell_id=CELLCTL_CELL_ID,
            image=image,
            replicas=replicas,
            read_only=False,
            catalogue_build_resources=self.manifests.ResourceSettings(),
        )

    def statefulset(self, image: str, *, replicas: int = 0) -> dict[str, Any]:
        return self.manifests.render_statefulset(self.spec(image, replicas=replicas))

    def prepare_job(self, image: str) -> dict[str, Any]:
        return self.manifests.render_prepare_job(self.spec(image), node=self.node, image=image)

    def catalogue_job(self, image: str) -> dict[str, Any]:
        return self.manifests.render_catalogue_build_job(
            self.spec(image), deadline_seconds=3600, node=self.node
        )

    def backup_job(self, image: str) -> dict[str, Any]:
        # cellctl renders a backup Job only inside a hold, which names the Job.
        held = replace(
            self.spec(image), hold_kind="backup", hold_started_at="2026-01-01T00:00:00+00:00"
        )
        return self.manifests.render_backup_job(
            held, bucket_name=BACKUP_BUCKET, endpoint=BACKUP_ENDPOINT
        )

    def clone_restore_job(self, image: str) -> dict[str, Any]:
        # A rollback restores from the attempt's clone, inside a restore hold.
        held = replace(
            self.spec(image), hold_kind="restore", hold_started_at="2026-01-01T00:00:00+00:00"
        )
        return self.manifests.render_clone_restore_job(held, snapshot_claim="cell-clone")


@pytest.fixture(scope="module")
def cellctl_cell(
    deploy_tier: DeployTier, cellctl_manifests: Any, cellctl_role: None
) -> CellctlCell:
    """The cell StatefulSet runs another digest of the release repository, as before an upgrade."""
    node = _kubectl(
        deploy_tier.k3s, ["get", "nodes", "--output=jsonpath={.items[0].metadata.name}"]
    ).stdout
    seeded = f"{RELEASE_CLOUD_IMAGE.split('@')[0]}@{PLACEHOLDER_DIGEST}"
    cell = CellctlCell(
        manifests=cellctl_manifests,
        namespace=f"exo-cell-{CELLCTL_CELL_ID}",
        node=node,
        seeded_image=seeded,
    )
    statefulset = cell.statefulset(seeded)
    assert statefulset["metadata"]["namespace"] == cell.namespace
    _seed_cell(deploy_tier, CELLCTL_CELL_ID, seeded, statefulset=statefulset)
    return cell


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_admits_a_published_digest_with_its_attestation(
    deploy_tier: DeployTier, evidence_cell: str, platform_workload: None, unsigned_image: str
) -> None:
    """Case 1: the release workflow's own image and attestation pass for a cell and for the platform workload."""
    cell_policy = "exomem-release-image-cloud-cell"
    _, attested, *_ = _validation_messages(deploy_tier, cell_policy)
    created = _admission_of_a_live_policy(
        lambda: _cellctl_creates(
            deploy_tier, _statefulset("unsigned", evidence_cell, unsigned_image)
        ),
        _denied_by(cell_policy, attested),
        lambda: _cellctl_creates(
            deploy_tier, _statefulset("cloud", evidence_cell, RELEASE_CLOUD_IMAGE)
        ),
    )
    assert created.returncode == 0, _errors(created)
    # The platform policy refuses an image of the other family's repository; it checks the repository first.
    platform_policy = "exomem-release-image-cellctl"
    repository, _, _ = _validation_messages(deploy_tier, platform_policy)
    patched = _admission_of_a_live_policy(
        lambda: _deployer_patches(deploy_tier, _set_image(RELEASE_CLOUD_IMAGE)),
        _denied_by(platform_policy, repository),
        lambda: _deployer_patches(deploy_tier, _set_image(RELEASE_CELLCTL_IMAGE)),
    )
    assert patched.returncode == 0, _errors(patched)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_denies_an_unsigned_digest_in_a_reachable_registry(
    deploy_tier: DeployTier, evidence_cell: str, unsigned_image: str
) -> None:
    """Case 2: the cell policy lists the registry, so the denial is the missing attestation, not the address."""
    policy = "exomem-release-image-cloud-cell"
    _, attested, *_ = _validation_messages(deploy_tier, policy)
    denied = _settled(
        lambda: _cellctl_creates(
            deploy_tier, _statefulset("unsigned", evidence_cell, unsigned_image)
        ),
        _denied_by(policy, attested),
    )
    assert _denied_by(policy, attested)(denied), _errors(denied)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_denies_a_digest_of_another_image_family(
    deploy_tier: DeployTier, evidence_cell: str
) -> None:
    """Case 3: the cellctl image carries a valid attestation of its own family, which a cell must not run."""
    policy = "exomem-release-image-cloud-cell"
    _, _, family, *_ = _validation_messages(deploy_tier, policy)
    denied = _settled(
        lambda: _cellctl_creates(
            deploy_tier, _statefulset("cellctl", evidence_cell, RELEASE_CELLCTL_IMAGE)
        ),
        _denied_by(policy, family),
    )
    assert _denied_by(policy, family)(denied), _errors(denied)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_denies_a_volume_patch_by_the_deploy_identity(
    deploy_tier: DeployTier, platform_workload: None
) -> None:
    """Case 4: the deploy identity changes container images and nothing else."""
    message = _native_message(deploy_tier, "exomem-image-only-deploy")
    volume = {
        "op": "add",
        "path": "/spec/template/spec/volumes",
        "value": [{"name": "x", "emptyDir": {}}],
    }
    denied = _settled(
        lambda: _deployer_patches(deploy_tier, [volume]),
        lambda result: result.returncode != 0 and message in result.stderr,
    )
    assert denied.returncode != 0 and message in denied.stderr, _errors(denied)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_deploy_identity_cannot_reach_secrets_exec_rbac_or_policies(
    deploy_tier: DeployTier,
) -> None:
    """Case 5: the deploy group reads nothing and grants nothing; its one right is the platform workload's image."""
    namespace = deploy_tier.cellctl_subject["namespace"]
    for verb, resource in (
        ("get", "secrets"),
        ("list", "secrets"),
        ("create", "pods/exec"),
        ("create", "roles"),
        ("create", "rolebindings"),
        ("create", "clusterroles"),
        ("create", "clusterrolebindings"),
        ("create", "validatingadmissionpolicies"),
        ("update", "validatingadmissionpolicies"),
        ("create", "validatingadmissionpolicybindings"),
        ("update", "imagevalidatingpolicies.policies.kyverno.io"),
        ("create", "validatingwebhookconfigurations"),
    ):
        answer = _kubectl(
            deploy_tier.k3s,
            ["auth", "can-i", verb, resource, "-n", namespace, *deploy_tier.deployer],
            check=False,
        )
        assert answer.stdout.strip() == "no", (verb, resource, answer.stdout, answer.stderr)
    allowed = _kubectl(
        deploy_tier.k3s,
        ["auth", "can-i", "patch", "deployments/cellctl", "-n", namespace, *deploy_tier.deployer],
        check=False,
    )
    assert allowed.stdout.strip() == "yes", (allowed.stdout, allowed.stderr)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_checks_the_signed_cell_release_floor(
    deploy_tier: DeployTier, cellctl_cell: CellctlCell
) -> None:
    manifests = ROOT / "infra/image-admission"
    tier = deploy_tier.k3s
    for workload in (cellctl_cell.statefulset, cellctl_cell.prepare_job):
        for image in (PREVIOUS_CLOUD_IMAGE, RELEASE_CLOUD_IMAGE):
            valid = _cellctl_applies(deploy_tier, workload(image), dry_run=True)
            assert valid.returncode == 0, _errors(valid)
    _kubectl(tier, ["apply", "-f", "-"], documents=list(yaml.safe_load_all(
        (manifests / "qualification-record.yaml").read_text(),
    )))
    _kubectl(tier, ["wait", "--for=condition=Established", "crd/cellimagequalifications.release.exomem.io"])
    _kubectl(tier, ["create", "-f", "-"], documents=[{
        "apiVersion": "release.exomem.io/v1alpha1",
        "kind": "CellImageQualification",
        "metadata": {"name": "current", "namespace": "exomem-release-policy"},
        "spec": {"floor": RELEASE_VERSION, "images": {RELEASE_CLOUD_IMAGE: RELEASE_VERSION}},
    }])
    for name in ("workload-qualification.yaml", "workload-qualification-bindings.yaml"):
        _kubectl(tier, ["apply", "-f", "-"], documents=list(yaml.safe_load_all((manifests / name).read_text())))
    try:
        for workload in (cellctl_cell.statefulset, cellctl_cell.prepare_job):
            admitted = _admission_of_a_live_policy(
                lambda render=workload: _cellctl_applies(deploy_tier, render(PREVIOUS_CLOUD_IMAGE), dry_run=True),
                _denied_by(IMAGE_POLICY, UNQUALIFIED_REFUSAL, binding=IMAGE_POLICY),
                lambda render=workload: _cellctl_applies(deploy_tier, render(RELEASE_CLOUD_IMAGE), dry_run=True),
            )
            assert admitted.returncode == 0, _errors(admitted)
    finally:
        _kubectl(tier, ["delete", "validatingadmissionpolicybinding", "exomem-qualified-cell-image",
                        "exomem-qualify-scratch-cell-images", "--ignore-not-found"], check=False)


RELEASE_VERIFIER_ACCOUNT = f"system:serviceaccount:{RELEASE_POLICY}:release-verifier"
# A version above every real release, so the seed never matches a candidate that the verifier considers.
SEED_VERSION = "0.999.0"
SEED_IMAGE = f"{RELEASE_CLOUD_IMAGE.split('@')[0]}@sha256:{'a' * 64}"
UNLISTED_REFUSAL = "The release verifier can append an image only from a repository listed in the CellImageRepositorySet current."
# The old repository redirects on GitHub to the release repository's tags, but no release was signed by it.
WRONG_BUILDER = "Artexis10/exomem"
# The script runs inside the verifier image, with the arguments that the chart renders for the CronJob.
VERSION_BINDING_SCRIPT = """
import os, sys
from releaseverifier.cli import build_parser
from releaseverifier.discovery import discover_releases
from releaseverifier.fetch import new_client
from releaseverifier.registry import Registry
from releaseverifier.verify import Refused, Settings, Verified, verify_digest

args = build_parser().parse_args(sys.argv[1:])
pair = args.pairs[0]
settings = Settings(args.workflow, args.family, tuple(args.predicate_types), args.gh)
version = os.environ["CLAIMED_VERSION"]
with new_client() as client:
    commit = discover_releases(client, pair.builder)[version]
    registry = Registry(client)
    own = verify_digest(registry, pair, os.environ["OWN_DIGEST"], version, commit, settings)
    other = verify_digest(registry, pair, os.environ["OTHER_DIGEST"], version, commit, settings)
print("own:", type(own).__name__, "other:", type(other).__name__)
sys.exit(0 if isinstance(own, Verified) and isinstance(other, Refused) else 1)
"""


def _docker_image_label(name: str) -> str:
    """The ownership label of an image this module builds (a container label is not inherited from it)."""
    helper = shutil_which("agent-docker-clean")
    if helper:
        return _run([helper, "--print-image-label"]).stdout.strip()
    return f"exomem.test-run={os.environ.get('GITHUB_RUN_ID', name)}"


@pytest.fixture(scope="module")
def release_verifier_image(tier_k3s: str, release_network: None) -> Iterator[str]:
    """The verifier image built from this checkout and imported into K3s: `<repository>@sha256:<digest>`."""
    suffix = uuid.uuid4().hex[:12]
    tag = f"localhost/exomem-release-verifier:proof-{suffix}"
    try:
        _run(
            [
                "docker", "build", "--label", _docker_image_label(suffix), "--build-context", "repository=.",
                "--target", "release-verifier", "--tag", tag, "infra/release-verifier",
            ]
        )
        # K3s has no registry for this image: import it, then name it by its digest as the chart's schema requires.
        _run(
            [
                "bash", "-c",
                'set -o pipefail; docker save "$1" | docker exec --interactive "$2" ctr --namespace k8s.io images import -',
                "_", tag, tier_k3s,
            ]
        )
        listing = _run(["docker", "exec", tier_k3s, "ctr", "--namespace", "k8s.io", "images", "ls"]).stdout
        source_ref, digest = next(
            (fields[0], fields[2])
            for fields in (line.split() for line in listing.splitlines()[1:])
            if len(fields) >= 3 and fields[0].endswith(tag)
        )
        reference = f"{tag.rsplit(':', 1)[0]}@{digest}"
        _run(["docker", "exec", tier_k3s, "ctr", "--namespace", "k8s.io", "images", "tag", "--force", source_ref, reference])
        yield reference
    finally:
        _run(["docker", "image", "rm", "--force", tag], check=False)


@dataclass(frozen=True)
class ReleaseVerifierProof:
    tier: DeployTier
    image: str
    api_server_cidr: str

    def kubectl(self, arguments: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        return _kubectl(self.tier.k3s, [*arguments, "-n", RELEASE_POLICY], **options)

    def cron_job(self, pairs: list[dict[str, str]]) -> dict[str, Any]:
        """Apply the chart's verifier for `pairs` and return its CronJob, as the platform install renders it."""
        rendered = _run(
            [
                str(HELM), "template", "exomem-platform", "infra/helm/platform",
                "-f", "infra/helm/platform/values.validation.yaml",
                "--set", "releaseVerifier.enabled=true",
                "--set", f"releaseVerifier.image={self.image}",
                "--set-json", f"cellctl.cellImageRepositories={json.dumps(pairs)}",
                # The pod reaches the API server at the node's own address, which this cluster fixes.
                "--set-json", f"edge.apiServerCidrs={json.dumps([self.api_server_cidr])}",
            ]
        )
        documents = [
            doc for doc in yaml.safe_load_all(rendered.stdout)
            if isinstance(doc, dict) and doc.get("metadata", {}).get("namespace") == RELEASE_POLICY
            and doc["kind"] in ("CronJob", "NetworkPolicy")
        ]
        cron_job = next(doc for doc in documents if doc["kind"] == "CronJob")
        # The proof starts each Job itself, so the schedule must not start another beside it.
        cron_job["spec"]["suspend"] = True
        _kubectl(self.tier.k3s, ["apply", "-f", "-"], documents=documents)
        return cron_job

    def start(self, cron_job: dict[str, Any], name: str, *, command: list[str] | None = None,
              env: dict[str, str] | None = None) -> None:
        """Run one Job from the CronJob's own template, optionally with another command in the same image."""
        spec = copy.deepcopy(cron_job["spec"]["jobTemplate"]["spec"])
        container = spec["template"]["spec"]["containers"][0]
        if command:
            container["command"] = command
        if env:
            container["env"] = [{"name": key, "value": value} for key, value in env.items()]
        self.kubectl(["create", "-f", "-"], documents=[{
            "apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name, "namespace": RELEASE_POLICY},
            "spec": spec,
        }])

    def outcome(self, name: str, *, seconds: int) -> str:
        """`complete` or `failed` when the Job ends, `running` when `seconds` pass first."""
        deadline = time.monotonic() + seconds
        while True:
            job = json.loads(self.kubectl(["get", f"job/{name}", "--output=json"]).stdout)
            ended = [c["type"].lower() for c in job["status"].get("conditions", []) if c["status"] == "True"
                     and c["type"] in ("Complete", "Failed")]
            if ended or time.monotonic() > deadline:
                return ended[0] if ended else "running"
            time.sleep(3)

    def log(self, name: str) -> str:
        done = self.kubectl(["logs", f"job/{name}", "--tail=-1"], check=False)
        print(f"release verifier job {name}\n{done.stdout}{done.stderr}")
        return done.stdout + done.stderr

    def record(self) -> dict[str, Any]:
        return json.loads(self.kubectl(["get", "cellimagequalification/current", "--output=json"]).stdout)["spec"]

    def reset_record(self) -> None:
        """The record as an operator seeds it: the floor and one entry, which the verifier must leave alone."""
        self.kubectl(["delete", "cellimagequalification/current", "--ignore-not-found"])
        _kubectl(self.tier.k3s, ["create", "-f", "-"], documents=[{
            "apiVersion": "release.exomem.io/v1alpha1", "kind": "CellImageQualification",
            "metadata": {"name": "current", "namespace": RELEASE_POLICY},
            "spec": {"floor": RELEASE_VERSION, "images": {SEED_IMAGE: SEED_VERSION}},
        }])


@pytest.fixture
def release_verifier(
    deploy_tier: DeployTier, cellctl_role: None, release_verifier_image: str
) -> Iterator[ReleaseVerifierProof]:
    """The admission manifests of the verifier, applied in the runbook's order: parameter object, policy, binding."""
    k3s = deploy_tier.k3s
    apply = _apply_admission_manifest(k3s)
    apply("qualification-record.yaml")
    _kubectl(k3s, ["wait", "--for=condition=Established", "crd/cellimagequalifications.release.exomem.io"])
    apply("release-verifier-repositories.yaml")
    _kubectl(k3s, ["wait", "--for=condition=Established", "crd/cellimagerepositorysets.release.exomem.io"])
    parameter = {
        "apiVersion": "release.exomem.io/v1alpha1", "kind": "CellImageRepositorySet",
        "metadata": {"name": "current", "namespace": RELEASE_POLICY},
        "spec": {"repositories": [RELEASE_CLOUD_IMAGE.split("@")[0]]},
    }
    _kubectl(k3s, ["apply", "-f", "-"], documents=[parameter])
    apply("release-verifier-policy.yaml")
    apply("release-verifier-policy-binding.yaml")
    address = _kubectl(
        k3s,
        ["get", "endpointslice", "-l", "kubernetes.io/service-name=kubernetes", "--output=jsonpath={.items[0].endpoints[0].addresses[0]}"],
    ).stdout.strip()
    proof = ReleaseVerifierProof(deploy_tier, release_verifier_image, f"{address}/32")
    proof.reset_record()
    try:
        yield proof
    finally:
        # Foreground deletion waits for the Job's pod, which would otherwise patch the next case's record.
        proof.kubectl(["delete", "cronjob,job,networkpolicy", "--all", "--cascade=foreground", "--timeout=120s", "--ignore-not-found"], check=False)
        proof.kubectl(["delete", "cellimagequalification/current", "cellimagerepositoryset/current", "--ignore-not-found"], check=False)
        _kubectl(k3s, ["delete", "validatingadmissionpolicybinding/exomem-release-verifier-repositories",
                       "validatingadmissionpolicy/exomem-release-verifier-repositories", "--ignore-not-found"], check=False)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_release_verifier_refuses_a_proof_signed_for_another_builder(
    release_verifier: ReleaseVerifierProof,
) -> None:
    """Task 4.2a: a configured pair that names another builder qualifies nothing, though the image is real and signed."""
    cron_job = release_verifier.cron_job([{"repository": RELEASE_CLOUD_IMAGE.split("@")[0], "builder": WRONG_BUILDER}])
    release_verifier.start(cron_job, "wrong-builder")

    ended = release_verifier.outcome("wrong-builder", seconds=330)
    log = release_verifier.log("wrong-builder")

    # A refusal fails the Job when the run ends; the record never changes whether or not it ends in time.
    assert ended != "complete"
    assert f"refused {RELEASE_CLOUD_IMAGE} as {RELEASE_VERSION}" in log
    assert release_verifier.record() == {"floor": RELEASE_VERSION, "images": {SEED_IMAGE: SEED_VERSION}}


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_release_verifier_appends_a_verified_release_and_nothing_else(
    release_verifier: ReleaseVerifierProof,
) -> None:
    """Task 4.2a: the CronJob's own Job verifies the published release with real gh and appends its digest, and
    writes no entry that is not a release of the listed repository at or above the floor."""
    repository = RELEASE_CLOUD_IMAGE.split("@")[0]
    cron_job = release_verifier.cron_job([{"repository": repository, "builder": RELEASE_BUILDER}])
    job_name = "published-release"
    release_verifier.start(cron_job, job_name)

    # The Job ends inside its own deadline, so the record is final when it does. Newer releases join the
    # candidates over time, so the test judges the shape of every new entry, not a fixed list.
    release_verifier.outcome(job_name, seconds=330)
    release_verifier.log(job_name)
    record = release_verifier.record()

    assert record["images"].get(RELEASE_CLOUD_IMAGE) == RELEASE_VERSION
    assert record["images"][SEED_IMAGE] == SEED_VERSION and record["floor"] == RELEASE_VERSION
    added = {key: version for key, version in record["images"].items() if key != SEED_IMAGE}
    floor = tuple(int(part) for part in RELEASE_VERSION.split("."))
    assert all(key.startswith(f"{repository}@") for key in added), added
    assert all(tuple(int(part) for part in version.split(".")) >= floor for version in added.values()), added
    # A release below the floor is signed too, and the verifier must not look at it.
    assert PREVIOUS_CLOUD_IMAGE not in added
    assert len(set(added.values())) == len(added), "two entries for one release"


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_release_verifier_refuses_another_releases_digest_claimed_as_this_one(
    release_verifier: ReleaseVerifierProof,
) -> None:
    """Task 4.2a: the proof binds a digest to its release tag, which Kyverno's family check never did.

    One Job in the verifier image checks two digests against the fixture's release tag. The tag's own digest must
    verify, and the digest from an earlier release signed by the same workflow must be refused."""
    cron_job = release_verifier.cron_job([{"repository": RELEASE_CLOUD_IMAGE.split("@")[0], "builder": RELEASE_BUILDER}])
    release_verifier.start(
        cron_job, "version-binding", command=["python3", "-c", VERSION_BINDING_SCRIPT],
        env={
            "CLAIMED_VERSION": RELEASE_VERSION,
            "OWN_DIGEST": RELEASE_CLOUD_IMAGE.split("@")[1],
            "OTHER_DIGEST": PREVIOUS_CLOUD_IMAGE.split("@")[1],
        },
    )

    ended = release_verifier.outcome("version-binding", seconds=240)
    log = release_verifier.log("version-binding")

    assert "own: Verified other: Refused" in log and ended == "complete"


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_release_verifier_may_append_only_from_a_listed_repository(
    release_verifier: ReleaseVerifierProof,
) -> None:
    """Task 4.2a: a compromised verifier cannot qualify an image from a repository that no one listed."""
    verifier = ["--as", RELEASE_VERIFIER_ACCOUNT, "patch", "cellimagequalification/current", "--type=merge", "-p"]
    unlisted = {"spec": {"images": {f"ghcr.io/example/unlisted@sha256:{'b' * 64}": "0.999.1"}}}
    listed = {"spec": {"images": {f"{RELEASE_CLOUD_IMAGE.split('@')[0]}@sha256:{'c' * 64}": "0.999.2"}}}

    def append(patch: dict[str, Any], *, dry_run: bool = True) -> subprocess.CompletedProcess[str]:
        # A dry run takes the whole admission path and persists nothing, so a policy that is not yet enforced cannot leave an entry behind.
        return release_verifier.kubectl(
            [*verifier, json.dumps(patch), *(["--dry-run=server"] if dry_run else [])], check=False
        )

    # The policy takes a few seconds to enforce, so wait for its refusal before the admission counts.
    refused = _settled(lambda: append(unlisted), lambda result: result.returncode != 0)
    assert UNLISTED_REFUSAL in refused.stderr, _errors(refused)
    admitted = append(listed, dry_run=False)
    assert admitted.returncode == 0, _errors(admitted)
    assert release_verifier.record()["images"].keys() >= set(listed["spec"]["images"])

    # With no parameter object the policy refuses every append, so deleting it never widens the verifier's rights.
    release_verifier.kubectl(["delete", "cellimagerepositoryset/current"])
    again = {"spec": {"images": {f"{RELEASE_CLOUD_IMAGE.split('@')[0]}@sha256:{'d' * 64}": "0.999.3"}}}
    missing = _settled(lambda: append(again), lambda result: result.returncode != 0)
    assert missing.returncode != 0 and "exomem-release-verifier-repositories" in missing.stderr, _errors(missing)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_release_verifier_is_out_of_cellctls_reach(
    release_verifier: ReleaseVerifierProof,
) -> None:
    """Task 4.2a: cellctl's own rights give it no Pod, token or CronJob in the verifier's namespace, and no write to
    the record or to the list of repositories. Its Job and NetworkPolicy writes are confined by admission instead
    (a chart test covers that scope)."""
    cellctl = release_verifier.tier.cellctl

    def can_i(*arguments: str) -> str:
        done = _kubectl(release_verifier.tier.k3s, [*cellctl, "auth", "can-i", *arguments, "-n", RELEASE_POLICY], check=False)
        return done.stdout.strip()

    # The identity is real: it holds the read right that qualification-record.yaml grants it.
    assert can_i("get", "cellimagequalifications.release.exomem.io/current") == "yes"
    for arguments in (
        ("create", "serviceaccounts", "--subresource=token"),
        ("create", "pods"),
        ("create", "cronjobs.batch"),
        ("update", "cronjobs.batch"),
        ("patch", "cellimagequalifications.release.exomem.io/current"),
        ("create", "cellimagequalifications.release.exomem.io"),
        ("create", "cellimagerepositorysets.release.exomem.io"),
        ("update", "cellimagerepositorysets.release.exomem.io/current"),
        ("patch", "cellimagerepositorysets.release.exomem.io/current"),
    ):
        assert can_i(*arguments) == "no", f"cellctl can {' '.join(arguments)} in {RELEASE_POLICY}"


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_admits_a_labelled_job_on_an_attested_cell_image(
    deploy_tier: DeployTier, cellctl_cell: CellctlCell, unsigned_image: str
) -> None:
    """Task 4.9: the label that cellctl's own Jobs carry sends their image to the Job policy."""
    policy = "exomem-release-image-cloud-cell-job"
    _, attested, family, *_ = _validation_messages(deploy_tier, policy)
    admitted = _admission_of_a_live_policy(
        lambda: _cellctl_applies(deploy_tier, cellctl_cell.prepare_job(unsigned_image), dry_run=True),
        _denied_by(policy, attested),
        lambda: _cellctl_applies(
            deploy_tier, cellctl_cell.prepare_job(RELEASE_CLOUD_IMAGE), dry_run=True
        ),
    )
    assert admitted.returncode == 0, _errors(admitted)
    # The catalogue build Job is admitted on the same digest. A real run needs a running cell-0 pod and a vault.
    catalogue = _cellctl_applies(
        deploy_tier, cellctl_cell.catalogue_job(RELEASE_CLOUD_IMAGE), dry_run=True
    )
    assert catalogue.returncode == 0, _errors(catalogue)
    # The policy also refuses an image of another family, for each of the two Jobs.
    for job in (
        cellctl_cell.prepare_job(RELEASE_CELLCTL_IMAGE),
        cellctl_cell.catalogue_job(RELEASE_CELLCTL_IMAGE),
    ):
        other_family = _settled(
            lambda job=job: _cellctl_applies(deploy_tier, job, dry_run=True),
            _denied_by(policy, family),
        )
        assert _denied_by(policy, family)(other_family), _errors(other_family)
    # The same Job without the label is refused by the native rule: the label is what sends it to the policy.
    unlabelled = cellctl_cell.prepare_job(RELEASE_CLOUD_IMAGE)
    del unlabelled["metadata"]["labels"][cellctl_cell.manifests.JOB_IMAGE_CHECK_LABEL]
    refused = _cellctl_applies(deploy_tier, unlabelled, dry_run=True)
    native = _native_message(deploy_tier, "exomem-cell-job-image")
    assert refused.returncode != 0 and native in refused.stderr, _errors(refused)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_runs_cellctls_prepare_job_to_completion(
    deploy_tier: DeployTier, cellctl_cell: CellctlCell, unsigned_image: str
) -> None:
    """Task 4.9: cellctl's prepare Job, created as cellctl, pulls the attested release image and completes."""
    policy = "exomem-release-image-cloud-cell-job"
    _, attested, *_ = _validation_messages(deploy_tier, policy)
    job = cellctl_cell.prepare_job(RELEASE_CLOUD_IMAGE)
    started = time.monotonic()
    created = _admission_of_a_live_policy(
        lambda: _cellctl_applies(deploy_tier, cellctl_cell.prepare_job(unsigned_image), dry_run=True),
        _denied_by(policy, attested),
        lambda: _cellctl_applies(deploy_tier, job),
    )
    assert created.returncode == 0, _errors(created)
    _wait_for_job_completion(deploy_tier, job)
    elapsed = time.monotonic() - started
    print(f"[task 4.9] prepare Job created as cellctl to Complete: {elapsed:.0f} s, image pull included")


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_builds_the_target_catalogue_while_the_cell_serves(
    deploy_tier: DeployTier, cellctl_manifests: Any, cellctl_role: None, unsigned_image: str
) -> None:
    """The attested Job must stage a new catalogue on an older cell's volume without stopping the cell."""
    tier, manifests = deploy_tier, cellctl_manifests
    spec = manifests.CellManifestSpec(
        cell_id="catalogueproofaa", image=PREVIOUS_CATALOGUE_IMAGE, replicas=1, read_only=False,
        storage_class="local-path", storage_gib=1, bearer_current=uuid.uuid4().hex,
        volume_passphrase="unused-by-local-path", catalogue_build_resources=manifests.ResourceSettings(),
    )
    namespace = spec.namespace
    _kubectl(tier.k3s, ["apply", "-f", "-"], documents=[manifests.render_namespace(spec)])
    try:
        _kubectl(tier.k3s, ["apply", "-f", "-"], documents=[
            manifests.render_secret(spec), manifests.render_pvc(spec), manifests.render_service(spec),
            manifests.render_statefulset(spec),
        ])
        _kubectl(tier.k3s, ["rollout", "status", "statefulset/cell", "-n", namespace, "--timeout=420s"])

        def serving_cell() -> tuple[str, str, str]:
            pod = json.loads(_kubectl(tier.k3s, ["get", "pod/cell-0", "-n", namespace, "-o", "json"]).stdout)
            (ready,) = [condition for condition in pod["status"]["conditions"] if condition["type"] == "Ready"]
            assert ready["status"] == "True", ready
            (runtime,) = pod["spec"]["containers"]
            return pod["metadata"]["uid"], runtime["image"], ready["lastTransitionTime"]

        before = serving_cell()
        assert before[1] == PREVIOUS_CATALOGUE_IMAGE
        node = _kubectl(tier.k3s, ["get", "pod/cell-0", "-n", namespace, "-o", "jsonpath={.spec.nodeName}"]).stdout
        assert node
        job = manifests.render_catalogue_build_job(replace(spec, image=RELEASE_CLOUD_IMAGE), deadline_seconds=600, node=node)
        unsigned = manifests.render_catalogue_build_job(replace(spec, image=unsigned_image), deadline_seconds=600, node=node)
        policy = "exomem-release-image-cloud-cell-job"
        _, attested, *_ = _validation_messages(tier, policy)
        created = _admission_of_a_live_policy(
            lambda: _cellctl_applies(tier, unsigned, dry_run=True),
            _denied_by(policy, attested),
            lambda: _cellctl_applies(tier, job),
        )
        assert created.returncode == 0, _errors(created)
        _wait_for_job_completion(tier, job)
        logs = _kubectl(tier.k3s, ["logs", f"job/{job['metadata']['name']}", "-n", namespace]).stdout
        assert "Catalogue build: staged." in logs, logs
        assert serving_cell() == before
    finally:
        _kubectl(tier.k3s, ["delete", "namespace", namespace, "--wait=false"], check=False)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_admits_cellctls_upgrade_of_a_seeded_cell(
    deploy_tier: DeployTier, cellctl_cell: CellctlCell, unsigned_image: str
) -> None:
    """Task 4.9: the patch that moves the seeded cell to the release is the upgrade's own admission."""
    policy = "exomem-release-image-cloud-cell"
    _, attested, *_ = _validation_messages(deploy_tier, policy)
    upgraded = _admission_of_a_live_policy(
        lambda: _cellctl_applies(
            deploy_tier, cellctl_cell.statefulset(unsigned_image), dry_run=True
        ),
        _denied_by(policy, attested),
        lambda: _cellctl_applies(
            deploy_tier, cellctl_cell.statefulset(RELEASE_CLOUD_IMAGE), dry_run=True
        ),
    )
    assert upgraded.returncode == 0, _errors(upgraded)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_has_no_tenant_keys_and_rotates_its_webhook_ca(
    deploy_tier: DeployTier, cellctl_cell: CellctlCell
) -> None:
    """The selected vendor profile starts with scoped credentials and updates its own trust after CA rotation."""
    k3s, namespace, selected = deploy_tier.k3s, deploy_tier.namespace, deploy_tier.selected
    profile = json.loads((ROOT / "infra/helm/platform/files/image-admission-v1.json").read_text())
    deployments = [doc for doc in selected if doc["kind"] == "Deployment"]
    assert len(deployments) == 1
    for container in deployments[0]["spec"]["template"]["spec"]["containers"]:
        assert (
            container["resources"]["requests"]["memory"]
            and container["resources"]["limits"]["memory"]
        )
        assert container["resources"]["requests"]["cpu"] and container["resources"]["limits"]["cpu"]
    actor = f"system:serviceaccount:{namespace}:exomem-image-admission"
    for verb, resource, target_namespace in (
        ("get", "secrets", "exo-cell-aaaaaaaaaaaaaaaa"),
        ("list", "secrets", "exo-cell-aaaaaaaaaaaaaaaa"),
        ("create", "secrets", namespace),
        ("update", "serviceaccounts", namespace),
        ("create", "validatingadmissionpolicies", None),
        ("update", "imagevalidatingpolicies.policies.kyverno.io", None),
        ("create", "validatingwebhookconfigurations", None),
    ):
        arguments = ["auth", "can-i", verb, resource, f"--as={actor}"]
        if target_namespace:
            arguments.extend(["-n", target_namespace])
        result = _kubectl(k3s, arguments, check=False)
        assert result.stdout.strip() == "no", (verb, resource, result.stdout, result.stderr)
    for hook in profile["webhooks"]:
        resource = (
            "validatingwebhookconfigurations"
            if hook["kind"] == "ValidatingWebhookConfiguration"
            else "mutatingwebhookconfigurations"
        )
        allowed = _kubectl(
            k3s,
            ["auth", "can-i", "update", f"{resource}/{hook['name']}", f"--as={actor}"],
        )
        assert allowed.stdout.strip() == "yes"
    hook = KYVERNO_RESOURCE_WEBHOOK

    # Wait for actual policy registration, then rotate only this test installation's CA and leaf.
    def bundle():
        item = json.loads(
            _kubectl(k3s, ["get", "validatingwebhookconfiguration", hook, "-o", "json"]).stdout
        )
        return next(
            (
                entry.get("clientConfig", {}).get("caBundle")
                for entry in item.get("webhooks", [])
                if entry.get("clientConfig", {}).get("caBundle")
            ),
            None,
        )

    deadline = time.monotonic() + 120
    previous = None
    while time.monotonic() < deadline and not previous:
        previous = bundle()
        if not previous:
            time.sleep(1)
    assert previous, "the runtime did not register its validating webhook"

    producer = deploy_tier.cellctl
    image = "127.0.0.1:1/runtime@sha256:" + "a" * 64
    # Admin seeds the previously admitted image; this does not prove a live signed family.
    cell_namespace = _seed_cell(deploy_tier, "eeeeeeeeeeeeeeee", image)
    changed_patch = [
        *producer,
        "patch",
        "statefulset/cell",
        "-n",
        cell_namespace,
        "--dry-run=server",
        "--type=json",
        "-p",
        json.dumps(
            [
                {
                    "op": "replace",
                    "path": "/spec/template/spec/containers/0/image",
                    "value": "127.0.0.1:1/runtime@sha256:" + "b" * 64,
                }
            ]
        ),
    ]
    changed_image = _kubectl(k3s, changed_patch, check=False)
    assert (
        changed_image.returncode != 0 and "exomem-release-image-cloud-cell" in changed_image.stderr
    ), changed_image.stderr
    unchanged_patch = [
        *producer,
        "patch",
        "statefulset/cell",
        "-n",
        cell_namespace,
        "--dry-run=server",
        "--type=merge",
        "-p",
        json.dumps(
            {
                "spec": {
                    "template": {
                        "metadata": {
                            "annotations": {
                                "kubectl.kubernetes.io/restartedAt": "2026-10-26T12:00:00Z"
                            }
                        }
                    }
                }
            }
        ),
    ]
    _kubectl(k3s, unchanged_patch)
    _kubectl(
        k3s,
        [*producer, "create", "--dry-run=server", "-f", "-"],
        documents=[
            {
                "apiVersion": "batch/v1",
                "kind": "Job",
                "metadata": {"name": "backup", "namespace": cell_namespace},
                "spec": {
                    "template": {
                        "spec": {
                            "restartPolicy": "Never",
                            "containers": [{"name": "backup", "image": image}],
                        }
                    }
                },
            }
        ],
    )
    # Task 4.9: a labelled Job reaches the Job policy, and an unlabelled one never does. The proof image has
    # no attestation and its registry is unreachable, so the policy's own check fails on the image's address.
    # Kyverno names the policy in an evaluation error too, so "verified" means the denial names that address
    # and carries no evaluation error. A labelled Job with a real attested digest is admitted in
    # test_image_admission_runtime_admits_a_labelled_job_on_an_attested_cell_image, which runs first.
    check = profile["jobImageCheck"]
    unattested = "127.0.0.1:1/runtime@sha256:" + "b" * 64
    volume = {"name": "data", "persistentVolumeClaim": {"claimName": "data"}}

    def job_for(
        container_image: str,
        *,
        job_labels: dict[str, str] | None = None,
        template_labels: dict[str, str] | None = None,
        volumes: bool = False,
    ) -> dict:
        pod: dict[str, Any] = {
            "restartPolicy": "Never",
            "containers": [{"name": "pull", "image": container_image}],
        }
        if volumes:
            pod["volumes"] = [volume]
            pod["containers"][0]["volumeMounts"] = [{"name": "data", "mountPath": "/data"}]
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": "pull", "namespace": cell_namespace, **({"labels": job_labels} if job_labels else {})},
            "spec": {"template": {"metadata": {"labels": template_labels or {}}, "spec": pod}},
        }

    def create_job(job: dict) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s, [*producer, "create", "--dry-run=server", "-f", "-"], documents=[job], check=False)

    def verification_refused(result: subprocess.CompletedProcess[str], policy: str) -> bool:
        return (
            result.returncode != 0
            and policy in result.stderr
            and "127.0.0.1:1" in result.stderr
            and "failed to evaluate policy: no such key" not in result.stderr
            and "admitted cell StatefulSet" not in result.stderr
        )

    release = {check["label"]: check["value"]}
    # Kyverno registers the Job policy's webhook asynchronously, so wait for its first verification denial.
    deadline = time.monotonic() + 180
    routed = create_job(job_for(unattested, job_labels=release))
    while time.monotonic() < deadline and not verification_refused(routed, "exomem-release-image-cloud-cell-job"):
        time.sleep(2)
        routed = create_job(job_for(unattested, job_labels=release))
    for case, labelled in {
        "no volume": job_for(unattested, job_labels=release),
        "a volume": job_for(unattested, job_labels=release, volumes=True),
        # The API server copies the pod template's labels to a Job that has none, so this Job is labelled.
        "pod template only on a Job with no labels": job_for(unattested, template_labels=release),
    }.items():
        denied = create_job(labelled)
        assert verification_refused(denied, "exomem-release-image-cloud-cell-job"), (
            f"case={case}\n{denied.stdout}{denied.stderr}"
        )
    for case, native in {
        "no label": job_for(unattested),
        "another value": job_for(unattested, job_labels={check["label"]: "other"}),
        "pod template only, beside another Job label": job_for(
            unattested, job_labels={"app": "pull"}, template_labels=release
        ),
        "no label and a volume": job_for(unattested, volumes=True),
    }.items():
        denied = create_job(native)
        assert (
            denied.returncode != 0
            and "admitted cell StatefulSet" in denied.stderr
            and "exomem-release-image-cloud-cell-job" not in denied.stderr
        ), f"case={case}\n{denied.stdout}{denied.stderr}"

    # The cell policy's CREATE of a StatefulSet shares the condition that once failed on a create's empty old object.
    sts_create = _kubectl(
        k3s,
        [*producer, "create", "--dry-run=server", "-f", "-"],
        documents=[
            {
                "apiVersion": "apps/v1",
                "kind": "StatefulSet",
                "metadata": {"name": "cell-new", "namespace": cell_namespace},
                "spec": {
                    "serviceName": "cell-new",
                    "replicas": 0,
                    "selector": {"matchLabels": {"app": "cell-new"}},
                    "template": {
                        "metadata": {"labels": {"app": "cell-new"}},
                        "spec": {"containers": [{"name": "exomem", "image": unattested}]},
                    },
                },
            }
        ],
        check=False,
    )
    assert verification_refused(sts_create, "exomem-release-image-cloud-cell"), sts_create.stdout + sts_create.stderr

    secrets = [f"kyverno-svc.{namespace}.svc.{suffix}" for suffix in profile["tlsSecretSuffixes"]]
    _kubectl(k3s, ["delete", "secret", *secrets, "-n", namespace])
    deadline = time.monotonic() + 180
    changed = False
    while time.monotonic() < deadline:
        current = bundle()
        if current and current != previous:
            changed = True
            break
        time.sleep(1)
    assert changed, "the runtime did not update its webhook CA with UPDATE-only credentials"
    # The API server must also trust the replacement leaf, not only store a new CA string.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        trusted = _kubectl(k3s, unchanged_patch, check=False)
        if trusted.returncode == 0:
            break
        time.sleep(1)
    assert trusted.returncode == 0, trusted.stderr
    changed_image = _kubectl(k3s, changed_patch, check=False)
    assert (
        changed_image.returncode != 0 and "exomem-release-image-cloud-cell" in changed_image.stderr
    ), changed_image.stderr
    # Task 4.9: with Kyverno gone, the writes of cellctl that name no new image still need no verifier, and a
    # labelled Job, whose image only Kyverno can check, is refused rather than admitted unchecked. This leaves the
    # admission controller at zero replicas, and the image admission evidence tests above read that controller from
    # the same module-scoped cluster, so only the verification-down test below follows it: it starts Kyverno again.
    # Use a new Job name because Kyverno verifies Job creations only.
    next_release = f"{RELEASE_CLOUD_IMAGE.split('@')[0]}@sha256:{'b' * 64}"
    probe_job = cellctl_cell.prepare_job(next_release)
    stop_image_admission(deploy_tier, lambda: _cellctl_applies(deploy_tier, probe_job, dry_run=True), "jobs")
    _assert_admission_during_verifier_outage(deploy_tier, cellctl_cell)


@requires_admission_runtime
@pytest.mark.timeout(900)
def test_image_admission_runtime_admits_cells_with_image_verification_down(
    deploy_tier: DeployTier, cellctl_cell: CellctlCell, platform_workload: None
) -> None:
    """Task 4.2a: with the independent image floor in force, no cell write waits on Kyverno or on a registry.

    This runs last: it changes the tier to qualified mode and ends with Kyverno at zero replicas. The API server
    runs validating policies before validating webhooks, so an admitted write proves Kyverno is out of its path,
    while a refusal by the record proves the policy is live."""
    k3s = deploy_tier.k3s
    manifests = cellctl_cell.manifests
    seeded = cellctl_cell.seeded_image  # A: the digest the record qualifies and the cell already runs
    repository = seeded.split("@")[0]
    next_release = f"{repository}@sha256:{'b' * 64}"  # U
    # Derive the synthetic upgrade version so it stays above the floor when the published pin advances.
    major, minor, patch = (int(part) for part in RELEASE_VERSION.split("."))
    next_version = f"{major}.{minor}.{patch + 1}"
    pending_release = f"{repository}@sha256:{'c' * 64}"  # P: published but not yet qualified
    platform_image = f"{RELEASE_CELLCTL_IMAGE.split('@')[0]}@sha256:{'b' * 64}"
    controller = "deployment/kyverno-admission-controller"

    # The tier comes from the previous test with Kyverno at zero. Qualified mode is reached by a platform upgrade
    # with Kyverno running, so start it and wait until the API server calls its webhook again.
    _kubectl(k3s, ["scale", controller, "-n", deploy_tier.namespace, "--replicas=1"])
    _kubectl(k3s, ["rollout", "status", controller, "-n", deploy_tier.namespace, "--timeout=180s"])
    reachable = _settled(
        lambda: _deployer_patches(deploy_tier, _set_image(platform_image)),
        lambda result: "failed calling webhook" not in result.stderr,
    )
    assert "failed calling webhook" not in reachable.stderr, _errors(reachable)

    # Render the chart in qualified mode, apply it and delete what it drops: the cell policies of the legacy mode.
    _, qualified = render_deploy_tier(
        str(HELM), deploy_tier.repositories, deploy_tier.namespace, minimum_release=RELEASE_VERSION
    )
    # Apply only what differs from the installed documents: Kyverno rewrites its webhook configurations after
    # the install, and every render draws a new immutable provenance Secret that the live one would refuse.
    provenance = json.loads(IMAGE_ADMISSION_PROFILE.read_text())["provenanceSecret"]
    changed = [
        doc for doc in qualified if doc not in deploy_tier.selected and doc["metadata"]["name"] != provenance
    ]
    if changed:
        _kubectl(k3s, ["apply", "--server-side", "-f", "-"], documents=changed)

    def identity(doc: dict[str, Any]) -> tuple[str, str | None, str]:
        return doc["kind"], doc["metadata"].get("namespace"), doc["metadata"]["name"]

    kept = {identity(doc) for doc in qualified}
    dropped = [doc for doc in deploy_tier.selected if identity(doc) not in kept]
    assert dropped and all(doc["kind"] == "ImageValidatingPolicy" for doc in dropped), dropped
    _kubectl(k3s, ["delete", "--ignore-not-found", "-f", "-"], documents=dropped)

    # The platform upgrade command's own check: Kyverno rewrote its webhooks, so none selects a cell write.
    upgrade = _script_module("platform_upgrade")

    def run_in_k3s(argv: list[str], cwd: Path | None, stdin: str | None) -> Any:
        done = _run(["docker", "exec", "--interactive", k3s, *argv], input_text=stdin, check=False)
        return upgrade.Completed(done.returncode, done.stdout, done.stderr)

    def run_on_host(argv: list[str], cwd: Path | None, stdin: str | None) -> Any:
        # The container has no uv, so the cell label render runs on the host.
        done = subprocess.run(argv, cwd=cwd, input=stdin, capture_output=True, text=True, check=False)
        return upgrade.Completed(done.returncode, done.stdout, done.stderr)

    upgrade.verify_cell_writes_need_no_verifier(run_in_k3s, ROOT, run_on_host)

    # The record qualifies A and U, and leaves P out. The floor cannot be lowered, so an earlier test's record is replaced.
    apply = _apply_admission_manifest(k3s)
    apply("qualification-record.yaml")
    _kubectl(k3s, ["wait", "--for=condition=Established", "crd/cellimagequalifications.release.exomem.io"])
    _kubectl(k3s, ["delete", "cellimagequalification/current", "-n", RELEASE_POLICY, "--ignore-not-found"])
    _kubectl(k3s, ["create", "-f", "-"], documents=[{
        "apiVersion": "release.exomem.io/v1alpha1",
        "kind": "CellImageQualification",
        "metadata": {"name": "current", "namespace": RELEASE_POLICY},
        "spec": {"floor": RELEASE_VERSION, "images": {seeded: RELEASE_VERSION, next_release: next_version}},
    }])
    apply("workload-qualification.yaml")
    apply("workload-qualification-bindings.yaml")

    stop_image_admission(
        deploy_tier, lambda: _deployer_patches(deploy_tier, _set_image(platform_image)), "deployments"
    )

    unqualified = _denied_by(IMAGE_POLICY, UNQUALIFIED_REFUSAL, binding=IMAGE_POLICY)

    # Creation: a new cell's namespace and StatefulSet, as cellctl writes them.
    new_cell = "ffffffffffffffff"  # unseeded: cccc, dddd and eeee belong to earlier cases on this cluster

    def new_cell_statefulset(image: str) -> dict[str, Any]:
        return manifests.render_statefulset(replace(cellctl_cell.spec(image), cell_id=new_cell))

    namespace = _cellctl_applies(deploy_tier, manifests.render_cell_namespace(new_cell, media_edge_access=False))
    assert namespace.returncode == 0, _errors(namespace)
    created = _admission_of_a_live_policy(
        lambda: _cellctl_applies(deploy_tier, new_cell_statefulset(pending_release), dry_run=True),
        unqualified,
        lambda: _cellctl_applies(deploy_tier, new_cell_statefulset(seeded), dry_run=True),
    )
    assert created.returncode == 0, _errors(created)

    # Reuse: the controller replaces a deleted Pod on A. A Pod stays Pending here; its creation is what counts.
    def pod_uid() -> subprocess.CompletedProcess[str]:
        return _kubectl(
            k3s,
            ["get", "pod", "cell-0", "-n", cellctl_cell.namespace, "--ignore-not-found", "--output=jsonpath={.metadata.uid}"],
            check=False,
        )

    def pod_after(previous: str) -> str:
        found = _settled(pod_uid, lambda result: result.stdout.strip() not in ("", previous))
        uid = found.stdout.strip()
        if uid in ("", previous):
            events = _kubectl(
                k3s, ["get", "events", "-n", cellctl_cell.namespace, "--sort-by=.metadata.creationTimestamp"], check=False
            )
            print(events.stdout + events.stderr)
        assert uid not in ("", previous), "the StatefulSet controller did not create the Pod"
        return uid

    started = _cellctl_applies(deploy_tier, cellctl_cell.statefulset(seeded, replicas=1))
    assert started.returncode == 0, _errors(started)
    first_pod = pod_after("")
    _kubectl(k3s, ["delete", "pod", "cell-0", "-n", cellctl_cell.namespace, "--timeout=120s"])
    pod_after(first_pod)

    # Upgrade: the labelled prepare and catalogue Jobs and the StatefulSet take U and refuse P.
    upgrade_writes = {
        "StatefulSet": lambda image: cellctl_cell.statefulset(image, replicas=1),
        "prepare Job": cellctl_cell.prepare_job,
        "catalogue Job": cellctl_cell.catalogue_job,
    }
    for name, render in upgrade_writes.items():
        admitted = _cellctl_applies(deploy_tier, render(next_release), dry_run=True)
        assert admitted.returncode == 0, (name, _errors(admitted))
        refused = _cellctl_applies(deploy_tier, render(pending_release), dry_run=True)
        assert unqualified(refused), (name, _errors(refused))
    upgraded = _cellctl_applies(deploy_tier, upgrade_writes["StatefulSet"](next_release))
    assert upgraded.returncode == 0, _errors(upgraded)

    # Rollback: the StatefulSet returns to A, which changes its template, so the qualification policy judges it.
    # The native Job rule admits an unlabelled Job only on the StatefulSet's own image, so A is applied before its Jobs.
    rollback = cellctl_cell.statefulset(seeded, replicas=1)
    admitted = _cellctl_applies(deploy_tier, rollback, dry_run=True)
    assert admitted.returncode == 0, _errors(admitted)
    rolled_back = _cellctl_applies(deploy_tier, rollback)
    assert rolled_back.returncode == 0, _errors(rolled_back)
    for name, job in {
        "clone restore": cellctl_cell.clone_restore_job(seeded),
        "backup": cellctl_cell.backup_job(seeded),
    }.items():
        admitted = _cellctl_applies(deploy_tier, job, dry_run=True)
        assert admitted.returncode == 0, (name, _errors(admitted))

    # Scratch restore: the operator starts the restore Job in a scratch namespace, which the other binding covers.
    tool = _restore_tool()
    scratch = tool.scratch_documents(
        cell_id=CELLCTL_CELL_ID,
        scratch=f"exo-scratch-{CELLCTL_CELL_ID}-0123abcd",
        snapshot="a" * 64,
        image=seeded,
        storage_gib=10,
        settings=tool.PlatformSettings(
            object_storage_bucket=BACKUP_BUCKET, object_storage_endpoint=BACKUP_ENDPOINT,
            cell_data_backup_bucket=BACKUP_BUCKET, cell_data_endpoint=BACKUP_ENDPOINT, job_egress_except=(),
        ),
        started_at=FLOOR_HOLD_STARTED_AT,
        storage_class="exomem-cloud-encrypted",
        credential={"backup-password": "p", "b2-key-id": "k", "b2-key-secret": "s"},
    )
    _kubectl(k3s, ["apply", "-f", "-"], documents=[scratch[0]])
    restore = _kubectl(k3s, ["create", "--dry-run=server", "-f", "-"], documents=[scratch[-1]], check=False)
    assert restore.returncode == 0, _errors(restore)
