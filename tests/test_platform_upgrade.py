"""infra/scripts/platform_upgrade.py on recorded tool output (task 4.2).

Every case runs the command with a runner that serves recorded answers to git,
helm, kubectl and gh, and asserts on the argv the command ran -- that a review
failure stops before any change, that a one-way barrier drops --atomic, and
that a success records the platform Deployment and dispatches cloud-deploy.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import types
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("platform_upgrade", ROOT / "infra/scripts/platform_upgrade.py")
assert spec and spec.loader
pu = importlib.util.module_from_spec(spec)
sys.modules["platform_upgrade"] = pu
spec.loader.exec_module(pu)

LIVE_TAG = "v0.171.0"
LIVE_REVISION = 7
LIVE_VALUES = "platform:\n  region: example-region\n"
TAG = "v0.175.0"
# When GitHub created the newest platform Deployment record.
RECORDED_AT = "2026-12-20T10:00:00Z"
REPOSITORY = "example-owner/example-repo"
CSI_DRIVER = {
    "name": "registry.example/csi",
    "tag": "v2@sha256:" + "2" * 64,
}

LIVE_MANIFEST = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cellctl
  namespace: exomem-cloud
spec:
  template:
    spec:
      containers:
        - name: cellctl
          image: cellctl@sha256:1111
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: platform-config
  namespace: exomem-platform
"""

NEW_MANIFEST = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cellctl
  namespace: exomem-cloud
spec:
  template:
    spec:
      containers:
        - name: cellctl
          image: cellctl@sha256:2222
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: platform-config
  namespace: exomem-platform
---
apiVersion: batch/v1
kind: Job
metadata:
  name: cell-prepare-0123456789abcdef
  namespace: exo-cell-aaaaaaaaaaaaaaaa
"""

LOCALHOST_MANIFEST = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cellctl
  namespace: exomem-cloud
spec:
  template:
    spec:
      securityContext:
        seccompProfile:
          type: Localhost
          localhostProfile: exomem/cellctl-0123456789ab.json
      nodeSelector:
        node-role.kubernetes.io/control-plane: "true"
        kubernetes.io/arch: amd64
        node-restriction.kubernetes.io/exomem-seccomp-cellctl-0123456789ab: installed
      containers:
        - name: cellctl
          image: cellctl@sha256:2222
"""
# The rendered Deployment's whole nodeSelector, which the check passes to `kubectl get nodes -l`.
LOCALHOST_SELECTOR = ("kubernetes.io/arch=amd64,"
                      "node-restriction.kubernetes.io/exomem-seccomp-cellctl-0123456789ab=installed,"
                      "node-role.kubernetes.io/control-plane=true")

#: Windows has no SIGHUP; the tests that send it run on Linux only, but their parameters are read on import.
_SIGHUP = getattr(signal, "SIGHUP", signal.SIGTERM)


def seccomp_node(ready: str, *, unschedulable: bool = False) -> dict:
    return {"metadata": {"name": "node-1"}, "spec": {"unschedulable": unschedulable},
            "status": {"conditions": [{"type": "Ready", "status": ready}]}}


OPERATOR_STEP = {"id": "secret-matrix-0.172.0", "version": "0.172.0", "scope": "platform",
                 "kind": "operator-step", "summary": "apply the re-signed active secrets first."}
ONE_WAY = {"id": "key-conversion-0.173.0", "version": "0.173.0", "scope": "platform",
           "kind": "one-way", "summary": "the key conversion cannot roll back."}
OLD_BARRIER = {"id": "secret-matrix-0.100.0", "version": "0.100.0", "scope": "platform",
               "kind": "operator-step", "summary": "an older step."}
CELL_BARRIER = {"id": "cell-something-0.173.0", "version": "0.173.0", "scope": "cell",
                "kind": "operator-step", "summary": "a cell-scope entry, never the command's."}
CELL_ONE_WAY = {"id": "cell-format-0.173.0", "version": "0.173.0", "scope": "cell",
                "kind": "one-way", "summary": "a cell-scope migration that cannot roll back."}


def env_for(tmp_path: Path) -> dict[str, str]:
    return {
        "EVERMATTER_PLATFORM_VALUES": str(tmp_path / "values.yaml"),
        "EVERMATTER_UPGRADE_DIR": str(tmp_path / "upgrade"),
        "EVERMATTER_CELLCTL_DSN": "postgres://example.invalid/cells",
        "EVERMATTER_REPOSITORY": REPOSITORY,
    }


def render_cell_labels() -> subprocess.CompletedProcess:
    """The real cell label render, run from the repository's own cellctl project."""
    uv = shutil.which("uv") or str(ROOT / ".uvbin" / "uv")
    return subprocess.run([uv, "run", "--frozen", "python", "-m", "cellctl.cell_labels"],
                          cwd=ROOT / "infra/cellctl", capture_output=True, text=True, check=False)


# Numbers every server-side dry run of the whole test session, so two runners never print the same one.
DRY_RUNS = itertools.count(1)


class Recorded:
    """Answers each tool call by argv prefix and records everything."""

    def __init__(self, tmp_path: Path, *, barriers=(), schema_check=True, secret_changed=False,
                 deployments=None, statuses=None, detail=None, live_tag=LIVE_TAG,
                 failures=(), cronjobs=None, storage_class=True,
                 status_fails=None, manifest_exists=None, schema_exit=0,
                 live_manifest=LIVE_MANIFEST, new_manifest=NEW_MANIFEST,
                 csi_rollout=None, seccomp_nodes=(), webhook_reads=None, old_cell_label_render=False,
                 live_revision=LIVE_REVISION, helm_read_error=None, dry_run_vary=None,
                 live_description=None, revision_descriptions=None, deploy_conclusion="success",
                 deploy_stop="CANARY_ON_TARGET", deploy_polls=0, deploy_lag=0, chart_values=None) -> None:
        self.live_revision = live_revision
        # The chart's own values at the target tag, which the card's undo check reads from git. Any other tag's
        # chart holds none, so a read at the wrong tag shows.
        self.chart_values = chart_values or {}
        # The `cloud-deploy` run that the dispatch starts: how it ended, the stop its last log line names (None: the
        # script printed none), how many reads of the run list find it still running, and how many come before
        # GitHub lists it at all (the dispatch returns before the run exists).
        self.deploy_conclusion = deploy_conclusion
        self.deploy_stop = deploy_stop
        self.deploy_polls = deploy_polls
        self.deploy_lag = deploy_lag
        self.dispatched = False
        self.upgraded_description: str | None = None
        # What differs between two server-side dry runs: "secret" draws a new Secret value, as the chart's
        # randBytes does whenever `lookup` finds no Secret, and "image" changes a Deployment's image.
        self.dry_run_vary = dry_run_vary
        self.dry_runs = 0
        # The live release's own description, when it is not `platform-<tag>` (a rollback writes its own), and
        # the description of each earlier revision that `helm status --revision` can read.
        self.live_description = live_description
        self.revision_descriptions = revision_descriptions or {}
        # What Helm prints when it cannot reach the cluster at all, for every read of the live release.
        self.helm_read_error = helm_read_error
        self.seccomp_nodes = list(seccomp_nodes)
        # An older release's cellctl prints none of the per-cell label fields.
        self.old_cell_label_render = old_cell_label_render
        # One answer per read of the webhook configurations; the last answer repeats.
        self.webhook_reads = [list(read) for read in (webhook_reads or [[]])]
        self.checkout = tmp_path / "upgrade" / "checkout"
        self.barriers = list(barriers)
        self.schema_check = schema_check
        self.schema_exit = schema_exit
        self.csi_rollout = csi_rollout or {
            "desiredNumberScheduled": 1, "updatedNumberScheduled": 1, "numberReady": 1}
        self.cluster_schema_result = None
        self.secret_changed = secret_changed
        self.deployments = deployments if deployments is not None else [{"id": 9001, "ref": LIVE_TAG, "created_at": RECORDED_AT}]
        self.statuses = statuses if statuses is not None else [{"state": "success"}]
        self.detail = detail if detail is not None else {"payload": {"barriers_crossed": ["secret-matrix-0.100.0"]}}
        self.live_tag = live_tag
        self.failures = set(failures)
        self.cronjobs = ("".join(f"{name} suspend=false\n" for name in pu.SCHEDULER_CRONJOBS)
                         if cronjobs is None else cronjobs)
        self.storage_class = storage_class
        self.status_fails = (live_tag is None) if status_fails is None else status_fails
        self.manifest_exists = (live_tag is not None) if manifest_exists is None else manifest_exists
        self.live_manifest = live_manifest
        self.new_manifest = new_manifest
        self.calls: list[list[str]] = []
        # The time limit that each call asked for, one entry per call: None for a call with no limit.
        self.timeouts: list[float | None] = []
        self.stdin_bodies: list[str] = []
        # What each call's environment said about the approval's scope, one entry per call.
        self.scopes: list[tuple[str | None, str | None]] = []

    def _materialize_checkout(self) -> None:
        if self.schema_check:
            (self.checkout / "infra/cellctl/src/cellctl").mkdir(parents=True, exist_ok=True)
            (self.checkout / "infra/cellctl/src/cellctl/__init__.py").write_text("")
            (self.checkout / "infra/cellctl/src/cellctl/schema_contract.py").write_text(
                f"EXIT_CODE = {self.schema_exit}\n")
            # cellctl imports the cell names from the key custodian package; a pod whose image
            # predates that package has only what the archive carries.
            (self.checkout / "infra/key-custodian/src/keycustodian").mkdir(parents=True, exist_ok=True)
            (self.checkout / "infra/key-custodian/src/keycustodian/__init__.py").write_text("")
            (self.checkout / "infra/key-custodian/src/keycustodian/cells.py").write_text("CELL_ID_RE = None\n")
            (self.checkout / "infra/cellctl/src/cellctl/schema_check.py").write_text(
                "import json, os, sys\n"
                "from keycustodian.cells import CELL_ID_RE\n"
                "from .schema_contract import EXIT_CODE\n"
                "print(json.dumps({'dsn': os.environ[sys.argv[-1]], 'module': __file__}))\n"
                "sys.exit(EXIT_CODE)\n")
        (self.checkout / "infra/contracts").mkdir(parents=True, exist_ok=True)
        (self.checkout / "infra/contracts/upgrade-barriers-v1.json").write_text(
            json.dumps({"schema_version": 1, "barriers": self.barriers}))
        (self.checkout / "infra/helm/platform").mkdir(parents=True, exist_ok=True)
        (self.checkout / "infra/helm/platform/reservation-post-renderer.py").write_text("")
        (self.checkout / pu.IMAGE_ADMISSION_PROFILE).parent.mkdir(parents=True, exist_ok=True)
        (self.checkout / pu.IMAGE_ADMISSION_PROFILE).write_text((ROOT / pu.IMAGE_ADMISSION_PROFILE).read_text())
        # The qualification and verifier policies ship in the tag like everything else under infra/.
        shutil.copytree(ROOT / "infra/image-admission", self.checkout / "infra/image-admission")

    def _render_platform(self) -> str:
        manifest = self.new_manifest
        for kind, component in (("Deployment", "controller"), ("DaemonSet", "node")):
            manifest += "---\n" + json.dumps({
                "kind": kind,
                "metadata": {
                    "namespace": "exomem-platform",
                    "name": f"exomem-platform-hcloud-csi-{component}",
                },
                "spec": {"template": {"spec": {"containers": [{
                    "name": "hcloud-csi-driver",
                    "image": f"{CSI_DRIVER['name']}:{CSI_DRIVER['tag']}",
                }]}}},
            }) + "\n"
        return manifest

    def _dry_run(self) -> str:
        """`helm upgrade --dry-run=server -o json`: the release, with a timestamp that moves on every run."""
        self.dry_runs = next(DRY_RUNS)
        key = f"drawn-{self.dry_runs}" if self.dry_run_vary == "secret" else "fixed"
        image = f"other@sha256:{self.dry_runs}" if self.dry_run_vary == "image" else "other@sha256:0"
        manifest = self._render_platform() + "---\n" + json.dumps({
            "kind": "Secret", "metadata": {"namespace": "exomem-platform", "name": "provenance"},
            "stringData": {"key": key}}) + "\n---\n" + json.dumps({
            "kind": "Deployment", "metadata": {"namespace": "exomem-platform", "name": "other"},
            "spec": {"template": {"spec": {"containers": [{"name": "other", "image": image}]}}}}) + "\n"
        hook = json.dumps({"kind": "Job", "metadata": {"namespace": "exomem-platform", "name": "hook"}})
        return json.dumps({"name": "exomem-platform", "version": self.live_revision + 1,
                           "info": {"last_deployed": f"2026-12-21T10:00:{self.dry_runs:02d}Z",
                                    "description": "Dry run complete"},
                           "manifest": manifest, "hooks": [{"name": "hook", "manifest": hook}]})

    def __call__(self, argv, cwd, stdin, timeout=None):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        self.timeouts.append(timeout)
        self.scopes.append((os.environ.get("EVERMATTER_UPGRADE_SCOPE"), os.environ.get("BWS_PROD_SCOPE")))
        if stdin is not None:
            self.stdin_bodies.append(stdin)
        for marker in self.failures:
            if any(marker in arg for arg in argv):
                return pu.Completed(1, "", "refused by the recorded failure")
        match argv[0]:
            case "git" if argv[1] == "rev-parse":
                return pu.Completed(0, "abc123\n")
            case "git" if argv[1] == "worktree" and argv[2] == "add":
                self._materialize_checkout()
                return pu.Completed(0)
            case "git" if argv[1] == "worktree":
                return pu.Completed(0)
            case "git" if argv[1] == "show":
                name = argv[2].partition(":")[2]
                if name == "infra/contracts/upgrade-barriers-v1.json":
                    return pu.Completed(0, json.dumps({"schema_version": 1, "barriers": self.barriers}))
                if name == "infra/helm/platform/values.yaml":
                    return pu.Completed(0, yaml.safe_dump(self.chart_values if argv[2].startswith(f"{TAG}:") else {}))
                raise AssertionError(f"unrecorded git show {argv}")
            case "git" if argv[1] == "diff":
                return pu.Completed(
                    0, "infra/contracts/active-secret-registry-v1.json\n" if self.secret_changed else "")
            case "git":
                return pu.Completed(0)
            case "uv" if "cellctl.cell_labels" in argv:
                # The cell label render runs for real; the materialized checkout has no project
                # file, so the repository's own cellctl project stands in for the tag's.
                result = render_cell_labels()
                rendered = json.loads(result.stdout)
                if self.old_cell_label_render:
                    for field in ("per_cell_label_keys", "arbitrary_label_keys", "cell_id_pattern"):
                        rendered.pop(field, None)
                return pu.Completed(result.returncode, json.dumps(rendered), result.stderr)
            case "uv":
                return pu.Completed(0)
            case "helm" if argv[1] in ("status", "get") and self.helm_read_error:
                return pu.Completed(1, "", self.helm_read_error)
            case "helm" if argv[1] == "status":
                if self.status_fails:
                    return pu.Completed(1, "", "Error: release: not found")
                if "--revision" in argv:
                    revision = int(argv[argv.index("--revision") + 1])
                    if revision not in self.revision_descriptions:
                        return pu.Completed(1, "", "Error: release: not found")
                    return pu.Completed(0, json.dumps({"info": {"description": self.revision_descriptions[revision]},
                                                       "version": revision}))
                description = (self.live_description or ("Upgrade complete" if self.live_tag is False
                                                         else f"platform-{self.live_tag}"))
                if self.upgraded_description:  # the upgrade that this runner served is the live revision
                    return pu.Completed(0, json.dumps({"info": {"description": self.upgraded_description,
                                                                "status": "deployed"},
                                                       "version": self.live_revision + 1}))
                return pu.Completed(0, json.dumps({"info": {"description": description, "status": "deployed"},
                                                   "version": self.live_revision}))
            case "helm" if argv[1] == "get":
                if not self.manifest_exists:
                    return pu.Completed(1, "", "Error: release: not found")
                return pu.Completed(0, LIVE_VALUES if argv[2] == "values" else self.live_manifest)
            case "helm" if argv[1] == "template":
                return pu.Completed(0, self._render_platform())
            case "conftest":
                return pu.Completed(0)
            case "helm" if argv[1] == "upgrade" and "--dry-run=server" in argv:
                return pu.Completed(0, self._dry_run())
            case "helm" if argv[1] == "rollback":
                # No command of the module rolls Helm back: a failed rollback leaves a release that only a person
                # can repair. Every test that runs a command through this double enforces it.
                raise AssertionError(f"the module must never run a Helm rollback: {argv}")
            case "helm" if argv[1] == "upgrade":
                self.upgraded_description = argv[argv.index("--description") + 1]
                return pu.Completed(0, "Release has been upgraded.")
            case "kubectl" if "exec" in argv:
                # Execute the streamed bootstrap locally in place of a pod; no cluster or database is contacted.
                result = subprocess.run(
                    [sys.executable, *argv[argv.index("-c"):]], input=stdin,
                    capture_output=True, text=True, check=False,
                    env={**os.environ, "CELLCTL_DATABASE_DSN": "postgres://pod.invalid/cells"})
                self.cluster_schema_result = result
                return pu.Completed(result.returncode, result.stdout, result.stderr)
            case "kubectl" if argv[2].startswith("validatingwebhookconfigurations"):
                read = self.webhook_reads.pop(0) if len(self.webhook_reads) > 1 else self.webhook_reads[0]
                return pu.Completed(0, json.dumps({"items": read}))
            case "kubectl" if "cronjob" in argv:
                return pu.Completed(0, self.cronjobs)
            case "kubectl" if "get" in argv and "daemonset/exomem-platform-hcloud-csi-node" in argv:
                return pu.Completed(0, json.dumps({"status": self.csi_rollout}))
            case "kubectl" if "nodes" in argv:
                return pu.Completed(0, json.dumps({"items": self.seccomp_nodes}))
            case "kubectl" if "storageclass" in argv:
                return pu.Completed(
                    0 if self.storage_class else 1, "",
                    f'storageclasses.storage.k8s.io "{pu.STORAGE_CLASS}" not found')
            case "kubectl":
                return pu.Completed(0)
            case "gh" if argv[1] == "api" and any("statuses?per_page=1" in a for a in argv):
                return pu.Completed(0, json.dumps(self.statuses))
            case "gh" if argv[1] == "api" and any(a.endswith("/statuses") for a in argv):
                return pu.Completed(0, json.dumps({"state": "success"}))
            case "gh" if argv[1] == "api" and any("deployments?" in a for a in argv):
                return pu.Completed(0, json.dumps(self.deployments))
            case "gh" if argv[1] == "api" and "--input" in argv:
                return pu.Completed(0, json.dumps({"id": 4242}))
            case "gh" if argv[1] == "api":
                return pu.Completed(0, json.dumps(self.detail))
            case "gh" if argv[1] == "workflow":
                self.dispatched = True
                return pu.Completed(0)
            case "gh" if argv[1:3] == ["run", "list"]:
                runs = [{"databaseId": 100, "status": "completed", "conclusion": "success"}]
                if self.dispatched and self.deploy_lag > 0:
                    self.deploy_lag -= 1
                elif self.dispatched:
                    if self.deploy_polls > 0:
                        self.deploy_polls -= 1
                        runs.append({"databaseId": 101, "status": "in_progress", "conclusion": ""})
                    else:
                        runs.append({"databaseId": 101, "status": "completed", "conclusion": self.deploy_conclusion})
                return pu.Completed(0, json.dumps(runs))
            case "gh" if argv[1:3] == ["run", "view"]:
                # `gh run view --log` prefixes each line with the job, the step and a timestamp.
                prefix = "deploy\tSet the cell image\t2026-12-21T10:00:00.0000000Z "
                lines = ["cloud-deploy: CELL_IMAGE_SET"] + (
                    [f"cloud-deploy: {self.deploy_stop}"] if self.deploy_stop else [])
                return pu.Completed(0, "".join(f"{prefix}{line}\n" for line in lines))
            case "end-approval":
                return pu.Completed(0)
        raise AssertionError(f"unrecorded call {argv}")

    def mutating(self) -> list[list[str]]:
        """Calls that change something outside the private upgrade directory."""
        return [c for c in self.calls
                if (c[0] == "helm" and c[1] == "upgrade" and "--dry-run=server" not in c)
                or (c[0] == "kubectl" and "apply" in c)
                or (c[0] == "gh" and "--input" in c)
                or (c[0] == "gh" and any(a.endswith("/statuses") for a in c))
                or (c[0] == "gh" and c[1] == "workflow")]


