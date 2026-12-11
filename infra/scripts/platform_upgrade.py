#!/usr/bin/env python3
"""One command for a Cloud platform upgrade (automate-cloud-releases D7).

`platform_upgrade.py <tag>` runs in an admin session with the operator's
presence. Its machine review runs to completion before anything changes:

1. export the tag into a private checkout and build the chart dependencies;
2. render the chart against the schema;
3. diff the live manifest against the new render and print the changed
   objects, so the operator can stop a diff that surprises;
4. run a server-side dry run;
5. run the release's `cellctl` schema check against the control database,
   locally with `EVERMATTER_CELLCTL_DSN` or in the running cellctl pod without it;
6. compare the secret contracts of the live release and the tag — a change
   with no barrier entry stops the command;
7. list the open barriers: those after the live release and at or below the
   tag, and those at or below the tag that the newest successful platform
   Deployment does not record. Each `platform` entry needs a `--crossed <id>`,
   and a `cell` entry may take one so the platform Deployment records it —
   `cloud-deploy` stops on an unrecorded entry of either scope.

Then it applies the namespaces, runs `helm upgrade --wait` (`--atomic`
unless a crossed platform barrier is `one-way` or the independent image
floor is selected), waits for `cellctl` and
the gateway, proves the scheduler CronJobs unsuspended and the encrypted
storage class present, records the platform Deployment, and dispatches
`cloud-deploy`. With the independent image floor it also proves that no
Kyverno webhook rule names a cell Pod, StatefulSet or Job, so a registry or
Kyverno outage cannot stop a cell write.

The live release's tag comes from the Helm release description this command
writes on every upgrade (`platform-v<tag>`); an older platform needs
`--from <tag>` once. The platform Deployment record is never the source,
so a wrong record cannot mislead the command.

Every step's files and renders stay in `$EVERMATTER_UPGRADE_DIR`, a private
directory outside the repository, because a render holds the private values.

Each `EVERMATTER_` input also reads under its earlier `EXOMEM_` name; two different values
for one input stop the command (operator_settings.py).
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

# The sibling module is not on the path when a test loads this file by its location.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from operator_settings import SettingConflict, operator_setting, operator_setting_name  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RELEASE = "exomem-platform"
PLATFORM_NAMESPACE = "exomem-platform"
CLOUD_NAMESPACE = "exomem-cloud"
PLATFORM_ENVIRONMENT = "cloud-platform"
DEPLOY_WORKFLOW = "cloud-deploy.yml"
DEFAULT_REPOSITORY = "substrate-systems/evermatter"
RELEASE_DESCRIPTION_PREFIX = "platform-"
# The files a release may not change without an operator-step barrier entry:
# the active secret registry, its selection and its destinations, at any
# contract version.
SECRET_CONTRACT_RE = re.compile(
    r"^infra/contracts/(?:active-secret-registry-v\d+\.json"
    r"|active-secret-selection-v\d+\.json"
    r"|secret-destinations-v\d+\.json"
    r"|active-secret-registries/.+\.json)$")
# kubectl wait's bound for cellctl and the gateway after a successful upgrade.
VERIFY_TIMEOUT = "180s"
CSI_NODE = f"daemonset/{RELEASE}-hcloud-csi-node"
SCHEMA_DSN_ENV = "EVERMATTER_CELLCTL_DSN"
PLATFORM_VALUES_ENV = "EVERMATTER_PLATFORM_VALUES"
UPGRADE_DIR_ENV = "EVERMATTER_UPGRADE_DIR"
REPOSITORY_ENV = "EVERMATTER_REPOSITORY"
KEY_RETENTION_VALUES_ENV = "EVERMATTER_KEY_RETENTION_VALUES"
# The scheduler CronJobs the verify step proves unsuspended, and the
# StorageClass the platform's volumes need.
SCHEDULER_CRONJOBS = (
    "exomem-hosted-scheduler-exomem-access-delivery",
    "exomem-hosted-scheduler-exomem-reconcile",
)
STORAGE_CLASS = "exomem-cloud-encrypted"
IMAGE_ADMISSION_PROFILE = "infra/helm/platform/files/image-admission-v1.json"
# The API group and resource of each object that a cell write reaches. These are Kubernetes' fixed API
# names, so a webhook rule can be matched against them without a tenant-defined list.
CELL_WRITE_RESOURCES = (("", "pods"), ("apps", "statefulsets"), ("batch", "jobs"))
# Kyverno rewrites its webhook rules some seconds after the policies change, so the check polls within this bound.
WEBHOOK_REWRITE_SECONDS = 120.0
WEBHOOK_POLL_SECONDS = 5.0
# The namespace the qualification record and the repository set live in (infra/image-admission).
RELEASE_POLICY_NAMESPACE = "exomem-release-policy"


class Stop(Exception):
    """The command ends here, before or at the step it names."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(message)
        self.step, self.message = step, message


@dataclass(frozen=True)
class Completed:
    returncode: int
    stdout: str = ""
    stderr: str = ""


Runner = Callable[[list[str], Path | None, str | None], Completed]


def subprocess_runner(argv: list[str], cwd: Path | None = None, stdin: str | None = None) -> Completed:
    result = subprocess.run(argv, cwd=cwd, input=stdin, capture_output=True, text=True, check=False)
    return Completed(result.returncode, result.stdout, result.stderr)


