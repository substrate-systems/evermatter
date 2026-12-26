#!/usr/bin/env python3
"""One command for a Cloud platform upgrade (automate-cloud-releases D7).

The upgrade runs in sub-commands, so that a person approves one release once. The approval's scope is
`platform-upgrade <tag>`, with no plan: the plan does not exist when the person approves, and its cluster reads need
the scope too. `plan`, `apply` and `run` set `EVERMATTER_UPGRADE_SCOPE` and `BWS_PROD_SCOPE` to it in the
environment of every child process, from the first child process on, and each ends the approval when it ends. The
scope grants the write verbs, so `plan` runs under the same scope as `apply`. The plan file still binds what
`apply` changes.

- `platform_upgrade.py card <tag>` reads no cluster and sets no scope. It prints what the person approves: the tag,
  the live tag as the newest successful platform Deployment records it, the chart and image-pin changes between the
  two tags from git, the barriers to cross and the undo. With `$EVERMATTER_PLATFORM_VALUES` set it reads the cell
  image floor from the private values; without it, the card says the undo is unchecked.
- `platform_upgrade.py plan <tag>` needs `$EVERMATTER_UPGRADE_END_COMMAND`. It runs review steps 1 to 7 below, which
  read the cluster and change nothing. It writes `plan-<tag>.json` and the live release's values (evidence only) to
  `$EVERMATTER_UPGRADE_DIR`, and prints the plan's path and sha256 with a summary. Helm's server-side dry run
  returns before its first write, so it is a read; `kubectl exec` is no read, so step 8 waits for `apply`.
  It ends the approval, so the `apply` that follows needs a new approval.
- `platform_upgrade.py apply <plan.json>` needs `$EVERMATTER_UPGRADE_END_COMMAND`. It stops at the first
  difference between the plan and what it finds now, runs steps 1 to 7 again, then runs step 8 and the upgrade below.
- `platform_upgrade.py run <tag>` is the attended command: plan, apply that plan, end the approval, wait for the
  `cloud-deploy` run that the upgrade dispatched and read its outcome. The wait reads only GitHub, so it runs after
  the approval has ended and in an environment that holds no scope. The outcome is the stop code on the last
  `cloud-deploy: <CODE>` line
  of the run's log, as `cloud_deploy.py` prints it. The canary passed on a success with `CANARY_ON_TARGET`, and
  failed on a failure with `CANARY_WAIT_TIMEOUT` or `ROLLOUT_PAUSED`. A success with `CELL_IMAGE_CURRENT` checked
  no canary, because the fleet already targets the image, so its outcome is unknown. A canary that failed, or whose
  outcome is unknown (the wait reached its ceiling, `POLL_RETRIES` rereads of GitHub failed, or no canary ran),
  exits 1 and prints the tag that the platform runs and the plan's undo text. `run` never undoes, because
  `cloud-deploy` has already moved the fleet's cell image to the new release and Substrate refuses an older one.
  Before any change, `run` stops when the plan's rollback mode contradicts the undo line that the card showed.
- No command undoes an upgrade. The plan holds the undo as text for a person, and the runbook's "Undo an upgrade"
  is the procedure: a rollback that stops half-way leaves a release that only a person can repair.
- `platform_upgrade.py <tag>` runs the review and the upgrade in one process, with no plan file and no scope.

`plan`, `apply` and `run` check, before any read, that the end command splits into a command line and that its
first word is an installed program. Each command that sets the scope runs the end command, with the scope words
appended, after it succeeds, fails or is stopped, and waits at most `END_COMMAND_SIGNAL_SECONDS` for it on every
exit. The command prints that the approval is ended only after the end command returned 0, and otherwise that the
approval may still be open. A SIGTERM or SIGHUP runs the end command first, before any child is stopped. Then it
sends the running children SIGTERM and waits at most `CHILD_STOP_SECONDS` for them. A signal while the end command
runs after the step stops the process at once.

A person who approved may not know where a command stopped, so every exit of `plan`, `apply` and `run` either runs
the end command or prints one `approval:` line. A stop before the scope is set (an argument error, an end command
that cannot run, an unreadable plan file, a signal) runs no end command. It prints that the approval is not
ended, and the end command to run by hand. Any stop after the scope is set runs the end command, and
`prepare_settings` runs after it. A step that fails after `helm upgrade` succeeded exits 1 and prints the tag that
now runs, that no canary started, and the plan's undo text.

`$EVERMATTER_UPGRADE_DIR/live.json` holds `live_tag` and `recorded_at` (UTC) for the approval card that a harness
shows. An upgrade writes it after each completed change, with the tag that runs afterwards. `card` seeds
it from the newest platform Deployment record when the file is absent or older than the record. Each write goes to a
temporary file in the same folder at mode 0600, then replaces the file.

The review runs to completion before anything changes:

1. export the tag into a private checkout and build the chart dependencies;
2. render the chart against the schema;
3. diff the live manifest against the new render and print the changed
   objects, so the operator can stop a diff that surprises. A live release that Helm cannot read
   (an unreachable cluster, a refused credential) stops here; only Helm's own "release: not found"
   reads as a first install;
4. run the release's `cellctl` schema check against the control database
   locally, when `EVERMATTER_CELLCTL_DSN` is set;
5. compare the secret contracts of the live release and the tag — a change
   with no barrier entry stops the command;
6. list the open barriers: those after the live release and at or below the
   tag, and those at or below the tag that the newest successful platform
   Deployment does not record. Each `platform` entry needs a `--crossed <id>`,
   and a `cell` entry may take one so the platform Deployment records it —
   `cloud-deploy` stops on an unrecorded entry of either scope;
7. run a server-side dry run, whose manifest the plan hashes: it checks that the chart renders against the live
   cluster, that each object fits the API server's schema and that none exists outside this release, and it runs
   no admission webhook or ValidatingAdmissionPolicy;
8. run the schema check in the running cellctl pod, when no DSN is set.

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
`--from <tag>` once. After a rollback, whose description is `Rollback to <revision>`, the tag is
the one that revision's description names. The platform Deployment record is never the source,
so a wrong record cannot mislead the command.

Every step's files and renders stay in `$EVERMATTER_UPGRADE_DIR`, a private
directory outside the repository, because a render holds the private values.

Each `EVERMATTER_` input also reads under its earlier `EXOMEM_` name; two different values
for one input stop the command (operator_settings.py).
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path
from typing import NamedTuple, Protocol

import yaml

# The sibling module is not on the path when a test loads this file by its location.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cloud_deploy import (  # noqa: E402
    CANARY_ON_TARGET,
    CANARY_WAIT_TIMEOUT,
    CELL_IMAGE_CURRENT,
    OUTCOME_PREFIX,
    PAUSED_STOP,
)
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
# Helm's own error for a release that does not exist (its `ErrReleaseNotFound`). Helm gives that
# error the same exit code as an unreachable cluster, so the message is the only difference.
RELEASE_NOT_FOUND = "release: not found"
# `plan-<tag>.json` and its `plan_version`: `apply` refuses a plan from a version it does not know.
PLAN_VERSION = 1
# One approval covers one release: the scope is the operation and the tag, and no plan. The harness reads the
# scope from either variable; both carry the same words. The plan still binds what `apply` changes: `apply`
# stops at the first difference between the plan file and the live release.
SCOPE_OPERATION = "platform-upgrade"
SCOPE_ENVS = ("EVERMATTER_UPGRADE_SCOPE", "BWS_PROD_SCOPE")
# New in this change, so it has no earlier `EXOMEM_` name and is read without operator_settings.
END_COMMAND_ENV = "EVERMATTER_UPGRADE_END_COMMAND"
# The description Helm gives a rollback, its own fixed format: the shape of a closed token, not a meaning.
ROLLBACK_DESCRIPTION_RE = re.compile(r"Rollback to (\d+)")
SCHEMA_DEFERRED = "deferred to apply"  # a plan's `schema_check` when no DSN is set: the pod half runs at apply
SHA256_RE = re.compile(r"[0-9a-f]{64}")  # the shape of a lower-case hex digest, not a meaning
# An image pin in the chart's values: a digest after `sha256:`, the same closed shape.
DIGEST_PIN_RE = re.compile(r"sha256:([0-9a-f]{12})[0-9a-f]{52}")
CHART_PATH = "infra/helm/platform"
# How a `cloud-deploy` run ends the canary (infra/scripts/cloud_deploy.py): its last `cloud-deploy:` log line says
# which stop it ended with. Only `CANARY_ON_TARGET` says that the canary ran the target. `CELL_IMAGE_CURRENT` ends the
# run in success before any canary starts, so `run` reports it as unknown and never as passed.
CANARY_PASSED = (CANARY_ON_TARGET,)
# Only these two failures say that the canary did not pass: it never ran the target, or the rollout paused. The
# cause can lie in the platform or in the cell release. A registry, Substrate or attestation failure says nothing
# about the canary, and `run` reports it as unknown.
CANARY_FAILED = (CANARY_WAIT_TIMEOUT, PAUSED_STOP)
DEPLOY_POLL_SECONDS = 30.0
# A read of GitHub while `run` waits for the canary gives up after this long, and counts as a failed read. Without
# it, one `gh` call that never returns would hold the wait past `DEPLOY_WAIT_SECONDS`.
GITHUB_READ_SECONDS = 60.0
# The workflow's own limit is 90 minutes; a run that outlasts this wait has no outcome for `run` to read.
DEPLOY_WAIT_SECONDS = 100 * 60.0
# How the upgrade can be undone, which its `helm upgrade` flags follow (see `read_review`).
ROLLBACK_ATOMIC = "--atomic"
ROLLBACK_FLOOR = "no --atomic: preserve the independent cell image floor and controller gate"
ROLLBACK_ONE_WAY = "no --atomic: a one-way barrier was crossed"
# How long a SIGTERM or SIGHUP waits for the running children after it has sent them SIGTERM, in all. A child
# that ignores SIGTERM keeps running: SIGKILL would leave Helm's release pending.
CHILD_STOP_SECONDS = 2.0
# How long a SIGTERM or SIGHUP waits for the end command. The command must return within this time.
END_COMMAND_SIGNAL_SECONDS = 4.0
# How many times `run` reads again after a read of GitHub failed, while it waits for the canary. The read that
# fails after the last of them ends the wait.
POLL_RETRIES = 5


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


class Runner(Protocol):
    """Runs one command and returns what it printed. A runner may take a time limit, which `run` passes only when
    a caller asks for one: the runners of the other commands that import this module take three arguments."""

    def __call__(self, argv: list[str], cwd: Path | None, stdin: str | None,
                 timeout: float | None = None) -> Completed: ...


# The children that `subprocess_runner` has started and not yet finished: a signal stops these.
CHILDREN: list[subprocess.Popen] = []


def subprocess_runner(argv: list[str], cwd: Path | None = None, stdin: str | None = None,
                      timeout: float | None = None) -> Completed:
    # Not `subprocess.run`: its `with` waits for the child without a limit, so a child that ignores SIGTERM would
    # hold this process, and the approval, open. `stop_children` bounds the wait, and nothing here sends SIGKILL.
    child = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE if stdin is not None else None,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    CHILDREN.append(child)
    try:
        stdout, stderr = child.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        # A read that gives no answer in time is a failed read, which the caller reads again. The child gets the
        # same SIGTERM and bounded wait as on a signal.
        stop_children([child])
        for pipe in (child.stdin, child.stdout, child.stderr):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()
        return Completed(124, "", f"`{' '.join(argv[:3])} ...` gave no answer within {timeout:g} s")
    except BaseException:
        # A signal's handler has already sent SIGTERM and waited. An interrupt that has no handler gets the same
        # SIGTERM and no wait: this process is leaving, and its `finally` blocks must run now.
        with contextlib.suppress(OSError):
            child.terminate()
        for pipe in (child.stdin, child.stdout, child.stderr):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()
        raise
    finally:
        CHILDREN.remove(child)
    return Completed(child.returncode, stdout, stderr)


def stop_children(children: list[subprocess.Popen]) -> None:
    """SIGTERM to every running child in the list, then a wait of `CHILD_STOP_SECONDS` in all for them to leave.

    Helm cancels its own work on SIGTERM. A child that has not left by then keeps running, and the person checks
    `helm status` after the stop."""
    running = [child for child in children if child.poll() is None]
    for child in running:
        with contextlib.suppress(OSError):
            child.terminate()
    deadline = time.monotonic() + CHILD_STOP_SECONDS
    for child in running:
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(timeout=max(0.0, deadline - time.monotonic()))


def configured_repository(env: dict[str, str]) -> str:
    """The GitHub repository that holds the Deployments and the workflow."""
    try:
        return operator_setting(env, REPOSITORY_ENV) or DEFAULT_REPOSITORY
    except SettingConflict as conflict:
        raise Stop("settings", str(conflict)) from conflict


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
            repository=configured_repository(env),
            timeout=timeout,
            retention_values=Path(retention_values) if retention_values else None,
        )


def parse_release(tag: str) -> tuple[int, int, int] | None:
    parts = tag.removeprefix("v").split(".")
    if len(parts) != 3 or not all(part.isdecimal() for part in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


def run(runner: Runner, step: str, argv: list[str], *, cwd: Path | None = None,
        stdin: str | None = None, timeout: float | None = None) -> Completed:
    # A runner takes a fourth argument only when a caller asks for a time limit: the runners of the other commands
    # that import this module take three.
    result = runner(argv, cwd, stdin) if timeout is None else runner(argv, cwd, stdin, timeout=timeout)
    if result.returncode != 0:
        raise Stop(step, f"`{' '.join(argv[:3])} ...` failed: {result.stderr.strip() or result.stdout.strip()}")
    return result


def resolve_tag(runner: Runner, tag: str) -> str:
    """The commit that the release tag names, fetching the tag when this checkout lacks it."""
    verify = ["git", "rev-parse", "--verify", f"{tag}^{{commit}}"]
    found = runner(verify, ROOT, None)
    if found.returncode != 0:
        run(runner, "checkout", ["git", "fetch", "origin", "tag", tag], cwd=ROOT)
        found = runner(verify, ROOT, None)
        if found.returncode != 0:
            raise Stop("checkout", f"no such tag {tag}")
    return found.stdout.strip()


def export_tag(runner: Runner, tag: str, destination: Path) -> None:
    """A clean checkout of the tag under the private upgrade directory."""
    resolve_tag(runner, tag)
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


def read_release(runner: Runner, argv: list[str]) -> Completed | None:
    """The result of a Helm read of the live release, or None when Helm says that no such release exists.

    Every other failure (an unreachable cluster, a refused credential, a timeout) stops the review at once.
    Read as "no release", it would plan a first install over a live platform. The sentinel is matched as
    a whole line of Helm's output, a fixed token of Helm's own, never as a word in some other error."""
    result = runner(argv, None, None)
    if result.returncode == 0:
        return result
    error = result.stderr.strip() or result.stdout.strip()
    if any(line.strip().removeprefix("Error: ") == RELEASE_NOT_FOUND for line in error.splitlines()):
        return None
    raise Stop("review", f"cannot read the live release, so nothing was planned or changed: "
                         f"`{' '.join(argv[:3])} ...` failed: {error}")


def status_command(revision: int | None = None) -> list[str]:
    argv = ["helm", "status", RELEASE, "--namespace", PLATFORM_NAMESPACE, "-o", "json"]
    return argv if revision is None else [*argv, "--revision", str(revision)]


def live_release_status(runner: Runner) -> tuple[str | None | bool, int | None]:
    """The tag this command last upgraded to (from the release description) and the Helm revision.

    The tag is None when no live release exists, False when one does but its description
    does not name the tag -- a platform this command has not upgraded yet. The revision is None
    when there is no release, or when Helm reports none.

    A Helm rollback writes the description `Rollback to <revision>`, and `helm rollback` has no flag to
    change it. So the undo of an upgrade leaves no tag there, and the tag is that of the revision the
    rollback restored. Each step goes to a strictly lower revision, so the walk ends."""
    status_argv = status_command()
    result = read_release(runner, status_argv)
    if result is None:
        return None, None
    try:
        status = json.loads(result.stdout)
        description = (status.get("info") or {}).get("description") or ""
    except (ValueError, AttributeError):
        return False, None
    revision = status.get("version")
    revision = revision if type(revision) is int else None
    walked = revision
    while walked is not None and (rolled := ROLLBACK_DESCRIPTION_RE.fullmatch(description.strip())):
        restored = int(rolled.group(1))
        earlier = read_release(runner, [*status_argv, "--revision", str(restored)]) if restored < walked else None
        if earlier is None:
            break
        try:
            description = (json.loads(earlier.stdout).get("info") or {}).get("description") or ""
        except (ValueError, AttributeError):
            break
        walked = restored
    match = re.fullmatch(rf"{RELEASE_DESCRIPTION_PREFIX}(v?\d+\.\d+\.\d+)", description.strip())
    return (match.group(1) if match else False), revision


def schema_check(runner: Runner, env: dict[str, str], checkout: Path, *, in_pod: bool) -> str | None:
    """Run the tag's column check locally with a DSN, otherwise inside the running cellctl pod.

    The local half reads only the control database. The pod half runs the tag's code through `kubectl exec`,
    which is no read, so a plan leaves it to `apply`. Each call runs one half and returns None when the other
    half is the one that applies (no DSN for the local half, a DSN for the pod half)."""
    package = checkout / "infra/cellctl/src/cellctl"
    if not (package / "schema_check.py").exists():
        return "skipped: the release predates cellctl's schema check"
    try:
        dsn_variable = operator_setting_name(env, SCHEMA_DSN_ENV)
    except SettingConflict as conflict:
        raise Stop("settings", str(conflict)) from conflict
    if bool(dsn_variable) == in_pod:
        return None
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


def open_barrier_entries(barriers: list[dict], live_tag: str | None, live_version: tuple[int, int, int] | None,
                         target: tuple[int, int, int], previous: dict | None) -> list[dict]:
    """The barriers that this upgrade has still to cross.

    A barrier is open when it lies after the live release and at or below the tag, or when it is at or below
    the tag and the newest successful record lacks it. The record keeps a barrier open after a failed verify
    or a skipped cell entry, so a rerun can still record it. The live range always counts, so a record that
    runs ahead of the platform (a wrong manual record, a Helm rollback) cannot hide a barrier."""
    in_range = barriers_between(barriers, live_version, target) if live_tag else []
    open_entries = list(in_range)
    if previous is not None:
        recorded = previous.get("barriers_crossed")
        if not isinstance(recorded, list):
            raise Stop("deployment-record", "the newest platform Deployment has no barriers_crossed list")
        open_entries += [entry for entry in barriers
                         if (v := parse_release(str(entry.get("version", "")))) is not None
                         and v <= target and entry["id"] not in recorded
                         and entry not in in_range]
    return open_entries


def all_crossed_up_to(barriers: list[dict], tag: tuple[int, int, int]) -> list[str]:
    return sorted(entry["id"] for entry in barriers
                  if (v := parse_release(str(entry.get("version", "")))) is not None and v <= tag)


def gh_api(runner: Runner, step: str, argv: list[str], timeout: float | None = None) -> str:
    return run(runner, step, argv, timeout=timeout).stdout


class PlatformRecord(NamedTuple):
    ref: str  # the tag that the upgrade recorded
    payload: dict
    created_at: str  # when GitHub created the record, as GitHub prints it


def newest_platform_record(runner: Runner, repository: str) -> PlatformRecord | None:
    """The tag (`ref`), payload and creation time of the newest successful platform Deployment, or None."""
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
            return PlatformRecord(str(deployment.get("ref")), payload if isinstance(payload, dict) else {},
                                  str(deployment.get("created_at") or ""))
    if len(deployments) >= 20:
        # More unsuccessful records than one read covers: an older success may
        # exist, so the record fails visibly rather than reading it as absent.
        raise Stop("deployment-record", "more than 20 platform Deployments without a success")
    return None


def newest_platform_deployment(runner: Runner, repository: str) -> dict | None:
    """The newest successful platform Deployment's payload, or None."""
    record = newest_platform_record(runner, repository)
    return None if record is None else record.payload