def run_upgrade(tmp_path: Path, runner_args=(), tag: str = TAG,
                **recorded) -> tuple[int, Recorded, list[str]]:
    env = env_for(tmp_path)
    runner = Recorded(tmp_path, **recorded)
    result = pu.platform_upgrade([tag, *runner_args], env, runner)
    return result, runner, runner.calls


def test_the_rendered_retention_sources_reach_helm_after_the_private_values(tmp_path: Path) -> None:
    """Defect: the command passes only the private values, so the chart keeps its empty source list and every
    deleted cell's key-expiry date stays unknown without any step failing."""
    retention = tmp_path / "key-retention-sources.json"
    env = {**env_for(tmp_path), "EVERMATTER_KEY_RETENTION_VALUES": str(retention)}
    runner = Recorded(tmp_path)

    assert pu.platform_upgrade([TAG], env, runner) == 0
    upgrades = [call for call in runner.calls if call[:2] == ["helm", "upgrade"]]

    assert upgrades
    for call in upgrades:
        values = [call[index + 1] for index, argument in enumerate(call) if argument == "--values"]
        assert values == [str(tmp_path / "values.yaml"), str(retention)]


def test_an_upgrade_without_the_rendered_retention_sources_goes_ahead_and_says_once_what_it_costs(
    tmp_path: Path, capsys
) -> None:
    """Defect: the upgrade drops the chart's source list without a word, so every cell deleted until the next
    rendered upgrade gets no key-expiry date and nobody learns why; or the upgrade waits on the render."""
    result, _, calls = run_upgrade(tmp_path)

    warnings = [line for line in capsys.readouterr().err.splitlines() if "EVERMATTER_KEY_RETENTION_VALUES" in line]
    assert result == 0
    assert any(call[:2] == ["helm", "upgrade"] for call in calls)
    assert len(warnings) == 1
    assert "no key-expiry date" in warnings[0]

    retention = tmp_path / "rendered" / "key-retention-sources.json"
    env = {**env_for(tmp_path / "rendered"), "EVERMATTER_KEY_RETENTION_VALUES": str(retention)}
    assert pu.platform_upgrade([TAG], env, Recorded(tmp_path / "rendered")) == 0
    assert "EVERMATTER_KEY_RETENTION_VALUES" not in capsys.readouterr().err


def test_a_review_failure_stops_before_any_change(tmp_path: Path) -> None:
    for index, failure in enumerate(("infra/scripts/helm_dependencies.py", "conftest", "--dry-run=server", "schema_check")):
        result, runner, _ = run_upgrade(tmp_path / f"case{index}", failures=[failure])
        assert result == 1, failure
        assert runner.mutating() == [], (failure, runner.calls)


def test_a_localhost_cellctl_profile_with_no_ready_labelled_node_stops_before_any_change(
    tmp_path: Path, capsys
) -> None:
    """Defect: the upgrade deploys cellctl under a profile no Ready, schedulable node holds, so Recreate removes the
    running controller and its replacement stays Pending."""
    result, runner, calls = run_upgrade(tmp_path, new_manifest=LOCALHOST_MANIFEST, seccomp_nodes=[
        seccomp_node("False"), seccomp_node("True", unschedulable=True)])

    refusal = capsys.readouterr().err.splitlines()[-1]
    assert result == 1
    assert runner.mutating() == []
    assert ["kubectl", "get", "nodes", "-l", LOCALHOST_SELECTOR, "-o", "json", "--request-timeout=5s"] in calls
    assert refusal.startswith("cellctl-seccomp: ")
    assert "no Ready, schedulable node matches" in refusal and "--tags cellctl_seccomp" in refusal


def test_a_localhost_cellctl_profile_goes_ahead_when_a_ready_node_carries_the_label(tmp_path: Path) -> None:
    """Defect: the check refuses an upgrade whose node holds the profile, or reads the Ready condition wrongly."""
    result, runner, _ = run_upgrade(
        tmp_path, new_manifest=LOCALHOST_MANIFEST, seccomp_nodes=[seccomp_node("False"), seccomp_node("True")])

    assert result == 0
    assert any(call[:2] == ["helm", "upgrade"] for call in runner.mutating())


def installed_qualification(record_spec: dict, repositories: list[str] | None = None) -> tuple[dict, Callable]:
    """The release's own policies as the API server stores them, and a kubectl that serves them with this record.
    `repositories` is what `cellimagerepositoryset/current` lists; None makes the get answer not-found."""
    installed = {}
    for path in (ROOT / "infra/image-admission").glob("*.yaml"):
        for document in yaml.safe_load_all(path.read_text()):
            if document["kind"] not in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"):
                continue
            document["metadata"]["generation"] = 1
            document["status"] = {"observedGeneration": 1, "typeChecking": {}}
            installed[(document["kind"], document["metadata"]["name"])] = document

    def kubectl(argv, cwd, stdin):
        assert argv[:2] == ["kubectl", "get"]
        if argv[2] == "cellimagequalification/current":
            return pu.Completed(0, json.dumps({"spec": record_spec}))
        if argv[2] == "cellimagerepositoryset/current":
            if repositories is None:
                return pu.Completed(1, "", 'cellimagerepositorysets.release.exomem.io "current" not found')
            return pu.Completed(0, json.dumps({"spec": {"repositories": repositories}}))
        document = installed.get(tuple(argv[2:4]))
        if document is None:
            return pu.Completed(1, "", "not found")
        return pu.Completed(0, json.dumps(document))

    return installed, kubectl


FIXTURE_IMAGE = "ghcr.io/fixture/cell@sha256:" + "a" * 64


def test_qualification_review_refuses_a_narrowed_scratch_binding() -> None:
    installed, kubectl = installed_qualification({"floor": "0.223.0", "images": {FIXTURE_IMAGE: "0.223.0"}})

    pu.review_cell_image_qualification(kubectl, ROOT, "0.223.0")

    scratch = installed[("ValidatingAdmissionPolicyBinding", "exomem-qualify-scratch-cell-images")]
    scratch["spec"]["matchResources"]["namespaceSelector"]["matchExpressions"][0]["key"] = "fixture.io/other"
    with pytest.raises(pu.Stop, match="differs from the release's qualification policy"):
        pu.review_cell_image_qualification(kubectl, ROOT, "0.223.0")


def test_a_release_with_closed_pod_templates_off_is_refused_while_the_retention_floor_is_set() -> None:
    def render(value: str | None) -> str:
        env = f"          env:\n            - name: CELLCTL_ENFORCE_POD_TEMPLATES\n              value: '{value}'\n" if value else ""
        return NEW_MANIFEST.replace("          image: cellctl@sha256:2222\n", "          image: cellctl@sha256:2222\n" + env)

    held = {"floor": "0.223.0", "images": {FIXTURE_IMAGE: "0.223.0"}, "backupRetentionFloor": "hourly"}
    _, with_floor = installed_qualification(held)
    for rendered in (render(None), render("false")):
        with pytest.raises(pu.Stop, match="enforcePodTemplates"):
            pu.review_cell_image_qualification(with_floor, ROOT, "0.223.0", rendered)
    pu.review_cell_image_qualification(with_floor, ROOT, "0.223.0", render("true"))
    # Before the floor is set the closed templates stay the operator's choice.
    _, without_floor = installed_qualification({k: v for k, v in held.items() if k != "backupRetentionFloor"})
    pu.review_cell_image_qualification(without_floor, ROOT, "0.223.0", render(None))


def test_qualification_mode_fixes_forward_after_a_failed_upgrade(tmp_path: Path, monkeypatch, capsys) -> None:
    rendered = NEW_MANIFEST.replace("          image: cellctl@sha256:2222", """          image: cellctl@sha256:2222
          env:
            - name: CELLCTL_MINIMUM_QUALIFIED_RELEASE
              value: '0.223.0'""")
    checked = []
    monkeypatch.setattr(pu, "review_cell_image_qualification", lambda _runner, _checkout, floor, _rendered=None: checked.append(floor))
    result, runner, _ = run_upgrade(tmp_path, new_manifest=rendered, failures=["--timeout"])

    assert result == 1
    assert checked == ["0.223.0"]
    upgrade = next(c for c in runner.calls if c[:2] == ["helm", "upgrade"] and "--dry-run=server" not in c)
    assert "--atomic" not in upgrade
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)

    runner = Recorded(tmp_path, live_manifest=rendered)
    assert pu.platform_upgrade([TAG], env_for(tmp_path), runner) == 1
    assert "Keep independent cell image qualification" in capsys.readouterr().err
    assert runner.mutating() == []


QUALIFIED_MANIFEST = NEW_MANIFEST.replace("          image: cellctl@sha256:2222", """          image: cellctl@sha256:2222
          env:
            - name: CELLCTL_MINIMUM_QUALIFIED_RELEASE
              value: '0.223.0'""")

VERIFIER_CRONJOB = """\
---
apiVersion: batch/v1
kind: CronJob
metadata:
  name: release-verifier
  namespace: exomem-release-policy
spec:
  jobTemplate:
    spec:
      template:
        spec:
          containers:
            - name: release-verifier
              image: ghcr.io/fixture/release-verifier@sha256:3333
              args:
                - --repository=ghcr.io/fixture/cell=fixture/cell
                - --repository=ghcr.io/example/old=example/old
                - --workflow=.github/workflows/release-please.yml
                - --family=cloud
                - --predicate-type=https://example.invalid/family/v1
"""
VERIFIER_MANIFEST = QUALIFIED_MANIFEST + VERIFIER_CRONJOB
VERIFIER_WITHOUT_FLOOR_MANIFEST = NEW_MANIFEST + VERIFIER_CRONJOB
# The two repositories the rendered CronJob above is told to check.
VERIFIER_REPOSITORIES = ["ghcr.io/fixture/cell", "ghcr.io/example/old"]
VERIFIER_RECORD = {"floor": "0.223.0", "images": {FIXTURE_IMAGE: "0.223.0"}}


def test_the_verifier_repository_limit_is_proved_before_an_upgrade_trusts_the_floor() -> None:
    """A rendered verifier checks only repositories its CellImageRepositorySet lists; the upgrade compares
    its policy and binding against the release files and stops on a set that misses a repository."""
    _, kubectl = installed_qualification(VERIFIER_RECORD, repositories=VERIFIER_REPOSITORIES)

    pu.review_cell_image_qualification(kubectl, ROOT, "0.223.0", VERIFIER_MANIFEST)


def test_a_missing_verifier_policy_stops_the_upgrade() -> None:
    installed, kubectl = installed_qualification(VERIFIER_RECORD, repositories=VERIFIER_REPOSITORIES)
    del installed[("ValidatingAdmissionPolicy", "exomem-release-verifier-repositories")]

    with pytest.raises(pu.Stop, match="failed"):
        pu.review_cell_image_qualification(kubectl, ROOT, "0.223.0", VERIFIER_MANIFEST)


def test_a_missing_verifier_policy_binding_stops_the_upgrade() -> None:
    installed, kubectl = installed_qualification(VERIFIER_RECORD, repositories=VERIFIER_REPOSITORIES)
    del installed[("ValidatingAdmissionPolicyBinding", "exomem-release-verifier-repositories")]

    with pytest.raises(pu.Stop, match="failed"):
        pu.review_cell_image_qualification(kubectl, ROOT, "0.223.0", VERIFIER_MANIFEST)


def test_a_missing_repository_set_stops_the_upgrade_with_the_runbook_remedy() -> None:
    _, kubectl = installed_qualification(VERIFIER_RECORD)  # repositories=None: the set is not there

    with pytest.raises(pu.Stop, match="cellimagerepositoryset/current is missing.*Start the release verifier"):
        pu.review_cell_image_qualification(kubectl, ROOT, "0.223.0", VERIFIER_MANIFEST)


def test_a_repository_set_missing_a_configured_repository_stops_the_upgrade() -> None:
    _, kubectl = installed_qualification(VERIFIER_RECORD, repositories=["ghcr.io/fixture/cell"])

    with pytest.raises(pu.Stop, match="does not list ghcr.io/example/old"):
        pu.review_cell_image_qualification(kubectl, ROOT, "0.223.0", VERIFIER_MANIFEST)


def test_the_repository_limit_is_proved_when_no_floor_is_configured(tmp_path: Path, capsys) -> None:
    """Defect: the check sat inside the floor review, so a release without `operatorDeploy.minimumRelease`
    would still run the verifier CronJob against a set nobody proved."""
    admission_gets = ("cellimagequalification/current", "cellimagerepositoryset/current",
                      "ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")

    def run_with(repositories: list[str] | None) -> tuple[int, Recorded]:
        _, installed_kubectl = installed_qualification(VERIFIER_RECORD, repositories=repositories)
        recorded = Recorded(tmp_path, new_manifest=VERIFIER_WITHOUT_FLOOR_MANIFEST)

        def runner(argv, cwd, stdin):
            if argv[:2] == ["kubectl", "get"] and argv[2] in admission_gets:
                return installed_kubectl(argv, cwd, stdin)
            return recorded(argv, cwd, stdin)

        return pu.platform_upgrade([TAG], env_for(tmp_path), runner), recorded

    result, runner = run_with(VERIFIER_REPOSITORIES)
    assert result == 0
    assert any(call[:2] == ["helm", "upgrade"] for call in runner.mutating())

    result, runner = run_with(None)
    assert result == 1
    assert "cellimagerepositoryset/current is missing" in capsys.readouterr().err
    assert runner.mutating() == []


def webhook_configuration(name: str, *rules: tuple[list[str], list[str]], kind: str = "ValidatingWebhookConfiguration",
                          hook_name: str = "validate.example.svc-fail", **hook_fields) -> dict:
    hook = {"name": hook_name,
            "rules": [{"apiGroups": groups, "apiVersions": ["v1"], "operations": ["CREATE", "UPDATE"], "resources": resources}
                      for groups, resources in rules], **hook_fields}
    return {"kind": kind, "metadata": {"name": name}, "webhooks": [hook]}


KYVERNO_RESOURCES = "kyverno-resource-validating-webhook-cfg"


@pytest.fixture
def qualified_upgrade(monkeypatch):
    """A qualified-mode upgrade whose earlier checks pass and whose webhook polling takes no real time."""
    monkeypatch.setattr(pu, "review_cell_image_qualification", lambda *_args: None)
    monkeypatch.setattr(pu, "WEBHOOK_POLL_SECONDS", 0)
    monkeypatch.setattr(pu, "WEBHOOK_REWRITE_SECONDS", 0)


@pytest.mark.parametrize("group,resource", [
    ("apps", "statefulsets"), ("batch", "jobs"), ("", "pods"), ("*", "*"), ("apps", "*/*")])
def test_a_qualified_upgrade_stops_while_a_kyverno_rule_still_selects_a_cell_workload(
    tmp_path: Path, capsys, qualified_upgrade, group: str, resource: str
) -> None:
    """Defect: an upgrade that Kyverno was down for leaves its fail-closed cell rule registered, and the first
    registry outage after the upgrade stops every cell create and upgrade while the upgrade reported success."""
    stale = webhook_configuration(KYVERNO_RESOURCES, ([group], [resource]))
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[stale]])

    output = capsys.readouterr().out
    assert result == 1
    assert f"{KYVERNO_RESOURCES} webhook validate.example.svc-fail selects" in output
    assert "A Ready Kyverno removes them" in output
    assert any("state=failure" in " ".join(c) for c in runner.calls if "/statuses" in " ".join(c))