@dataclass(frozen=True)
class Settings:
    values: Path
    upgrade_dir: Path
    repository: str
    timeout: str
    # Task 1.5 of make-cloud-cells-operator-resistant: the render of `cellctl.keyRetentionSources`,
    # which Helm must read after the private values to replace the list.
    retention_values: Path | None = None

    @classmethod
    def from_env(cls, env: dict[str, str], timeout: str) -> Settings:
        try:
            values, upgrade_dir = (operator_setting(env, name) for name in (PLATFORM_VALUES_ENV, UPGRADE_DIR_ENV))
            repository = operator_setting(env, REPOSITORY_ENV)
            retention_values = operator_setting(env, KEY_RETENTION_VALUES_ENV)
            operator_setting(env, SCHEMA_DSN_ENV)  # refuse a conflicting DSN before the review starts
        except SettingConflict as conflict:
            raise Stop("settings", str(conflict)) from conflict
        missing = [name for name, value in ((PLATFORM_VALUES_ENV, values), (UPGRADE_DIR_ENV, upgrade_dir)) if not value]
        if missing:
            raise Stop("settings", f"set {', '.join(missing)} (see docs/runbooks/cloud-platform-deploy.md)")
        return cls(
            values=Path(values),
            upgrade_dir=Path(upgrade_dir),
            repository=repository or DEFAULT_REPOSITORY,
            timeout=timeout,
            retention_values=Path(retention_values) if retention_values else None,
        )


