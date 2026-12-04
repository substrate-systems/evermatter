"""contain-cloud-controller-compromise D4: the platform chart's protected executor and node observers, and the
address that cellctl's import registration reads from the same place."""

from __future__ import annotations

import json
import re
from typing import Any

import prometheus_client
import pytest
from exomem import (
    cloud_executor_service,
    cloud_import_registration,
    cloud_node_observer_service,
    cloud_observer_directory,
)

from cellctl import manifests

from .test_key_custodian_chart import _namespace_pattern, _scope_rule
from .test_platform_chart_headers import (
    ARTIFACT_BROKER_ARGS,
    HELM,
    _container_env,
    _find,
    _helm_template,
    _helm_template_result,
    _public_key_pem,
)

pytestmark = pytest.mark.skipif(HELM is None, reason="helm binary not on PATH")

EXECUTOR_NAMESPACE = "exomem-protected-executor"
OBSERVER_NAMESPACE = "exomem-node-observer"
EXECUTOR_IMAGE = "ghcr.io/substrate-systems/evermatter-protected-executor@sha256:" + "d" * 64
GRANT_KEY = _public_key_pem()
EXECUTOR = (
    "--set", "protectedExecutor.enabled=true",
    "--set-string", f"protectedExecutor.image={EXECUTOR_IMAGE}",
    "--set-string", "protectedExecutor.substrateOrigin=https://substrate.example",
    "--set-json", f"cellOperations.grantPublicKeys={json.dumps([GRANT_KEY])}",
)
CLOSED_TEMPLATES = (
    *ARTIFACT_BROKER_ARGS,
    "--set", "cloudGateway.artifactTransportEnabled=true",
    "--set", "cellOperations.enforcePodTemplates=true",
    "--set", "cellOperations.allowProtectedImportRegistration=true",
    # The schema refuses registration until the executor serves its route; these renders prove the wiring for then.
    "--skip-schema-validation",
    "--set", "operatorDeploy.enabled=true",
    "--set-string", "operatorDeploy.sourceRepository=example/evermatter",
    "--set-string", "operatorDeploy.registryReadSecretName=registry-read",
    "--set-string", "operatorDeploy.minimumRelease=1.2.3",
    "--set-json", f"cellOperations.proofPublicKeys={json.dumps([_public_key_pem()])}",
)


def _resolved_env(container: dict[str, Any]) -> dict[str, str]:
    """The environment a process would see, with each Secret reference standing in as a 40-character value."""
    return {entry["name"]: entry.get("value", "s" * 40) for entry in container["env"] if "fieldRef" not in entry.get("valueFrom", {})}


def test_the_executor_and_observers_render_nothing_until_they_are_switched_on() -> None:
    documents = _helm_template()
    owned = {EXECUTOR_NAMESPACE, OBSERVER_NAMESPACE, "exomem-node-observer"}
    assert not [d for d in documents if {d["metadata"]["name"], d["metadata"].get("namespace")} & owned]
    assert "CELLCTL_PROTECTED_EXECUTOR_NAMESPACE" not in _container_env(documents, "cellctl")


def test_neither_namespace_is_one_that_cellctl_may_write_and_the_chart_refuses_one_that_it_could() -> None:
    """Defect: cellctl's write scope reaches the executor's namespace, where its CA and its journal credential live,
    or the observers' namespace, which runs privileged Pods."""
    documents = _helm_template(*EXECUTOR)
    writable = _namespace_pattern(_scope_rule(documents, "may write only inside a cell namespace"))
    prefix = _resolved_env(_find(documents, "Deployment", "exomem-protected-executor")["spec"]["template"]["spec"]["containers"][0])[
        cloud_executor_service.NAMESPACE_PREFIX_ENV]

    assert not re.fullmatch(writable, EXECUTOR_NAMESPACE) and not re.fullmatch(writable, OBSERVER_NAMESPACE)
    assert re.fullmatch(writable, f"{prefix}aaaaaaaaaaaaaaaa")  # the executor names cell namespaces by the pattern's prefix
    for override, refusal in (
        ("protectedExecutor.namespace=exo-cell-aaaaaaaaaaaaaaaa", "neither a cell namespace nor cellctl.namespace"),
        ("protectedExecutor.observerNamespace=exomem-cloud", "neither a cell namespace nor cellctl.namespace"),
        (f"protectedExecutor.observerNamespace={EXECUTOR_NAMESPACE}", "must differ"),
    ):
        result = _helm_template_result(*EXECUTOR, "--set-string", override)
        assert result.returncode != 0 and refusal in result.stderr, override