def test_kyvernos_generation_protection_webhook_does_not_count_as_a_cell_write_rule(
    tmp_path: Path, qualified_upgrade
) -> None:
    """Kyverno's own protect-generation-labels webhook stays registered while Kyverno is Ready; its
    objectSelector matches only objects carrying Kyverno's generate label, which no cell write has."""
    protection = webhook_configuration(
        KYVERNO_RESOURCES, (["*"], ["*/*"]),
        hook_name="protect-generation-labels.kyverno.svc",
        failurePolicy="Fail",
        objectSelector={"matchExpressions": [
            {"key": "generate.kyverno.io/policy-name", "operator": "Exists"}]},
        matchConditions=[{"name": "skip-bootstrap", "expression": "false"}])
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[protection]])

    assert result == 0
    assert any(call[:2] == ["helm", "upgrade"] for call in runner.mutating())


def test_the_same_rule_with_no_object_selector_still_counts(tmp_path: Path, capsys, qualified_upgrade) -> None:
    """A webhook that selects cell resources and carries no objectSelector can stop a cell write; its
    matchConditions are CEL, which the check cannot evaluate, so they make no difference."""
    selecting = webhook_configuration(
        KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail",
        matchConditions=[{"name": "skip-bootstrap", "expression": "false"}])
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[selecting]])

    output = capsys.readouterr().out
    assert result == 1
    assert "A Ready Kyverno removes them" in output
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)


def test_a_webhook_with_failure_policy_ignore_cannot_stop_a_cell_write(tmp_path: Path, qualified_upgrade) -> None:
    """failurePolicy Ignore means the API server admits the write when the webhook is down, so the rule
    cannot stop a cell write even though it selects one."""
    ignoring = webhook_configuration(KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Ignore")
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[ignoring]])

    assert result == 0
    assert any(call[:2] == ["helm", "upgrade"] for call in runner.mutating())


def test_a_namespace_selector_that_excludes_cell_namespaces_does_not_count(
    tmp_path: Path, qualified_upgrade
) -> None:
    """A webhook whose namespaceSelector excludes every namespace a cell write lands in can never see a cell
    write; the check evaluates real label-selector semantics, so a selector need not literally name a label.
    `exomem.io/cell` is the label that every such namespace carries, scratch restore namespaces included."""
    excluding = webhook_configuration(
        KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail",
        namespaceSelector={"matchExpressions": [{"key": "exomem.io/cell", "operator": "DoesNotExist"}]})
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[excluding]])

    assert result == 0
    assert any(call[:2] == ["helm", "upgrade"] for call in runner.mutating())


def test_a_namespace_selector_that_leaves_out_the_scratch_restore_namespace_still_counts(
    tmp_path: Path, capsys, qualified_upgrade
) -> None:
    """Defect: a selector that excludes only the cell label still matches the scratch restore namespace,
    where a restore Job is a cell write that an outage of the webhook's controller would stop."""
    half_excluding = webhook_configuration(
        KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail",
        namespaceSelector={"matchExpressions": [{"key": "exomem.io/cloud-cell", "operator": "DoesNotExist"}]})
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[half_excluding]])

    assert result == 1
    assert "A Ready Kyverno removes them" in capsys.readouterr().out
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)


# A 16-character base32 cell ID, other than the one the label render samples.
REAL_CELL_ID = "mfrggzdfmztwq2lk"


@pytest.mark.parametrize("field,selector", [
    ("namespaceSelector", {"matchLabels": {"exomem.io/cell": REAL_CELL_ID}}),
    ("namespaceSelector", {"matchExpressions": [
        {"key": "kubernetes.io/metadata.name", "operator": "In", "values": [f"exo-cell-{REAL_CELL_ID}"]}]}),
    ("objectSelector", {"matchLabels": {"exomem.io/cell": REAL_CELL_ID}}),
], ids=["cell label", "namespace name", "object cell label"])
def test_a_webhook_pinned_to_one_cells_identity_still_counts(
    tmp_path: Path, capsys, qualified_upgrade, field: str, selector: dict
) -> None:
    """Defect: the render samples one fixed cell ID, so a selector that pins a real cell's ID never matches
    the sample, and a webhook for that tenant's cell stays registered and stops its writes in an outage."""
    pinned = webhook_configuration(KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail", **{field: selector})
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[pinned]])

    assert result == 1
    assert "A Ready Kyverno removes them" in capsys.readouterr().out
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)


def test_a_webhook_pinned_to_one_cells_identity_counts_on_a_release_that_does_not_name_per_cell_labels(
    tmp_path: Path, capsys, qualified_upgrade
) -> None:
    """Defect: the check runs from main against an exported release tag whose older cellctl prints no
    `per_cell_label_keys`; falling back to exact values there would let the same pinned webhook pass."""
    pinned = webhook_configuration(
        KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail",
        namespaceSelector={"matchLabels": {"exomem.io/cell": REAL_CELL_ID}})
    result, runner, _ = run_upgrade(
        tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[pinned]], old_cell_label_render=True)

    assert result == 1
    assert "A Ready Kyverno removes them" in capsys.readouterr().out


def test_a_webhook_that_pins_a_label_every_cell_carries_with_another_value_does_not_count(
    tmp_path: Path, qualified_upgrade
) -> None:
    """Defect: treating every label as per-cell would count a webhook that no cell namespace can match, and
    block every upgrade for it; only a label that differs between cells may match any value."""
    other_enforcement = webhook_configuration(
        KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail",
        namespaceSelector={"matchLabels": {"pod-security.kubernetes.io/enforce": "privileged"}})
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[other_enforcement]])

    assert result == 0
    assert any(call[:2] == ["helm", "upgrade"] for call in runner.mutating())


def test_a_webhook_that_selects_a_cell_pod_by_the_import_registration_label_counts(
    tmp_path: Path, capsys, qualified_upgrade
) -> None:
    """Defect: a cell the platform selected for import registration runs serving Pods that carry a label no other
    cell Pod has; a render without them lets a Fail webhook on that label stay registered through an outage."""
    registered = webhook_configuration(
        KYVERNO_RESOURCES, ([""], ["pods"]), failurePolicy="Fail",
        objectSelector={"matchLabels": {"exomem.io/import-registration": "true"}})
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[registered]])

    assert result == 1
    assert "A Ready Kyverno removes them" in capsys.readouterr().out


def test_a_webhook_that_selects_a_cell_namespace_by_the_labels_the_platform_sets_counts(
    tmp_path: Path, capsys, qualified_upgrade
) -> None:
    """Defect: the platform sets these labels on a cell's namespace after the cell exists, so the render's
    namespaces lacked them and a Fail webhook that selects such a namespace stayed registered unseen. Both
    labels at once also need the render's combinations, which test_cell_labels pins one by one."""
    selected = webhook_configuration(
        KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail",
        namespaceSelector={"matchLabels": {"exomem.io/import-registration": "true",
                                           "exomem.io/protected-exports": "true"}})
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[selected]])

    assert result == 1
    assert "A Ready Kyverno removes them" in capsys.readouterr().out


@pytest.mark.parametrize("field,selector", [
    ("namespaceSelector", {"matchExpressions": [
        {"key": "kubernetes.io/metadata.name", "operator": "In", "values": ["kube-system"]}]}),
    ("namespaceSelector", {"matchLabels": {"exomem.io/cloud-cell": "staging"}}),
    ("objectSelector", {"matchLabels": {"exomem.io/cell": "staging"}}),
], ids=["another namespace", "namespace label value that is no cell ID", "object label value that is no cell ID"])
def test_a_webhook_that_pins_a_per_cell_label_to_a_value_no_cell_has_does_not_count(
    tmp_path: Path, qualified_upgrade, field: str, selector: dict
) -> None:
    """Defect: matching any value of a per-cell label counts a webhook for kube-system or for a name that no cell
    can carry, and the upgrade then stops for a rule that cannot reach a cell write."""
    elsewhere = webhook_configuration(
        KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail", **{field: selector})
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[elsewhere]])

    assert result == 0
    assert any(call[:2] == ["helm", "upgrade"] for call in runner.mutating())


@pytest.mark.parametrize("field,selector", [
    ("namespaceSelector", {"matchExpressions": [
        {"key": "kubernetes.io/metadata.name", "operator": "In", "values": [f"evm-cell-{REAL_CELL_ID}", "kube-system"]}]}),
    ("objectSelector", {"matchExpressions": [{"key": "job-name", "operator": "In", "values": ["any-job-at-all"]}]}),
], ids=["list with another cell's namespace", "controller label with any value"])
def test_a_webhook_that_another_cells_value_or_a_controllers_value_can_match_counts(
    tmp_path: Path, capsys, qualified_upgrade, field: str, selector: dict
) -> None:
    """Defect: the narrowing that ignores values no cell has also ignores a name that holds another cell's ID and a
    label whose value a Kubernetes controller picks."""
    possible = webhook_configuration(
        KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail", **{field: selector})
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[possible]])

    assert result == 1
    assert "A Ready Kyverno removes them" in capsys.readouterr().out


def test_a_not_in_term_that_lists_the_sample_cells_own_id_still_counts(
    tmp_path: Path, capsys, qualified_upgrade
) -> None:
    """Defect: the sample cell stands for every cell, and any other cell carries another ID, so `NotIn` the
    sample's ID still selects that other cell's objects. `Exists` keeps out objects with no cell label, which
    satisfy any `NotIn` and would count without the widening."""
    sample = next(entry["labels"]["exomem.io/cell"] for entry in json.loads(render_cell_labels().stdout)["objects"]
                  if "exomem.io/cell" in entry["labels"])
    selector = {"matchExpressions": [{"key": "exomem.io/cell", "operator": "Exists"},
                                     {"key": "exomem.io/cell", "operator": "NotIn", "values": [sample]}]}
    other_cells = webhook_configuration(KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail", objectSelector=selector)
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[other_cells]])

    assert result == 1
    assert "A Ready Kyverno removes them" in capsys.readouterr().out


def test_a_webhook_for_another_namespace_counts_on_a_release_that_does_not_name_per_cell_labels(
    tmp_path: Path, capsys, qualified_upgrade
) -> None:
    """Defect: the narrowing needs the release's cell ID pattern; on an older release every comparison on a
    label the sample carries must still count, or an older release passes webhooks it cannot describe."""
    other = webhook_configuration(
        KYVERNO_RESOURCES, (["*"], ["*/*"]), failurePolicy="Fail",
        namespaceSelector={"matchExpressions": [
            {"key": "kubernetes.io/metadata.name", "operator": "In", "values": ["kube-system"]}]})
    result, runner, _ = run_upgrade(
        tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[other]], old_cell_label_render=True)

    assert result == 1
    assert "A Ready Kyverno removes them" in capsys.readouterr().out


def test_a_webhook_that_selects_the_restore_helper_pod_counts(
    tmp_path: Path, capsys, qualified_upgrade
) -> None:
    """Defect: the operator's restore helper Pod is a write into a cell or scratch namespace that the render
    omitted, so a webhook that selects only it would stay registered and stop a restore in an outage."""
    helper = webhook_configuration(
        KYVERNO_RESOURCES, ([""], ["pods"]), failurePolicy="Fail",
        objectSelector={"matchLabels": {"app.kubernetes.io/name": "cloud-restore-helper"}})
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[helper]])

    assert result == 1
    assert "A Ready Kyverno removes them" in capsys.readouterr().out


def test_the_shared_selector_evaluator_is_exact_on_the_labels_it_is_given_and_stops_on_a_malformed_expression() -> None:
    """Defect: the image floor census and the webhook check once held two evaluators; the census needs the
    API server's exact answer for the namespaces a binding admits, and an operator it cannot read must not
    read as a match."""
    labels = {"exomem.io/cloud-cell": "a", "tier": "x"}
    match = lambda selector: pu.selector_matches(selector, labels, "census")  # noqa: E731

    assert match(None) and match({})
    assert match({"matchLabels": {"tier": "x"}, "matchExpressions": [{"key": "tier", "operator": "In", "values": ["x"]}]})
    assert not match({"matchLabels": {"tier": "y"}})
    assert not match({"matchExpressions": [{"key": "tier", "operator": "NotIn", "values": ["x"]}]})
    assert not match({"matchExpressions": [{"key": "tier", "operator": "DoesNotExist"}]})
    with pytest.raises(pu.Stop, match="unknown operator Gt"):
        match({"matchExpressions": [{"key": "tier", "operator": "Gt", "values": ["1"]}]})
    with pytest.raises(pu.Stop, match="names no label key"):
        match({"matchExpressions": [{"operator": "Exists"}]})


def test_a_failing_cell_label_render_stops_the_upgrade_before_anything_is_applied(
    tmp_path: Path, capsys, qualified_upgrade
) -> None:
    """Defect: an older tag has no `cellctl.cell_labels`, and a render that first runs after `helm upgrade`
    leaves the cluster on the new release while the upgrade reports a failure."""
    result, runner, _ = run_upgrade(
        tmp_path, new_manifest=QUALIFIED_MANIFEST, failures=("cellctl.cell_labels",))

    assert result == 1
    # The pre-apply render is a review step; "verify" names the post-apply checks.
    assert "review: `uv run --frozen ...` failed: refused by the recorded failure" in capsys.readouterr().err
    assert runner.mutating() == []


def test_a_qualified_upgrade_goes_ahead_when_kyvernos_rules_leave_cell_workloads_alone(
    tmp_path: Path, qualified_upgrade
) -> None:
    """Defect: the check stops on Kyverno's own subresource rules, on a deploy-only policy, or on another
    controller's webhook, which would block every qualified upgrade for a reason that no outage reaches."""
    kyverno = webhook_configuration(
        KYVERNO_RESOURCES,
        (["apps"], ["deployments"]), (["kyverno.io"], ["clusterpolicies/*", "policies/*"]), ([""], ["pods/*"]))
    other = webhook_configuration("topolvm-hook", ([""], ["pods"]), kind="MutatingWebhookConfiguration")
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[kyverno, other]])

    assert result == 0
    assert any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)


def test_a_qualified_upgrade_waits_for_kyverno_to_rewrite_its_rules(tmp_path: Path, monkeypatch, qualified_upgrade) -> None:
    """Defect: the check reads once, right after helm returns, so every qualified upgrade stops before Kyverno has
    removed the rules of the cell policies that the upgrade deleted."""
    monkeypatch.setattr(pu, "WEBHOOK_REWRITE_SECONDS", 30)
    stale = webhook_configuration(KYVERNO_RESOURCES, (["apps"], ["statefulsets"]))
    rewritten = webhook_configuration(KYVERNO_RESOURCES, (["apps"], ["deployments"]))
    result, runner, _ = run_upgrade(tmp_path, new_manifest=QUALIFIED_MANIFEST, webhook_reads=[[stale], [rewritten]])

    reads = [c for c in runner.calls if c[:2] == ["kubectl", "get"] and c[2].startswith("validatingwebhookconfigurations")]
    assert result == 0
    assert len(reads) == 2


def test_the_schema_check_uses_the_local_dsn_when_set(tmp_path: Path) -> None:
    runner = Recorded(tmp_path)
    runner._materialize_checkout()

    def local(argv, cwd, stdin):
        assert argv == ["uv", "run", "--frozen", "python", "-m", "cellctl.schema_check",
                        "--dsn-env", "EVERMATTER_CELLCTL_DSN"]
        assert cwd == runner.checkout / "infra/cellctl"
        assert stdin is None
        return pu.Completed(0)

    assert pu.schema_check(local, env_for(tmp_path), runner.checkout, in_pod=False) == (
        "the release's schema check passed against EVERMATTER_CELLCTL_DSN")


EARLIER_NAMES = {
    "EVERMATTER_PLATFORM_VALUES": "EXOMEM_PLATFORM_VALUES", "EVERMATTER_UPGRADE_DIR": "EXOMEM_UPGRADE_DIR",
    "EVERMATTER_CELLCTL_DSN": "EXOMEM_CELLCTL_DSN", "EVERMATTER_REPOSITORY": "EXOMEM_REPOSITORY",
    "EVERMATTER_KEY_RETENTION_VALUES": "EXOMEM_KEY_RETENTION_VALUES",
}


def test_an_operator_shell_that_still_exports_the_earlier_names_upgrades_as_before(tmp_path: Path) -> None:
    """Defect: the rename drops the earlier names, so an operator shell that exports them stops with 'set ...'."""
    retention = tmp_path / "key-retention-sources.json"
    new_names = {**env_for(tmp_path), "EVERMATTER_KEY_RETENTION_VALUES": str(retention)}
    env = {EARLIER_NAMES[name]: value for name, value in new_names.items()}
    runner = Recorded(tmp_path)

    assert pu.platform_upgrade([TAG], env, runner) == 0
    upgrade = next(call for call in runner.calls if call[:2] == ["helm", "upgrade"])
    assert str(retention) in upgrade
    assert ["gh", "workflow", "run", "cloud-deploy.yml", "--ref", "main", "-R", REPOSITORY] in runner.calls
    schema = next(call for call in runner.calls if "cellctl.schema_check" in call)
    assert schema[-2:] == ["--dsn-env", "EXOMEM_CELLCTL_DSN"]


def test_two_different_values_for_one_input_stop_the_upgrade_before_any_command_runs(tmp_path: Path, capsys) -> None:
    """Defect: one name silently wins, so the upgrade renders private values from a file the operator did not mean."""
    env = {**env_for(tmp_path), "EXOMEM_PLATFORM_VALUES": str(tmp_path / "other-values.yaml")}
    runner = Recorded(tmp_path)

    assert pu.platform_upgrade([TAG], env, runner) == 1

    message = capsys.readouterr().err
    assert message.startswith("settings: EVERMATTER_PLATFORM_VALUES and EXOMEM_PLATFORM_VALUES")
    assert str(tmp_path) not in message
    assert runner.calls == []


