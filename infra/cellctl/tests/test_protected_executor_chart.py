"""contain-cloud-controller-compromise D4: the platform chart's protected executor, and the address that
cellctl's import registration reads from the same place."""

from __future__ import annotations

import json
import re
from typing import Any

import prometheus_client
import pytest
from evermatter import (
    cloud_executor_service,
    cloud_export_protocol,
    cloud_import_registration,
    env_compat,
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
EXECUTOR_IMAGE = "ghcr.io/substrate-systems/evermatter-protected-executor@sha256:" + "d" * 64
GRANT_KEY = _public_key_pem()
EXECUTOR = (
    "--set", "protectedExecutor.enabled=true",
    "--set-string", f"protectedExecutor.image={EXECUTOR_IMAGE}",
    "--set-string", "protectedExecutor.substrateOrigin=https://substrate.example",
    "--set-json", f"cellOperations.grantPublicKeys={json.dumps([GRANT_KEY])}",
)
SCRAPED = ("--set-string", "protectedExecutor.metricsScrapeNamespace=monitoring")
CLOSED_TEMPLATES = (
    *ARTIFACT_BROKER_ARGS,
    "--set", "cloudGateway.artifactTransportEnabled=true",
    "--set", "cellOperations.enforcePodTemplates=true",
    "--set", "cellOperations.allowProtectedImportRegistration=true",
    "--set", "operatorDeploy.enabled=true",
    "--set-string", "operatorDeploy.sourceRepository=example/evermatter",
    "--set-string", "operatorDeploy.registryReadSecretName=registry-read",
    "--set-string", "operatorDeploy.minimumRelease=1.2.3",
    "--set-json", f"cellOperations.proofPublicKeys={json.dumps([_public_key_pem()])}",
)


def _squashed(text: str) -> str:
    """An expression's text with every whitespace removed, so a harmless chart reformat cannot break a check."""
    return "".join(text.split())


def _resolved_env(container: dict[str, Any]) -> dict[str, str]:
    """The environment a process would see, with each Secret reference standing in as a 40-character value."""
    return {entry["name"]: entry.get("value", "s" * 40) for entry in container["env"] if "fieldRef" not in entry.get("valueFrom", {})}


def test_the_executor_renders_nothing_until_it_is_switched_on() -> None:
    documents = _helm_template()
    assert not [d for d in documents if {d["metadata"]["name"], d["metadata"].get("namespace")} & {EXECUTOR_NAMESPACE}]
    assert "CELLCTL_PROTECTED_EXECUTOR_NAMESPACE" not in _container_env(documents, "cellctl")


def test_the_executor_namespace_is_not_one_that_cellctl_may_write_and_the_chart_refuses_one_that_it_could() -> None:
    """Defect: cellctl's write scope reaches the executor's namespace, where its CA and its journal credential live."""
    documents = _helm_template(*EXECUTOR)
    writable = _namespace_pattern(_scope_rule(documents, "may write only inside a cell namespace"))
    prefix = _resolved_env(_find(documents, "Deployment", "exomem-protected-executor")["spec"]["template"]["spec"]["containers"][0])[
        cloud_executor_service.NAMESPACE_PREFIX_ENV]

    assert not re.fullmatch(writable, EXECUTOR_NAMESPACE)
    assert re.fullmatch(writable, f"{prefix}aaaaaaaaaaaaaaaa")  # the executor names cell namespaces by the pattern's prefix
    new_prefix = _resolved_env(_find(documents, "Deployment", "exomem-protected-executor")["spec"]["template"]["spec"]["containers"][0])[
        cloud_executor_service.NEW_NAMESPACE_PREFIX_ENV]
    assert new_prefix != prefix and re.fullmatch(writable, f"{new_prefix}aaaaaaaaaaaaaaaa")
    for override in ("exo-cell-aaaaaaaaaaaaaaaa", "exomem-cloud"):
        result = _helm_template_result(*EXECUTOR, "--set-string", f"protectedExecutor.namespace={override}")
        assert result.returncode != 0 and "neither a cell namespace nor cellctl.namespace" in result.stderr, override


def test_the_executor_is_restricted_and_reads_the_pod_to_disk_chain_with_get_only_access() -> None:
    """Defect: the executor holds a write verb or a node-level privilege, so a flaw in it reaches the evidence it reads,
    or a render keeps the retired node observer."""
    documents = _helm_template(*EXECUTOR)
    executor = _find(documents, "Deployment", "exomem-protected-executor")["spec"]["template"]["spec"]
    container = executor["containers"][0]

    assert executor["securityContext"]["runAsNonRoot"] is True
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert not any("hostPath" in v for v in executor["volumes"]) and not executor.get("hostPID")
    labels = {n["metadata"]["name"]: n["metadata"]["labels"] for n in documents if n["kind"] == "Namespace"}
    assert labels[EXECUTOR_NAMESPACE]["pod-security.kubernetes.io/enforce"] == "restricted"
    assert not [d for d in documents if "observer" in d["metadata"]["name"]]
    secrets = {e["name"] for e in container["env"] if "secretKeyRef" in e.get("valueFrom", {})}
    assert secrets == {
        cloud_executor_service.DATABASE_DSN_ENV, cloud_executor_service.SECRET_ENV}

    role = _find(documents, "ClusterRole", "exomem-protected-executor")
    assert role["rules"] == [
        {"apiGroups": ["authentication.k8s.io"], "resources": ["tokenreviews"], "verbs": ["create"]},
        {"apiGroups": [""], "resources": ["namespaces", "pods", "persistentvolumeclaims", "persistentvolumes"],
         "verbs": ["get"]},
        {"apiGroups": ["topolvm.io"], "resources": ["logicalvolumes"], "verbs": ["get"]},
    ]

    # The process refuses what it cannot start on; the chart's own values must pass that check, and the
    # chart's ports and names must be the ones the code listens on and looks for.
    config = cloud_executor_service.ExecutorConfig.from_env(env_compat.rename_settings({
        **_resolved_env(container), "KUBERNETES_SERVICE_HOST": "10.43.0.1", "KUBERNETES_SERVICE_PORT": "443",
    })[0])
    assert config.url.endswith(f":{cloud_executor_service.LISTEN_PORT}")
    assert {p["containerPort"] for p in container["ports"]} == {
        cloud_executor_service.LISTEN_PORT, cloud_executor_service.METRICS_PORT}
    assert config.grant_public_key == GRANT_KEY.strip()


def test_the_chart_accepts_import_registration_exactly_because_the_executor_serves_its_route() -> None:
    """Defect: the schema accepts `true` while the executor's app does not serve REGISTRATION_PATH, so serving Pods
    register against a route that answers nothing; or the serving account that cellctl's admission pins is not
    the account the route accepts, so every registration is refused."""
    # The render keeps the schema on: a schema that refuses `true` fails it.
    documents = _helm_template(*EXECUTOR, *CLOSED_TEMPLATES)
    config = cloud_executor_service.ExecutorConfig.from_env(env_compat.rename_settings({
        **_resolved_env(_find(documents, "Deployment", "exomem-protected-executor")["spec"]["template"]["spec"]["containers"][0]),
        "KUBERNETES_SERVICE_HOST": "10.43.0.1", "KUBERNETES_SERVICE_PORT": "443",
    })[0])
    registry = prometheus_client.CollectorRegistry()
    app = cloud_executor_service.executor_app(
        cloud_executor_service.restore_route(None, registry),
        cloud_executor_service.build_registration_route(config, pool=None, kubernetes_api=None, registry=registry),
    )
    assert cloud_import_registration.REGISTRATION_PATH in {route.path for route in app.routes}

    policy = _find(documents, "ValidatingAdmissionPolicy", "exomem-cellctl-scope")
    expressions = _squashed("".join(v["expression"] for v in policy["spec"]["validations"]))
    assert _squashed(f"variables.podSpec.?serviceAccountName.orValue('') == "
                     f"'{cloud_import_registration.SERVING_SERVICE_ACCOUNT}'") in expressions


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
    assert _container_env(documents, "exomem-protected-executor")["EVERMATTER_EXECUTOR_URL"]["value"] == url.removesuffix(
        "/internal/v1/import-recipient/register")
    policy = _find(documents, "ValidatingAdmissionPolicy", "exomem-cellctl-scope")
    pin = _squashed("".join(v["expression"] for v in policy["spec"]["validations"] if "import registration policy" in v["message"]))
    assert _squashed("{'kubernetes.io/metadata.name': \"exomem-executor-two\"}") in pin


EXPORTS = (*EXECUTOR, *CLOSED_TEMPLATES, "--set", "cellOperations.allowProtectedExports=true")


def test_staging_egress_admits_host_addresses_but_refuses_a_network_range() -> None:
    """A broad private CIDR would turn the executor's object-storage exception into general private-network egress."""
    wide = _helm_template_result(*EXPORTS, "--set-json", 'protectedExecutor.stagingEgressCidrs=["10.0.0.0/16"]')
    assert wide.returncode != 0 and "/protectedExecutor/stagingEgressCidrs/0" in wide.stderr

    documents = _helm_template(*EXPORTS, "--set-json", 'protectedExecutor.stagingEgressCidrs=["10.20.30.40/32"]')
    policy = _find(documents, "NetworkPolicy", "exomem-protected-executor")
    egress_443 = next(rule for rule in policy["spec"]["egress"] if rule["ports"][0]["port"] == 443)
    assert {"ipBlock": {"cidr": "10.20.30.40/32"}} in egress_443["to"]


def test_protected_exports_need_the_executor_closed_templates_and_a_ttl_that_the_bucket_keeps() -> None:
    """Defect: the switch lifts while no executor holds the staging key, or while open pod templates let any workload
    take the export worker account, or while the bucket hides the object before the owner's link expires."""
    for arguments, reason in (
        ((*CLOSED_TEMPLATES, "--set", "cellOperations.allowProtectedExports=true"), "/protectedExecutor/enabled"),
        ((*EXECUTOR, "--set", "cellOperations.allowProtectedExports=true"), "/cellOperations/enforcePodTemplates"),
        ((*EXPORTS, "--set", "cellData.endpoint=http://s3.example"), "/cellData/endpoint"),
        ((*EXPORTS, "--set", "cellctl.exportTtlHours=25", "--set", "cellData.stagingObjectExpiryDays=1"), "must not exceed"),
        ((*EXPORTS, "--set", "cellctl.exportTtlHours=169", "--set", "cellData.stagingObjectExpiryDays=30"), "must not exceed"),
    ):
        result = _helm_template_result(*arguments)
        assert result.returncode != 0 and reason in result.stderr, (reason, result.stderr[-300:])
    assert _helm_template_result(*EXPORTS, "--set", "cellctl.exportTtlHours=168",
                                 "--set", "cellData.stagingObjectExpiryDays=7").returncode == 0


def test_the_protected_export_settings_reach_the_executor_and_cellctl_as_one_set() -> None:
    """Defect: cellctl renders Jobs for an executor URL that the executor does not serve, or the executor starts
    without the staging key or with another export TTL than cellctl's rows use, so every export fails or a link
    outlives its row."""
    off = _helm_template(*EXECUTOR, *CLOSED_TEMPLATES)
    assert "CELLCTL_EXPORT_EXECUTOR_URL" not in _container_env(off, "cellctl")
    assert "EVERMATTER_EXECUTOR_STAGING_BUCKET" not in _container_env(off, "exomem-protected-executor")

    documents = _helm_template(*EXPORTS, "--set", "cellctl.exportTtlHours=48")
    cellctl = _container_env(documents, "cellctl")
    executor = _find(documents, "Deployment", "exomem-protected-executor")["spec"]["template"]["spec"]["containers"][0]
    config = cloud_executor_service.ExecutorConfig.from_env(env_compat.rename_settings({
        **_resolved_env(executor), "KUBERNETES_SERVICE_HOST": "10.43.0.1", "KUBERNETES_SERVICE_PORT": "443",
    })[0])

    assert cellctl["CELLCTL_EXPORT_EXECUTOR_URL"]["value"] == config.url + cloud_export_protocol.EXPORT_PATH
    assert config.staging is not None and config.staging.export_ttl_hours == 48
    assert cellctl["EVERMATTER_EXPORT_TTL_HOURS"]["value"] == "48"
    keys = {e["name"]: e["valueFrom"]["secretKeyRef"] for e in executor["env"] if "secretKeyRef" in e.get("valueFrom", {})}
    assert keys[cloud_executor_service.STAGING_KEY_ID_ENV]["key"] == "keyId"
    assert keys[cloud_executor_service.STAGING_KEY_ENV]["key"] == "applicationKey"
    assert keys[cloud_executor_service.STAGING_KEY_ID_ENV]["optional"] is True
    assert keys[cloud_executor_service.STAGING_KEY_ENV]["optional"] is True


def test_the_policy_admits_the_export_worker_account_only_for_the_protocols_three_jobs_and_their_one_projection() -> None:
    """Defect: the policy's account, audience or container names drift from the protocol that the executor and the
    renderer share, so admission refuses every protected Job or admits the account on another Pod."""
    documents = _helm_template(*EXPORTS)
    policy = _find(documents, "ValidatingAdmissionPolicy", "exomem-cellctl-scope")
    expressions = _squashed("".join(v["expression"] for v in [*policy["spec"]["variables"], *policy["spec"]["validations"]]))
    audience = _container_env(documents, "cellctl")["CELLCTL_EXPORT_EXECUTOR_URL"]["value"]

    assert _squashed(f"serviceAccountName.orValue('') == '{cloud_export_protocol.WORKER_SERVICE_ACCOUNT}'") in expressions
    assert _squashed(f"v.name == '{cloud_export_protocol.CREDENTIAL_VOLUME}'") in expressions
    assert _squashed(f"'audience': dyn(\"{audience}\")") in expressions
    assert _squashed(f"'{cloud_export_protocol.CREDENTIAL_VOLUME}': '{cloud_export_protocol.CREDENTIAL_DIR}'") in expressions
    assert all(f"'{container}'" in expressions for container in cloud_export_protocol.CONTAINERS.values())
    off = _find(_helm_template(), "ValidatingAdmissionPolicy", "exomem-cellctl-scope")
    assert _squashed("'audience': dyn(" + json.dumps(audience)) not in _squashed(
        "".join(v["expression"] for v in off["spec"]["variables"]))


def test_the_executor_alerts_render_only_where_the_prometheus_rule_api_exists() -> None:
    """Defect: a platform chart that always renders PrometheusRule cannot install on a cluster without the
    Prometheus operator, because Helm refuses the unknown monitoring.coreos.com kind before anything starts.
    Without a scrape namespace no scraper reaches the executor, so the absent alert would fire for ever."""
    without = _helm_template(*EXECUTOR, *SCRAPED)
    assert not [doc for doc in without if doc["kind"] == "PrometheusRule"]
    unscraped = _helm_template(*EXECUTOR, "--api-versions", "monitoring.coreos.com/v1/PrometheusRule")
    assert not [doc for doc in unscraped if doc["kind"] == "PrometheusRule"]

    with_api = _helm_template(*EXECUTOR, *SCRAPED, "--api-versions", "monitoring.coreos.com/v1/PrometheusRule")
    rule = _find(with_api, "PrometheusRule", "exomem-protected-executor")
    assert rule["apiVersion"] == "monitoring.coreos.com/v1"
    assert {entry["alert"] for group in rule["spec"]["groups"] for entry in group["rules"]} == {
        "ExomemExecutorRouteErrors", "ExomemExecutorRouteLatency", "ExomemExecutorMetricsAbsent"}
    expressions = {entry["alert"]: entry["expr"] for group in rule["spec"]["groups"] for entry in group["rules"]}
    # A bare `or` union of empty-label vectors keeps only the first present arm. Each arm must therefore
    # become a boolean before the union, so a healthy restore arm cannot hide a breaching export or import arm.
    # Each route is compared with its threshold on its own.
    errors = expressions["ExomemExecutorRouteErrors"]
    assert errors.count("> 0.05") == 3 and ") > 0.05" not in errors.splitlines()[-1]
    latency = expressions["ExomemExecutorRouteLatency"]
    assert latency.count("> 2") == 3 and ") > 2" not in latency.splitlines()[-1]


def test_the_executor_alerts_read_the_series_the_executor_exports() -> None:
    """Defect: the chart's alert expressions hold hand copies of the executor's metric names. A rename on either
    side leaves every alert matching no series, so the alerts stay silent while the routes fail."""
    documents = _helm_template(
        *EXECUTOR, *SCRAPED, *CLOSED_TEMPLATES, "--api-versions", "monitoring.coreos.com/v1/PrometheusRule")
    rule = _find(documents, "PrometheusRule", "exomem-protected-executor")
    config = cloud_executor_service.ExecutorConfig.from_env(env_compat.rename_settings({
        **_resolved_env(_find(documents, "Deployment", "exomem-protected-executor")["spec"]["template"]["spec"]["containers"][0]),
        "KUBERNETES_SERVICE_HOST": "10.43.0.1", "KUBERNETES_SERVICE_PORT": "443",
    })[0])
    registry = prometheus_client.CollectorRegistry()
    cloud_executor_service.restore_route(None, registry)
    cloud_executor_service.build_registration_route(config, pool=None, kubernetes_api=None, registry=registry)
    cloud_executor_service.unavailable_export_routes(registry)
    # A labelled family exports no sample until first use, so the series names come from each family's type.
    suffixes = {"counter": ("_total",), "histogram": ("_bucket", "_count", "_sum")}
    exported = {family.name + suffix for family in registry.collect() for suffix in suffixes.get(family.type, ())}
    expressions = {entry["alert"]: entry["expr"] for group in rule["spec"]["groups"] for entry in group["rules"]}
    # Any spelling of an executor series, so a selector left on the old exomem_ name is caught too.
    selected = set(re.findall(r"\b[a-z]+_executor_[a-z_]+", "\n".join(expressions.values())))

    assert selected
    assert selected <= exported, sorted(selected - exported)
    # The absent alert needs a series that exists from process start: an unlabelled one with a sample at once.
    (watched,) = re.findall(r"absent\(([a-z_]+)\)", expressions["ExomemExecutorMetricsAbsent"])
    started = {sample.name for family in registry.collect() for sample in family.samples}
    assert watched in started


def test_a_namespace_enrolled_for_protected_exports_refuses_the_legacy_plaintext_export_job() -> None:
    """Defect: enrolment labels the namespace, but admission still lets cellctl start the plaintext upload there,
    so the controller can read the export it was meant to lose."""
    documents = _helm_template(*EXPORTS)
    policy = _find(documents, "ValidatingAdmissionPolicy", "exomem-cellctl-scope")

    refusal = [v for v in policy["spec"]["validations"] if "legacy plaintext export" in v["message"]]

    assert len(refusal) == 1
    expression = _squashed(refusal[0]["expression"])
    assert _squashed("variables.protectedExportsNamespace") in expression
    assert _squashed("variables.protectedExport") in expression
    assert _squashed("variables.podLabels[?'exomem.io/cell-job'].orValue('') != 'export'") in expression