def test_the_observer_has_only_the_host_access_it_needs_and_the_executor_stays_restricted() -> None:
    documents = _helm_template(*EXECUTOR)
    observer = _find(documents, "DaemonSet", "exomem-node-observer")["spec"]["template"]["spec"]
    container = observer["containers"][0]
    executor = _find(documents, "Deployment", "exomem-protected-executor")["spec"]["template"]["spec"]
    executor_container = executor["containers"][0]

    assert observer["hostPID"] is True and not observer.get("hostNetwork")
    assert observer["automountServiceAccountToken"] is False
    assert observer["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert container["securityContext"] == {
        "runAsUser": 0, "runAsNonRoot": False, "allowPrivilegeEscalation": False, "privileged": False,
        "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"], "add": ["SYS_PTRACE"]},
    }
    host_paths = {v["name"]: (v["hostPath"]["path"], v["hostPath"]["type"]) for v in observer["volumes"] if "hostPath" in v}
    assert host_paths == {
        "cri-socket": ("/run/k3s/containerd/containerd.sock", "Socket"),
        "disk-by-id": ("/dev/disk/by-id", "Directory"),
        "kubelet-certificate": ("/var/lib/rancher/k3s/agent/serving-kubelet.crt", "File"),
        "kubelet-key": ("/var/lib/rancher/k3s/agent/serving-kubelet.key", "File"),
    }
    assert all(m.get("readOnly") is True for m in container["volumeMounts"] if m["name"] in host_paths)
    assert [t["operator"] for t in observer["tolerations"]] == ["Exists"]
    labels = {n["metadata"]["name"]: n["metadata"]["labels"] for n in documents if n["kind"] == "Namespace"}
    assert labels[OBSERVER_NAMESPACE]["pod-security.kubernetes.io/enforce"] == "privileged"
    assert labels[EXECUTOR_NAMESPACE]["pod-security.kubernetes.io/enforce"] == "restricted"

    assert executor["securityContext"]["runAsNonRoot"] is True
    assert executor_container["securityContext"]["readOnlyRootFilesystem"] is True
    assert not any("hostPath" in v for v in executor["volumes"]) and not executor.get("hostPID")
    secrets = {e["name"] for e in executor_container["env"] if "secretKeyRef" in e.get("valueFrom", {})}
    assert secrets == {cloud_executor_service.DATABASE_DSN_ENV, cloud_executor_service.SECRET_ENV}

    # The process refuses what it cannot start on; the chart's own values must pass that check, and the
    # chart's ports and names must be the ones the code listens on and looks for.
    config = cloud_executor_service.ExecutorConfig.from_env({
        **_resolved_env(executor_container), "KUBERNETES_SERVICE_HOST": "10.43.0.1", "KUBERNETES_SERVICE_PORT": "443",
    })
    assert config.url.endswith(f":{cloud_executor_service.LISTEN_PORT}")
    assert {p["containerPort"] for p in executor_container["ports"]} == {
        cloud_executor_service.LISTEN_PORT, cloud_executor_service.METRICS_PORT}
    assert config.grant_public_key == GRANT_KEY.strip()
    observer_config = cloud_node_observer_service.ObserverConfig.from_env(_resolved_env(container) | {
        cloud_node_observer_service.NODE_NAME_ENV: "node-a"})
    assert container["command"] == ["python", "-m", "exomem.cloud_node_observer_service"]
    assert observer_config.port == config.observer_port
    ca_volume = next(v for v in observer["volumes"] if v["name"] == "executor-ca")["configMap"]
    ca_map = _find(documents, "ConfigMap", cloud_observer_directory.CA_CONFIGMAP)
    assert ca_map["metadata"]["namespace"] == config.observer_namespace and ca_volume["optional"] is True
    assert ca_volume["name"] == cloud_observer_directory.CA_CONFIGMAP == manifests.IMPORT_EXECUTOR_CA_CONFIGMAP
    assert ca_volume["items"][0]["key"] == cloud_observer_directory.CA_BUNDLE_KEY
    daemonset = _find(documents, "DaemonSet", cloud_observer_directory.OBSERVER_DAEMONSET)
    assert daemonset["spec"]["template"]["metadata"]["labels"]["app"] == cloud_observer_directory.OBSERVER_APP_LABEL


def test_import_registration_is_refused_while_the_executor_does_not_serve_its_route() -> None:
    """Defect: an operator enables registration, and every serving Pod registers against an executor route that
    answers nothing, so protected imports wait forever with no error that names the cause."""
    schema_checked = [arg for arg in (*EXECUTOR, *CLOSED_TEMPLATES) if arg != "--skip-schema-validation"]
    result = _helm_template_result(*schema_checked)
    assert result.returncode != 0
    assert "/cellOperations/allowProtectedImportRegistration': value must be false" in result.stderr
    # Lift the schema refusal in the release whose executor serves the route; this fails when the two disagree.
    served = {route.path for route in cloud_executor_service.restore_app(None, prometheus_client.CollectorRegistry()).routes}
    assert cloud_import_registration.REGISTRATION_PATH not in served


def test_import_registration_needs_the_executor_and_names_its_address_and_namespace() -> None:
    """Defect: registration is allowed while no executor exists, or cellctl's policy for a cell pins the executor's
    address to a namespace the executor is not in, so every registration is refused by the cell's own policy."""
    without = _helm_template_result(*CLOSED_TEMPLATES)
    assert without.returncode != 0 and "requires protectedExecutor.enabled" in without.stderr

    documents = _helm_template(*EXECUTOR, *CLOSED_TEMPLATES, "--set-string", "protectedExecutor.namespace=exomem-executor-two")
    env = _container_env(documents, "cellctl")
    url = env["CELLCTL_IMPORT_REGISTRATION_URL"]["value"]
    assert url == (f"https://{manifests.IMPORT_EXECUTOR_NAME}.exomem-executor-two.svc:{manifests.IMPORT_EXECUTOR_PORT}"
                   "/internal/v1/import-recipient/register")
    assert env["CELLCTL_PROTECTED_EXECUTOR_NAMESPACE"]["value"] == "exomem-executor-two"
    assert _container_env(documents, "exomem-protected-executor")["EXOMEM_EXECUTOR_URL"]["value"] == url.removesuffix(
        "/internal/v1/import-recipient/register")
    policy = _find(documents, "ValidatingAdmissionPolicy", "exomem-cellctl-scope")
    pin = " ".join(" ".join(v["expression"].split()) for v in policy["spec"]["validations"] if "import registration policy" in v["message"])
    assert "{'kubernetes.io/metadata.name': \"exomem-executor-two\"}" in pin