LIVE_STATE_FILE = "live.json"


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_stamp(text: object) -> datetime | None:
    """An ISO 8601 time with an offset, or None. A time with no offset names no moment, so it is no time."""
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def read_live_state(upgrade_dir: Path) -> tuple[str, datetime] | None:
    """The tag and time that `live.json` holds, or None when the file is absent or is not what this command
    writes. The approval card reads the file and nothing else relies on it, so a file that fails to parse counts
    as absent and the next write replaces it."""
    try:
        state = json.loads((upgrade_dir / LIVE_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    recorded_at = parse_stamp(state.get("recorded_at")) if isinstance(state, dict) else None
    live_tag = state.get("live_tag") if isinstance(state, dict) else None
    return (live_tag, recorded_at) if isinstance(live_tag, str) and recorded_at else None


def write_live_state(upgrade_dir: Path, live_tag: str, recorded_at: datetime) -> None:
    """Replace `live.json` whole: a temporary file in the same folder, renamed into place, so that a reader sees
    the old file or the new one and never half of one. `mkstemp` creates the file at mode 0600."""
    upgrade_dir.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=upgrade_dir, prefix=f".{LIVE_STATE_FILE}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"live_tag": live_tag, "recorded_at": stamp(recorded_at)}, handle)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, upgrade_dir / LIVE_STATE_FILE)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def remember_live_tag(upgrade_dir: Path, live_tag: str) -> None:
    """After a completed change: the tag that the platform runs from now on. The change is done, so a file that
    cannot be written says so and never changes the outcome. The next `card` refreshes it, because the record
    that the change wrote is newer than the file."""
    try:
        write_live_state(upgrade_dir, live_tag, datetime.now(UTC))
    except OSError as error:
        print(f"{LIVE_STATE_FILE}: not written ({error.strerror}); run `card` to refresh it")


def seed_live_state(env: dict[str, str], record: PlatformRecord) -> str:
    """What `card` does with `live.json`: write the newest record's tag when the file is absent or older than the
    record, and say which. Returns one line for the card."""
    try:
        directory = operator_setting(env, UPGRADE_DIR_ENV)
    except SettingConflict as conflict:
        raise Stop("settings", str(conflict)) from conflict
    if not directory:
        return f"{LIVE_STATE_FILE}: not written, {UPGRADE_DIR_ENV} is not set."
    created = parse_stamp(record.created_at)
    if created is None:
        return f"{LIVE_STATE_FILE}: not written, the record carries no creation time."
    held = read_live_state(Path(directory))
    if held is not None and held[1] >= created:
        return f"{LIVE_STATE_FILE}: kept ({held[0]}, recorded {stamp(held[1])}); it is not older than the record."
    try:
        write_live_state(Path(directory), record.ref, created)
    except OSError as error:
        return f"{LIVE_STATE_FILE}: not written ({error.strerror})."
    return f"{LIVE_STATE_FILE}: wrote {record.ref}, as recorded {stamp(created)}."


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


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Review:
    """What the read-only review settled: the plan records it, and the upgrade runs from it."""

    tag: str
    settings: Settings
    checkout: Path
    dry_run_sha256: str  # what Helm's server-side dry run would apply, as `server_dry_run` reduces it
    schema_check: str | None  # None while only the pod half applies, which `pod_schema_review` runs
    from_tag: str | None
    live_tag: str | None
    live_exists: bool
    live_revision: int | None
    changed: list[str]  # the diff against the live release, one line for each changed object
    minimum: str | None
    cell_labels: dict | None
    post_renderer_args: list[str]
    previous: dict | None
    crossed: list[str]
    barriers: list[dict]
    target_version: tuple[int, int, int]
    rollback_mode: str  # one of ROLLBACK_ATOMIC, ROLLBACK_FLOOR, ROLLBACK_ONE_WAY


def require_release_tag(tag: str) -> None:
    if parse_release(tag) is None:
        raise Stop("settings", f"{tag}: not a release tag")


def prepare_settings(env: dict[str, str], tag: str, from_tag: str | None, timeout: str) -> Settings:
    require_release_tag(tag)
    if from_tag and parse_release(from_tag) is None:
        raise Stop("settings", f"--from {from_tag}: not a release tag")
    settings = Settings.from_env(env, timeout)
    if settings.retention_values is None:
        # Optional: an upgrade never waits on the render, but the operator learns what skipping it costs.
        print(f"warning: {KEY_RETENTION_VALUES_ENV} is unset, so a cell deleted before the next upgrade with the "
              "rendered key retention sources gets no key-expiry date", file=sys.stderr)
    if settings.upgrade_dir.resolve().is_relative_to(ROOT):
        # Name the variable that holds the path, which is the earlier name when the operator still uses it.
        raise Stop("settings", f"{operator_setting_name(env, UPGRADE_DIR_ENV)} must be outside the repository: "
                               "the renders it holds carry the private values")
    settings.upgrade_dir.mkdir(parents=True, exist_ok=True)
    return settings


def read_review(runner: Runner, env: dict[str, str], settings: Settings, tag: str, crossed_args: list[str],
                from_tag: str | None, plan: dict | None = None) -> Review:
    """Every review step. Each one only reads, so each failure stops before any change.

    A plan runs this and nothing else. Helm's server-side dry run sends no write, so it is part of the review;
    the one step that is no read, `kubectl exec` into the cellctl pod, is `pod_schema_review`, which `apply` runs.
    An apply passes its `plan`: the review stops at the first thing that differs from it, the live release
    as soon as it is read and the dry run's manifest at the end."""
    checkout = settings.upgrade_dir / "checkout"
    print("review: exporting the tag and building the chart")
    export_tag(runner, tag, checkout)
    run(runner, "dependencies",
        ["uv", "run", "--frozen", "python", "infra/scripts/helm_dependencies.py", "infra/helm/platform"],
        cwd=checkout)

    print("review: rendering the release")
    new_manifest = render(runner, "render", settings, checkout, ["--no-hooks"])
    check_csi_manifest(runner, new_manifest, checkout)
    (settings.upgrade_dir / "new.yaml").write_text(new_manifest, encoding="utf-8")

    print("review: diffing against the live release")
    described, live_revision = live_release_status(runner)
    live_tag = from_tag or (described if isinstance(described, str) else None)
    manifest = read_release(runner, ["helm", "get", "manifest", RELEASE, "--namespace", PLATFORM_NAMESPACE])
    live_exists = manifest is not None
    live_manifest = manifest.stdout if manifest is not None else ""
    if (live_exists or described is False) and not isinstance(described, str) and not from_tag:
        raise Stop("from", "a live release exists but its tag cannot be read; "
                           "pass --from <tag> (this command writes it on every upgrade)")
    if isinstance(described, str) and from_tag and described != from_tag:
        print(f"  note: the release description says {described}; --from says {from_tag}")
    if live_tag is None:
        print("  no live release found; first install")
    changed: list[str] = []
    if live_exists:
        (settings.upgrade_dir / "live.yaml").write_text(live_manifest, encoding="utf-8")
        changed = diff_manifests(live_manifest, new_manifest)
        for line in changed:
            print(f"  {line}")
    elif live_tag is not None:
        raise Stop("review", f"live release is {live_tag} but `helm get manifest` found no release")
    if plan is not None:
        check_live_matches(plan, live_tag, live_revision)

    post_renderer = checkout / "infra/helm/platform/reservation-post-renderer.py"
    post_renderer_args = ["--post-renderer", str(post_renderer)] if post_renderer.exists() else []

    minimum = configured_cell_image_floor(new_manifest)
    if minimum:
        review_cell_image_qualification(runner, checkout, minimum, new_manifest)
    elif live_exists and configured_cell_image_floor(live_manifest):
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
    schema = schema_check(runner, env, checkout, in_pod=False)
    print(f"review: schema check — {schema or 'deferred to apply: it runs in the cellctl pod'}")
    dry_run_sha256 = server_dry_run(runner, settings, checkout, post_renderer_args)
    if plan is not None:
        check_dry_run_matches(plan, dry_run_sha256)

    live_version = parse_release(live_tag) if live_tag else None
    target_version = parse_release(tag)
    assert target_version is not None  # prepare_settings already refuses a bad tag
    if live_version is not None and target_version < live_version:
        raise Stop("settings", f"{tag} is older than the live release {live_tag}; "
                               "the platform does not downgrade")
    barriers = json.loads((checkout / "infra/contracts/upgrade-barriers-v1.json").read_text())["barriers"]
    previous = newest_platform_deployment(runner, settings.repository)
    open_entries = open_barrier_entries(barriers, live_tag, live_version, target_version, previous)
    # Platform entries are mandatory here; cell entries are optional
    # --crossed values that only the record can carry.
    due = [entry for entry in open_entries if entry.get("scope") == "platform"]
    recordable = [entry for entry in open_entries if entry.get("scope") != "platform"]
    if live_tag:
        changed_contracts = secret_contract_changed(runner, live_tag, tag)
        if changed_contracts and not due:
            raise Stop("secret-contract",
                       f"secret contract changed between {live_tag} and {tag} "
                       f"({', '.join(changed_contracts)}) with no platform barrier entry")

    if due or recordable:
        print("review: barriers at or below the tag that the platform has not recorded:")
        for entry in due:
            print(f"  {entry['id']} ({entry['kind']}): {entry.get('summary', '')}")
        for entry in recordable:
            print(f"  {entry['id']} ({entry.get('scope', '?')}, {entry['kind']}): "
                  f"{entry.get('summary', '')}")
    crossed = set(crossed_args)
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
    rollback_mode = rollback_mode_for(minimum, one_way)
    return Review(
        tag=tag, settings=settings, checkout=checkout, dry_run_sha256=dry_run_sha256, schema_check=schema,
        from_tag=from_tag, live_tag=live_tag, live_exists=live_exists, live_revision=live_revision,
        changed=changed, minimum=minimum, cell_labels=cell_labels, post_renderer_args=post_renderer_args,
        previous=previous, crossed=sorted(crossed), barriers=barriers, target_version=target_version,
        rollback_mode=rollback_mode)


def server_dry_run(runner: Runner, settings: Settings, checkout: Path, post_renderer_args: list[str]) -> str:
    """Helm's server-side dry run of the upgrade, reduced to the sha256 of what it would apply.

    Helm returns from `--dry-run=server` before its first create or update. It resolves each `lookup` against
    the cluster, checks each object against the API server's schema, and refuses an object that exists
    outside this release. It runs no admission webhook or ValidatingAdmissionPolicy, so a policy refusal
    still shows only at the upgrade itself. It needs read verbs only."""
    print("review: server-side dry run")
    result = run(runner, "dry-run",
                 ["helm", "upgrade", "--install", *helm_args(settings, checkout),
                  "--dry-run=server", "-o", "json", *post_renderer_args])
    try:
        release = json.loads(result.stdout)
        texts = [release["manifest"], *(hook["manifest"] for hook in release.get("hooks") or [])]
        documents = [document for text in texts for document in yaml.safe_load_all(text)
                     if isinstance(document, dict)]
    except (ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as error:
        raise Stop("dry-run", f"`helm upgrade --dry-run=server -o json` printed no release manifest: {error}") from error
    write_private(settings.upgrade_dir / "dry-run.yaml", "---\n".join(texts))
    # The hash covers the objects Helm would apply (the manifest and the hook manifests) and nothing of the
    # release record around them: its timestamp, chart and values change on every run or have their own
    # hash. A Secret counts by its key names, because a template may draw a value at random whenever
    # `lookup` finds no Secret, and a Secret's values come from the values files, which the plan hashes.
    # An offline render cannot serve: `helm template` finds no Secret, so it draws a new value each time.
    for document in documents:
        if document.get("kind") == "Secret":
            for field in ("data", "stringData"):
                if isinstance(document.get(field), dict):
                    document[field] = sorted(document[field])
    canonical = sorted(json.dumps(document, sort_keys=True, default=str) for document in documents)
    return sha256_of("\n".join(canonical).encode("utf-8"))


def pod_schema_review(review: Review, env: dict[str, str], runner: Runner) -> None:
    """The one review step that is no read: `kubectl exec` runs the tag's schema check inside the cellctl pod.

    It runs when no DSN let `read_review` check the schema locally, after the apply's plan checks and before
    the first change."""
    if review.schema_check is None:
        print(f"review: schema check — {schema_check(runner, env, review.checkout, in_pod=True)}")


def after_upgrade_failure(tag: str, undo: str) -> None:
    """What a person needs once a step failed after `helm upgrade` succeeded: the platform runs the new tag, no
    canary started (the dispatch is the last step), and the undo text that the plan holds."""
    print(f"The platform now runs {tag}: `helm upgrade` succeeded before this step failed. No canary started.")
    print(f"undo: {undo}")


def apply_upgrade(review: Review, runner: Runner, undo: str) -> int:
    """The upgrade, the verify, the record and the dispatch: every step that changes something.

    `undo` is the text that a step prints with the tag when it fails after the upgrade succeeded."""
    settings, checkout, tag, previous = review.settings, review.checkout, review.tag, review.previous
    print("upgrade: applying the namespaces")
    namespaces = render(runner, "upgrade", settings, checkout, ["--show-only", "templates/namespaces.yaml"])
    run(runner, "upgrade", ["kubectl", "apply", "-f", "-"], stdin=namespaces)

    upgrade_argv = ["helm", "upgrade", "--install", *helm_args(settings, checkout),
                    "--wait", "--timeout", settings.timeout,
                    "--description", f"{RELEASE_DESCRIPTION_PREFIX}{tag}",
                    *review.post_renderer_args]
    if review.rollback_mode == ROLLBACK_ATOMIC:
        upgrade_argv.append("--atomic")
    print(f"upgrade: {' '.join(upgrade_argv[:3])} ... ({review.rollback_mode})")
    upgraded = False
    try:
        run(runner, "upgrade", upgrade_argv)
        upgraded = True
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
        if review.minimum:
            print("verify: no Kyverno webhook rule selects a cell Pod, StatefulSet or Job")
            verify_cell_writes_need_no_verifier(runner, checkout, label_sets=review.cell_labels)
    except Stop as error:
        print(f"{error.step}: {error.message}")
        try:
            record_deployment(runner, settings, tag,
                              list((previous or {}).get("barriers_crossed", [])), "failure")
            print(f"recorded a failed platform Deployment for {tag}")
        except Stop as record_error:
            print(f"the failure record itself failed: {record_error.message}")
        if upgraded:
            after_upgrade_failure(tag, undo)
        return 1

    # --- Record and dispatch. ---
    try:
        if previous is None:
            crossed_ids = all_crossed_up_to(review.barriers, review.target_version)
        else:
            crossed_ids = sorted(set(previous.get("barriers_crossed", [])) | set(review.crossed))
        record_deployment(runner, settings, tag, crossed_ids, "success")
        print(f"recorded the platform Deployment for {tag}")
        remember_live_tag(settings.upgrade_dir, tag)

        run(runner, "dispatch",
            ["gh", "workflow", "run", DEPLOY_WORKFLOW, "--ref", "main", "-R", settings.repository])
        print(f"dispatched {DEPLOY_WORKFLOW} on main")
    except Stop as error:
        print(f"{error.step}: {error.message}", file=sys.stderr)
        after_upgrade_failure(tag, undo)
        return 1
    return 0


def add_release_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("tag", help="release tag to upgrade to, for example v0.175.0")
    parser.add_argument("--crossed", action="append", default=[], metavar="ID",
                        help="an open barrier (at or below the tag, not yet recorded) that this "
                             "upgrade records as crossed; mandatory for platform entries, "
                             "optional for cell entries")
    parser.add_argument("--from", dest="from_tag", metavar="TAG",
                        help="the release the platform runs, when the release description does not say")


def platform_upgrade(argv: list[str], env: dict[str, str], runner: Runner) -> int:
    try:
        if argv[:1] == ["plan"]:
            return plan_command(argv[1:], env, runner)
        if argv[:1] == ["apply"]:
            return apply_command(argv[1:], env, runner)
        if argv[:1] == ["card"]:
            return card_command(argv[1:], env, runner)
        if argv[:1] == ["run"]:
            return run_command(argv[1:], env, runner)
        return upgrade_command(argv, env, runner)
    except Stop as error:
        print(f"{error.step}: {error.message}", file=sys.stderr)
        return 1


NO_PLAN_UNDO = "This form writes no plan, so it holds no undo text. Read \"Undo an upgrade\" in the runbook."


def upgrade_command(argv: list[str], env: dict[str, str], runner: Runner) -> int:
    """The original form, `platform_upgrade.py <tag>`: the review, then the upgrade, in one process.

    It stays as it was and writes no plan. A plan written and read back inside one process proves
    nothing, and the operator is present for the whole run, which is what the plan exists to replace."""
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog="Two steps instead of one: `plan <tag>` reviews and writes a plan, `apply <plan.json>` upgrades from it.")
    add_release_arguments(parser)
    parser.add_argument("--timeout", default="10m", help="helm upgrade --timeout (default 10m)")
    args = parser.parse_args(argv)
    print("notice: this form runs without a plan and without an approval scope. `plan` then `apply` is the "
          "supported path; see \"Upgrade with the command\" in the runbook.")
    settings = prepare_settings(env, args.tag, args.from_tag, args.timeout)
    review = read_review(runner, env, settings, args.tag, args.crossed, args.from_tag)
    pod_schema_review(review, env, runner)
    return apply_upgrade(review, runner, NO_PLAN_UNDO)


def values_record(settings: Settings) -> list[dict[str, str]]:
    """The path and sha256 of every values file the render reads, in the order Helm reads them."""
    records = []
    for path in (settings.values, settings.retention_values):
        if path is None:
            continue
        try:
            digest = sha256_of(path.read_bytes())
        except OSError as error:
            raise Stop("values", f"cannot read the values file {path}: {error.strerror}") from error
        records.append({"path": str(path.resolve()), "sha256": digest})
    return records


def write_private(path: Path, text: str) -> None:
    """A file that only its owner reads, whatever the umask: the live release's values hold secrets."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def save_live_values(runner: Runner, review: Review) -> dict[str, str] | None:
    """The live release's values in a private file, as evidence of what ran at plan time, or None without one.

    Nothing restores from this file: `helm rollback` takes the values from the revision it restores."""
    if not review.live_exists:
        return None
    values = run(runner, "review", ["helm", "get", "values", RELEASE, "--namespace", PLATFORM_NAMESPACE,
                                    "-o", "yaml"]).stdout
    path = review.settings.upgrade_dir / f"live-values-{review.tag}.yaml"
    write_private(path, values)
    return {"path": str(path.resolve()), "sha256": sha256_of(values.encode("utf-8"))}


def rollback_argv(revision: int, timeout: str) -> list[str]:
    return ["helm", "rollback", RELEASE, str(revision), "--namespace", PLATFORM_NAMESPACE,
            "--wait", "--timeout", timeout]


def rollback_mode_for(minimum: str | None, one_way: bool) -> str:
    """How a failed upgrade rolls back, from the two facts that decide it. `plan` and `card` both call this."""
    if minimum:
        return ROLLBACK_FLOOR
    return ROLLBACK_ONE_WAY if one_way else ROLLBACK_ATOMIC


UNDO_NEVER_DOWNGRADES = "This command refuses a tag older than the live release, so it cannot undo an upgrade."
UNDO_POINTER = "The plan prints the undo; follow \"Undo an upgrade\" in the runbook."
UNDO_CELLCTL_FACTS = ("The rollback restores cellctl, and the old cellctl then resumes moving cells toward the "
                      "release that the fleet targets.")


def undo_refusal(rollback_mode: str) -> str | None:
    """Why this rollback mode has no undo, or None when it has one. `plan` and `card` both call this."""
    if rollback_mode == ROLLBACK_ONE_WAY:
        return ("The upgrade crosses a one-way barrier. Fix forward: correct the cause and rerun the "
                "upgrade. A rollback is safe only while no cell has crossed the barrier, as "
                "\"Cross the backup key conversion\" in the runbook says. " + UNDO_NEVER_DOWNGRADES)
    if rollback_mode == ROLLBACK_FLOOR:
        return ("The independent cell image floor is selected, and a Helm rollback can remove it. "
                "Correct the cause and rerun the upgrade, or roll back by hand to a revision that "
                "keeps the floor and the controller's qualification check, as \"Prepare the cell "
                "image floor\" in the runbook says. " + UNDO_NEVER_DOWNGRADES)
    return None


def plan_undo(review: Review, timeout: str) -> str:
    """How a person undoes this upgrade by hand, or why there is no undo. No command runs it.

    A rollback that stops half-way leaves a release that only a person can repair, so the plan holds the steps as
    text. The text carries the Helm rollback to the live revision at plan time and the record to write again,
    because `cloud-deploy` reads the newest successful record. It never offers a downgrade: this command refuses
    a tag older than the live release."""
    if not review.live_exists:
        return "There is no live release, so there is nothing to undo."
    if review.live_revision is None:
        raise Stop("review", "helm status reported no revision for the live release; the undo needs one")
    if (note := undo_refusal(review.rollback_mode)) is not None:
        return note
    if review.previous is None or not isinstance(review.previous.get("barriers_crossed"), list):
        return ("No undo is supported: no platform Deployment record exists, so there is no record to write "
                "again. " + UNDO_NEVER_DOWNGRADES)
    command = shlex.join(rollback_argv(review.live_revision, timeout))
    return (f"Follow \"Undo an upgrade\" in the runbook, under a new approval of `{scope_for(review.tag)}`. Read the "
            f"rollout view first, and decide on the cells. Check for a cell that upgrades and stop cellctl, as step 5 of "
            f"that section says. Then run `{command}`. Write the platform Deployment record for "
            f"{review.live_tag} with the barriers {json.dumps(review.previous['barriers_crossed'])}, as \"Record the "
            f"platform Deployment\" in the runbook says, only when `helm status` reads `deployed` with the description "
            f"`Rollback to {review.live_revision}`. Otherwise repair the release by hand first, as step 6 of \"Undo "
            "an upgrade\" says (`helm history`, the pods' events). The next `card` rewrites live.json from that "
            "record. " + UNDO_CELLCTL_FACTS + " " + UNDO_NEVER_DOWNGRADES + " End the approval, also "
            f"when a step stops you: `$EVERMATTER_UPGRADE_END_COMMAND {scope_for(review.tag)}`.")


def plan_command(argv: list[str], env: dict[str, str], runner: Runner) -> int:
    """Run the whole machine review, change nothing, and write the plan that `apply` takes."""
    parser = argparse.ArgumentParser(prog="platform_upgrade.py plan", description=plan_command.__doc__)
    add_release_arguments(parser)
    # The plan reads Secrets (Helm keeps its release records in them), so it runs under the scope, and the scope
    # grants more than the plan uses. Every command that sets it ends it, so that none leaves a write grant open:
    # an `apply` after a `plan` needs a new approval. The approval opens before the arguments are read, so that
    # every exit, an argument error included, ends it or says that it did not.
    with approval(env, runner) as held:
        args = parser.parse_args(argv)
        held.hold(args.tag)
        settings = prepare_settings(env, args.tag, args.from_tag, "10m")
        make_plan(runner, env, settings, args.tag, args.crossed, args.from_tag)
    return 0


def make_plan(runner: Runner, env: dict[str, str], settings: Settings, tag: str, crossed: list[str],
              from_tag: str | None) -> tuple[Path, str]:
    """The review, the plan file and its sha256 sidecar; the caller holds the scope."""
    review = read_review(runner, env, settings, tag, crossed, from_tag)
    live_values = save_live_values(runner, review)
    undo = plan_undo(review, settings.timeout)
    plan = {
        "plan_version": PLAN_VERSION,
        "tag": review.tag,
        "tag_commit": resolve_tag(runner, review.tag),
        "from_tag": review.from_tag,
        "live_tag": review.live_tag,
        "live_revision": review.live_revision,
        "crossed": review.crossed,
        "rollback_mode": review.rollback_mode,
        "values": values_record(settings),
        "dry_run_sha256": review.dry_run_sha256,
        "schema_check": review.schema_check or SCHEMA_DEFERRED,
        "live_values": live_values,
        "undo": undo,
    }
    data = (json.dumps(plan, indent=2) + "\n").encode("utf-8")
    digest = sha256_of(data)
    path = settings.upgrade_dir / f"plan-{review.tag}.json"
    path.write_bytes(data)
    sidecar_path(path).write_text(f"{digest}  {path.name}\n", encoding="utf-8")
    print(f"plan: {path}")
    print(f"plan sha256: {digest}")
    print(f"from: {review.live_tag or 'none (first install)'}")
    print(f"to: {review.tag}")
    print(f"revision: {review.live_revision if review.live_revision is not None else 'none'}")
    print(f"changed objects: {len(review.changed) if review.live_exists else 'n/a (first install)'}")
    if review.schema_check is None:
        print("deferred to apply: schema check in the cellctl pod")
    print(f"undo: {undo}")
    return path, digest


def sidecar_path(plan_path: Path) -> Path:
    """Where `plan` records the sha256 of the plan file, the reference `apply` checks the file against."""
    return plan_path.with_name(plan_path.name + ".sha256")


def load_plan(path: Path, expected: str | None) -> tuple[dict, str]:
    """The plan and its sha256, refused when the file is not the one that `plan` wrote."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise Stop("plan", f"cannot read the plan {path}: {error.strerror}") from error
    digest = sha256_of(data)
    if expected is None:
        try:
            expected = sidecar_path(path).read_text(encoding="utf-8").split()[0]
        except (OSError, IndexError) as error:
            raise Stop("plan", f"{sidecar_path(path)} is missing: pass --sha256 with the hash that `plan` printed, "
                               "or run `plan` again") from error
    if digest != expected:
        raise Stop("plan", f"{path} has sha256 {digest}, and `plan` wrote {expected}: "
                           "the file changed since it was planned; run `plan` again")
    try:
        plan = json.loads(data)
        fields = {"tag": str, "tag_commit": str, "crossed": list, "rollback_mode": str, "values": list,
                  "dry_run_sha256": str, "undo": str}
        optional = {"from_tag": str, "live_tag": str, "live_revision": int}
        well_formed = (isinstance(plan, dict) and plan.get("plan_version") == PLAN_VERSION
                       and all(isinstance(plan.get(key), kind) for key, kind in fields.items())
                       and all(plan.get(key) is None or type(plan[key]) is kind for key, kind in optional.items())
                       and parse_release(plan["tag"]) is not None)
    except (ValueError, KeyError):
        well_formed = False
    if not well_formed:
        raise Stop("plan", f"{path} is not a plan this command reads (plan_version {PLAN_VERSION}); run `plan` again")
    return plan, digest


def check_values_unchanged(settings: Settings, plan: dict) -> None:
    for expected, actual in zip_longest(plan["values"], values_record(settings)):
        if expected == actual:
            continue
        if actual is None:
            raise Stop("plan-values", f"the plan used {expected['path']}, which is not an input now")
        if expected is None or expected["path"] != actual["path"]:
            raise Stop("plan-values", f"the values inputs differ from the plan: {actual['path']} is not "
                                      f"{(expected or {}).get('path', 'an input of the plan')}")
        raise Stop("plan-values", f"{actual['path']} changed since the plan: "
                                  f"sha256 {actual['sha256']}, not {expected['sha256']}")


def check_live_matches(plan: dict, live_tag: str | None, live_revision: int | None) -> None:
    if live_revision != plan.get("live_revision"):
        raise Stop("plan-live", f"the live revision is {live_revision}, and the plan was made at revision "
                                f"{plan.get('live_revision')}: the platform changed since the plan")
    if live_tag != plan.get("live_tag"):
        raise Stop("plan-live", f"the live release is {live_tag}, and the plan was made at {plan.get('live_tag')}")


def check_dry_run_matches(plan: dict, dry_run_sha256: str) -> None:
    if dry_run_sha256 != plan["dry_run_sha256"]:
        raise Stop("plan-manifest", f"the server-side dry run of {plan['tag']} has sha256 {dry_run_sha256}, not the "
                                    f"plan's {plan['dry_run_sha256']}: what Helm would apply changed since the "
                                    "plan (the chart, a dependency, a values file or the cluster)")


@contextlib.contextmanager
def scoped_environment(scope: str | None) -> Iterator[None]:
    """The scope in the environment of every child process started inside the block, or no scope when it is None.

    A child inherits `os.environ`, and the runner has no environment of its own to carry. The block puts back what
    it found, which is a scope that the person exported in their shell, when there is one."""
    saved = {name: os.environ.get(name) for name in SCOPE_ENVS}
    if scope is None:
        for name in SCOPE_ENVS:
            os.environ.pop(name, None)
    else:
        os.environ.update(dict.fromkeys(SCOPE_ENVS, scope))
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def require_end_command(env: dict[str, str]) -> None:
    """A step that sets the scope needs a command that ends it, so it refuses to start without one that can run.

    The check runs before any read or change. An end command that cannot start is otherwise found only after the
    production change, when the approval can no longer be ended. It reads `PATH` from `env`, the environment that
    the command will run in."""
    command = env.get(END_COMMAND_ENV, "").strip()
    if not command:
        raise Stop("settings", f"set {END_COMMAND_ENV} to the command that ends the approval; it runs with the "
                               "scope words appended (see docs/runbooks/cloud-platform-deploy.md)")
    try:
        program = shlex.split(command)[0]
    except ValueError as error:
        raise Stop("settings", f"{END_COMMAND_ENV} is not a command line ({error}); fix its quoting") from error
    if shutil.which(program, path=env.get("PATH")) is None:
        raise Stop("settings", f"{END_COMMAND_ENV} runs `{program}`, which is not an installed program; "
                               "install it, or set the variable to its full path")


def run_end_command(env: dict[str, str], runner: Runner, scope: str, limit: float) -> str | None:
    """Run `EVERMATTER_UPGRADE_END_COMMAND` with the scope words appended, split by `shlex` and run with no shell.

    Returns None when the command exited 0, else why it did not: the approval may still be open then. The caller
    says in this command how the approval ends. It runs as a child of this process, never detached, after a step
    that succeeded and one that failed alike, and its failure never replaces the step's result.

    The command runs in a daemon thread, and this returns after `limit` seconds whether it has returned or not,
    because a command that hangs must not hold the process open, and a signal must still reach the main thread."""
    answer: list[str | None] = []

    def attempt() -> None:
        try:
            argv = [*shlex.split(env[END_COMMAND_ENV]), *scope.split()]
            # The scope is in `os.environ` already, because the caller is inside `approval`. This thread must never
            # set it again: it can outlive `limit`, and a late write would put the scope back after `approval`
            # removed it.
            result = runner(argv, None, None)
        except (ValueError, OSError) as error:  # an unbalanced quote, or a command that is not installed
            answer.append(f"{END_COMMAND_ENV} did not run: {error}")
            return
        answer.append(None if result.returncode == 0 else
                      f"`{argv[0]}` exited {result.returncode}: {result.stderr.strip() or result.stdout.strip()}")

    worker = threading.Thread(target=attempt, daemon=True)
    worker.start()
    worker.join(limit)
    return answer[0] if answer else f"the end command did not return within {limit:g} s"


@contextlib.contextmanager
def exits_on_signal(on_signal: Callable[[int], None]) -> Iterator[None]:
    """Run `on_signal(number)` on a SIGTERM or SIGHUP, in the main thread, and put the old handlers back after.

    Python's default for either signal ends the process at once and skips every `finally`, so the approval's end
    command would never run."""
    def handler(number: int, _frame: object) -> None:
        on_signal(number)

    previous = {number: signal.signal(number, handler) for number in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for number, old in previous.items():
            signal.signal(number, old)


class Hold:
    """What `approval` gives a command: the means to set the scope once the command knows the release.

    A command opens `approval` before it reads its arguments. An exit before `hold` has set the scope ends nothing,
    and says so. An exit after it runs the end command."""

    def __init__(self, env: dict[str, str], in_scope: contextlib.ExitStack) -> None:
        self.env = env
        self.tag: str | None = None  # the release as the command was given it, which may be no release tag
        self.scope: str | None = None  # the scope words, once they are in the environment
        self._in_scope = in_scope

    def hold(self, tag: str) -> None:
        """Set the scope of the release `tag`, after the checks that make its end command safe to rely on.

        The tag is kept before the checks, so that a stop in them still names the release in its line."""
        self.tag = tag
        require_end_command(self.env)
        require_release_tag(tag)
        self.enter(scope_for(tag))

    def enter(self, scope: str) -> None:
        # The environment first: a signal between the two lines finds no scope and says that nothing was ended.
        self._in_scope.enter_context(scoped_environment(scope))
        self.scope = scope


def unended_line(env: dict[str, str], tag: str | None) -> str:
    """The one line that a command prints when it stops before it sets the scope, for a person who approved.

    It names the end command as the person set it, because they run it by hand. The tag is a placeholder when the
    command stopped before it knew a release tag, so no text that a person typed reaches the line."""
    words = scope_for(tag) if tag and parse_release(tag) else f"{SCOPE_OPERATION} <tag>"
    command = env.get(END_COMMAND_ENV, "").strip() or "<your end command>"
    return (f"approval: the approval is not ended, because this command stopped before it set the scope. "
            f"If you approved, end it by hand: {command} {words}")


@contextlib.contextmanager
def approval(env: dict[str, str], runner: Runner) -> Iterator[Hold]:
    """Every exit of a command that holds an approval either runs the end command or prints that it did not.

    The command calls `hold(tag)` once it knows the release. From then the scope is on every child process in the
    block, and the end command runs once, after a success, a failure, a SIGTERM and a SIGHUP alike. It gets
    `END_COMMAND_SIGNAL_SECONDS` on every path, so a command that hangs never holds the process open. This block
    alone says that the approval is ended, and only after the end command returned 0, so no other message claims it.
    An exit before `hold` has set the scope, whatever its cause, prints `unended_line` and runs no end command.

    A signal ends the approval first, before anything waits for a child: a child that ignores SIGTERM must not keep
    the approval open. The end command's own process is no child to stop, so the list of children is taken before
    it starts. A signal that arrives while an earlier signal ends the approval changes nothing. A signal that
    arrives while the end command runs after the step stops the process at once, with the signal's status, and
    says that the approval may still be open, because the end command may not have finished."""
    ending: str | None = None  # None, then "signal" or "step" while the end command runs, then "done"

    def end(why: str, scope: str) -> None:
        nonlocal ending
        ending = why
        error = run_end_command(env, runner, scope, END_COMMAND_SIGNAL_SECONDS)
        if error is None:
            print(f"approval: the approval is ended ({scope})")
        else:
            print(f"approval: the approval may still be open: {error}", file=sys.stderr)
        ending = "done"

    with contextlib.ExitStack() as in_scope:
        held = Hold(env, in_scope)

        def on_signal(number: int) -> None:
            scope = held.scope
            if scope is None:
                raise SystemExit(128 + number)  # the `finally` below prints the line
            if ending in ("signal", "done"):
                return
            if ending == "step":
                print(f"approval: signal {number} stopped the command while the end command ran, so the approval "
                      "may still be open", file=sys.stderr)
                raise SystemExit(128 + number)
            running = list(CHILDREN)
            end("signal", scope)
            stop_children(running)
            raise SystemExit(128 + number)

        with exits_on_signal(on_signal):
            try:
                yield held
            finally:
                if held.scope is None:
                    print(unended_line(env, held.tag), file=sys.stderr)
                elif ending is None:
                    end("step", held.scope)


def sha256_argument(value: str) -> str:
    if not SHA256_RE.fullmatch(value):
        raise argparse.ArgumentTypeError("64 lower-case hex digits expected")
    return value


RETRY = ("Nothing was changed. Read a new `card`, get a new approval, fix the cause, and run `apply` again, or "
         "run `plan` again when the plan no longer holds.")


def scope_for(tag: str) -> str:
    """The scope words of one release's approval."""
    return f"{SCOPE_OPERATION} {tag}"


def apply_command(argv: list[str], env: dict[str, str], runner: Runner) -> int:
    """Upgrade from a plan: stop at the first difference from the plan, then change the platform under its scope."""
    parser = argparse.ArgumentParser(prog="platform_upgrade.py apply", description=apply_command.__doc__)
    parser.add_argument("plan", type=Path, help="the plan-<tag>.json that `plan` wrote")
    parser.add_argument("--sha256", type=sha256_argument,
                        help="the plan's sha256 as `plan` printed it (default: the .sha256 file beside the plan)")
    parser.add_argument("--timeout", default="10m", help="helm upgrade --timeout (default 10m)")
    # Called alone, `apply` ends the approval however it ends, a stop before the first change included: the
    # process that holds the scope ends it. `run` holds the scope itself and calls `apply_plan` without ending it.
    with approval(env, runner) as held:
        args = parser.parse_args(argv)
        require_end_command(env)  # before the plan is read, as in the other commands
        # The plan names the release, so it is read before the scope is set. A plan that cannot be read names no
        # release, and the exit says so with a placeholder.
        plan, digest = load_plan(args.plan, args.sha256)
        held.hold(plan["tag"])
        settings = prepare_settings(env, plan["tag"], plan.get("from_tag"), args.timeout)
        return apply_plan(plan, digest, args.plan, settings, env, runner)


def apply_plan(plan: dict, digest: str, path: Path, settings: Settings, env: dict[str, str], runner: Runner) -> int:
    """The checks against the plan and the upgrade, under a scope that the caller holds and ends."""
    try:
        if resolve_tag(runner, plan["tag"]) != plan["tag_commit"]:
            raise Stop("plan-tag", f"{plan['tag']} no longer names commit {plan['tag_commit']}; run `plan` again")
        check_values_unchanged(settings, plan)
        # The hashes do not cover what the review reads from live state (admission records, node readiness, the
        # newest platform Deployment), and the upgrade needs this Review's other fields, so the reads run again.
        review = read_review(runner, env, settings, plan["tag"], plan["crossed"], plan.get("from_tag"), plan)
        if review.rollback_mode != plan["rollback_mode"]:
            raise Stop("plan-mode", f"the upgrade would run as `{review.rollback_mode}`, and the plan says "
                                    f"`{plan['rollback_mode']}`; run `plan` again")
    except Stop as error:
        # Every read so far changed nothing.
        raise Stop(error.step, f"{error.message}. {RETRY}") from error
    print(f"apply: the plan {path.name} (sha256 {digest}) holds; scope: {scope_for(plan['tag'])}")
    pod_schema_review(review, env, runner)
    return apply_upgrade(review, runner, plan["undo"])


def digest_pins(values: object, path: str = "") -> dict[str, str]:
    """Every string in the chart's values that pins an image by digest, by its dotted path."""
    if isinstance(values, dict):
        children = ((f"{path}.{key}" if path else str(key), child) for key, child in values.items())
    elif isinstance(values, list):
        children = ((f"{path}[{index}]", child) for index, child in enumerate(values))
    else:
        return {path: values} if isinstance(values, str) and DIGEST_PIN_RE.search(values) else {}
    pins: dict[str, str] = {}
    for child_path, child in children:
        pins |= digest_pins(child, child_path)
    return pins


def short_pin(value: str) -> str:
    return DIGEST_PIN_RE.sub(r"sha256:\1", value)


def pin_changes(old: dict[str, str], new: dict[str, str]) -> list[str]:
    """One line for each distinct change of a pin; an anchor that repeats a pin counts once."""
    changes: dict[tuple[str | None, str | None], list[str]] = {}
    for path in sorted(old.keys() | new.keys()):
        if old.get(path) != new.get(path):
            changes.setdefault((old.get(path), new.get(path)), []).append(path)
    lines = []
    for (before, after), paths in changes.items():
        extra = f" (and {len(paths) - 1} more)" if len(paths) > 1 else ""
        lines.append(f"{paths[0]}{extra}: {short_pin(before) if before else 'new'} -> "
                     f"{short_pin(after) if after else 'removed'}")
    return lines


def git_show(runner: Runner, tag: str, path: str) -> str:
    return run(runner, "card", ["git", "show", f"{tag}:{path}"], cwd=ROOT).stdout


def tag_chart_values(runner: Runner, tag: str) -> dict:
    """The chart's own values at one release tag, read from git."""
    return yaml.safe_load(git_show(runner, tag, f"{CHART_PATH}/values.yaml"))


def due_platform_barriers(runner: Runner, tag: str, record: PlatformRecord) -> list[dict]:
    """The platform barriers that an upgrade from the recorded release to `tag` has to cross, from the tag's own
    barrier file in git. `card` and `run` read them the same way."""
    target = parse_release(tag)
    if target is None:
        raise Stop("settings", f"{tag}: not a release tag")
    barriers = json.loads(git_show(runner, tag, "infra/contracts/upgrade-barriers-v1.json"))["barriers"]
    return [entry for entry in open_barrier_entries(barriers, record.ref, parse_release(record.ref), target,
                                                    record.payload)
            if entry.get("scope") == "platform"]


def card_command(argv: list[str], env: dict[str, str], runner: Runner) -> int:
    """Print what one release's approval covers. It reads no cluster, and needs no approval of its own.

    The live tag is the one in the newest successful platform Deployment record on GitHub, which is
    what the last upgrade wrote, not what the cluster runs now: `plan` reads the cluster."""
    parser = argparse.ArgumentParser(prog="platform_upgrade.py card", description=card_command.__doc__)
    parser.add_argument("tag", help="release tag to upgrade to, for example v0.175.0")
    args = parser.parse_args(argv)
    target = parse_release(args.tag)
    if target is None:
        raise Stop("settings", f"{args.tag}: not a release tag")
    record = newest_platform_record(runner, configured_repository(env))
    live_tag = record.ref if record else None
    live_version = parse_release(live_tag) if live_tag else None
    if live_tag and live_version is None:
        raise Stop("deployment-record", f"the newest platform Deployment names {live_tag}, which is not a release tag")
    if live_version is not None and target < live_version:
        raise Stop("settings", f"{args.tag} is older than the recorded release {live_tag}; "
                               "the platform does not downgrade")
    resolve_tag(runner, args.tag)
    if record is not None and live_version == target:
        # Nothing is left to upgrade, so the approval can only serve the undo. Say so before it is given.
        recorded = parse_stamp(record.created_at)
        print(f"The platform already runs {args.tag} (recorded {stamp(recorded) if recorded else 'with no creation time'}). "
              f"An approval of {scope_for(args.tag)} covers a rerun of `run {args.tag}`, which applies the same release "
              "again, or the manual undo in \"Undo an upgrade\".")
        print(seed_live_state(env, record))
        return 0
    print(f"Platform upgrade to {args.tag}")
    print(f"Approval scope: {scope_for(args.tag)}. The run ends it when it finishes, fails or is stopped.")
    if record is None:
        print("From: no platform Deployment is recorded, so this reads as a first install. "
              "`plan` reads the cluster.")
        return 0
    live_tag = record.ref
    resolve_tag(runner, live_tag)
    print(f"From: {live_tag}, as the newest successful platform Deployment records it (not read from the cluster).")
    changed = run(runner, "card", ["git", "diff", "--name-only", live_tag, args.tag, "--", CHART_PATH],
                  cwd=ROOT).stdout.splitlines()
    areas: dict[str, int] = {}
    for path in changed:
        relative = path.removeprefix(f"{CHART_PATH}/")
        area = relative.split("/", 1)[0] if "/" in relative else "chart root"
        areas[area] = areas.get(area, 0) + 1
    by_area = ", ".join(f"{area} {count}" for area, count in sorted(areas.items(), key=lambda item: (-item[1], item[0])))
    print(f"Chart: {len(changed)} files changed under {CHART_PATH}" + (f" ({by_area})." if changed else "."))
    target_values = tag_chart_values(runner, args.tag)
    pins = pin_changes(digest_pins(tag_chart_values(runner, live_tag)), digest_pins(target_values))
    print("Image pins that differ in the chart's values (the private values may pin more)"
          + (":" if pins else ": none."))
    for line in pins:
        print(f"  {line}")
    due = due_platform_barriers(runner, args.tag, record)
    one_way = [entry["id"] for entry in due if entry["kind"] == "one-way"]
    print("Platform barriers to cross: " + (", ".join(f"{entry['id']} ({entry['kind']})" for entry in due) or "none."))
    print(undo_line(one_way, *private_cell_image_floor(env, target_values)))
    print(seed_live_state(env, record))
    return 0


def merged_values(base: dict, override: dict) -> dict:
    """Helm's merge of a values file over the chart's: maps merge key by key, any other value replaces."""
    merged = dict(base)
    for key, value in override.items():
        if value is None:
            merged.pop(key, None)
        elif isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merged_values(merged[key], value)
        else:
            merged[key] = value
    return merged


def values_cell_image_floor(values: dict) -> str | None:
    """The cell image floor that the chart renders from these values: the same two keys that its cellctl template
    tests, `operatorDeploy.enabled` and `operatorDeploy.minimumRelease`. The `plan` reads the render itself."""
    deploy = values.get("operatorDeploy")
    deploy = deploy if isinstance(deploy, dict) else {}
    return str(deploy["minimumRelease"]) if deploy.get("enabled") and deploy.get("minimumRelease") else None


def private_cell_image_floor(env: dict[str, str], chart_values: dict) -> tuple[str | None, str | None]:
    """The floor that the target tag's values and the private values file select, and why it is unchecked.

    One of the two is None: a floor, or the reason the card cannot judge. The private file is read here and
    never printed."""
    try:
        path = operator_setting(env, PLATFORM_VALUES_ENV)
    except SettingConflict as conflict:
        raise Stop("settings", str(conflict)) from conflict
    if not path:
        return None, f"{PLATFORM_VALUES_ENV} is not set, so the card reads no private values"
    try:
        private = yaml.safe_load(Path(path).read_text())
    except (OSError, yaml.YAMLError) as error:
        return None, f"the private values file cannot be read ({type(error).__name__})"
    if not isinstance(private, dict):
        return None, "the private values file holds no mapping"
    return values_cell_image_floor(merged_values(chart_values, private)), None


def undo_state(rollback_mode: str) -> str:
    return "not supported" if undo_refusal(rollback_mode) is not None else "supported, by hand"


def check_card_undo(runner: Runner, env: dict[str, str], plan: dict, record: PlatformRecord) -> None:
    """Stop before any change when the plan's rollback mode contradicts the undo line that the card showed.

    The card judges the cell image floor from a copy of the chart's own condition and the private values, and the
    plan reads the render. Nothing but this check keeps the two in step: when they differ, the person approved a
    line that is false. A card that said "unchecked" claimed nothing about the floor, and one that named only an
    open one-way barrier claimed only that there is no undo."""
    one_way = [entry["id"] for entry in due_platform_barriers(runner, plan["tag"], record) if entry["kind"] == "one-way"]
    floor, unchecked = private_cell_image_floor(env, tag_chart_values(runner, plan["tag"]))
    carded = rollback_mode_for(floor, bool(one_way))
    planned = plan["rollback_mode"]
    if unchecked is None:
        agrees = planned == carded
    else:
        agrees = undo_refusal(planned) is not None if one_way else True
    if not agrees:
        raise Stop("plan-undo", f"the card judged the rollback mode as `{carded}` (undo {undo_state(carded)}), and the "
                                f"plan renders `{planned}` (undo {undo_state(planned)}). The card reads the newest "
                                f"platform Deployment record ({record.ref}), also when `--from` names another live "
                                "tag, and its reading of the chart's cell image floor differs from the render. "
                                "Nothing was changed. Fix the card's rule or the record, read a new `card`, and "
                                "get a new approval.")


def undo_line(one_way: list[str], floor: str | None, unchecked: str | None) -> str:
    """The card's one line on the undo: whether one is supported, and where the steps are. It writes no steps of
    its own, so that the plan's text and the runbook stay the only two places that hold them. Mode and refusal text
    come from the functions that `plan` calls too."""
    if unchecked is not None and not one_way:
        return (f"Undo: unchecked. A cell image floor makes it unsupported, and {unchecked}. {UNDO_POINTER}")
    note = undo_refusal(rollback_mode_for(floor, bool(one_way)))
    if note is not None:
        barrier = f"A one-way barrier is open ({', '.join(one_way)}). " if one_way else ""
        return f"Undo: not supported. {barrier}{note}"
    return f"Undo: supported, by hand. {UNDO_POINTER}"


def deploy_runs(runner: Runner, repository: str) -> list[dict]:
    """The newest dispatched runs of the `cloud-deploy` workflow on main, as GitHub lists them."""
    listing = gh_api(runner, "canary", [
        "gh", "run", "list", "--workflow", DEPLOY_WORKFLOW, "--branch", "main", "--event", "workflow_dispatch",
        "--limit", "10", "--json", "databaseId,status,conclusion", "-R", repository], GITHUB_READ_SECONDS)
    try:
        runs = json.loads(listing)
    except json.JSONDecodeError:
        runs = None
    if not isinstance(runs, list) or not all(
            isinstance(entry, dict) and isinstance(entry.get("databaseId"), int) for entry in runs):
        raise Stop("canary", "`gh run list` printed an answer that this command does not read")
    return runs


def wait_for_deploy_run(runner: Runner, repository: str, baseline: int) -> dict:
    """The newest `cloud-deploy` run after the baseline, once it has completed.

    The dispatch prints no run id, so the run is the newest one whose id is above the newest before the
    dispatch. The workflow runs one at a time and each run reads the newest release, so a run that another
    dispatch started has the same outcome, and a run that GitHub replaced with a newer one hands over to it.
    A read of GitHub that fails is read again up to `POLL_RETRIES` times in a row, and the next failure ends the wait."""
    deadline = time.monotonic() + DEPLOY_WAIT_SECONDS
    failed_reads = 0
    while True:
        newest = None
        try:
            runs = deploy_runs(runner, repository)
        except Stop as failed:
            failed_reads += 1
            if failed_reads > POLL_RETRIES:
                raise Stop("canary", f"{failed_reads} reads of the run list failed in a row, and the last said: "
                                     f"{failed.message}") from failed
        else:
            failed_reads = 0
            after = [entry for entry in runs if entry["databaseId"] > baseline]
            newest = max(after, key=lambda entry: entry["databaseId"], default=None)
            if newest is not None and newest.get("status") == "completed":
                return newest
        if time.monotonic() >= deadline:
            if failed_reads:
                seen = "the last read of the run list failed"
            elif newest is None:
                seen = "no cloud-deploy run started"
            else:
                seen = f"cloud-deploy run {newest['databaseId']} is still {newest.get('status')}"
            raise Stop("canary", f"{seen} after {DEPLOY_WAIT_SECONDS / 60:.0f} minutes")
        time.sleep(DEPLOY_POLL_SECONDS)


def deploy_outcome_code(runner: Runner, repository: str, run_id: int) -> str | None:
    """The stop code in the last `cloud-deploy:` line of the run's log, as `cloud_deploy.finish` prints it.

    A read that fails is read again up to `POLL_RETRIES` times in a row, and the next failure leaves the code
    unread."""
    for attempt in range(POLL_RETRIES + 1):
        if attempt:
            time.sleep(DEPLOY_POLL_SECONDS)
        log = runner(["gh", "run", "view", str(run_id), "--log", "-R", repository], None, None,
                     timeout=GITHUB_READ_SECONDS)
        if log.returncode == 0:
            break
    else:
        return None
    for line in reversed(log.stdout.splitlines()):
        _, found, after = line.rpartition(OUTCOME_PREFIX)
        if found and after.split():
            return after.split()[0]
    return None


def canary_verdict(conclusion: str | None, code: str | None) -> str:
    """`passed`, `failed` or `unknown`. Only a stop that `cloud_deploy` names for the canary decides."""
    if conclusion == "success" and code in CANARY_PASSED:
        return "passed"
    if conclusion == "failure" and code in CANARY_FAILED:
        return "failed"
    return "unknown"


def canary_not_passed(plan: dict, outcome: str) -> int:
    """What a person needs after a canary that did not pass or is not known: the tag that the platform runs, the
    outcome, and the plan's undo text, which says how to undo by hand or why there is no undo. Returns 1."""
    print(f"canary: the platform runs {plan['tag']}. {outcome}")
    print(f"undo: {plan['undo']}")
    return 1


def follow_canary(plan: dict, settings: Settings, runner: Runner, baseline: int) -> int:
    """Wait for the `cloud-deploy` run that the upgrade dispatched, and say what its outcome means.

    `run` never undoes the upgrade. `cloud-deploy` has set the fleet's cell image to the new release before the
    canary result exists, Substrate refuses an older image, and a canary stop can come from the cell release
    as well as from the platform. A person decides, after the runbook's checks, and gets a new approval.

    The wait reads only GitHub, so it runs with no scope in the environment of its `gh` children, also when the
    person exported one in their shell. The approval has ended before it starts, so a signal here ends nothing: it
    stops the children, says that the outcome is unknown and prints the undo text."""
    def on_signal(number: int) -> None:
        canary_not_passed(plan, f"The canary outcome is unknown: signal {number} stopped the wait.")
        stop_children(list(CHILDREN))
        raise SystemExit(128 + number)

    with scoped_environment(None), exits_on_signal(on_signal):
        return read_canary(plan, settings, runner, baseline)


def read_canary(plan: dict, settings: Settings, runner: Runner, baseline: int) -> int:
    try:
        finished = wait_for_deploy_run(runner, settings.repository, baseline)
    except Stop as gave_up:
        return canary_not_passed(plan, f"The canary outcome is unknown: {gave_up.message}.")
    code = deploy_outcome_code(runner, settings.repository, finished["databaseId"])
    verdict = canary_verdict(finished.get("conclusion"), code)
    print(f"canary: cloud-deploy run {finished['databaseId']} ended {finished.get('conclusion')}, "
          f"stop {code or 'not readable'}: {verdict}")
    if verdict == "passed":
        return 0
    if code == CELL_IMAGE_CURRENT and finished.get("conclusion") == "success":
        # `cloud-deploy` ends here before it reads a canary, so the run succeeded and no canary ran.
        return canary_not_passed(plan, "The canary outcome is unknown: no canary ran, because the fleet already "
                                       "targets this image. Read the run, then decide whether the platform needs a check "
                                       "of its own.")
    if verdict == "unknown":
        return canary_not_passed(plan, "The canary outcome is unknown: the run says nothing about the "
                                                  "canary. Read the run, then decide whether the canary failed.")
    return canary_not_passed(plan, "The canary did not pass, and the cause can lie in the platform or "
                                              "in the cell release.")


def run_command(argv: list[str], env: dict[str, str], runner: Runner) -> int:
    """The attended upgrade of one release: plan, apply that plan, wait for the canary and report it.

    One approval covers the plan and the apply, and the end command ends it when the apply returns, however it
    returns, before the wait for the canary. A failed canary leaves the platform on the new tag and prints the
    plan's undo text; the run never undoes by itself."""
    parser = argparse.ArgumentParser(prog="platform_upgrade.py run", description=run_command.__doc__)
    add_release_arguments(parser)
    parser.add_argument("--timeout", default="10m", help="helm upgrade --timeout (default 10m)")
    with approval(env, runner) as held:
        args = parser.parse_args(argv)
        held.hold(args.tag)
        settings = prepare_settings(env, args.tag, args.from_tag, args.timeout)
        path, digest = make_plan(runner, env, settings, args.tag, args.crossed, args.from_tag)
        plan, digest = load_plan(path, digest)
        record = newest_platform_record(runner, settings.repository)
        recorded = record.ref if record else None
        if not args.from_tag and plan["live_tag"] != recorded:
            # The approval card names the tag of the newest record. A platform that runs another tag is not the
            # upgrade that the person approved, and `--from` is how they say they mean it.
            raise Stop("plan-live", f"the platform runs {plan['live_tag'] or 'nothing'}, and the newest platform "
                                    f"Deployment records {recorded or 'nothing'}, which the approval card shows. "
                                    "Nothing was changed. Check the record, or pass --from <tag> to name the "
                                    "release that the platform runs.")
        if record is not None and recorded != plan["tag"]:
            # The card says nothing on the undo for a first install or for the tag that already runs. It reads the
            # newest record, also when `--from` names another live tag, so the check reads it too.
            check_card_undo(runner, env, plan, record)
        baseline = max((entry["databaseId"] for entry in deploy_runs(runner, settings.repository)), default=0)
        if apply_plan(plan, digest, path, settings, env, runner) != 0:
            return 1
    # The approval has ended. The wait reads only GitHub, and an undo needs a new approval whatever the canary says.
    return follow_canary(plan, settings, runner, baseline)


def main() -> int:
    try:
        os.umask(0o077)
        return platform_upgrade(sys.argv[1:], dict(os.environ), subprocess_runner)
    except Stop as error:
        print(f"{error.step}: {error.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
