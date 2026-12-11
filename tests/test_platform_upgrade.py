"""infra/scripts/platform_upgrade.py on recorded tool output (task 4.2).

Every case runs the command with a runner that serves recorded answers to git,
helm, kubectl and gh, and asserts on the argv the command ran -- that a review
failure stops before any change, that a one-way barrier drops --atomic, and
that a success records the platform Deployment and dispatches cloud-deploy.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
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
TAG = "v0.175.0"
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


class Recorded:
    """Answers each tool call by argv prefix and records everything."""

    def __init__(self, tmp_path: Path, *, barriers=(), schema_check=True, secret_changed=False,
                 deployments=None, statuses=None, detail=None, live_tag=LIVE_TAG,
                 failures=(), cronjobs=None, storage_class=True,
                 status_fails=None, manifest_exists=None, schema_exit=0,
                 live_manifest=LIVE_MANIFEST, new_manifest=NEW_MANIFEST,
                 csi_rollout=None, seccomp_nodes=(), webhook_reads=None, old_cell_label_render=False) -> None:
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
        self.deployments = deployments if deployments is not None else [{"id": 9001, "ref": LIVE_TAG}]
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
        self.stdin_bodies: list[str] = []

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

    def __call__(self, argv, cwd, stdin):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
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
            case "helm" if argv[1] == "status":
                if self.status_fails:
                    return pu.Completed(1, "", "release: not found")
                if self.live_tag is False:
                    return pu.Completed(0, json.dumps({"info": {"description": "Upgrade complete"}}))
                return pu.Completed(0, json.dumps({"info": {"description": f"platform-{self.live_tag}"}}))
            case "helm" if argv[1] == "get":
                if not self.manifest_exists:
                    return pu.Completed(1, "", "release: not found")
                return pu.Completed(0, self.live_manifest)
            case "helm" if argv[1] == "template":
                return pu.Completed(0, self._render_platform())
            case "conftest":
                return pu.Completed(0)
            case "helm" if argv[1] == "upgrade" and "--dry-run=server" in argv:
                return pu.Completed(0, self._render_platform())
            case "helm" if argv[1] == "upgrade":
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

    assert pu.schema_check(local, env_for(tmp_path), runner.checkout) == (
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