def test_the_repository_directory_error_names_the_variable_that_holds_the_path(tmp_path: Path, capsys) -> None:
    """Defect: the error names EVERMATTER_UPGRADE_DIR while the operator set EXOMEM_UPGRADE_DIR, so they look for a variable they never set."""
    env = {EARLIER_NAMES[name]: value for name, value in env_for(tmp_path).items()}
    env["EXOMEM_UPGRADE_DIR"] = str(pu.ROOT / "upgrade-inside-the-repository")

    assert pu.platform_upgrade([TAG], env, Recorded(tmp_path)) == 1

    assert "settings: EXOMEM_UPGRADE_DIR must be outside the repository" in capsys.readouterr().err


# The bootstrap runs on the host here, and asserts the pod's Linux /tmp path.
@pytest.mark.skipif(sys.platform != "linux", reason="the pod bootstrap's /tmp path is Linux-specific")
@pytest.mark.parametrize("schema_exit", [0, 1], ids=["passes", "stops-before-any-change"])
def test_without_a_local_dsn_the_tag_checks_the_schema_in_the_pod_and_removes_its_copy(
    tmp_path: Path, schema_exit: int, capsys
) -> None:
    env = env_for(tmp_path)
    del env["EVERMATTER_CELLCTL_DSN"]
    runner = Recorded(tmp_path, schema_exit=schema_exit)

    result = pu.platform_upgrade([TAG], env, runner)

    assert runner.cluster_schema_result is not None
    assert result == schema_exit
    call = next(c for c in runner.calls if c[0] == "kubectl" and "exec" in c)
    assert call[:8] == ["kubectl", "--namespace", "exomem-cloud", "exec", "-i", "deploy/cellctl",
                       "--", "/opt/cellctl/bin/python"]
    report = json.loads(runner.cluster_schema_result.stdout)
    assert report["dsn"] == "postgres://pod.invalid/cells"
    copy = Path(report["module"]).parents[1]
    assert copy.parent == Path("/tmp")
    assert not copy.exists()
    if schema_exit:
        assert runner.mutating() == []
        assert "schema-check" in capsys.readouterr().err
    else:
        assert runner.mutating()


def test_a_secret_contract_change_with_no_barrier_stops_the_command(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, secret_changed=True)
    assert result == 1
    assert runner.mutating() == []


def test_a_secret_contract_change_with_a_barrier_entry_needs_crossing(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, secret_changed=True, barriers=[OPERATOR_STEP])
    assert result == 1  # the entry exists but nothing passed --crossed
    assert runner.mutating() == []

    result, runner, _ = run_upgrade(tmp_path, ("--crossed", "secret-matrix-0.172.0"),
                                    secret_changed=True, barriers=[OPERATOR_STEP])
    assert result == 0
    assert any("--atomic" in c for c in runner.calls if c[:2] == ["helm", "upgrade"]
               and "--dry-run=server" not in c)


def test_an_unknown_crossed_id_is_refused(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, ("--crossed", "not-a-barrier"))
    assert result == 1
    assert runner.mutating() == []


def test_a_crossed_one_way_barrier_removes_atomic(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, ("--crossed", "key-conversion-0.173.0"),
                                    barriers=[ONE_WAY])
    assert result == 0
    upgrade = next(c for c in runner.calls if c[:2] == ["helm", "upgrade"] and "--dry-run=server" not in c)
    assert "--atomic" not in upgrade


def test_an_operator_step_barrier_keeps_atomic(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, ("--crossed", "secret-matrix-0.172.0"),
                                    barriers=[OPERATOR_STEP])
    assert result == 0
    upgrade = next(c for c in runner.calls if c[:2] == ["helm", "upgrade"] and "--dry-run=server" not in c)
    assert "--atomic" in upgrade


def test_a_cell_scope_barrier_between_releases_needs_no_crossed(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, barriers=[CELL_BARRIER])
    assert result == 0


def test_a_cell_scope_barrier_accepts_a_crossed_id_and_records_it(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, ("--crossed", "cell-format-0.173.0"),
                                    barriers=[CELL_ONE_WAY])
    assert result == 0
    bodies = [json.loads(b) for b in runner.stdin_bodies if b.lstrip().startswith('{')]
    deployment = next(b for b in bodies if b.get("environment") == "cloud-platform")
    assert sorted(deployment["payload"]["barriers_crossed"]) == [
        "cell-format-0.173.0", "secret-matrix-0.100.0"]
    # A cell-scope one-way changes nothing helm would roll back, so --atomic stays.
    upgrade = next(c for c in runner.calls if c[:2] == ["helm", "upgrade"]
                   and "--dry-run=server" not in c)
    assert "--atomic" in upgrade


def test_a_rerun_at_the_live_tag_still_records_an_unrecorded_barrier(tmp_path: Path) -> None:
    # Catches a barrier that a failed verify leaves unrecorded for good: helm already
    # moved the live tag to the target, so a range from the live tag is empty.
    result, runner, _ = run_upgrade(tmp_path, ("--crossed", "key-conversion-0.173.0"),
                                    barriers=[ONE_WAY], live_tag=TAG)
    assert result == 0
    bodies = [json.loads(b) for b in runner.stdin_bodies if b.lstrip().startswith('{')]
    deployment = next(b for b in bodies if b.get("environment") == "cloud-platform")
    assert "key-conversion-0.173.0" in deployment["payload"]["barriers_crossed"]

    result, runner, _ = run_upgrade(tmp_path / "again", barriers=[ONE_WAY], live_tag=TAG)
    assert result == 1  # still a mandatory platform entry until a record lists it
    assert runner.mutating() == []


def test_a_record_ahead_of_the_platform_cannot_hide_a_one_way_barrier(tmp_path: Path) -> None:
    # Catches a wrong or rolled-back record that lists a barrier the live release
    # has not crossed: the upgrade must still need --crossed and drop --atomic.
    ahead = {"payload": {"barriers_crossed": ["secret-matrix-0.100.0", "key-conversion-0.173.0"]}}
    result, runner, _ = run_upgrade(tmp_path, barriers=[ONE_WAY], detail=ahead)
    assert result == 1
    assert runner.mutating() == []

    result, runner, _ = run_upgrade(tmp_path / "crossed", ("--crossed", "key-conversion-0.173.0"),
                                    barriers=[ONE_WAY], detail=ahead)
    assert result == 0
    upgrade = next(c for c in runner.calls if c[:2] == ["helm", "upgrade"] and "--dry-run=server" not in c)
    assert "--atomic" not in upgrade


def test_the_dry_run_and_the_upgrade_share_the_post_renderer(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path)
    assert result == 0
    dry_run = next(c for c in runner.calls if "--dry-run=server" in c)
    upgrade = next(c for c in runner.calls if c[:2] == ["helm", "upgrade"]
                   and "--dry-run=server" not in c)
    assert "--post-renderer" in dry_run
    assert "--post-renderer" in upgrade


def test_a_tag_older_than_the_live_release_is_refused(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, tag="v0.170.0")
    assert result == 1
    assert runner.mutating() == []


def test_a_live_release_helm_status_cannot_read_needs_from(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, live_tag=None,
                                    status_fails=True, manifest_exists=True)
    assert result == 1
    assert runner.mutating() == []
    result, runner, _ = run_upgrade(tmp_path, ("--from", LIVE_TAG), live_tag=None,
                                    status_fails=True, manifest_exists=True)
    assert result == 0


def test_a_suspended_scheduler_cronjob_fails_the_verify(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(
        tmp_path,
        cronjobs="exomem-hosted-scheduler-exomem-access-delivery suspend=true\n"
                 "exomem-hosted-scheduler-exomem-reconcile suspend=false\n")
    assert result == 1
    assert any("state=failure" in " ".join(c) for c in runner.calls if "/statuses" in " ".join(c))
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)


def test_a_missing_storage_class_fails_the_verify(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, storage_class=False)
    assert result == 1
    assert any("state=failure" in " ".join(c) for c in runner.calls if "/statuses" in " ".join(c))
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)


def test_an_incomplete_csi_rollout_never_records_a_success(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, failures=["daemonset/exomem-platform-hcloud-csi-node"])
    assert result == 1
    assert any("state=failure" in " ".join(c) for c in runner.calls if "/statuses" in " ".join(c))
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)


def test_a_csi_rollout_to_zero_nodes_never_records_a_success(tmp_path: Path, capsys) -> None:
    # The API omits updatedNumberScheduled and numberReady when they are zero.
    result, runner, _ = run_upgrade(tmp_path, csi_rollout={"desiredNumberScheduled": 0})
    assert result == 1
    captured = capsys.readouterr()
    assert "no scheduled pods" in captured.out + captured.err
    assert any("state=failure" in " ".join(c) for c in runner.calls if "/statuses" in " ".join(c))
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)


def test_a_success_records_the_deployment_and_dispatches(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, ("--crossed", "secret-matrix-0.172.0"),
                                    barriers=[OPERATOR_STEP, OLD_BARRIER])
    assert result == 0

    bodies = [json.loads(b) for b in runner.stdin_bodies if b.lstrip().startswith('{')]
    deployment = next(b for b in bodies if b.get("environment") == "cloud-platform")
    assert deployment["ref"] == TAG
    assert sorted(deployment["payload"]["barriers_crossed"]) == [
        "secret-matrix-0.100.0", "secret-matrix-0.172.0"]

    statuses = [c for c in runner.calls if "deployments/4242/statuses" in " ".join(c)]
    assert any("state=success" in " ".join(c) for c in statuses)
    assert not any("state=failure" in " ".join(c) for c in statuses)
    assert any(c[:3] == ["gh", "workflow", "run"] and "cloud-deploy.yml" in c and "--ref" in c and "main" in c
               for c in runner.calls)


def test_the_first_platform_deployment_lists_every_barrier_at_or_below_the_tag(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, deployments=[], barriers=[OPERATOR_STEP, OLD_BARRIER],
                                    runner_args=["--crossed", "secret-matrix-0.172.0"])
    assert result == 0
    bodies = [json.loads(b) for b in runner.stdin_bodies if b.lstrip().startswith('{')]
    deployment = next(b for b in bodies if b.get("environment") == "cloud-platform")
    assert sorted(deployment["payload"]["barriers_crossed"]) == [
        "secret-matrix-0.100.0", "secret-matrix-0.172.0"]


def test_a_failed_upgrade_records_failure_and_dispatches_nothing(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, failures=["deployment/exomem-cloud-gateway"])
    assert result == 1
    bodies = [json.loads(b) for b in runner.stdin_bodies if b.lstrip().startswith('{')]
    deployment = next(b for b in bodies if b.get("environment") == "cloud-platform")
    assert deployment["ref"] == TAG
    assert deployment["payload"]["barriers_crossed"] == ["secret-matrix-0.100.0"]
    assert any("state=failure" in " ".join(c) for c in runner.calls if "/statuses" in " ".join(c))
    assert not any("state=success" in " ".join(c) for c in runner.calls if "/statuses" in " ".join(c))
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)


def test_a_platform_with_no_description_needs_from(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path, live_tag=False)
    assert result == 1
    assert runner.mutating() == []

    result, runner, _ = run_upgrade(tmp_path, ("--from", LIVE_TAG), live_tag=False)
    assert result == 0


def test_every_upgrade_writes_the_release_description(tmp_path: Path) -> None:
    result, runner, _ = run_upgrade(tmp_path)
    assert result == 0
    upgrade = next(c for c in runner.calls if c[:2] == ["helm", "upgrade"] and "--dry-run=server" not in c)
    assert f"platform-{TAG}" in upgrade


def plan_upgrade(tmp_path: Path, runner_args=(), tag: str = TAG, *, dsn: bool = True,
                 **recorded) -> tuple[int, Recorded, Path]:
    """`plan <tag>` against a platform at revision 7, with a real values file for the plan to hash."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "values.yaml").write_text("private: values\n")
    runner = Recorded(tmp_path, **recorded)
    result = pu.platform_upgrade(["plan", tag, *runner_args], apply_env(tmp_path, dsn=dsn), runner)
    return result, runner, tmp_path / "upgrade" / f"plan-{tag}.json"


END_COMMAND = "end-approval --note 'a b'"


def installed_end_command(tmp_path: Path) -> str:
    """A PATH on which `end-approval` is installed, as the start check looks for the end command's program."""
    program = tmp_path / "bin" / "end-approval"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    return f"{program.parent}{os.pathsep}{os.environ['PATH']}"


def apply_env(tmp_path: Path, *, dsn: bool = True) -> dict[str, str]:
    env = {**env_for(tmp_path), "EVERMATTER_UPGRADE_END_COMMAND": END_COMMAND, "PATH": installed_end_command(tmp_path)}
    if not dsn:
        del env["EVERMATTER_CELLCTL_DSN"]
    return env


# One approval covers one release: the operation and the tag, and no plan.
SCOPE = f"platform-upgrade {TAG}"
UNDO_BY_HAND = f"undo: Follow \"Undo an upgrade\" in the runbook, under a new approval of `{SCOPE}`"


@contextlib.contextmanager
def approved(env: dict[str, str], runner):
    """`approval` with the scope of `SCOPE` set, as a command does once it has read its tag."""
    with pu.approval(env, runner) as held:
        held.enter(SCOPE)
        yield held


END_CALL = ["end-approval", "--note", "a b", *SCOPE.split()]


def assert_the_wait_follows_the_end(runner: Recorded) -> None:
    """The end command ran once, and every call after it is a read of GitHub that carries no scope.

    This is what makes a run's wait safe: the approval ended before it, so a child of the wait cannot use it."""
    ends = [i for i, call in enumerate(runner.calls) if call[0] == "end-approval"]
    assert len(ends) == 1 and runner.calls[ends[0]] == END_CALL
    wait = runner.calls[ends[0] + 1:]
    assert wait and all(call[0] == "gh" and call[1] in ("run", "workflow") for call in wait)
    assert all(seen == (None, None) for seen in runner.scopes[ends[0] + 1:])
    assert runner.scopes[:ends[0] + 1] and all(seen == (SCOPE, SCOPE) for seen in runner.scopes[:ends[0] + 1])


def canary_line(out: str) -> str:
    """The line that says how the deploy run ended and whether the canary passed."""
    return next(line for line in out.splitlines() if line.startswith("canary: cloud-deploy run"))


def canary_outcome(out: str) -> str:
    """The one line that says which tag the platform runs and what the canary's outcome is."""
    return next(line for line in out.splitlines() if line.startswith("canary: the platform runs"))


def after_canary_line(out: str) -> str:
    """What a run prints once it says what the platform runs: the plan's own summary printed the undo text earlier."""
    return out.split("canary: the platform runs", 1)[1]


def test_a_plan_runs_the_server_dry_run_binds_what_helm_would_apply_and_changes_nothing(
    tmp_path: Path, capsys
) -> None:
    """Defect: a plan that leaves the dry run to the apply, that binds an offline render (the chart draws a new
    Secret value in every `helm template`), that omits what `apply` must hold the platform to, or that offers a Helm
    rollback across a one-way barrier, where the rollback is the step that loses data."""
    result, runner, plan_path = plan_upgrade(tmp_path)

    printed = capsys.readouterr().out
    plan = json.loads(plan_path.read_text())
    digest = hashlib.sha256(plan_path.read_bytes()).hexdigest()
    assert result == 0
    assert runner.mutating() == []
    dry_run = next(call for call in runner.calls if "--dry-run=server" in call)
    assert dry_run[:3] == ["helm", "upgrade", "--install"] and "-o json" in " ".join(dry_run)
    assert not any("exec" in call for call in runner.calls)
    assert f"plan: {plan_path}" in printed and f"plan sha256: {digest}" in printed
    # The render changes cellctl and adds the Job and the two CSI workloads.
    lines = printed.splitlines()
    summary = lines.index(f"from: {LIVE_TAG}")
    assert lines[summary:summary + 4] == [
        f"from: {LIVE_TAG}", f"to: {TAG}", f"revision: {LIVE_REVISION}", "changed objects: 4"]
    assert lines[-1] == f"approval: the approval is ended ({SCOPE})"
    assert {key: plan[key] for key in ("plan_version", "tag", "live_tag", "live_revision", "crossed", "rollback_mode")} == {
        "plan_version": 1, "tag": TAG, "live_tag": LIVE_TAG, "live_revision": LIVE_REVISION, "crossed": [],
        "rollback_mode": "--atomic"}
    assert plan["tag_commit"] == "abc123"
    assert plan["values"] == [{"path": str(tmp_path / "values.yaml"),
                               "sha256": hashlib.sha256(b"private: values\n").hexdigest()}]
    assert re.fullmatch(r"[0-9a-f]{64}", plan["dry_run_sha256"]) and "render_sha256" not in plan
    assert plan["schema_check"] == "the release's schema check passed against EVERMATTER_CELLCTL_DSN"
    # The live values are evidence of what ran. The undo is text for a person: the rollback to run, the record to
    # write again, and what the rollback does to cellctl. Nothing in the plan runs it.
    assert Path(plan["live_values"]["path"]).read_text() == LIVE_VALUES
    assert plan["live_values"]["sha256"] == hashlib.sha256(LIVE_VALUES.encode()).hexdigest()
    undo = plan["undo"]
    assert isinstance(undo, str)
    assert "`helm rollback exomem-platform 7 --namespace exomem-platform --wait --timeout 10m`" in undo
    assert f"record for {LIVE_TAG} with the barriers [\"secret-matrix-0.100.0\"]" in undo
    assert f"under a new approval of `{SCOPE}`" in undo and "as \"Record the platform Deployment\" in the runbook" in undo
    assert "repair the release by hand first, as step 6 of \"Undo an upgrade\" says" in undo and "Manual fallback" not in undo
    # The record waits for Helm's own word that the rollback finished, and the approval ends last.
    assert f"only when `helm status` reads `deployed` with the description `Rollback to {LIVE_REVISION}`" in undo
    assert undo.endswith(f"End the approval, also when a step stops you: `$EVERMATTER_UPGRADE_END_COMMAND {SCOPE}`.")
    assert "The rollback restores cellctl, and the old cellctl then resumes moving cells toward the release" in undo
    assert f"undo: {undo}" in printed

    # With no DSN, the pod half of the schema check is the one step that a plan cannot run, so it defers it.
    result, runner, no_dsn_path = plan_upgrade(tmp_path / "no-dsn", dsn=False)
    assert result == 0
    assert runner.mutating() == []
    assert not any("exec" in call for call in runner.calls)
    assert json.loads(no_dsn_path.read_text())["schema_check"] == "deferred to apply"
    assert "deferred to apply: schema check in the cellctl pod" in capsys.readouterr().out

    result, _, one_way_path = plan_upgrade(tmp_path / "one-way", ["--crossed", ONE_WAY["id"]], barriers=[ONE_WAY])
    undo = json.loads(one_way_path.read_text())["undo"]
    assert result == 0
    assert "helm rollback" not in undo and "cannot undo an upgrade" in undo