def parse_release(tag: str) -> tuple[int, int, int] | None:
    parts = tag.removeprefix("v").split(".")
    if len(parts) != 3 or not all(part.isdecimal() for part in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


def run(runner: Runner, step: str, argv: list[str], *, cwd: Path | None = None,
        stdin: str | None = None) -> Completed:
    result = runner(argv, cwd, stdin)
    if result.returncode != 0:
        raise Stop(step, f"`{' '.join(argv[:3])} ...` failed: {result.stderr.strip() or result.stdout.strip()}")
    return result


def export_tag(runner: Runner, tag: str, destination: Path) -> None:
    """A clean checkout of the tag under the private upgrade directory."""
    if runner(["git", "rev-parse", "--verify", f"{tag}^{{commit}}"], ROOT, None).returncode != 0:
        run(runner, "checkout", ["git", "fetch", "origin", "tag", tag], cwd=ROOT)
        if runner(["git", "rev-parse", "--verify", f"{tag}^{{commit}}"], ROOT, None).returncode != 0:
            raise Stop("checkout", f"no such tag {tag}")
    # Only this command's own export lives under the upgrade directory.
    if destination.exists():
        shutil.rmtree(destination)
        runner(["git", "worktree", "prune"], ROOT, None)
    run(runner, "checkout",
        ["git", "worktree", "add", "--detach", str(destination), tag], cwd=ROOT)


def helm_chart(checkout: Path) -> Path:
    return checkout / "infra/helm/platform"


def helm_args(settings: Settings, checkout: Path) -> list[str]:
    retention = ["--values", str(settings.retention_values)] if settings.retention_values else []
    return [RELEASE, str(helm_chart(checkout)), "--namespace", PLATFORM_NAMESPACE,
            "--values", str(settings.values), *retention]


def render(runner: Runner, step: str, settings: Settings, checkout: Path,
           extra: list[str]) -> str:
    return run(runner, step, ["helm", "template", *helm_args(settings, checkout), *extra]).stdout


def manifest_objects(manifest: str) -> dict[tuple[str, str, str], dict]:
    """Every rendered object by (kind, namespace, name)."""
    objects = {}
    for document in yaml.safe_load_all(manifest):
        if not isinstance(document, dict) or not document.get("kind"):
            continue
        meta = document.get("metadata") or {}
        objects[(document["kind"], str(meta.get("namespace") or ""), str(meta.get("name") or ""))] = document
    return objects


def pod_template(document: dict) -> dict | None:
    spec = document.get("spec") or {}
    if document.get("kind") == "CronJob":
        spec = ((spec.get("jobTemplate") or {}).get("spec") or {})
    template = ((spec.get("template") or {}).get("spec"))
    return template if isinstance(template, dict) else None


def check_csi_manifest(runner: Runner, manifest: str, checkout: Path) -> None:
    """Run the release's policy on the CSI workloads in the effective render."""
    objects = manifest_objects(manifest)
    workloads = []
    for kind, component in (("Deployment", "controller"), ("DaemonSet", "node")):
        name = f"{RELEASE}-hcloud-csi-{component}"
        document = objects.get((kind, PLATFORM_NAMESPACE, name))
        if document is None:
            raise Stop("render", f"{kind}/{name} is missing; restore the CSI workload in the Helm values")
        workloads.append(document)
    chart = helm_chart(checkout)
    try:
        run(runner, "render", [
            "conftest", "test", "--parser", "yaml", "--no-color", "--show-builtin-errors",
            "--policy", str(checkout / "infra/policy"),
            "--data", str(chart / "Chart.yaml"),
            "--data", str(chart / "values.yaml"), "-",
        ], stdin=yaml.safe_dump_all(workloads))
    except FileNotFoundError as error:
        raise Stop("render", "install the Conftest version in infra/tool-versions.env "
                   "on the upgrade machine") from error


def verify_csi_node_rollout(runner: Runner) -> None:
    kubectl = ["kubectl", "--namespace", PLATFORM_NAMESPACE]
    run(runner, "verify", [*kubectl, "rollout", "status", CSI_NODE, "--timeout", VERIFY_TIMEOUT])
    try:
        status = json.loads(run(runner, "verify", [*kubectl, "get", CSI_NODE, "-o", "json"]).stdout)["status"]
        # The API omits a count that is zero, so a missing count reads as zero.
        desired, updated, ready = (int(status.get(field, 0)) for field in
                                   ("desiredNumberScheduled", "updatedNumberScheduled", "numberReady"))
    except (ValueError, KeyError, TypeError) as error:
        raise Stop("verify", "CSI node rollout status is incomplete; read the DaemonSet status again") from error
    if desired == 0:
        raise Stop("verify", "CSI node driver has no scheduled pods; check its node selector and affinity")
    if updated != desired or ready != desired:
        raise Stop("verify", "CSI node driver is not ready on all scheduled nodes")


def webhook_rule_selects(rule: dict, group: str, resource: str) -> bool:
    """Whether a webhook rule selects `resource` itself in API group `group`, as the API server matches it:
    `*` covers every resource but no subresource, `*/*` covers both, and a rule such as `policies/*` covers
    subresources only."""
    return (any(name in (group, "*") for name in rule.get("apiGroups") or ())
            and any(name in (resource, "*", "*/*") for name in rule.get("resources") or ()))


@dataclass(frozen=True)
class PerCellLabels:
    """What the release's cell label render says about label values that differ between cells."""

    cell_keys: frozenset[str]  # keys whose value is a cell ID, or a name that contains one
    arbitrary_keys: frozenset[str]  # keys whose value a Kubernetes controller picks
    cell_id: re.Pattern[str]  # the shape of a cell ID, from cellctl


def cell_write_label_sets(runner: Runner, checkout: Path, step: str = "verify") -> dict:
    """The label sets a cell write can carry, rendered by the release's own cellctl (`cell_labels` holds
    the enumeration of cell writes): every object and pod template's labels, and each cell namespace's
    labels plus the `kubernetes.io/metadata.name` label the API server matches on during admission.

    `per_cell` is what the render says about label values that differ between cells, or None when the
    release's cellctl prints no such field. `step` names the command step that a failure stops."""
    result = run(runner, step,
                 ["uv", "run", "--frozen", "python", "-m", "cellctl.cell_labels"],
                 cwd=checkout / "infra/cellctl")
    try:
        rendered = json.loads(result.stdout)
        objects = [entry["labels"] for entry in rendered["objects"]]
        namespaces = [{**entry["labels"], "kubernetes.io/metadata.name": entry["name"]}
                      for entry in rendered["namespaces"]]
        per_cell = None if "per_cell_label_keys" not in rendered else PerCellLabels(
            cell_keys=frozenset({*rendered["per_cell_label_keys"], "kubernetes.io/metadata.name"}),
            arbitrary_keys=frozenset(rendered["arbitrary_label_keys"]),
            cell_id=re.compile(rendered["cell_id_pattern"]))
    except (ValueError, KeyError, TypeError, re.error) as error:
        raise Stop(step, "the cell label render is incomplete; run the cellctl manifest render again") from error
    return {"objects": objects, "namespaces": namespaces, "per_cell": per_cell}


def selector_matches(
    selector: dict | None, labels: dict, step: str,
    cell_may_carry: Callable[[str, Sequence[str]], bool] = lambda key, values: False,
    cell_may_differ: Callable[[str], bool] = lambda key: False,
) -> bool:
    """A `metav1.LabelSelector` as the API server evaluates it: `matchLabels` and `matchExpressions`
    are ANDed, an absent or empty selector matches every object, and an expression with no string
    key, or an operator outside the four the API accepts, stops the command at `step`. It is the one
    evaluator for both callers: exact on `labels` alone, and widened by the two hooks where `labels`
    is one sample of many (see `label_selector_matches`). `cell_may_carry` says whether another
    cell's value could satisfy a pinned value of a key, `cell_may_differ` whether another cell's
    value could differ from the sample's."""
    if not selector:
        return True
    for key, value in (selector.get("matchLabels") or {}).items():
        if labels.get(key) != value and not cell_may_carry(key, [value]):
            return False
    for expression in selector.get("matchExpressions") or ():
        key, values, operator = expression.get("key"), expression.get("values") or (), expression.get("operator")
        if operator not in ("In", "NotIn", "Exists", "DoesNotExist"):
            raise Stop(step, f"a selector uses the unknown operator {operator}")
        if not isinstance(key, str) or not key:
            raise Stop(step, "a selector expression names no label key")
        if (operator == "In" and labels.get(key) not in values and not cell_may_carry(key, values)
                or operator == "NotIn" and labels.get(key) in values and not cell_may_differ(key)
                or operator == "Exists" and key not in labels
                or operator == "DoesNotExist" and key in labels):
            return False
    return True


def label_selector_matches(selector: dict | None, labels: dict, per_cell: PerCellLabels | None) -> bool:
    """A webhook selector against one sample cell's label set, widened for the cells it stands for.

    `labels` is one sample cell's label set, so its value of a per-cell key stands for any cell's value, the same
    conservative stance as for CEL matchConditions. A `matchLabels` or `In` term on such a key counts when a listed
    value could be a cell's: it contains a cell ID, or a Kubernetes controller picks the key's value. A `NotIn`
    term on such a key counts, since another cell carries another value. `Exists` and `DoesNotExist` read presence
    only. `per_cell` is None for a release whose cellctl does not say which keys differ per cell: every comparison
    on a key the sample carries then counts, never exact values, or a webhook pinned to one cell would pass the
    check on exactly that release."""

    def cell_may_carry(key: str, values: Sequence[str]) -> bool:
        if key not in labels:
            return False
        if per_cell is None or key in per_cell.arbitrary_keys:
            return True
        return key in per_cell.cell_keys and any(per_cell.cell_id.search(value) for value in values)

    def cell_may_differ(key: str) -> bool:
        return key in labels and (per_cell is None or key in per_cell.cell_keys | per_cell.arbitrary_keys)

    return selector_matches(selector, labels, "verify", cell_may_carry, cell_may_differ)


def webhook_stops_cell_writes(hook: dict, label_sets: dict) -> bool:
    """Whether a Kyverno webhook can stop a cell write while Kyverno is down: its failurePolicy is Fail
    (admissionregistration/v1 reads an absent failurePolicy as Fail, and `Ignore` can never stop a write)
    and its objectSelector and namespaceSelector each match labels a cell object or namespace carries.
    matchConditions are CEL and cannot be evaluated here, so a webhook whose selectors match still counts."""
    if hook.get("failurePolicy") == "Ignore":
        return False
    per_cell = label_sets["per_cell"]
    return (any(label_selector_matches(hook.get("objectSelector"), labels, per_cell)
                for labels in label_sets["objects"])
            and any(label_selector_matches(hook.get("namespaceSelector"), labels, per_cell)
                    for labels in label_sets["namespaces"]))


def cell_write_webhook_rules(runner: Runner, profile: dict, label_sets: dict) -> list[str]:
    """Each rule of Kyverno's own webhooks (the names in the image admission profile) that can stop a cell write."""
    listed = run(runner, "verify", ["kubectl", "get", "validatingwebhookconfigurations,mutatingwebhookconfigurations",
                                    "-o", "json", "--request-timeout=10s"]).stdout
    own = {(hook["kind"], hook["name"]) for hook in profile["webhooks"]}
    try:
        configurations = [item for item in json.loads(listed)["items"]
                          if (item["kind"], item["metadata"]["name"]) in own]
    except (ValueError, KeyError, TypeError) as error:
        raise Stop("verify", "the webhook configuration list is incomplete; "
                             "run `kubectl get validatingwebhookconfigurations,mutatingwebhookconfigurations` again") from error
    return [f"{item['metadata']['name']} webhook {hook.get('name', '?')} selects {group or 'core'}/{resource}"
            for item in configurations for hook in item.get("webhooks") or ()
            if webhook_stops_cell_writes(hook, label_sets)
            for rule in hook.get("rules") or () for group, resource in CELL_WRITE_RESOURCES
            if webhook_rule_selects(rule, group, resource)]


def verify_cell_writes_need_no_verifier(runner: Runner, checkout: Path, render_runner: Runner | None = None,
                                        label_sets: dict | None = None) -> None:
    """With the independent image floor the API server's own policies admit a cell write, so no rule of
    Kyverno's may be able to stop a cell Pod, StatefulSet or Job. A webhook that stays registered fails
    closed when Kyverno or its registry is down, and then every cell create and upgrade stops.

    `render_runner` runs the cell label render (it needs `uv` in the checkout's cellctl project, which a
    sandboxed kubectl runner does not have); it defaults to `runner` in production. `label_sets` is the render
    that the upgrade took before it applied anything; without it the render runs here."""
    profile = json.loads((checkout / IMAGE_ADMISSION_PROFILE).read_text(encoding="utf-8"))
    if label_sets is None:
        label_sets = cell_write_label_sets(render_runner or runner, checkout)
    deadline = time.monotonic() + WEBHOOK_REWRITE_SECONDS
    while rules := cell_write_webhook_rules(runner, profile, label_sets):
        if time.monotonic() >= deadline:
            raise Stop("verify", "Kyverno still has webhook rules that can stop cell workloads: " + "; ".join(rules) + ". "
                                 "A Ready Kyverno removes them: wait until deployment/kyverno-admission-controller "
                                 "is Ready in the namespace that kyverno.namespaceOverride names, then rerun the "
                                 "upgrade. A rule that stays while Kyverno is Ready is a defect: do not start a "
                                 "cell create or upgrade until it is fixed.")
        time.sleep(WEBHOOK_POLL_SECONDS)


def diff_manifests(live: str, new: str) -> list[str]:
    """The added, removed and changed objects, and every workload whose pod
    template changed, for the operator's eyes."""
    before, after = manifest_objects(live), manifest_objects(new)
    lines = []
    for key in sorted(before.keys() | after.keys()):
        kind, namespace, name = key
        label = f"{kind} {namespace + '/' if namespace else ''}{name}"
        if key not in before:
            lines.append(f"added: {label}")
        elif key not in after:
            lines.append(f"removed: {label}")
        elif before[key] != after[key]:
            if pod_template(before[key]) is not None and pod_template(before[key]) != pod_template(after[key]):
                lines.append(f"changed (pod template): {label}")
            else:
                lines.append(f"changed: {label}")
    return lines


def _admission_spec(document: dict) -> dict:
    """Compare the policy as stored by Kubernetes, including its equivalent defaults."""
    spec = document["spec"]
    match = spec.get("matchConstraints") or spec.get("matchResources")
    if match is not None:
        for field in ("namespaceSelector", "objectSelector"):
            if match.get(field) == {}:
                del match[field]
        if match.get("matchPolicy") == "Equivalent":
            del match["matchPolicy"]
        for rule in match.get("resourceRules", ()):
            if rule.get("scope") == "*":
                del rule["scope"]
    return spec


def cellctl_env_value(manifest: str, name: str) -> str | None:
    deployment = manifest_objects(manifest).get(("Deployment", CLOUD_NAMESPACE, "cellctl"), {})
    pod = pod_template(deployment) or {}
    return next((item.get("value") for container in pod.get("containers", ()) if container["name"] == "cellctl"
                 for item in container.get("env", ()) if item["name"] == name), None)


def configured_cell_image_floor(manifest: str) -> str | None:
    return cellctl_env_value(manifest, "CELLCTL_MINIMUM_QUALIFIED_RELEASE")


def release_verifier_job(manifest: str) -> dict | None:
    """The rendered release-verifier CronJob, or None when the release does not render it."""
    return next((document for (kind, _namespace, name), document in manifest_objects(manifest).items()
                 if kind == "CronJob" and name == "release-verifier"), None)


def review_release_verifier_repositories(runner: Runner, step: str, verifier: dict) -> None:
    """`cellimagerepositoryset/current` must list every repository the rendered verifier checks. The set is
    admin-applied like the record: the deploy identity cannot widen it, so the upgrade proves it in place."""
    pod = pod_template(verifier) or {}
    args = next((container.get("args") or () for container in pod.get("containers", ())
                 if container["name"] == "release-verifier"), ())
    required = [arg.removeprefix("--repository=").partition("=")[0] for arg in args
                if arg.startswith("--repository=")]
    remedy = ("apply the repository list as in the runbook's `Start the release verifier` step "
              "(docs/runbooks/cloud-platform-deploy.md)")
    listed = runner(["kubectl", "get", "cellimagerepositoryset/current", "-n", RELEASE_POLICY_NAMESPACE,
                     "-o", "json", "--request-timeout=5s"], None, None)
    if listed.returncode != 0:
        if "not found" in listed.stderr.lower():
            raise Stop(step, f"cellimagerepositoryset/current is missing; {remedy}")
        # A wrong stop costs one operator rerun; a missed check would let an unlimited verifier
        # append any image.
        raise Stop(step, "could not read cellimagerepositoryset/current "
                         f"({listed.stderr.strip() or listed.stdout.strip()}); fix the cause and rerun the upgrade")
    try:
        repositories = json.loads(listed.stdout)["spec"]["repositories"]
    except (ValueError, KeyError, TypeError) as error:
        raise Stop(step, "cellimagerepositoryset/current is unreadable; read the object again") from error
    missing = [repository for repository in required if repository not in repositories]
    if missing:
        raise Stop(step, f"cellimagerepositoryset/current does not list {', '.join(missing)}; {remedy}")


def review_admission_files(runner: Runner, step: str, directory: Path, filenames: list[str]) -> None:
    """The live admission policies and bindings named by `filenames` must equal the release's copies."""
    for filename in filenames:
        for expected in yaml.safe_load_all((directory / filename).read_text(encoding="utf-8")):
            name, kind = expected["metadata"]["name"], expected["kind"]
            if kind not in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"):
                continue
            command = ["kubectl", "get", kind, name, "-o", "json", "--request-timeout=5s"]
            actual = json.loads(run(runner, step, command).stdout)
            if _admission_spec(actual) != _admission_spec(expected):
                raise Stop(step, f"The live {kind} {name} differs from the release's qualification policy.")
            if kind == "ValidatingAdmissionPolicy":
                status = actual.get("status", {})
                checking = status.get("typeChecking")
                if (status.get("observedGeneration") != actual["metadata"].get("generation")
                        or checking is None or checking.get("expressionWarnings")):
                    raise Stop(step, f"The API server has not accepted the current {name} policy.")


def review_release_verifier(runner: Runner, checkout: Path, step: str, verifier: dict) -> None:
    """The verifier's repository policy and binding are admin-applied by hand, like the record, and its
    repository set must list every repository it checks — a limit the deploy identity cannot widen."""
    directory = checkout / "infra/image-admission"
    review_admission_files(runner, step, directory,
                           ["release-verifier-policy.yaml", "release-verifier-policy-binding.yaml"])
    review_release_verifier_repositories(runner, step, verifier)


def review_cell_image_qualification(runner: Runner, checkout: Path, minimum: str, rendered: str | None = None) -> None:
    step = "cell-image-qualification"
    directory = checkout / "infra/image-admission"
    filenames = ["qualification-record.yaml", "workload-qualification.yaml", "workload-qualification-bindings.yaml"]
    verifier = release_verifier_job(rendered) if rendered is not None else None
    review_admission_files(runner, step, directory, filenames)
    record = json.loads(run(runner, step, [
        "kubectl", "get", "cellimagequalification/current", "-n", RELEASE_POLICY_NAMESPACE,
        "-o", "json", "--request-timeout=5s",
    ]).stdout)
    floor = parse_release("v" + str(record["spec"].get("floor", "")))
    required = parse_release("v" + minimum)
    if required is None or floor is None or floor < required or not record["spec"].get("images"):
        raise Stop(step, "The installed cell image qualification record does not satisfy the requested floor.")
    # Under the backup retention floor admission pins a credential holder's command, not its environment or mounts.
    # Only the chart's closed pod templates contain injected code there, and the chart leaves them off by default,
    # so a release that renders them off, a forward upgrade or a rollback alike, would reopen that gap.
    if (rendered is not None and record["spec"].get("backupRetentionFloor")
            and cellctl_env_value(rendered, "CELLCTL_ENFORCE_POD_TEMPLATES") != "true"):
        raise Stop(step, "The live record sets the backup retention floor, so the release must render "
                         "cellOperations.enforcePodTemplates on.")
    if verifier is not None:
        review_release_verifier(runner, checkout, step, verifier)
    print(f"review: independent cell image qualification is installed at floor {record['spec']['floor']}")


def review_cellctl_seccomp_node(runner: Runner, manifest: str) -> None:
    """With cellctl on the Localhost profile, a Ready, schedulable node must match the Pod's whole nodeSelector.

    The chart adds the profile's digest label and amd64 to that selector, and the k3s role labels a node once it
    has installed the file. Without a match the Recreate rollout removes the running cellctl and leaves its
    replacement Pending. The check reads the selector from the render, so it holds no copy of the chart's rule."""
    step = "cellctl-seccomp"
    deployment = manifest_objects(manifest).get(("Deployment", CLOUD_NAMESPACE, "cellctl"), {})
    template = pod_template(deployment) or {}
    profile = (template.get("securityContext") or {}).get("seccompProfile") or {}
    if profile.get("type") != "Localhost":
        return
    selector = ",".join(f"{key}={value}" for key, value in sorted((template.get("nodeSelector") or {}).items()))
    listed = run(runner, step, ["kubectl", "get", "nodes", "-l", selector, "-o", "json", "--request-timeout=5s"]).stdout
    try:
        nodes = json.loads(listed)["items"]
        ready = [node for node in nodes if not (node.get("spec") or {}).get("unschedulable") and any(
            condition.get("type") == "Ready" and condition.get("status") == "True"
            for condition in node["status"]["conditions"])]
    except (ValueError, KeyError, TypeError) as error:
        raise Stop(step, "the node list is incomplete; run `kubectl get nodes` again") from error
    if not ready:
        raise Stop(step, f"cellctl.seccompProfile is Localhost but no Ready, schedulable node matches {selector}; "
                         "run the k3s role with --tags cellctl_seccomp, then rerun the upgrade")
    print(f"review: {len(ready)} Ready node(s) match cellctl's nodeSelector, its seccomp profile included")


def live_release_tag(runner: Runner) -> str | None | bool:
    """The tag this command last upgraded to, from the release description.

    None when no live release exists, False when one does but its description
    does not name the tag -- a platform this command has not upgraded yet."""
    result = runner(["helm", "status", RELEASE, "--namespace", PLATFORM_NAMESPACE, "-o", "json"], None, None)
    if result.returncode != 0:
        return None
    try:
        description = (json.loads(result.stdout).get("info") or {}).get("description") or ""
    except ValueError:
        return False
    match = re.fullmatch(rf"{RELEASE_DESCRIPTION_PREFIX}(v?\d+\.\d+\.\d+)", description.strip())
    return match.group(1) if match else False


def schema_check(runner: Runner, env: dict[str, str], checkout: Path) -> str:
    """Run the tag's column check locally with a DSN, otherwise inside the running cellctl pod."""
    package = checkout / "infra/cellctl/src/cellctl"
    if not (package / "schema_check.py").exists():
        return "skipped: the release predates cellctl's schema check"
    try:
        dsn_variable = operator_setting_name(env, SCHEMA_DSN_ENV)
    except SettingConflict as conflict:
        raise Stop("settings", str(conflict)) from conflict
    if dsn_variable:
        # The check reads the DSN from the variable that holds it, whichever of the two names that is.
        run(runner, "schema-check",
            ["uv", "run", "--frozen", "python", "-m", "cellctl.schema_check", "--dsn-env", dsn_variable],
            cwd=checkout / "infra/cellctl")
        return f"the release's schema check passed against {dsn_variable}"
    else:
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as source:
            source.add(package, arcname="cellctl")
            # cellctl imports the cell names from the key custodian package, which a pod
            # whose image predates that package does not hold. An older tag has none.
            custodian = checkout / "infra/key-custodian/src/keycustodian"
            if custodian.is_dir():
                source.add(custodian, arcname="keycustodian")
        # The runner carries text stdin; base64 preserves the tag's archive through kubectl without a shell.
        bootstrap = """\
import base64, io, os, subprocess, sys, tarfile, tempfile
with tempfile.TemporaryDirectory(prefix="cellctl-schema-", dir="/tmp") as scratch:
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(sys.stdin.buffer.read())), mode="r:gz") as source:
        source.extractall(scratch, filter="data")
    result = subprocess.run(
        [sys.executable, "-m", "cellctl.schema_check", "--dsn-env", "CELLCTL_DATABASE_DSN"],
        cwd=scratch, env={**os.environ, "PYTHONPATH": scratch}, check=False)
sys.exit(result.returncode)
"""
        run(runner, "schema-check",
            ["kubectl", "--namespace", CLOUD_NAMESPACE, "exec", "-i", "deploy/cellctl", "--",
             "/opt/cellctl/bin/python", "-c", bootstrap],
            stdin=base64.b64encode(archive.getvalue()).decode("ascii"))
    return "the release's schema check passed in the cellctl pod"


def secret_contract_changed(runner: Runner, live_tag: str, tag: str) -> list[str]:
    diff = runner(["git", "diff", "--name-only", live_tag, tag, "--", "infra/contracts/"],
                  ROOT, None)
    if diff.returncode != 0:
        raise Stop("secret-contract", f"cannot compare the secret contracts between {live_tag} and {tag}")
    return [path for path in diff.stdout.splitlines() if SECRET_CONTRACT_RE.match(path)]


def barriers_between(barriers: list[dict], live: tuple[int, int, int] | None,
                     tag: tuple[int, int, int]) -> list[dict]:
    """Every entry, of either scope, after the live release and at or below the tag."""
    entries = []
    for entry in barriers:
        version = parse_release(str(entry.get("version", "")))
        if version is None or version > tag or (live is not None and version <= live):
            continue
        entries.append(entry)
    return entries


def all_crossed_up_to(barriers: list[dict], tag: tuple[int, int, int]) -> list[str]:
    return sorted(entry["id"] for entry in barriers
                  if (v := parse_release(str(entry.get("version", "")))) is not None and v <= tag)


def gh_api(runner: Runner, step: str, argv: list[str]) -> str:
    return run(runner, step, argv).stdout


def newest_platform_deployment(runner: Runner, repository: str) -> dict | None:
    """The newest successful platform Deployment's payload, or None."""
    deployments = json.loads(gh_api(
        runner, "deployment-record",
        ["gh", "api", f"repos/{repository}/deployments?environment={PLATFORM_ENVIRONMENT}&per_page=20"]))
    for deployment in deployments:
        statuses = json.loads(gh_api(
            runner, "deployment-record",
            ["gh", "api", f"repos/{repository}/deployments/{deployment['id']}/statuses?per_page=1"]))
        if statuses and statuses[0].get("state") == "success":
            detail = json.loads(gh_api(
                runner, "deployment-record",
                ["gh", "api", f"repos/{repository}/deployments/{deployment['id']}"]))
            payload = detail.get("payload") or {}
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload or "{}")
                except json.JSONDecodeError as error:
                    raise Stop("deployment-record",
                               f"the newest platform Deployment's payload is not JSON: {error}") from error
            return payload if isinstance(payload, dict) else {}
    if len(deployments) >= 20:
        # More unsuccessful records than one read covers: an older success may
        # exist, so the record fails visibly rather than reading it as absent.
        raise Stop("deployment-record", "more than 20 platform Deployments without a success")
    return None