def test_a_plan_whose_undo_is_not_text_is_refused_and_says_to_plan_again(tmp_path: Path) -> None:
    """Defect: a plan from an earlier build, whose `undo` is a structure, that `run` prints as a dict after a failed
    canary instead of the steps a person follows."""
    _, _, plan_path = plan_upgrade(tmp_path)
    plan = json.loads(plan_path.read_text())
    plan["undo"] = {"supported": True}
    data = json.dumps(plan).encode()
    plan_path.write_bytes(data)

    with pytest.raises(pu.Stop, match="run `plan` again"):
        pu.load_plan(plan_path, hashlib.sha256(data).hexdigest())


def test_a_plan_reads_under_the_release_scope_and_ends_the_approval_however_it_ends(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Defect: a plan that reads the cluster before the scope is set, so the harness refuses its first Secret read
    (Helm keeps its release records in Secrets), or one that leaves the write grant open once it has printed the
    plan, for the person to forget."""
    for name in ("EVERMATTER_UPGRADE_SCOPE", "BWS_PROD_SCOPE"):
        monkeypatch.delenv(name, raising=False)

    result, runner, _ = plan_upgrade(tmp_path)

    assert result == 0
    assert runner.scopes and all(seen == (SCOPE, SCOPE) for seen in runner.scopes)
    assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]
    assert sum(call[0] == "end-approval" for call in runner.calls) == 1
    assert all(name not in os.environ for name in ("EVERMATTER_UPGRADE_SCOPE", "BWS_PROD_SCOPE"))
    assert "stays open" not in capsys.readouterr().out

    result, runner, _ = plan_upgrade(tmp_path / "failed", failures=["--dry-run=server"])
    assert result == 1
    assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]
    assert sum(call[0] == "end-approval" for call in runner.calls) == 1


@pytest.mark.parametrize(("vary", "outcome"), [("secret", 0), ("image", 1)], ids=["a-drawn-secret-value", "a-new-image"])
def test_an_apply_ignores_a_secret_value_drawn_anew_and_stops_before_any_change_on_a_new_image(
    tmp_path: Path, capsys, vary: str, outcome: int
) -> None:
    """Defect: a plan hash that moves on every run (a Secret drawn by the chart's randBytes), so an apply can never
    pass, or one that misses a changed Deployment, so the upgrade is not the one reviewed."""
    _, _, plan_path = plan_upgrade(tmp_path, dsn=False, dry_run_vary=vary)
    capsys.readouterr()
    runner = Recorded(tmp_path, dry_run_vary=vary)

    assert pu.platform_upgrade(["apply", str(plan_path)], apply_env(tmp_path, dsn=False), runner) == outcome

    if outcome == 0:
        assert runner.mutating() != []
    else:
        refusal = capsys.readouterr().err.splitlines()[-1]
        assert refusal.startswith("plan-manifest: ")
        assert runner.mutating() == []
        assert not any(call[0] in ("kubectl", "end-approval") and "exec" in call for call in runner.calls)


@pytest.mark.parametrize(("change", "refusal"), [
    ("the plan is edited to match a platform that moved", "plan: "),
    ("a values file changes", "plan-values: "),
    ("the live revision moves", "plan-live: "),
])
def test_an_apply_stops_before_any_change_when_the_plan_no_longer_holds(
    tmp_path: Path, capsys, change: str, refusal: str
) -> None:
    """Defect: an apply that trusts a plan the platform, the values or the file itself no longer match, so the
    approved review and the upgrade that runs are two different things. A stop after the scope is set ends the
    approval and says so; a plan file that is not the one `plan` wrote stops before any scope exists."""
    _, _, plan_path = plan_upgrade(tmp_path)
    live_revision = LIVE_REVISION
    if change.startswith("the plan is edited"):
        live_revision = 8
        plan_path.write_text(plan_path.read_text().replace('"live_revision": 7', '"live_revision": 8'))
    elif change == "a values file changes":
        (tmp_path / "values.yaml").write_text("private: other values\n")
    else:
        live_revision = 8
    capsys.readouterr()
    runner = Recorded(tmp_path, live_revision=live_revision)

    assert pu.platform_upgrade(["apply", str(plan_path)], apply_env(tmp_path), runner) == 1

    printed = capsys.readouterr()
    last = printed.err.splitlines()[-1]
    assert last.startswith(refusal)
    assert runner.mutating() == []
    assert not any("--dry-run=server" in call for call in runner.calls)
    if refusal == "plan: ":
        assert runner.calls == []  # no scope was set, so nothing ends
        assert "approval" not in printed.out
    else:
        # The stop's own text claims no end. The approval block says it, once, after the end command returned 0.
        assert "Nothing was changed. Read a new `card`" in last and "approval ended" not in last
        assert printed.out.splitlines()[-1] == f"approval: the approval is ended ({SCOPE})"
        assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]
        assert all(seen == (SCOPE, SCOPE) for seen in runner.scopes)


def test_an_unreadable_cluster_during_an_apply_ends_the_approval_and_prints_the_retry(
    tmp_path: Path, capsys
) -> None:
    """Defect: an apply whose first cluster read fails and that leaves the approval open, or says nothing about
    what to do next."""
    _, _, plan_path = plan_upgrade(tmp_path)
    capsys.readouterr()
    runner = Recorded(tmp_path, helm_read_error="Error: kubernetes cluster unreachable: connection refused")

    assert pu.platform_upgrade(["apply", str(plan_path)], apply_env(tmp_path), runner) == 1

    last = capsys.readouterr().err.splitlines()[-1]
    assert last.startswith("review: cannot read the live release") and "run `apply` again" in last
    assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]
    assert all(seen == (SCOPE, SCOPE) for seen in runner.scopes)
    assert runner.mutating() == []


@pytest.mark.parametrize("command", ["plan", "apply", "run"])
def test_a_step_that_sets_the_scope_refuses_to_start_without_the_end_command(
    tmp_path: Path, capsys, command: str
) -> None:
    """Defect: an approval nothing ends, because the variable that names the end command was never set."""
    _, _, plan_path = plan_upgrade(tmp_path)
    capsys.readouterr()
    runner = Recorded(tmp_path)

    assert pu.platform_upgrade([command, str(plan_path)], env_for(tmp_path), runner) == 1

    err = capsys.readouterr().err
    assert "settings: set EVERMATTER_UPGRADE_END_COMMAND" in err
    assert err.count("approval:") == 1 and "end it by hand: <your end command> platform-upgrade <tag>" in err
    assert runner.calls == []


def test_an_apply_runs_its_changes_under_the_scope_and_ends_the_approval_after_a_failed_upgrade(
    tmp_path: Path, monkeypatch
) -> None:
    """Defect: an apply whose commands (the cluster reads, the pod schema check, the upgrade) do not carry the
    approval's scope, so the harness cannot bind them to the release, or one that leaves the approval open when
    the upgrade fails."""
    for name in ("EVERMATTER_UPGRADE_SCOPE", "BWS_PROD_SCOPE"):
        monkeypatch.delenv(name, raising=False)
    _, _, plan_path = plan_upgrade(tmp_path, dsn=False)
    runner = Recorded(tmp_path, failures=["--timeout"])

    assert pu.platform_upgrade(["apply", str(plan_path)], apply_env(tmp_path, dsn=False), runner) == 1

    dry_run = next(i for i, call in enumerate(runner.calls) if "--dry-run=server" in call)
    exec_pod = next(i for i, call in enumerate(runner.calls) if call[:1] == ["kubectl"] and "exec" in call)
    first_change = next(i for i, call in enumerate(runner.calls) if runner.calls[i] in runner.mutating())
    assert dry_run < exec_pod < first_change
    # The scope holds from the first read to the end command, so the reads that the plan binds carry it as well.
    assert all(seen == (SCOPE, SCOPE) for seen in runner.scopes)
    assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]
    assert all(name not in os.environ for name in ("EVERMATTER_UPGRADE_SCOPE", "BWS_PROD_SCOPE"))


class Signalled(Recorded):
    """A platform that gets a signal while Helm upgrades it, or while the run waits for the canary."""

    def __init__(self, tmp_path: Path, number: int, *, during: str = "upgrade", **options) -> None:
        super().__init__(tmp_path, **options)
        self.number = number
        self.during = during

    def __call__(self, argv, cwd, stdin, timeout=None):
        result = super().__call__(argv, cwd, stdin, timeout)
        upgrading = argv[:2] == ["helm", "upgrade"] and "--dry-run=server" not in argv
        waiting = argv[1:3] == ["run", "list"] and self.dispatched
        if (upgrading, waiting) == (self.during == "upgrade", self.during == "canary") and (upgrading or waiting):
            os.kill(os.getpid(), self.number)
        return result


@pytest.mark.skipif(sys.platform != "linux", reason="SIGHUP and SIGTERM semantics are POSIX")
@pytest.mark.parametrize("number", [signal.SIGTERM, _SIGHUP], ids=["sigterm", "sighup"])
def test_a_sigterm_or_sighup_during_an_apply_ends_the_approval_and_exits_with_the_signals_status(
    tmp_path: Path, number: int
) -> None:
    """Defect: a terminal that closes or a process that is told to stop while Helm runs, which leaves the approval
    open until it expires, because Python ends the process without running its `finally` blocks."""
    _, _, plan_path = plan_upgrade(tmp_path)
    runner = Signalled(tmp_path, number)
    before = signal.getsignal(number)

    with pytest.raises(SystemExit) as stopped:
        pu.platform_upgrade(["apply", str(plan_path)], apply_env(tmp_path), runner)

    assert stopped.value.code == 128 + number
    assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]
    assert signal.getsignal(number) is before
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in runner.calls)


@pytest.mark.skipif(sys.platform != "linux", reason="SIGTERM semantics are POSIX")
def test_a_signal_hands_the_running_child_a_sigterm_and_never_a_sigkill(tmp_path: Path) -> None:
    """Defect: a stop that kills Helm with SIGKILL mid-upgrade, which leaves the release pending where Helm's own
    SIGTERM handler would cancel the upgrade and roll it back."""
    marker, ready = tmp_path / "marker", tmp_path / "ready"
    child = (f"import signal, sys, time, pathlib\n"
             f"signal.signal(signal.SIGTERM, lambda *_: (pathlib.Path({str(marker)!r}).write_text('sigterm'), sys.exit(0)))\n"
             f"pathlib.Path({str(ready)!r}).write_text('up')\n"
             "time.sleep(30)\n")

    def signal_when_ready() -> None:
        while not ready.exists():
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGTERM)

    def runner(argv, cwd, stdin):
        return pu.Completed(0) if argv[0] == "end-approval" else pu.subprocess_runner(argv, cwd, stdin)

    threading.Thread(target=signal_when_ready, daemon=True).start()
    with pytest.raises(SystemExit), approved({pu.END_COMMAND_ENV: "end-approval"}, runner):
        runner([sys.executable, "-c", child], None, None)

    assert marker.read_text() == "sigterm"


@pytest.mark.skipif(sys.platform != "linux", reason="SIGINT semantics are POSIX")
def test_an_interrupt_that_no_handler_catches_still_hands_the_running_child_a_sigterm(tmp_path: Path) -> None:
    """Defect: a Ctrl-C that ends the command and leaves Helm running with nothing to stop it, because only the
    signals with a handler stop the children."""
    marker, ready = tmp_path / "marker", tmp_path / "ready"
    child = (f"import pathlib, signal, sys, time\n"
             f"signal.signal(signal.SIGTERM, lambda *_: (pathlib.Path({str(marker)!r}).write_text('sigterm'), sys.exit(0)))\n"
             f"pathlib.Path({str(ready)!r}).write_text('up')\n"
             "time.sleep(30)\n")

    def interrupt_when_ready() -> None:
        while not ready.exists():
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=interrupt_when_ready, daemon=True).start()
    # A run that a shell started in the background ignores SIGINT, and then no interrupt arrives at all.
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises(KeyboardInterrupt):
            pu.subprocess_runner([sys.executable, "-c", child], None, None)
    finally:
        signal.signal(signal.SIGINT, previous)

    deadline = time.monotonic() + 5
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.read_text() == "sigterm" and not pu.CHILDREN


@pytest.mark.skipif(sys.platform != "linux", reason="SIGTERM semantics are POSIX")
def test_a_signal_runs_the_end_command_before_it_waits_for_a_child_that_ignores_sigterm(tmp_path: Path) -> None:
    """Defect: a stop that waits for Helm to leave before it ends the approval, so a child that ignores SIGTERM
    keeps the write grant open for the wait, and the process may be killed before it ends the grant at all."""
    ready = tmp_path / "ready"
    child = ("import os, pathlib, signal, time\n"
             "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
             f"pathlib.Path({str(ready)!r}).write_text(str(os.getpid()))\n"
             "time.sleep(10)\n")
    moments: dict[str, float] = {}

    def runner(argv, cwd, stdin):
        if argv[0] == "end-approval":
            moments["ended"] = time.monotonic()
            return pu.Completed(0)
        return pu.subprocess_runner([sys.executable, "-c", child], cwd, stdin)

    def signal_when_ready() -> None:
        while not ready.exists():
            time.sleep(0.02)
        moments["sent"] = time.monotonic()
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=signal_when_ready, daemon=True).start()
    try:
        with pytest.raises(SystemExit) as stopped, approved({pu.END_COMMAND_ENV: "end-approval"}, runner):
            runner(["helm"], None, None)
    finally:  # nothing sends SIGKILL, by design, so the test stops its own child
        with contextlib.suppress(ProcessLookupError, ValueError):
            os.kill(int(ready.read_text()), signal.SIGKILL)

    assert stopped.value.code == 128 + signal.SIGTERM
    assert moments["ended"] - moments["sent"] < 1.0
    assert time.monotonic() - moments["sent"] < 5.0  # the child sleeps 10 s: the stop does not wait for it
    assert not pu.CHILDREN


class EndFails(Recorded):
    """A platform whose end command exits 3, or is not installed."""

    def __init__(self, tmp_path: Path, how: str, **options) -> None:
        super().__init__(tmp_path, **options)
        self.how = how

    def __call__(self, argv, cwd, stdin, timeout=None):
        result = super().__call__(argv, cwd, stdin, timeout)
        if argv[0] != "end-approval":
            return result
        if self.how == "missing":
            raise FileNotFoundError("end-approval: not installed")
        return pu.Completed(3, "", "grant service unreachable")


@pytest.mark.parametrize(("how", "said"), [
    ("exit", "`end-approval` exited 3: grant service unreachable"),
    ("missing", f"{pu.END_COMMAND_ENV} did not run: end-approval: not installed"),
], ids=["exits-non-zero", "not-installed"])
def test_a_command_says_the_approval_is_ended_only_after_the_end_command_returned_zero(
    tmp_path: Path, capsys, how: str, said: str
) -> None:
    """Defect: a command that tells the person that the approval is ended while its end command failed, so the
    person leaves the write grant open until it expires. The step's own result stands."""
    _, _, plan_path = plan_upgrade(tmp_path)
    capsys.readouterr()

    result = pu.platform_upgrade(["apply", str(plan_path)], apply_env(tmp_path), EndFails(tmp_path, how))

    printed = capsys.readouterr()
    assert result == 0
    assert f"approval: the approval may still be open: {said}" in printed.err
    assert "is ended" not in printed.out + printed.err


@pytest.mark.skipif(sys.platform != "linux", reason="SIGTERM semantics are POSIX")
def test_a_signal_waits_for_a_hanging_end_command_only_as_long_as_it_says_and_never_signals_it(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Defect: a stop that waits without a limit for an end command that hangs, so the process that the operator
    stopped keeps running, or one that sends SIGTERM to the end command while it is closing the approval."""
    monkeypatch.setattr(pu, "END_COMMAND_SIGNAL_SECONDS", 0.3)
    ready = tmp_path / "ready"
    helm = f"import pathlib, time\npathlib.Path({str(ready)!r}).write_text('up')\ntime.sleep(30)\n"
    moments: dict[str, float] = {}

    def runner(argv, cwd, stdin):
        code = "import time\ntime.sleep(30)\n" if argv[0] == "end-approval" else helm
        return pu.subprocess_runner([sys.executable, "-c", code], cwd, stdin)

    def signal_when_ready() -> None:
        while not ready.exists():
            time.sleep(0.02)
        moments["sent"] = time.monotonic()
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=signal_when_ready, daemon=True).start()
    try:
        with pytest.raises(SystemExit) as stopped, approved({pu.END_COMMAND_ENV: "end-approval"}, runner):
            runner(["helm"], None, None)
        moments["left"] = time.monotonic()
        hung = list(pu.CHILDREN)
        alive = [child.poll() is None for child in hung]
    finally:
        for child in list(pu.CHILDREN):
            child.kill()
        deadline = time.monotonic() + 5
        while pu.CHILDREN and time.monotonic() < deadline:
            time.sleep(0.02)

    assert stopped.value.code == 128 + signal.SIGTERM
    assert 0.3 <= moments["left"] - moments["sent"] < 3.0
    assert len(hung) == 1 and alive == [True]  # the end command's own process got no SIGTERM
    assert "approval: the approval may still be open: the end command did not return within 0.3 s" in capsys.readouterr().err


def live_state(tmp_path: Path) -> dict | None:
    """What `live.json` holds in the upgrade directory, or None when there is no such file."""
    path = tmp_path / "upgrade" / "live.json"
    return json.loads(path.read_text()) if path.exists() else None


def test_an_apply_records_the_tag_that_runs_afterwards_for_the_approval_card(tmp_path: Path) -> None:
    """Defect: a state file that still names the old tag after the upgrade completed, so the approval card shows
    the next approver a platform that no longer runs, or one that a failed upgrade has changed."""
    _, _, plan_path = plan_upgrade(tmp_path)
    assert live_state(tmp_path) is None

    assert pu.platform_upgrade(["apply", str(plan_path)], apply_env(tmp_path), Recorded(tmp_path)) == 0

    state = live_state(tmp_path)
    assert state is not None and state["live_tag"] == TAG
    assert pu.parse_stamp(state["recorded_at"]) is not None and state["recorded_at"].endswith("Z")
    assert (tmp_path / "upgrade" / "live.json").stat().st_mode & 0o777 == 0o600
    assert not list((tmp_path / "upgrade").glob(".live.json.*"))

    # An upgrade that fails changes no tag, so the file keeps what it held.
    failed = tmp_path / "failed"
    _, _, failed_plan = plan_upgrade(failed)
    pu.write_live_state(failed / "upgrade", LIVE_TAG, pu.datetime(2026, 12, 20, tzinfo=pu.UTC))
    assert pu.platform_upgrade(["apply", str(failed_plan)], apply_env(failed),
                               Recorded(failed, failures=["--timeout"])) == 1
    assert live_state(failed)["live_tag"] == LIVE_TAG


@pytest.mark.parametrize(("held", "expected"), [
    (None, LIVE_TAG),
    ({"live_tag": TAG, "recorded_at": "2026-12-21T09:00:00Z"}, TAG),
    ({"live_tag": "v0.100.0", "recorded_at": "2026-12-19T09:00:00Z"}, LIVE_TAG),
    ("not json", LIVE_TAG),
])
def test_the_card_seeds_the_live_file_only_when_it_is_absent_or_older_than_the_record(
    tmp_path: Path, held, expected: str
) -> None:
    """Defect: a card that overwrites a file that an upgrade wrote after the record, so the card then shows an
    older tag than the platform runs, or one that never seeds a missing or unreadable file."""
    directory = tmp_path / "upgrade"
    directory.mkdir()
    if held is not None:
        (directory / "live.json").write_text(held if isinstance(held, str) else json.dumps(held))
    env = {"EVERMATTER_REPOSITORY": REPOSITORY, "EVERMATTER_UPGRADE_DIR": str(directory)}

    assert pu.platform_upgrade(["card", TAG], env, card_for(tmp_path, [])) == 0

    state = live_state(tmp_path)
    assert state["live_tag"] == expected
    if expected == LIVE_TAG:
        assert state["recorded_at"] == RECORDED_AT
        assert (directory / "live.json").stat().st_mode & 0o777 == 0o600


def test_a_live_file_that_cannot_be_written_never_changes_the_outcome_of_a_change(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Defect: a full disk that turns an upgrade which completed into a failure, or stops it before the
    `cloud-deploy` dispatch that moves the cells."""
    _, _, plan_path = plan_upgrade(tmp_path)
    capsys.readouterr()

    def full_disk(*_args) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(pu, "write_live_state", full_disk)
    runner = Recorded(tmp_path)

    assert pu.platform_upgrade(["apply", str(plan_path)], apply_env(tmp_path), runner) == 0

    assert "live.json: not written (No space left on device)" in capsys.readouterr().out
    assert runner.dispatched


def test_a_write_that_fails_leaves_the_old_live_file_whole_and_no_temporary_file(tmp_path: Path, monkeypatch) -> None:
    """Defect: a write that dies half way and leaves a partial file where the approval card reads, or a litter of
    temporary files in the private upgrade directory."""
    pu.write_live_state(tmp_path, TAG, pu.datetime(2026, 12, 21, tzinfo=pu.UTC))
    before = (tmp_path / "live.json").read_text()

    def refused(*_args) -> None:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(pu.os, "replace", refused)
    with pytest.raises(OSError):
        pu.write_live_state(tmp_path, LIVE_TAG, pu.datetime(2026, 12, 22, tzinfo=pu.UTC))

    assert (tmp_path / "live.json").read_text() == before
    assert [path.name for path in tmp_path.iterdir()] == ["live.json"]


def test_a_plan_after_an_undo_reads_the_tag_from_the_revision_that_the_rollback_restored(
    tmp_path: Path, capsys
) -> None:
    """Defect: a rollback leaves the description `Rollback to 7` and no tag, so the next plan stops and asks for
    --from, or reads no live tag and plans a first install over a live platform."""
    result, _, plan_path = plan_upgrade(
        tmp_path / "chain", live_description="Rollback to 7", live_revision=9,
        revision_descriptions={7: "Rollback to 5", 5: f"platform-{LIVE_TAG}"})
    assert result == 0
    assert json.loads(plan_path.read_text())["live_tag"] == LIVE_TAG

    capsys.readouterr()
    result, _, _ = plan_upgrade(tmp_path / "untagged", live_description="Rollback to 7", live_revision=9,
                                revision_descriptions={7: "Upgrade complete"})
    assert result == 1
    assert capsys.readouterr().err.splitlines()[-1].startswith("from: a live release exists but its tag")


def test_the_one_process_form_says_that_it_runs_without_a_plan_or_a_scope(tmp_path: Path, capsys) -> None:
    """Defect: a person who runs `platform_upgrade.py <tag>` and takes it for the approved path, when it binds no
    plan and sets no scope for a grant to bind."""
    result, runner, _ = run_upgrade(tmp_path)

    assert result == 0
    assert "runs without a plan and without an approval scope" in capsys.readouterr().out
    assert all(seen == (None, None) for seen in runner.scopes)


def test_an_unreachable_cluster_stops_the_review_before_the_dry_run_and_only_not_found_means_a_first_install(
    tmp_path: Path, capsys
) -> None:
    """Defect: a failed Helm read taken for "no live release", so the review plans a first install over a platform
    it could not see, and the dry run and the upgrade follow. The same read answering "release: not found" is
    still a first install."""
    unreachable = 'Error: kubernetes cluster unreachable: Get "https://203.0.113.9/version": connection refused'
    result, runner, calls = run_upgrade(tmp_path / "down", helm_read_error=unreachable)

    refusal = capsys.readouterr().err.splitlines()[-1]
    assert result == 1
    assert refusal.startswith("review: cannot read the live release")
    assert "kubernetes cluster unreachable" in refusal
    assert not any("--dry-run=server" in call for call in calls)
    assert runner.mutating() == []

    result, runner, calls = run_upgrade(tmp_path / "new", live_tag=None, manifest_exists=False, deployments=[])
    assert result == 0
    assert any("--dry-run=server" in call for call in calls)


class Carded(Recorded):
    """A platform whose git history the card reads: the chart files that changed, and each tag's own files."""

    def __init__(self, tmp_path: Path, *, chart_files: list[str], shown: dict[str, str], **options) -> None:
        super().__init__(tmp_path, **options)
        self.chart_files = chart_files
        self.shown = shown

    def __call__(self, argv, cwd, stdin, timeout=None):
        argv = [str(a) for a in argv]
        if argv[:2] == ["git", "diff"] and argv[-1] == "infra/helm/platform":
            self.calls.append(argv)
            self.timeouts.append(timeout)
            self.scopes.append((os.environ.get("EVERMATTER_UPGRADE_SCOPE"), os.environ.get("BWS_PROD_SCOPE")))
            return pu.Completed(0, "".join(f"{path}\n" for path in self.chart_files))
        if argv[:2] == ["git", "show"]:
            self.calls.append(argv)
            self.timeouts.append(timeout)
            self.scopes.append((os.environ.get("EVERMATTER_UPGRADE_SCOPE"), os.environ.get("BWS_PROD_SCOPE")))
            return pu.Completed(0, self.shown[argv[2]])
        return super().__call__(argv, cwd, stdin, timeout)


def card_for(tmp_path: Path, barriers: list[dict], *, chart_extra: dict | None = None, **options) -> Carded:
    chart = "infra/helm/platform"
    pin = lambda letter: "sha256:" + letter * 64  # noqa: E731
    old_values = {"csi": {"image": {"tag": f"v1@{pin('a')}"}}, "unchanged": {"digest": pin("c")}, "gone": {"digest": pin("e")}}
    new_values = {"csi": {"image": {"tag": f"v2@{pin('b')}"}}, "unchanged": {"digest": pin("c")}, "added": {"digest": pin("d")},
                  **(chart_extra or {})}
    barrier_file = json.dumps({"schema_version": 1, "barriers": barriers})
    return Carded(
        tmp_path,
        chart_files=[f"{chart}/templates/a.yaml", f"{chart}/templates/b.yaml", f"{chart}/values.yaml"],
        shown={f"{LIVE_TAG}:{chart}/values.yaml": yaml.safe_dump(old_values),
               f"{TAG}:{chart}/values.yaml": yaml.safe_dump(new_values),
               f"{TAG}:infra/contracts/upgrade-barriers-v1.json": barrier_file},
        **options)


def card_env(tmp_path: Path, values: str | None = "private: values\n") -> dict[str, str]:
    """The card's environment: the repository, and the private values file when `values` is text."""
    env = {"EVERMATTER_REPOSITORY": REPOSITORY}
    if values is not None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        (tmp_path / "values.yaml").write_text(values)
        env["EVERMATTER_PLATFORM_VALUES"] = str(tmp_path / "values.yaml")
    return env


def test_the_card_reads_no_cluster_and_shows_the_tag_the_changes_and_the_undo(tmp_path: Path, capsys) -> None:
    """Defect: an approval card that reads the cluster, so the person must approve before they can read it, or
    one that shows the recorded tag as the live one, hides which image pins change or says nothing about the undo."""
    runner = card_for(tmp_path, [OPERATOR_STEP])
    (tmp_path / "values.yaml").write_text("private: values\n")

    assert pu.platform_upgrade(["card", TAG], card_env(tmp_path), runner) == 0

    lines = capsys.readouterr().out.splitlines()
    assert {call[0] for call in runner.calls} <= {"git", "gh"}
    assert all(call[1] == "api" and "--input" not in call for call in runner.calls if call[0] == "gh")
    assert runner.mutating() == []
    assert all(seen == (None, None) for seen in runner.scopes)
    def line(prefix: str) -> str:
        return next(text for text in lines if text.startswith(prefix))

    assert lines[0] == f"Platform upgrade to {TAG}"
    assert f"platform-upgrade {TAG}" in line("Approval scope")
    assert LIVE_TAG in line("From:") and "not read from the cluster" in line("From:")
    assert "3 files" in line("Chart:") and "templates 2" in line("Chart:")
    # An unchanged pin shows nowhere, and an added or removed pin shows.
    pins = [text for text in lines if text.startswith("  ")]
    assert sorted(pins) == [
        f"  added.digest: new -> sha256:{'d' * 12}",
        f"  csi.image.tag: v1@sha256:{'a' * 12} -> v2@sha256:{'b' * 12}",
        f"  gone.digest: sha256:{'e' * 12} -> removed"]
    assert OPERATOR_STEP["id"] in line("Platform barriers")
    # The card holds no undo steps and names no record tag: the plan prints them.
    undo = line("Undo:")
    assert undo.startswith("Undo: supported") and "Undo an upgrade" in undo and LIVE_TAG not in undo


def test_the_card_says_when_the_undo_is_not_supported_and_when_nothing_is_recorded(tmp_path: Path, capsys) -> None:
    """Defect: a card that offers an undo across a one-way barrier, where the rollback loses data, or that
    reads a platform with no record as one that runs the newest release."""
    _, _, plan_path = plan_upgrade(tmp_path / "plan", ["--crossed", ONE_WAY["id"]], barriers=[ONE_WAY])
    plan_note = json.loads(plan_path.read_text())["undo"]
    capsys.readouterr()

    runner = card_for(tmp_path / "one-way", [ONE_WAY])
    assert pu.platform_upgrade(["card", TAG], card_env(tmp_path / "one-way"), runner) == 0
    shown = capsys.readouterr().out
    assert f"Undo: not supported. A one-way barrier is open ({ONE_WAY['id']}). {plan_note}" in shown

    runner = card_for(tmp_path / "one-way-unchecked", [ONE_WAY])
    assert pu.platform_upgrade(["card", TAG], card_env(tmp_path / "one-way-unchecked", None), runner) == 0
    assert f"Undo: not supported. A one-way barrier is open ({ONE_WAY['id']}). {plan_note}" in capsys.readouterr().out

    runner = card_for(tmp_path / "none", [], deployments=[])
    assert pu.platform_upgrade(["card", TAG], card_env(tmp_path / "none"), runner) == 0
    assert "no platform Deployment is recorded" in capsys.readouterr().out

    runner = card_for(tmp_path / "older", [], deployments=[{"id": 9001, "ref": "v0.180.0"}])
    assert pu.platform_upgrade(["card", TAG], card_env(tmp_path / "older"), runner) == 1
    assert "the platform does not downgrade" in capsys.readouterr().err


def test_a_card_for_the_tag_the_platform_already_runs_says_that_the_approval_covers_a_rerun_or_the_undo(
    tmp_path: Path, capsys
) -> None:
    """Defect: an upgrade card for a release that the platform already runs, which asks a person to approve a change
    that does not exist, or says that the approval serves only the undo when `run <tag>` under it applies the
    release again."""
    runner = card_for(tmp_path, [OPERATOR_STEP], deployments=[{"id": 9001, "ref": TAG, "created_at": RECORDED_AT}])
    (tmp_path / "upgrade").mkdir()
    env = {**card_env(tmp_path), "EVERMATTER_UPGRADE_DIR": str(tmp_path / "upgrade")}

    assert pu.platform_upgrade(["card", TAG], env, runner) == 0

    lines = capsys.readouterr().out.splitlines()
    assert live_state(tmp_path)["live_tag"] == TAG  # the card still heals the state file
    assert lines[0].startswith(f"The platform already runs {TAG} (recorded {RECORDED_AT}).")
    assert SCOPE in lines[0] and f"`run {TAG}`" in lines[0] and "applies the same release again" in lines[0]
    assert "Undo an upgrade" in lines[0]
    assert not any(line.startswith(("Platform upgrade to", "Approval scope", "From:", "Chart:")) for line in lines)
    assert runner.mutating() == []


@pytest.mark.parametrize(("private", "chart", "expected"), [
    ("operatorDeploy: {enabled: true, minimumRelease: v0.170.0}\n", None, "Undo: not supported. The independent cell image floor"),
    ("operatorDeploy: {minimumRelease: v0.170.0}\n", {"operatorDeploy": {"enabled": True, "minimumRelease": ""}},
     "Undo: not supported. The independent cell image floor"),
    ("operatorDeploy: {enabled: false, minimumRelease: v0.170.0}\n", None, "Undo: supported, by hand."),
    ("operatorDeploy: {enabled: true}\n", {"operatorDeploy": {"enabled": False, "minimumRelease": ""}},
     "Undo: supported, by hand."),
    ("private: values\n", None, "Undo: supported, by hand."),
    (None, None, "Undo: unchecked. A cell image floor makes it unsupported, and EVERMATTER_PLATFORM_VALUES is not set"),
    ("{not: closed\n", None, "Undo: unchecked. A cell image floor makes it unsupported, and the private values file cannot"),
    ("- a list\n", None, "Undo: unchecked. A cell image floor makes it unsupported, and the private values file holds no mapping"),
], ids=["floor-in-private", "floor-over-chart-keys", "floor-off", "chart-off-private-on-nothing", "no-floor",
        "no-values-file-set", "unreadable", "not-a-mapping"])
def test_the_card_judges_the_undo_by_the_cell_image_floor_that_the_private_values_select(
    tmp_path: Path, capsys, private: str | None, chart: dict | None, expected: str
) -> None:
    """Defect: a card that offers an undo where the independent cell image floor is selected, which a Helm
    rollback can remove, or that says the undo is supported for a platform it could not judge."""
    runner = card_for(tmp_path, [], chart_extra=chart)

    assert pu.platform_upgrade(["card", TAG], card_env(tmp_path, private), runner) == 0

    out = capsys.readouterr().out
    assert next(line for line in out.splitlines() if line.startswith("Undo:")).startswith(expected)
    assert "v0.170.0" not in out and "private: values" not in out  # the private file is read and never printed


@pytest.fixture
def no_waiting(monkeypatch) -> list[float]:
    """The command's own clock, with no wait: each sleep is recorded and returns at once."""
    naps: list[float] = []
    monkeypatch.setattr(pu, "time", types.SimpleNamespace(monotonic=time.monotonic, sleep=naps.append))
    return naps


def run_release(tmp_path: Path, args=(), tag: str = TAG, *, runner: Recorded | None = None,
                private_values: str = "private: values\n", **recorded) -> tuple[int, Recorded]:
    """`run <tag>` against a platform at revision 7, with the approval's end command set."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "values.yaml").write_text(private_values)
    runner = runner or Recorded(tmp_path, **recorded)
    return pu.platform_upgrade(["run", tag, *args], apply_env(tmp_path), runner), runner


def index_of(runner: Recorded, *prefix: str, after: int = 0) -> int:
    return next(i for i, call in enumerate(runner.calls) if i >= after and call[:len(prefix)] == list(prefix))


def test_a_run_plans_applies_that_plan_waits_for_the_canary_and_ends_the_approval_once(
    tmp_path: Path, monkeypatch, no_waiting, capsys
) -> None:
    """Defect: a run that ends the approval between its steps (the person approves twice), reads the run list
    before its own dispatch, so it waits on an older run, or reports success while the run is still going."""
    for name in ("EVERMATTER_UPGRADE_SCOPE", "BWS_PROD_SCOPE"):
        monkeypatch.delenv(name, raising=False)

    result, runner = run_release(tmp_path, deploy_lag=1, deploy_polls=2)

    assert result == 0
    dry_runs = [i for i, call in enumerate(runner.calls) if "--dry-run=server" in call]
    baseline = index_of(runner, "gh", "run", "list")
    upgrade = next(i for i, call in enumerate(runner.calls) if call in runner.mutating() and call[:2] == ["helm", "upgrade"])
    dispatch = index_of(runner, "gh", "workflow", "run")
    polls = [i for i, call in enumerate(runner.calls) if call[:3] == ["gh", "run", "list"]]
    log = index_of(runner, "gh", "run", "view")
    assert len(dry_runs) == 2 and dry_runs[1] < upgrade  # the plan's review, then the apply's
    assert polls[0] < upgrade < dispatch < polls[1] and polls[-1] < log  # a baseline read, then reads after the dispatch
    assert baseline == polls[0] and no_waiting  # the run was still going at the first read after the dispatch
    assert runner.calls[log][:6] == ["gh", "run", "view", "101", "--log", "-R"]
    assert_the_wait_follows_the_end(runner)
    assert upgrade < index_of(runner, "end-approval") < polls[1] < log  # the approval ends before the first wait read
    assert not any(call[:2] == ["helm", "rollback"] for call in runner.calls)
    assert canary_line(capsys.readouterr().out).endswith("passed")
    assert (tmp_path / "upgrade" / f"plan-{TAG}.json").exists()


@pytest.mark.parametrize("stop", ["CANARY_WAIT_TIMEOUT", "ROLLOUT_PAUSED UPGRADE_READINESS_TIMEOUT"],
                         ids=["canary-timeout", "rollout-paused"])
def test_a_run_whose_canary_failed_leaves_the_platform_prints_the_undo_text_and_never_undoes(
    tmp_path: Path, no_waiting, capsys, stop: str
) -> None:
    """Defect: a run that rolls the platform back by itself after `cloud-deploy` moved the fleet's cell image to the
    new release, which Substrate then refuses to move back, so the next deploy stops before it reads the record."""
    result, runner = run_release(tmp_path, deploy_conclusion="failure", deploy_stop=stop)

    out = capsys.readouterr().out
    assert result == 1
    assert not any(call[0] == "gh" and "--input" in call and "restore" in " ".join(call) for call in runner.calls)
    assert f"the platform runs {TAG}." in canary_outcome(out) and "did not pass" in canary_outcome(out)
    assert UNDO_BY_HAND in after_canary_line(out)
    assert "`helm rollback exomem-platform 7 --namespace exomem-platform --wait --timeout 10m`" in after_canary_line(out)
    assert "platform_upgrade.py undo" not in out
    assert_the_wait_follows_the_end(runner)
    lines = out.splitlines()
    assert lines.index(f"approval: the approval is ended ({SCOPE})") < lines.index(canary_line(out))


def test_a_run_whose_canary_failed_names_why_when_the_plan_offers_no_undo(tmp_path: Path, no_waiting, capsys) -> None:
    """Defect: undo steps printed for a plan that holds none, across a one-way barrier where the rollback is
    the step that loses data."""
    result, runner = run_release(tmp_path, ["--crossed", ONE_WAY["id"]], barriers=[ONE_WAY],
                                 deploy_conclusion="failure", deploy_stop="CANARY_WAIT_TIMEOUT")

    out = capsys.readouterr().out
    assert result == 1
    assert "undo: The upgrade crosses a one-way barrier" in after_canary_line(out) and "helm rollback" not in out
    assert_the_wait_follows_the_end(runner)


def test_a_run_ends_at_its_ceiling_when_the_canary_never_finishes_and_ends_the_approval(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Defect: a run that waits without a ceiling for a `cloud-deploy` run that never ends, or one that
    stops without saying which tag the platform runs, so the person guesses between the old and the new one."""
    clock = [0.0]
    monkeypatch.setattr(pu, "time", types.SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))

    result, runner = run_release(tmp_path, deploy_polls=10**6)

    printed = capsys.readouterr()
    assert result == 1
    outcome = canary_outcome(printed.out)
    assert f"runs {TAG}" in outcome and "unknown" in outcome and "still in_progress" in outcome
    assert UNDO_BY_HAND in after_canary_line(printed.out)
    assert pu.DEPLOY_WAIT_SECONDS <= clock[0] < pu.DEPLOY_WAIT_SECONDS + 2 * pu.DEPLOY_POLL_SECONDS
    assert_the_wait_follows_the_end(runner)


class Flaky(Recorded):
    """A GitHub whose reads of the canary run fail: `list_fails` says for each read of the run list after the
    dispatch whether it fails, and `view_fails` is how many reads of the run's log fail first."""

    def __init__(self, tmp_path: Path, *, list_fails=(), view_fails: int = 0, **options) -> None:
        super().__init__(tmp_path, **options)
        self.list_fails = list(list_fails)
        self.view_fails = view_fails

    def __call__(self, argv, cwd, stdin, timeout=None):
        result = super().__call__(argv, cwd, stdin, timeout)
        if self.dispatched and argv[1:3] == ["run", "list"] and self.list_fails and self.list_fails.pop(0):
            return pu.Completed(1, "", "HTTP 502")
        if argv[1:3] == ["run", "view"] and self.view_fails > 0:
            self.view_fails -= 1
            return pu.Completed(1, "", "HTTP 502")
        return result


@pytest.mark.parametrize(("list_fails", "polls", "passed"), [
    ([True] * 5, 0, True),
    ([True] * 6, 0, False),
    ([True, True, True, False, True, True, True], 4, True),  # the double counts a failed read as a poll too
], ids=["five-in-a-row", "six-in-a-row", "six-in-all-never-six-in-a-row"])
def test_a_run_reads_the_run_list_again_up_to_five_times_in_a_row_and_then_says_the_outcome_is_unknown(
    tmp_path: Path, no_waiting, capsys, list_fails: list[bool], polls: int, passed: bool
) -> None:
    """Defect: a run that gives up on the canary at the first failed read of GitHub, or one that never gives up
    on a GitHub that is down, or that counts failures that were not in a row."""
    runner = Flaky(tmp_path, list_fails=list_fails, deploy_polls=polls)

    result, _ = run_release(tmp_path, runner=runner)

    out = capsys.readouterr().out
    assert result == (0 if passed else 1)
    if passed:
        assert canary_line(out).endswith("passed")
    else:
        assert f"runs {TAG}" in canary_outcome(out) and "unknown" in canary_outcome(out)
        assert "run list failed" in canary_outcome(out)
        assert UNDO_BY_HAND in after_canary_line(out)
        assert not any(call[:3] == ["gh", "run", "view"] for call in runner.calls)
    assert_the_wait_follows_the_end(runner)


@pytest.mark.parametrize(("view_fails", "passed"), [(5, True), (6, False)], ids=["five-in-a-row", "six-in-a-row"])
def test_a_run_reads_the_log_again_up_to_five_times_and_then_says_the_outcome_is_unknown(
    tmp_path: Path, no_waiting, capsys, view_fails: int, passed: bool
) -> None:
    """Defect: a canary reported as failed or unknown because one read of the log failed while GitHub was busy."""
    runner = Flaky(tmp_path, view_fails=view_fails)

    result, _ = run_release(tmp_path, runner=runner)

    out = capsys.readouterr().out
    assert result == (0 if passed else 1)
    assert no_waiting  # the rereads wait between reads
    if passed:
        assert canary_line(out).endswith("passed")
    else:
        assert f"runs {TAG}" in canary_outcome(out) and "unknown" in canary_outcome(out)
        assert UNDO_BY_HAND in after_canary_line(out)


@pytest.mark.parametrize(("conclusion", "stop"), [
    ("failure", "ATTESTATION_UNVERIFIED"),
    ("failure", "SUBSTRATE_UNREACHABLE"),
    ("failure", None),
    ("cancelled", None),
    ("success", "CLOUD_DEPLOY_NOT_CONFIGURED"),
    ("failure", "CANARY_ON_TARGET"),
], ids=["unverified-image", "substrate-down", "no-stop-line", "replaced-run", "nothing-ran", "a-stop-the-conclusion-denies"])
def test_a_run_whose_deploy_run_says_nothing_about_the_canary_leaves_the_platform_and_says_so(
    tmp_path: Path, no_waiting, capsys, conclusion: str, stop: str | None
) -> None:
    """Defect: a rollback in production for a registry or Substrate outage, a cancelled run or an answer that
    could not be read, which say nothing about the new platform, or a success reported for a run that checked
    no canary."""
    result, runner = run_release(tmp_path, deploy_conclusion=conclusion, deploy_stop=stop)

    out = capsys.readouterr().out
    assert result == 1
    assert not any(call[:2] == ["helm", "rollback"] for call in runner.calls)
    assert f"runs {TAG}" in canary_outcome(out) and "unknown" in canary_outcome(out)
    assert UNDO_BY_HAND in after_canary_line(out)
    assert_the_wait_follows_the_end(runner)


def test_a_run_whose_upgrade_fails_ends_the_approval_and_waits_for_no_canary(
    tmp_path: Path, no_waiting, capsys
) -> None:
    """Defect: a failed upgrade that leaves the approval open until it expires, or waits for a canary that
    nothing dispatched, or one that tells the person that the platform runs the new tag."""
    result, runner = run_release(tmp_path, failures=["--timeout"])

    printed = capsys.readouterr()
    assert result == 1
    assert "platform now runs" not in printed.out + printed.err
    assert not any(call[:3] in (["gh", "workflow", "run"], ["gh", "run", "view"]) for call in runner.calls)
    assert sum(call[:3] == ["gh", "run", "list"] for call in runner.calls) == 1  # the baseline, and no wait
    assert sum(call[0] == "end-approval" for call in runner.calls) == 1
    assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]
    assert all(seen == (SCOPE, SCOPE) for seen in runner.scopes)


@pytest.mark.skipif(sys.platform != "linux", reason="SIGHUP and SIGTERM semantics are POSIX")
@pytest.mark.parametrize("number", [signal.SIGTERM, _SIGHUP], ids=["sigterm", "sighup"])
def test_a_sigterm_or_sighup_while_a_run_upgrades_ends_the_approval_and_never_undoes(
    tmp_path: Path, no_waiting, number: int
) -> None:
    """Defect: a terminal that closes while Helm upgrades, which leaves the approval open until it expires, or one
    that rolls the platform back because the person stopped waiting."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "values.yaml").write_text("private: values\n")
    runner = Signalled(tmp_path, number)
    before = signal.getsignal(number)

    with pytest.raises(SystemExit) as stopped:
        pu.platform_upgrade(["run", TAG], apply_env(tmp_path), runner)

    assert stopped.value.code == 128 + number
    assert runner.calls[-1] == END_CALL
    assert sum(call[0] == "end-approval" for call in runner.calls) == 1
    assert not any(call[:3] == ["gh", "workflow", "run"] for call in runner.calls)
    assert not any(call[:2] == ["helm", "rollback"] for call in runner.calls)
    assert signal.getsignal(number) is before


@pytest.mark.skipif(sys.platform != "linux", reason="SIGHUP and SIGTERM semantics are POSIX")
@pytest.mark.parametrize("number", [signal.SIGTERM, _SIGHUP], ids=["sigterm", "sighup"])
def test_a_sigterm_or_sighup_while_a_run_waits_for_the_canary_ends_nothing_and_says_the_outcome_is_unknown(
    tmp_path: Path, no_waiting, capsys, number: int
) -> None:
    """Defect: a terminal that closes during the wait, which runs the end command a second time, leaves the person
    with no word on the tag that runs, or rolls the platform back because the person stopped waiting."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "values.yaml").write_text("private: values\n")
    runner = Signalled(tmp_path, number, during="canary", deploy_polls=1)
    before = signal.getsignal(number)

    with pytest.raises(SystemExit) as stopped:
        pu.platform_upgrade(["run", TAG], apply_env(tmp_path), runner)

    out = capsys.readouterr().out
    assert stopped.value.code == 128 + number
    assert_the_wait_follows_the_end(runner)  # the one end command came before the wait, and none came after
    assert any(call[:3] == ["gh", "workflow", "run"] for call in runner.calls)
    assert not any(call[:2] == ["helm", "rollback"] for call in runner.calls)
    assert f"the platform runs {TAG}. The canary outcome is unknown: signal {number} stopped the wait." in out
    assert UNDO_BY_HAND in after_canary_line(out)
    assert signal.getsignal(number) is before


def test_a_run_stops_before_any_change_when_the_platform_runs_a_tag_that_the_card_did_not_show(
    tmp_path: Path, no_waiting, capsys
) -> None:
    """Defect: a person who approves "from the recorded tag to the new one" and gets an upgrade from another tag,
    which crosses other barriers. `--from` says they mean the tag Helm reports."""
    result, runner = run_release(tmp_path / "differs", deployments=[{"id": 9001, "ref": "v0.150.0"}])

    err = capsys.readouterr().err.splitlines()[-1]
    assert result == 1
    assert err.startswith("plan-live:") and LIVE_TAG in err and "v0.150.0" in err  # it names both tags
    assert runner.mutating() == []
    assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]

    result, runner = run_release(tmp_path / "named", ["--from", LIVE_TAG], deployments=[{"id": 9001, "ref": "v0.150.0"}])
    assert result == 0
    assert any(call[:3] == ["gh", "workflow", "run"] for call in runner.calls)