def record_deployment(runner: Runner, settings: Settings, tag: str,
                      crossed: list[str], state: str) -> None:
    body = json.dumps({
        "ref": tag, "environment": PLATFORM_ENVIRONMENT,
        "auto_merge": False, "required_contexts": [],
        "payload": {"barriers_crossed": crossed},
        "description": "Platform upgrade",
    })
    result = run(runner, "deployment-record",
                 ["gh", "api", f"repos/{settings.repository}/deployments", "--input", "-"],
                 stdin=body)
    deployment_id = json.loads(result.stdout)["id"]
    gh_api(runner, "deployment-record",
           ["gh", "api", f"repos/{settings.repository}/deployments/{deployment_id}/statuses",
            "-f", f"state={state}"])


def platform_upgrade(argv: list[str], env: dict[str, str], runner: Runner) -> int:
    try:
        return _platform_upgrade(argv, env, runner)
    except Stop as error:
        print(f"{error.step}: {error.message}", file=sys.stderr)
        return 1


def _platform_upgrade(argv: list[str], env: dict[str, str], runner: Runner) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tag", help="release tag to upgrade to, for example v0.175.0")
    parser.add_argument("--crossed", action="append", default=[], metavar="ID",
                        help="an open barrier (at or below the tag, not yet recorded) that this "
                             "upgrade records as crossed; mandatory for platform entries, "
                             "optional for cell entries")
    parser.add_argument("--from", dest="from_tag", metavar="TAG",
                        help="the release the platform runs, when the release description does not say")
    parser.add_argument("--timeout", default="10m", help="helm upgrade --timeout (default 10m)")
    args = parser.parse_args(argv)

    if parse_release(args.tag) is None:
        raise Stop("settings", f"{args.tag}: not a release tag")
    if args.from_tag and parse_release(args.from_tag) is None:
        raise Stop("settings", f"--from {args.from_tag}: not a release tag")
    settings = Settings.from_env(env, args.timeout)
    if settings.retention_values is None:
        # Optional: an upgrade never waits on the render, but the operator learns what skipping it costs.
        print(f"warning: {KEY_RETENTION_VALUES_ENV} is unset, so a cell deleted before the next upgrade with the "
              "rendered key retention sources gets no key-expiry date", file=sys.stderr)
    if settings.upgrade_dir.resolve().is_relative_to(ROOT):
        # Name the variable that holds the path, which is the earlier name when the operator still uses it.
        raise Stop("settings", f"{operator_setting_name(env, UPGRADE_DIR_ENV)} must be outside the repository: "
                               "the renders it holds carry the private values")
    settings.upgrade_dir.mkdir(parents=True, exist_ok=True)
    checkout = settings.upgrade_dir / "checkout"

    # --- The machine review: every failure below stops before any change. ---
    print("review: exporting the tag and building the chart")
    export_tag(runner, args.tag, checkout)
    run(runner, "dependencies",
        ["uv", "run", "--frozen", "python", "infra/scripts/helm_dependencies.py", "infra/helm/platform"],
        cwd=checkout)

    print("review: rendering the release")
    new_manifest = render(runner, "render", settings, checkout, ["--no-hooks"])
    check_csi_manifest(runner, new_manifest, checkout)
    (settings.upgrade_dir / "new.yaml").write_text(new_manifest, encoding="utf-8")

    print("review: diffing against the live release")
    described = live_release_tag(runner)
    live_tag = args.from_tag or (described if isinstance(described, str) else None)
    manifest = runner(["helm", "get", "manifest", RELEASE, "--namespace", PLATFORM_NAMESPACE], None, None)
    live_exists = manifest.returncode == 0
    if (live_exists or described is False) and not isinstance(described, str) and not args.from_tag:
        raise Stop("from", "a live release exists but its tag cannot be read; "
                           "pass --from <tag> (this command writes it on every upgrade)")
    if isinstance(described, str) and args.from_tag and described != args.from_tag:
        print(f"  note: the release description says {described}; --from says {args.from_tag}")
    if live_tag is None:
        print("  no live release found; first install")
    if live_exists:
        (settings.upgrade_dir / "live.yaml").write_text(manifest.stdout, encoding="utf-8")
        for line in diff_manifests(manifest.stdout, new_manifest):
            print(f"  {line}")
    elif live_tag is not None:
        raise Stop("review", f"live release is {live_tag} but `helm get manifest` failed")

    post_renderer = checkout / "infra/helm/platform/reservation-post-renderer.py"
    post_renderer_args = ["--post-renderer", str(post_renderer)] if post_renderer.exists() else []

    minimum = configured_cell_image_floor(new_manifest)
    if minimum:
        review_cell_image_qualification(runner, checkout, minimum, new_manifest)
    elif live_exists and configured_cell_image_floor(manifest.stdout):
        raise Stop("cell-image-qualification", "Keep independent cell image qualification in the rendered release.")
    elif (verifier := release_verifier_job(new_manifest)) is not None:
        # The verifier's repository limit is admin-applied like the record, so the upgrade proves it
        # whenever the release renders the CronJob — a floor need not be configured for that.
        review_release_verifier(runner, checkout, "cell-image-qualification", verifier)
    review_cellctl_seccomp_node(runner, new_manifest)
    # The render runs the tag's own cellctl, which an older tag may lack: it must fail here, before any change,
    # not after helm has applied the release. The post-apply webhook check reads these label sets.
    cell_labels = None
    if minimum:
        print("review: rendering the label sets of the cell writes")
        cell_labels = cell_write_label_sets(runner, checkout, "review")
    print("review: server-side dry run")
    dry_run = run(runner, "dry-run",
                  ["helm", "upgrade", "--install", *helm_args(settings, checkout),
                   "--dry-run=server", *post_renderer_args])
    (settings.upgrade_dir / "dry-run.yaml").write_text(dry_run.stdout, encoding="utf-8")

    print(f"review: schema check — {schema_check(runner, env, checkout)}")

    live_version = parse_release(live_tag) if live_tag else None
    target_version = parse_release(args.tag)
    assert target_version is not None  # parse_args already refuses a bad tag
    if live_version is not None and target_version < live_version:
        raise Stop("settings", f"{args.tag} is older than the live release {live_tag}; "
                               "the platform does not downgrade")
    barriers = json.loads((checkout / "infra/contracts/upgrade-barriers-v1.json").read_text())["barriers"]
    # A barrier is open when it lies after the live release and at or below the
    # tag, or when it is at or below the tag and the newest successful record
    # lacks it. The record keeps a barrier open after a failed verify or a
    # skipped cell entry, so a rerun can still record it.
    # The live range always counts, so a record that runs ahead of the platform
    # (a wrong manual record, a Helm rollback) cannot hide a barrier.
    previous = newest_platform_deployment(runner, settings.repository)
    in_range = barriers_between(barriers, live_version, target_version) if live_tag else []
    open_entries = list(in_range)
    if previous is not None:
        recorded = previous.get("barriers_crossed")
        if not isinstance(recorded, list):
            raise Stop("deployment-record", "the newest platform Deployment has no barriers_crossed list")
        open_entries += [entry for entry in barriers
                         if (v := parse_release(str(entry.get("version", "")))) is not None
                         and v <= target_version and entry["id"] not in recorded
                         and entry not in in_range]
    # Platform entries are mandatory here; cell entries are optional
    # --crossed values that only the record can carry.
    due = [entry for entry in open_entries if entry.get("scope") == "platform"]
    recordable = [entry for entry in open_entries if entry.get("scope") != "platform"]
    if live_tag:
        changed = secret_contract_changed(runner, live_tag, args.tag)
        if changed and not due:
            raise Stop("secret-contract",
                       f"secret contract changed between {live_tag} and {args.tag} "
                       f"({', '.join(changed)}) with no platform barrier entry")

    if due or recordable:
        print("review: barriers at or below the tag that the platform has not recorded:")
        for entry in due:
            print(f"  {entry['id']} ({entry['kind']}): {entry.get('summary', '')}")
        for entry in recordable:
            print(f"  {entry['id']} ({entry.get('scope', '?')}, {entry['kind']}): "
                  f"{entry.get('summary', '')}")
    crossed = set(args.crossed)
    missing = [entry["id"] for entry in due if entry["id"] not in crossed]
    if missing:
        raise Stop("barriers", f"uncrossed platform barriers: {', '.join(missing)} — "
                               "do each runbook step, then pass --crossed <id>")
    extra = crossed - {entry["id"] for entry in (*due, *recordable)}
    if extra:
        raise Stop("barriers", f"--crossed names no barrier that is open at this tag: "
                               f"{', '.join(sorted(extra))}")
    unrecorded = [entry["id"] for entry in recordable if entry["id"] not in crossed]
    if unrecorded:
        print(f"  note: {', '.join(unrecorded)} is a cell-scope barrier — not required here, "
              "but cloud-deploy stops until a platform upgrade records it with --crossed")
    # Any open one-way platform barrier drops --atomic. A fix-forward after a
    # failed one-way upgrade may name the target as --from, and an atomic
    # rollback would then return to the release before the crossing.
    one_way = any(entry["kind"] == "one-way" for entry in due)

    # --- The upgrade. ---
    print("upgrade: applying the namespaces")
    namespaces = render(runner, "upgrade", settings, checkout, ["--show-only", "templates/namespaces.yaml"])
    run(runner, "upgrade", ["kubectl", "apply", "-f", "-"], stdin=namespaces)

    upgrade_argv = ["helm", "upgrade", "--install", *helm_args(settings, checkout),
                    "--wait", "--timeout", settings.timeout,
                    "--description", f"{RELEASE_DESCRIPTION_PREFIX}{args.tag}",
                    *post_renderer_args]
    if minimum:
        rollback_mode = "no --atomic: preserve the independent cell image floor and controller gate"
    elif one_way:
        rollback_mode = "no --atomic: a one-way barrier was crossed"
    else:
        upgrade_argv.append("--atomic")
        rollback_mode = "--atomic"
    print(f"upgrade: {' '.join(upgrade_argv[:3])} ... ({rollback_mode})")
    try:
        run(runner, "upgrade", upgrade_argv)
        print("verify: waiting for the CSI node driver rollout")
        verify_csi_node_rollout(runner)
        print("verify: waiting for cellctl and the gateway")
        run(runner, "verify",
            ["kubectl", "--namespace", CLOUD_NAMESPACE, "wait", "--for=condition=Available",
             "deployment/cellctl", "deployment/exomem-cloud-gateway", "--timeout", VERIFY_TIMEOUT])
        print("verify: scheduler CronJobs and the encrypted storage class")
        cronjobs = run(runner, "verify",
                       ["kubectl", "--namespace", PLATFORM_NAMESPACE, "get", "cronjob",
                        *SCHEDULER_CRONJOBS,
                        "-o", "jsonpath={range .items[*]}{.metadata.name} "
                              "suspend={.spec.suspend}{\"\\n\"}{end}"])
        lines = [line.strip() for line in cronjobs.stdout.splitlines() if line.strip()]
        if len(lines) != len(SCHEDULER_CRONJOBS) or not all(
                line.endswith("suspend=false") for line in lines):
            raise Stop("verify", "a scheduler CronJob is missing or suspended: " + "; ".join(lines))
        run(runner, "verify", ["kubectl", "get", "storageclass", STORAGE_CLASS])
        if minimum:
            print("verify: no Kyverno webhook rule selects a cell Pod, StatefulSet or Job")
            verify_cell_writes_need_no_verifier(runner, checkout, label_sets=cell_labels)
    except Stop as error:
        print(f"{error.step}: {error.message}")
        try:
            record_deployment(runner, settings, args.tag,
                              list((previous or {}).get("barriers_crossed", [])), "failure")
            print(f"recorded a failed platform Deployment for {args.tag}")
        except Stop as record_error:
            print(f"the failure record itself failed: {record_error.message}")
        return 1

    # --- Record and dispatch. ---
    if previous is None:
        crossed_ids = all_crossed_up_to(barriers, target_version)
    else:
        crossed_ids = sorted(set(previous.get("barriers_crossed", [])) | set(args.crossed))
    record_deployment(runner, settings, args.tag, crossed_ids, "success")
    print(f"recorded the platform Deployment for {args.tag}")

    run(runner, "dispatch",
        ["gh", "workflow", "run", DEPLOY_WORKFLOW, "--ref", "main", "-R", settings.repository])
    print(f"dispatched {DEPLOY_WORKFLOW} on main")
    return 0


def main() -> int:
    try:
        os.umask(0o077)
        return platform_upgrade(sys.argv[1:], dict(os.environ), subprocess_runner)
    except Stop as error:
        print(f"{error.step}: {error.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