FLOOR_VALUES = {"operatorDeploy": {"enabled": True, "minimumRelease": "0.223.0"}}


def test_a_run_that_names_the_live_tag_with_from_still_stops_when_the_card_and_the_render_disagree(
    tmp_path: Path, no_waiting, qualified_upgrade, capsys
) -> None:
    """Defect: a check that `--from` switches off. The card reads the newest record, so a person who names another
    live tag approved the same undo line, and a render that selects a floor makes that line false."""
    record = [{"id": 9001, "ref": "v0.150.0", "created_at": RECORDED_AT}]
    result, runner = run_release(tmp_path, ["--from", LIVE_TAG], new_manifest=QUALIFIED_MANIFEST, deployments=record)

    err = capsys.readouterr().err
    assert result == 1
    assert "plan-undo:" in err and "v0.150.0" in err and f"`{pu.ROLLBACK_ATOMIC}`" in err and f"`{pu.ROLLBACK_FLOOR}`" in err
    assert runner.mutating() == []
    assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]


@pytest.mark.parametrize(("render", "chart"), [
    pytest.param(QUALIFIED_MANIFEST, {}, id="the-render-selects-a-floor-the-card-did-not-see"),
    pytest.param(NEW_MANIFEST, FLOOR_VALUES, id="the-card-saw-a-floor-the-render-lacks"),
])
def test_a_run_stops_before_any_change_when_the_card_and_the_render_judge_the_cell_image_floor_differently(
    tmp_path: Path, no_waiting, qualified_upgrade, capsys, render: str, chart: dict
) -> None:
    """Defect: an approval that rests on a card line that is false. The card copies the chart's condition for the
    floor, and nothing else keeps the copy in step with what the render selects, so the person would approve "undo
    supported" for an upgrade that runs without `--atomic`, or the reverse."""
    result, runner = run_release(tmp_path, new_manifest=render, chart_values=chart)

    err = capsys.readouterr().err
    assert result == 1
    assert "plan-undo:" in err and f"`{pu.ROLLBACK_ATOMIC}`" in err and f"`{pu.ROLLBACK_FLOOR}`" in err  # names both
    assert runner.mutating() == []
    assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]


def test_a_run_goes_ahead_when_the_card_and_the_render_judge_the_cell_image_floor_alike(
    tmp_path: Path, no_waiting, qualified_upgrade
) -> None:
    """Defect: a check that stops a run whose card was right, which would turn every qualified upgrade away."""
    result, runner = run_release(tmp_path, new_manifest=QUALIFIED_MANIFEST, chart_values=FLOOR_VALUES)

    assert result == 0
    assert any(call[:3] == ["gh", "workflow", "run"] for call in runner.calls)


@pytest.mark.parametrize("command", ["plan", "apply", "run"])
@pytest.mark.parametrize(("end_command", "named"), [
    ("end-approval --note 'unbalanced", "No closing quotation"),
    ("no-such-end-program-installed --note x", "no-such-end-program-installed"),
], ids=["unbalanced-quote", "program-not-installed"])
def test_an_end_command_that_cannot_run_stops_every_step_before_any_read_or_change(
    tmp_path: Path, capsys, command: str, end_command: str, named: str
) -> None:
    """Defect: an end command that is found to be broken only after the production change, when the approval can no
    longer be ended: the grant stays open until it expires and the person learns it from a message at the end."""
    env = {**apply_env(tmp_path), "EVERMATTER_UPGRADE_END_COMMAND": end_command}
    runner = Recorded(tmp_path)

    target = str(tmp_path / "plan.json") if command == "apply" else TAG
    assert pu.platform_upgrade([command, target], env, runner) == 1

    err = capsys.readouterr().err
    assert "settings: " in err and "EVERMATTER_UPGRADE_END_COMMAND" in err and named in err
    # The command did not run the end command, so it names the one to run by hand. `apply` stops before it reads
    # its plan, so it does not know the tag.
    words = SCOPE if command != "apply" else "platform-upgrade <tag>"
    assert err.count("approval:") == 1 and f"end it by hand: {end_command} {words}" in err
    assert runner.calls == []


def through_main(monkeypatch, argv: list[str], env: dict[str, str], runner) -> int:
    """The real entry point: `main()` reads `sys.argv` and the process environment, and starts its children with
    `subprocess_runner`. The umask call is a no-op here, because it would change every later test."""
    monkeypatch.setattr(sys, "argv", ["platform_upgrade.py", *argv])
    monkeypatch.setattr(os, "environ", dict(env))
    monkeypatch.setattr(os, "umask", lambda mask: 0)
    monkeypatch.setattr(pu, "subprocess_runner", runner)
    return pu.main()


def approval_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith("approval:")]


NOT_ENDED = "approval: the approval is not ended, because this command stopped before it set the scope. If you approved, end it by hand: "
BY_HAND = f"{NOT_ENDED}{END_COMMAND}"


def a_plan_that_cannot_be_read(tmp_path: Path) -> list[str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    return ["apply", str(tmp_path / "no-such-plan.json")]


def a_plan_that_changed(tmp_path: Path) -> list[str]:
    _, _, plan_path = plan_upgrade(tmp_path)
    plan_path.write_text(plan_path.read_text() + " ")
    return ["apply", str(plan_path)]


@pytest.mark.parametrize(("argv", "end_command", "expected"), [
    (["plan"], END_COMMAND, f"{BY_HAND} platform-upgrade <tag>"),
    (["apply"], END_COMMAND, f"{BY_HAND} platform-upgrade <tag>"),
    (["run"], END_COMMAND, f"{BY_HAND} platform-upgrade <tag>"),
    (["plan", "-h"], END_COMMAND, f"{BY_HAND} platform-upgrade <tag>"),
    (["plan", TAG, "--no-such-option"], END_COMMAND, f"{BY_HAND} platform-upgrade <tag>"),
    (["plan", "latest"], END_COMMAND, f"{BY_HAND} platform-upgrade <tag>"),
    (["run", "v1.2.3 --force"], END_COMMAND, f"{BY_HAND} platform-upgrade <tag>"),
    (["plan", TAG], None, f"{NOT_ENDED}<your end command> {SCOPE}"),
    (["run", TAG], "end-approval --note 'unbalanced", f"{NOT_ENDED}end-approval --note 'unbalanced {SCOPE}"),
    (["plan", TAG], "no-such-end-program-installed", f"{NOT_ENDED}no-such-end-program-installed {SCOPE}"),
    (a_plan_that_cannot_be_read, END_COMMAND, f"{BY_HAND} platform-upgrade <tag>"),
    (a_plan_that_changed, END_COMMAND, f"{BY_HAND} platform-upgrade <tag>"),
], ids=["plan-without-tag", "apply-without-plan", "run-without-tag", "help", "unknown-option", "tag-not-a-release",
        "tag-with-a-space", "end-command-unset", "end-command-unbalanced", "end-command-not-installed",
        "plan-file-unreadable", "plan-file-changed"])
def test_every_exit_of_a_command_before_the_scope_is_set_prints_the_line_that_ends_the_approval_by_hand(
    tmp_path: Path, monkeypatch, capsys, argv, end_command, expected: str
) -> None:
    """Defect: a person who approved, whose command stops on an argument, a setting or a plan file before it sets
    the scope, and who learns nothing about the approval: it stays open until it expires and nothing says so."""
    env = apply_env(tmp_path)
    (tmp_path / "values.yaml").write_text("private: values\n")
    if end_command is None:
        del env["EVERMATTER_UPGRADE_END_COMMAND"]
    else:
        env["EVERMATTER_UPGRADE_END_COMMAND"] = end_command
    given = argv(tmp_path) if callable(argv) else argv
    runner = Recorded(tmp_path)
    capsys.readouterr()

    try:
        code = through_main(monkeypatch, given, env, runner)
    except SystemExit as stopped:
        code = stopped.code

    err = capsys.readouterr().err
    assert (code == 0) == ("-h" in given)  # `-h` is the one exit that is no error; it prints the line as well
    assert approval_lines(err) == [expected]
    assert not any(call[0] == "end-approval" for call in runner.calls) and runner.calls == []
    assert all(name not in os.environ for name in pu.SCOPE_ENVS)


def a_plan_to_apply(tmp_path: Path) -> list[str]:
    _, _, plan_path = plan_upgrade(tmp_path)
    return ["apply", str(plan_path)]


@pytest.mark.parametrize(("argv", "change", "said"), [
    (["plan", TAG], {"EVERMATTER_UPGRADE_DIR": None}, "settings: set EVERMATTER_UPGRADE_DIR"),
    (["plan", TAG], {"EVERMATTER_PLATFORM_VALUES": None}, "settings: set EVERMATTER_PLATFORM_VALUES"),
    (["plan", TAG, "--from", "latest"], {}, "settings: --from latest: not a release tag"),
    (["plan", TAG], {"EXOMEM_UPGRADE_DIR": "/elsewhere"}, "settings: EVERMATTER_UPGRADE_DIR and EXOMEM_UPGRADE_DIR"),
    (["run", TAG, "--from", "latest"], {}, "settings: --from latest: not a release tag"),
    (["run", TAG], {"EVERMATTER_UPGRADE_DIR": None}, "settings: set EVERMATTER_UPGRADE_DIR"),
    (a_plan_to_apply, {"EVERMATTER_UPGRADE_DIR": None}, "settings: set EVERMATTER_UPGRADE_DIR"),
    (a_plan_to_apply, {"EXOMEM_UPGRADE_DIR": "/elsewhere"}, "settings: EVERMATTER_UPGRADE_DIR and EXOMEM_UPGRADE_DIR"),
], ids=["plan-dir-unset", "plan-values-unset", "plan-from-latest", "plan-conflicting-names", "run-from-latest",
        "run-dir-unset", "apply-dir-unset", "apply-conflicting-names"])
def test_a_stop_in_the_settings_after_the_scope_is_set_runs_the_end_command_once(
    tmp_path: Path, monkeypatch, capsys, argv, change: dict, said: str
) -> None:
    """Defect: a command that sets the scope, then stops on a setting before its first child process, and leaves
    the approval open because the settings were read before the approval, where no end command could run."""
    env = apply_env(tmp_path)
    (tmp_path / "values.yaml").write_text("private: values\n")
    given = argv(tmp_path) if callable(argv) else argv
    for name, value in change.items():
        if value is None:
            del env[name]
        else:
            env[name] = value
    runner = Recorded(tmp_path)
    capsys.readouterr()

    assert through_main(monkeypatch, given, env, runner) == 1

    printed = capsys.readouterr()
    assert said in printed.err
    assert runner.calls == [END_CALL] and runner.scopes == [(SCOPE, SCOPE)]
    assert f"approval: the approval is ended ({SCOPE})" in printed.out and "not ended" not in printed.err
    assert all(name not in os.environ for name in pu.SCOPE_ENVS)


@pytest.mark.skipif(sys.platform != "linux", reason="SIGHUP and SIGTERM semantics are POSIX")
@pytest.mark.parametrize("number", [signal.SIGTERM, _SIGHUP], ids=["sigterm", "sighup"])
def test_a_signal_before_the_scope_is_set_prints_the_line_and_exits_with_the_signals_status(
    tmp_path: Path, monkeypatch, capsys, number: int
) -> None:
    """Defect: a SIGTERM or SIGHUP in the first moments of a command, where Python's default action ends the
    process with no word on the approval that the person holds."""
    monkeypatch.setattr(pu, "require_end_command", lambda env: os.kill(os.getpid(), number))
    runner = Recorded(tmp_path)
    before = signal.getsignal(number)

    with pytest.raises(SystemExit) as stopped:
        through_main(monkeypatch, ["plan", TAG], apply_env(tmp_path), runner)

    assert stopped.value.code == 128 + number
    assert approval_lines(capsys.readouterr().err) == [f"{BY_HAND} {SCOPE}"]
    assert runner.calls == [] and signal.getsignal(number) is before


def test_an_end_command_that_returns_after_its_bound_never_puts_the_scope_back_into_the_environment(
    monkeypatch, capsys
) -> None:
    """Defect: an end command that outlives its bound, whose thread sets the scope again as it ends: the scope
    returns to the process after the approval removed it, and every later child process carries it."""
    for name in pu.SCOPE_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(pu, "END_COMMAND_SIGNAL_SECONDS", 0.2)
    release = threading.Event()

    def runner(argv, cwd, stdin):
        release.wait(10)
        return pu.Completed(0)

    before = set(threading.enumerate())
    with approved({pu.END_COMMAND_ENV: "end-approval"}, runner):
        pass
    assert "the approval may still be open" in capsys.readouterr().err
    assert all(name not in os.environ for name in pu.SCOPE_ENVS)

    release.set()
    for late in set(threading.enumerate()) - before:
        late.join(10)

    assert all(name not in os.environ for name in pu.SCOPE_ENVS)


def test_the_wait_for_the_canary_starts_no_child_with_a_scope_even_when_the_shell_exported_one(
    tmp_path: Path, monkeypatch, no_waiting
) -> None:
    """Defect: a wait that reads GitHub under the write grant it no longer needs: a scope that the person exported
    in their shell earlier, or one that the run left behind, reaches every `gh` child of the wait."""
    for name in pu.SCOPE_ENVS:
        monkeypatch.setenv(name, "platform-upgrade v0.1.0")

    result, runner = run_release(tmp_path, deploy_polls=2)

    assert result == 0
    assert_the_wait_follows_the_end(runner)
    assert len(runner.calls) - runner.calls.index(END_CALL) > 2  # the wait read GitHub more than once
    assert [os.environ[name] for name in pu.SCOPE_ENVS] == ["platform-upgrade v0.1.0"] * 2  # the person's own value


@pytest.mark.skipif(sys.platform != "linux", reason="SIGTERM semantics are POSIX")
def test_an_end_command_that_hangs_after_a_finished_step_holds_the_process_only_as_long_as_the_bound(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Defect: a step that has finished and then waits without a limit for an end command that hangs, so the
    process stays up and nothing says that the approval may still be open."""
    monkeypatch.setattr(pu, "END_COMMAND_SIGNAL_SECONDS", 0.3)

    def runner(argv, cwd, stdin):
        return pu.subprocess_runner([sys.executable, "-c", "import time\ntime.sleep(30)\n"], cwd, stdin)

    started = time.monotonic()
    try:
        with approved({pu.END_COMMAND_ENV: "end-approval"}, runner):
            pass
        elapsed = time.monotonic() - started
    finally:
        for child in list(pu.CHILDREN):
            child.kill()
        deadline = time.monotonic() + 5
        while pu.CHILDREN and time.monotonic() < deadline:
            time.sleep(0.02)

    assert 0.3 <= elapsed < 3.0
    assert "the approval may still be open" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "linux", reason="SIGTERM semantics are POSIX")
@pytest.mark.parametrize("number", [signal.SIGTERM, _SIGHUP], ids=["sigterm", "sighup"])
def test_a_signal_while_the_end_command_runs_after_a_finished_step_stops_the_process_at_once(
    tmp_path: Path, monkeypatch, capsys, number: int
) -> None:
    """Defect: a SIGTERM or SIGHUP that changes nothing while the end command runs after the step, so the
    operator who stops the process waits for the whole end command."""
    monkeypatch.setattr(pu, "END_COMMAND_SIGNAL_SECONDS", 20.0)  # the signal, not the bound, ends this wait
    ready = tmp_path / "ready"
    code = f"import pathlib, time\npathlib.Path({str(ready)!r}).write_text('up')\ntime.sleep(30)\n"
    moments: dict[str, float] = {}

    def runner(argv, cwd, stdin):
        return pu.subprocess_runner([sys.executable, "-c", code], cwd, stdin)

    def signal_when_ready() -> None:
        while not ready.exists():
            time.sleep(0.02)
        moments["sent"] = time.monotonic()
        os.kill(os.getpid(), number)

    threading.Thread(target=signal_when_ready, daemon=True).start()
    try:
        with pytest.raises(SystemExit) as stopped, approved({pu.END_COMMAND_ENV: "end-approval"}, runner):
            pass
        moments["left"] = time.monotonic()
    finally:
        for child in list(pu.CHILDREN):
            child.kill()
        deadline = time.monotonic() + 5
        while pu.CHILDREN and time.monotonic() < deadline:
            time.sleep(0.02)

    assert stopped.value.code == 128 + number
    assert moments["left"] - moments["sent"] < 3.0
    assert "the approval may still be open" in capsys.readouterr().err


@pytest.mark.parametrize(("failure", "stage"), [
    pytest.param("--ref", "dispatch", id="the-dispatch-fails"),
    pytest.param("storageclass", "verify", id="the-verify-fails"),
])
def test_a_step_that_fails_after_a_good_helm_upgrade_says_which_tag_runs_and_prints_the_undo(
    tmp_path: Path, no_waiting, capsys, failure: str, stage: str
) -> None:
    """Defect: a run that exits 1 with only the failed step's error after Helm applied the release, so the person
    does not know that the platform runs the new tag, that no canary started, or where the undo is."""
    result, runner = run_release(tmp_path, failures=[failure])

    printed = capsys.readouterr()
    assert result == 1
    assert any(call[:2] == ["helm", "upgrade"] and "--dry-run=server" not in call for call in runner.calls)
    assert stage in printed.out + printed.err
    said = next(line for line in printed.out.splitlines() if "No canary started" in line)
    assert TAG in said
    assert UNDO_BY_HAND in printed.out.rpartition("No canary started")[2]
    assert not any(call[:3] == ["gh", "run", "view"] for call in runner.calls)
    assert runner.calls[-1] == ["end-approval", "--note", "a b", *SCOPE.split()]


def test_a_run_whose_deploy_run_found_the_cells_on_this_image_says_that_no_canary_ran(
    tmp_path: Path, no_waiting, capsys
) -> None:
    """Defect: a run that reports a canary as passed when `cloud-deploy` ended before it read any canary, because
    the cells already ran the image, so the person reads a check that never happened as a pass."""
    result, _ = run_release(tmp_path, deploy_stop="CELL_IMAGE_CURRENT")

    out = capsys.readouterr().out
    assert result == 1
    assert not canary_line(out).endswith("passed") and "passed" not in canary_outcome(out)
    assert "unknown" in canary_outcome(out) and "no canary ran" in canary_outcome(out)
    assert UNDO_BY_HAND in after_canary_line(out)


def test_every_read_of_github_while_a_run_waits_for_the_canary_carries_a_time_limit(
    tmp_path: Path, no_waiting
) -> None:
    """Defect: one `gh` call that never returns, which holds the wait past its 100-minute ceiling because the
    ceiling is checked only between the calls."""
    result, runner = run_release(tmp_path, deploy_lag=1, deploy_polls=1)

    reads = [i for i, call in enumerate(runner.calls) if call[:3] in (["gh", "run", "list"], ["gh", "run", "view"])]
    assert result == 0 and len(reads) >= 3
    assert all(runner.timeouts[i] for i in reads)


@pytest.mark.skipif(sys.platform != "linux", reason="SIGTERM semantics are POSIX")
def test_a_child_that_gives_no_answer_in_time_returns_a_failed_read_and_leaves_no_child(tmp_path: Path) -> None:
    """Defect: a read of GitHub that hangs for good: the process that waits on it never returns, and the
    approval stays open."""
    pid_file = tmp_path / "pid"
    code = f"import os, pathlib, time\npathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\ntime.sleep(30)\n"
    started = time.monotonic()
    result = pu.subprocess_runner([sys.executable, "-c", code], None, None, timeout=3.0)
    elapsed = time.monotonic() - started
    pid = int(pid_file.read_text())
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.02)
        else:
            pytest.fail("the child that gave no answer is still running")
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)

    assert result.returncode != 0 and result.stderr
    assert elapsed < 10.0
    assert not pu.CHILDREN


def test_a_plan_with_no_platform_deployment_record_says_that_no_undo_is_supported(tmp_path: Path) -> None:
    """Defect: undo text for a platform with no record to write again, which sends a person to roll back by hand
    to a state that no `card` or `cloud-deploy` run can read."""
    result, _, plan_path = plan_upgrade(tmp_path, deployments=[])

    undo = json.loads(plan_path.read_text())["undo"]
    assert result == 0
    assert "No undo is supported" in undo and "helm rollback" not in undo


def test_a_run_goes_ahead_when_the_card_could_not_judge_the_floor_and_no_barrier_is_open(
    tmp_path: Path, no_waiting, qualified_upgrade
) -> None:
    """Defect: a check that turns away every run whose card said "unchecked", although that card claimed nothing
    about the undo, so an approving machine that cannot read the private values can never run an upgrade."""
    result, runner = run_release(tmp_path, new_manifest=QUALIFIED_MANIFEST, private_values="- not\n- a mapping\n")

    assert result == 0
    assert any(call[:3] == ["gh", "workflow", "run"] for call in runner.calls)


def test_a_run_for_the_tag_that_already_runs_compares_no_undo_line_because_the_card_printed_none(
    tmp_path: Path, no_waiting, qualified_upgrade
) -> None:
    """Defect: a check of an undo line that the card never printed, which stops the run that re-applies the tag the
    platform already runs, on a floor that the card did not claim anything about."""
    record = [{"id": 9001, "ref": TAG, "created_at": RECORDED_AT}]
    result, runner = run_release(tmp_path, new_manifest=QUALIFIED_MANIFEST, deployments=record, live_tag=TAG)

    assert result == 0
    assert not any(call[:2] == ["git", "show"] and call[2].endswith("values.yaml") for call in runner.calls)


@pytest.mark.skipif(sys.platform != "linux", reason="SIGTERM semantics are POSIX")
def test_a_second_signal_while_the_end_command_runs_after_a_first_signal_runs_it_no_second_time(
    tmp_path: Path, capsys
) -> None:
    """Defect: a terminal that sends SIGHUP right after SIGTERM, which runs the end command twice at once, so two
    copies of it race to close the same approval and each prints that the approval is ended."""
    ended: list[list[str]] = []

    def runner(argv, cwd, stdin):
        ended.append(argv)
        if len(ended) == 1:
            os.kill(os.getpid(), signal.SIGHUP)  # the second signal, while the first one's end command runs
            time.sleep(0.4)
        return pu.Completed(0, "", "")

    def first_signal() -> None:
        time.sleep(0.1)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=first_signal, daemon=True).start()
    with pytest.raises(SystemExit) as stopped, approved({pu.END_COMMAND_ENV: "end-approval"}, runner):
        time.sleep(10)

    assert stopped.value.code == 128 + signal.SIGTERM
    assert len(ended) == 1
    assert capsys.readouterr().out.count("the approval is ended") == 1
