#!/usr/bin/env python3
"""Raise the cell image floor of the qualification record (contain-cloud-controller-compromise, task 4.2a).

`raise_cell_image_floor.py X.Y.Z` runs in an admin session, from a checkout of the release the platform
runs. The raise deletes every recorded image below X.Y.Z, and only a break-glass recreation of the
record undoes it. The command therefore proves first that nothing still needs a removed image:

1. review that the live admission policies equal this checkout and are type-checked, against the
   platform's configured minimum release (never X.Y.Z, which the record only reaches after the raise);
2. take the census of the admitted namespaces: every StatefulSet image (containers and init containers,
   at any replica count), every unfinished Job image, and every `previous-image` and `upgrade-target`
   annotation. A removed image refuses the raise and changes nothing;
3. merge-patch the record's floor and delete the removed images, which keeps its other spec fields;
4. poll server-side dry-run creates of a probe Pod until admission refuses a removed image and admits a
   kept one, in a namespace of each binding;
5. take the census again as a report.

The census cannot see the control database, so a one-off Pod with the identity of the live cellctl
Deployment reads it, before the patch and again for the report, at any cellctl replica count. A target that
admission would refuse is a warning, and a failed read is reported as unknown.

A run at the floor that the record already holds (a rerun after a failed patch call, or `--probe IMAGE`) has no
removed image left in the record. It reads each reference's release from cellctl's image history instead: an
image that the record does not hold is removed when its release is below the floor or unknown. It probes
admission with a removed image that it found or that `--probe` names, and exits 2 when it has none.

The first output line is the outcome. Diagnostics follow it. Exit code 0 means the floor is raised and
enforced, 1 means the command refused and changed nothing, and 2 means the record changed but the
output names what remains.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

# The Pod fields and annotation names come from the same release tree as this file, never from an
# installed cellctl, as cloud_restore_manifests.py does.
sys.path[:0] = [str(Path(__file__).resolve().parent)] + [
    str(Path(__file__).resolve().parents[1] / package / "src") for package in ("cellctl", "key-custodian")
]

from cellctl.barriers import image_digest  # noqa: E402
from cellctl.manifests import (  # noqa: E402
    PREVIOUS_IMAGE_ANNOTATION,
    UPGRADE_TARGET_ANNOTATION,
    _container_security_context,
    _pod_security_fields,
)
from keycustodian.cells import namespace_names  # noqa: E402
from platform_upgrade import (  # noqa: E402
    CLOUD_NAMESPACE,
    PLATFORM_NAMESPACE,
    RELEASE,
    ROOT,
    Runner,
    Stop,
    configured_cell_image_floor,
    parse_release,
    review_cell_image_qualification,
    run,
    subprocess_runner,
)

RECORD_NAMESPACE = "exomem-release-policy"
IMAGE_POLICY = "exomem-qualified-cell-image"
LIST_ARGS = ("-o", "json", "--chunk-size=500", "--request-timeout=60s")
ADMISSION_DEADLINE_SECONDS = 120
POLL_SECONDS = 5
READ_DEADLINE_SECONDS = 90
READ_POLL_SECONDS = 2
TARGETS_UNKNOWN = "warning: the configured targets are unknown"
PROBE_CANDIDATES = 5
REPORT_LINES = 50
# The record schema's floor format: stable SemVer with no tag prefix and no leading zeros.
FLOOR_RE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")

# Configured targets live in the control database, which only a pod of cellctl's identity reaches. The pod runs
# cellctl's own readers, so this holds no copy of their queries. The kept images arrive as arguments, so the output
# lists only the cells that run another image, never the whole fleet. The image history maps each digest to its
# release, one row per release, for a run that must judge an image that the record no longer holds.
TARGETS_BOOTSTRAP = """\
import asyncio, json, os, sys
from cellctl import db
async def main():
    connection = await db.connect(os.environ["CELLCTL_DATABASE_DSN"])
    try:
        cell_image = await db.read_cell_image(connection)
        rows = [row for row in await db.select_all_rows(connection) if row.desired_state != "deleted"]
        rollout = await db.read_rollout(connection)
        image_releases = await db.read_image_releases(connection)
    finally:
        await connection.close()
    kept = set(sys.argv[1:])
    print(json.dumps({"cell_image": cell_image,
                      "desired_images": sorted({row.desired_image for row in rows if row.desired_image}),
                      "observed_images": {row.cell_id: row.observed_image for row in rows
                                          if row.observed_image and row.observed_image not in kept},
                      "last_good_image": rollout.last_good_image,
                      "image_releases": image_releases}))
asyncio.run(main())
"""

# cellctl upgrades only a running cell, and only while the record admits its image, so a stopped cell and a cell
# that the raise stranded move by hand (design: the window between census and patch).
MOVE_TO_KEPT_IMAGE = (
    "move the cell onto a kept image. cellctl does this for a running cell before the raise. For a stopped cell, or after "
    "the raise, first confirm a current backup of that cell (a change by hand gets no pre-upgrade backup or barrier "
    "check), then change the StatefulSet's image by hand or follow break-glass"
)

# Each reference's source reads as the output names it, and maps to the action that clears it.
NEXT_ACTION = {
    "container image": MOVE_TO_KEPT_IMAGE,
    "init container image": MOVE_TO_KEPT_IMAGE,
    "unfinished Job container image": "let the Job finish or delete it",
    "unfinished Job init container image": "let the Job finish or delete it",
    "previous-image annotation": "let the upgrade or recovery that holds this rollback image finish",
    "upgrade-target annotation": "let the upgrade onto this target finish or roll back",
}
ANNOTATION_SOURCES = {
    PREVIOUS_IMAGE_ANNOTATION: "previous-image annotation",
    UPGRADE_TARGET_ANNOTATION: "upgrade-target annotation",
}


class Refused(Stop):
    """The command refuses before it changes anything, with the items that cause it."""

    def __init__(self, step: str, message: str, details: list[str]) -> None:
        super().__init__(step, message)
        self.details = details


@dataclass(frozen=True)
class Reference:
    """One place that names an image: a workload's template or a cell's upgrade annotation."""

    namespace: str
    owner: str
    source: str
    image: str


@dataclass
class Census:
    blockers: list[Reference] = field(default_factory=list)
    unrecorded: list[Reference] = field(default_factory=list)
    # One list per binding of its first live namespaces, in name order. A probe moves to the next one when its
    # namespace ends between the census and the probe.
    probe_groups: list[list[str]] = field(default_factory=list)
    # Admitted namespaces that hold a StatefulSet, at any replica count. A cell outside them restarts from the database.
    statefulset_namespaces: set[str] = field(default_factory=set)


def release(version: str) -> tuple[int, int, int]:
    parsed = parse_release(f"v{version}")
    if parsed is None:
        raise Stop("record", f"{version} is not a stable release version")
    return parsed


@dataclass(frozen=True)
class Judge:
    """Which image references a run treats as removed, and what it knows of an image's release.

    A raise knows its removed images from the record. A run at the held floor (`floor` set) finds none there, so it
    reads a reference's release in the image history, which maps a digest to a release tag. An image that the record
    does not hold is removed when that release is below the floor or unknown. `removed` also holds an image that
    `--probe` names.
    """

    images: dict[str, str]
    removed: frozenset[str] = frozenset()
    history: dict[str, str] = field(default_factory=dict)
    floor: tuple[int, int, int] | None = None

    @property
    def held(self) -> bool:
        return self.floor is not None

    def kept(self) -> list[str]:
        return sorted(set(self.images) - self.removed)

    def version(self, image: str) -> str | None:
        if image in self.images:
            return self.images[image]
        tag = self.history.get(image_digest(image) or "")
        return tag.removeprefix("v") if tag and parse_release(tag) else None

    def is_removed(self, image: str | None) -> bool:
        if not image:
            return False
        if image in self.removed:
            return True
        if self.floor is None or image in self.images:
            return False
        version = self.version(image)
        return version is None or release(version) < self.floor

    def tag(self, image: str) -> str:
        """What the output shows beside an image: its version, or that an unknown release counts as removed."""
        version = self.version(image)
        if version:
            return f" (version {version})"
        return " (release unknown, treated as removed)" if self.is_removed(image) and image not in self.removed else ""

    def standing(self, image: str) -> str:
        if image in self.images:
            return "is below the new floor"
        if self.version(image):
            return "is not in the record and is below the floor"
        return "is not in the record and has no known release, so it counts as removed"


def read_json(runner: Runner, step: str, argv: list[str]) -> dict:
    return json.loads(run(runner, step, argv).stdout)


def read_record(runner: Runner) -> dict:
    return read_json(runner, "record", [
        "kubectl", "get", "cellimagequalification/current", "-n", RECORD_NAMESPACE, "-o", "json", "--request-timeout=10s"])


def selector_matches(selector: dict | None, labels: dict[str, str]) -> bool:
    """A Kubernetes namespace selector; an empty one matches every namespace."""
    selector = selector or {}
    if any(labels.get(key) != value for key, value in (selector.get("matchLabels") or {}).items()):
        return False
    for expression in selector.get("matchExpressions") or ():
        key, operator, values = expression["key"], expression["operator"], expression.get("values") or ()
        if operator not in ("In", "NotIn", "Exists", "DoesNotExist"):
            raise Stop("census", f"a binding selector uses the unknown operator {operator}")
        if ((operator == "Exists" and key not in labels) or (operator == "DoesNotExist" and key in labels)
                or (operator == "In" and labels.get(key) not in values)
                or (operator == "NotIn" and labels.get(key) in values)):
            return False
    return True


def job_finished(job: dict) -> bool:
    return any(condition.get("type") in ("Complete", "Failed") and condition.get("status") == "True"
               for condition in (job.get("status") or {}).get("conditions") or ())


def template_images(template: dict | None) -> list[tuple[str, str]]:
    spec = (template or {}).get("spec") or {}
    return [(label, container["image"])
            for label, key in (("container image", "containers"), ("init container image", "initContainers"))
            for container in spec.get(key) or () if container.get("image")]


def take_census(runner: Runner, judge: Judge) -> Census:
    """Every image reference in the namespaces that the live bindings admit, one paginated list per kind."""
    step = "census"
    bindings = [item for item in read_json(runner, step, [
        "kubectl", "get", "validatingadmissionpolicybindings", *LIST_ARGS])["items"]
        if item["spec"].get("policyName") == IMAGE_POLICY]
    if not bindings:
        raise Stop(step, f"no live binding uses the {IMAGE_POLICY} policy, so no namespace is admitted")
    namespaces = read_json(runner, step, ["kubectl", "get", "namespaces", *LIST_ARGS])["items"]
    census, admitted = Census(), set[str]()
    for binding in bindings:
        selector = (binding["spec"].get("matchResources") or {}).get("namespaceSelector")
        chosen = [item["metadata"] for item in namespaces
                  if selector_matches(selector, item["metadata"].get("labels") or {})]
        admitted.update(metadata["name"] for metadata in chosen)
        # A namespace that is being deleted refuses every create, so it proves nothing about the record.
        live = sorted(metadata["name"] for metadata in chosen if not metadata.get("deletionTimestamp"))
        if live and live[:PROBE_CANDIDATES] not in census.probe_groups:
            census.probe_groups.append(live[:PROBE_CANDIDATES])
    found: list[Reference] = []
    for item in read_json(runner, step, ["kubectl", "get", "statefulsets", "--all-namespaces", *LIST_ARGS])["items"]:
        namespace, owner = item["metadata"]["namespace"], f"StatefulSet {item['metadata']['name']}"
        if namespace not in admitted:
            continue
        census.statefulset_namespaces.add(namespace)
        found += [Reference(namespace, owner, label, image) for label, image in template_images(item["spec"].get("template"))]
        annotations = item["metadata"].get("annotations") or {}
        found += [Reference(namespace, owner, label, annotations[name])
                  for name, label in ANNOTATION_SOURCES.items() if annotations.get(name)]
    for item in read_json(runner, step, ["kubectl", "get", "jobs", "--all-namespaces", *LIST_ARGS])["items"]:
        namespace, owner = item["metadata"]["namespace"], f"Job {item['metadata']['name']}"
        if namespace in admitted and not job_finished(item):
            found += [Reference(namespace, owner, f"unfinished Job {label}", image)
                      for label, image in template_images(item["spec"].get("template"))]
    for reference in found:
        if judge.is_removed(reference.image):
            census.blockers.append(reference)
        elif reference.image not in judge.images:
            census.unrecorded.append(reference)
    return census


def describe(reference: Reference, judge: Judge) -> str:
    return (f"{reference.namespace} {reference.owner}: {reference.source} {reference.image}{judge.tag(reference.image)}. "
            f"Next: {NEXT_ACTION[reference.source]}.")


def listing(blockers: list[Reference], judge: Judge) -> list[str]:
    lines = [f"  {describe(reference, judge)}" for reference in blockers[:REPORT_LINES]]
    if len(blockers) > REPORT_LINES:
        lines.append(f"  ... and {len(blockers) - REPORT_LINES} more. Clear these and run the command again to list the rest.")
    return lines


def probe_pod(namespace: str, image: str) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "cell-image-floor-probe", "namespace": namespace,
                     "labels": {"app.kubernetes.io/name": "cell-image-floor-probe"}},
        "spec": {
            "restartPolicy": "Never",
            # Pod Security admits the probe before the image policy judges it, as it admits cellctl's own Pods.
            **_pod_security_fields(),
            "containers": [{
                "name": "probe",
                "image": image,
                "imagePullPolicy": "IfNotPresent",
                "command": ["/bin/true"],
                "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}, "limits": {"cpu": "100m", "memory": "64Mi"}},
                "securityContext": _container_security_context(),
            }],
        },
    }


def dry_run_create(runner: Runner, namespace: str, image: str) -> tuple[bool, str]:
    """Whether a server-side dry-run Pod create is admitted, with the server's answer. Nothing is stored."""
    result = runner(["kubectl", "create", "--dry-run=server", "-f", "-", "-o", "name", "--request-timeout=10s"],
                    None, json.dumps(probe_pod(namespace, image)))
    return result.returncode == 0, (result.stderr.strip() or result.stdout.strip())


def namespace_is_ending(runner: Runner, namespace: str) -> bool:
    """Whether the namespace is gone or being deleted, read now.

    A probe there is refused for a reason that says nothing about the record. The namespace's own state decides,
    never the wording of the refusal. A failed read is no evidence that it ended, so the probe's answer stands.
    """
    result = runner(["kubectl", "get", "namespace", namespace, "--ignore-not-found", "-o", "json",
                     "--request-timeout=10s"], None, None)
    if result.returncode != 0:
        return False
    try:
        return not result.stdout.strip() or bool(json.loads(result.stdout)["metadata"].get("deletionTimestamp"))
    except (ValueError, KeyError):
        return False


def probe_namespace(runner: Runner, namespace: str, removed_image: str, kept_image: str) -> list[str]:
    """What one namespace's dry-run creates still show wrong: empty when it refuses the removed image and admits the kept one."""
    problems = []
    admitted, answer = dry_run_create(runner, namespace, removed_image)
    # The policy name is this repository's own identifier, not wording to interpret: a refusal by any
    # other admission control (quota, Pod Security) proves nothing about the record.
    if admitted:
        problems.append(f"{namespace}: a removed image is still admitted")
    elif f"ValidatingAdmissionPolicy '{IMAGE_POLICY}'" not in answer:
        problems.append(f"{namespace}: a removed image was refused, but not by {IMAGE_POLICY}: {answer}")
    admitted, answer = dry_run_create(runner, namespace, kept_image)
    if not admitted:
        problems.append(f"{namespace}: a kept image is not admitted: {answer}")
    return problems


def confirm_admission(runner: Runner, groups: list[list[str]], removed_image: str, kept_image: str,
                      sleep: Callable[[float], None], monotonic: Callable[[], float]) -> tuple[list[str], list[str]]:
    """Poll until admission refuses a removed image and admits a kept one for every binding.

    Returns what is still unconfirmed at the deadline, and the namespaces that carried the probes; an empty
    first list means admission enforces the new record. A fixed sleep would not bound how long the API server
    takes to read the raised record.
    """
    deadline = monotonic() + ADMISSION_DEADLINE_SECONDS
    while True:
        unconfirmed, probed = [], []
        for group in groups:
            for namespace in group:
                problems = probe_namespace(runner, namespace, removed_image, kept_image)
                if not problems or not namespace_is_ending(runner, namespace):
                    probed.append(namespace)
                    unconfirmed += problems
                    break
            else:
                unconfirmed.append(f"{', '.join(group)}: every namespace was deleted or is being deleted, so none could be probed")
        if not unconfirmed or monotonic() >= deadline:
            return unconfirmed, probed
        sleep(POLL_SECONDS)


def targets_pod(deployment: dict, kept: list[str]) -> dict:
    """A one-off Pod that runs the bootstrap with the identity of the live cellctl Deployment.

    It takes the Deployment's own pod template, so it has the same image, environment, service account, security
    context and labels (the NetworkPolicy that lets cellctl reach the database selects those labels). It needs no
    cellctl replica. The template's labels lack the pod-template-hash that the ReplicaSet selects on, so the
    ReplicaSet never adopts this Pod.
    """
    template = deployment["spec"]["template"]
    spec = template["spec"]
    container = next(item for item in spec["containers"] if item["name"] == "cellctl")
    reader = {key: value for key, value in container.items()
              if key not in ("args", "ports", "lifecycle", "livenessProbe", "readinessProbe", "startupProbe")}
    reader["command"] = ["/opt/cellctl/bin/python", "-c", TARGETS_BOOTSTRAP, *kept]
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"generateName": "cell-image-floor-read-", "namespace": CLOUD_NAMESPACE,
                         "labels": dict(template["metadata"]["labels"])},
            "spec": {**spec, "containers": [reader], "restartPolicy": "Never", "terminationGracePeriodSeconds": 5,
                     "activeDeadlineSeconds": READ_DEADLINE_SECONDS}}


def read_targets(runner: Runner, kept: list[str], sleep: Callable[[float], None],
                 monotonic: Callable[[], float]) -> dict:
    """The bootstrap's output, read through a one-off Pod that this function always deletes. Raises Stop when the read fails."""
    step, namespace = "targets", ["kubectl", "--namespace", CLOUD_NAMESPACE]
    deployment = read_json(runner, step, [*namespace, "get", "deployment", "cellctl", "-o", "json", "--request-timeout=10s"])
    created = run(runner, step, [*namespace, "create", "-f", "-", "-o", "name", "--request-timeout=10s"],
                  stdin=json.dumps(targets_pod(deployment, kept))).stdout.strip()
    name = created.rsplit("/", 1)[-1]
    try:
        deadline = monotonic() + READ_DEADLINE_SECONDS
        while True:
            phase = run(runner, step, [*namespace, "get", "pod", name, "-o", "jsonpath={.status.phase}",
                                       "--request-timeout=10s"]).stdout.strip()
            if phase in ("Succeeded", "Failed"):
                break
            if monotonic() >= deadline:
                raise Stop(step, f"the read Pod {name} did not finish within {READ_DEADLINE_SECONDS} s (phase {phase or 'unknown'})")
            sleep(READ_POLL_SECONDS)
        # The logs hold the JSON when the Pod succeeded and the traceback when it failed.
        logs = run(runner, step, [*namespace, "logs", name, "--request-timeout=10s"]).stdout
        if phase == "Failed":
            raise Stop(step, f"the read Pod {name} failed: {logs.strip()[-300:]}")
        return json.loads(logs)
    finally:
        runner([*namespace, "delete", "pod", name, "--wait=false", "--ignore-not-found", "--request-timeout=10s"], None, None)


@dataclass(frozen=True)
class DatabaseRead:
    """What the control database holds, as the bootstrap reports it."""

    targets: dict[str, list[str | None]]  # each configured target's images; an unset one is None
    observed: dict[str, str]  # cell id -> the last image of each cell that does not run a kept image
    history: dict[str, str]  # image digest -> release tag

    def images(self) -> set[str]:
        return {image for found in self.targets.values() for image in found if image} | set(self.observed.values())


def read_database(runner: Runner, kept: list[str], sleep: Callable[[float], None],
                  monotonic: Callable[[], float]) -> DatabaseRead | str:
    """The database read, or the reason it failed. A failed read is unknown, never clean."""
    try:
        read = read_targets(runner, kept, sleep, monotonic)
        return DatabaseRead({"the fleet cell image": [read["cell_image"]], "a cell's desired image": read["desired_images"],
                             "the rollout's last good image": [read["last_good_image"]]},
                            read["observed_images"], read["image_releases"])
    except (Stop, ValueError, KeyError) as error:
        return error.message if isinstance(error, Stop) else str(error)


def unknown_warning(reason: str) -> str:
    return (f"{TARGETS_UNKNOWN}, so none was checked against the floor: {reason}. Check the four columns by hand "
            "with the SQL in docs/runbooks/cloud-platform-deploy.md, section Raise the cell image floor.")


def target_warnings(read: DatabaseRead | str, judge: Judge, census: Census) -> list[str]:
    """Warn about each image that the control database would start a cell on and admission refuses.

    A raise judges by the images it removes. A run at the held floor judges by release: an image that the record does
    not hold and that is at or above the floor only waits for the release verifier, so it is a note. The census
    cannot see the database. A warning stays a warning because the read can fail, and a failed read is reported as
    unknown, never as clean.
    """
    if isinstance(read, str):
        return [unknown_warning(read)]
    never_served = ("A cell that has never served starts on its target, and admission would refuse it. "
                    "Move the target to a kept image first.")
    explain = {
        "the fleet cell image": never_served,
        "a cell's desired image": never_served,
        "the rollout's last good image": "A cell that has never served starts on it while the rollout is paused, and "
                                         "admission would refuse it. Move the fleet cell image to a kept image, and let "
                                         "one cell become ready on it, first.",
    }
    lines = []
    for label, found in read.targets.items():
        for image in filter(None, found):
            if judge.is_removed(image):
                lines.append(f"warning: {label} {image}{judge.tag(image)} {judge.standing(image)}. {explain[label]}")
            elif judge.held and image not in judge.images:
                lines.append(f"note: {label} {image}{judge.tag(image)} is not in the record yet. Admission refuses it "
                             "until the release verifier records it.")
    # A cell whose StatefulSet is gone restarts on the image it last ran, so a removed image there strands it.
    stranded = [(cell_id, image) for cell_id, image in sorted(read.observed.items())
                if not any(name in census.statefulset_namespaces for name in namespace_names(cell_id))]
    removed = [(cell_id, image) for cell_id, image in stranded if judge.is_removed(image)]
    lines += [f"warning: cell {cell_id} last ran {image}{judge.tag(image)}, which {judge.standing(image)}, and "
              "no StatefulSet of it is in the census. cellctl restarts it on that image, and admission would refuse "
              "it. Let cellctl recreate the StatefulSet and move the cell onto a kept image first."
              for cell_id, image in removed[:REPORT_LINES]]
    if len(removed) > REPORT_LINES:
        lines.append(f"warning: {len(removed) - REPORT_LINES} more cells without a StatefulSet last ran a removed image.")
    pending = [cell_id for cell_id, image in stranded if judge.held and image not in judge.images and not judge.is_removed(image)]
    if pending:
        lines.append(f"note: {len(pending)} cells without a StatefulSet last ran an image that the record does not hold yet "
                     f"(first: cell {pending[0]}). Admission refuses their restart until the release verifier records it.")
    return lines


def unrecorded_notes(census: Census) -> list[str]:
    lines = [f"note: {reference.namespace} {reference.owner} names {reference.image}, which the record does not hold. "
             "Admission already refuses it." for reference in census.unrecorded[:REPORT_LINES]]
    if len(census.unrecorded) > REPORT_LINES:
        lines.append(f"note: {len(census.unrecorded) - REPORT_LINES} more references name an image that the record does not hold.")
    return lines


def probe_candidates(judge: Judge, census: Census, read: DatabaseRead | str | None) -> list[str]:
    """The removed images that can prove the raised record in force.

    An image that `--probe` names, or that has a known release, was qualified once, so an older record held it and the
    new record refuses it. An image of unknown release may never have been in any record, so every record refuses it
    and its refusal proves nothing: it still blocks as a removed image, but it is never a probe.
    """
    found = {reference.image for reference in census.blockers}
    if isinstance(read, DatabaseRead):
        found |= {image for image in read.images() if judge.is_removed(image)}
    return sorted(judge.removed) + sorted(image for image in found - judge.removed if judge.version(image))


def confirm_and_report(runner: Runner, floor: str, census: Census, judge: Judge, headline: str, diagnostics: list[str],
                       sleep: Callable[[float], None], monotonic: Callable[[], float],
                       first_read: DatabaseRead | str | None = None) -> tuple[int, list[str]]:
    """Steps 4 and 5. The record has changed or was raised earlier, so no failure here claims that nothing changed.

    Admission is probed with a removed image: one of the raise, or at the held floor one of known release that the
    census, the first database read or `--probe` supplies. Without one, nothing proves the record in force, so the run
    exits 2.
    """
    known = probe_candidates(judge, census, first_read)
    probe_image = known[0] if known else None
    unconfirmed: list[str] = []
    if probe_image:
        unconfirmed, probed = (confirm_admission(runner, census.probe_groups, probe_image, judge.kept()[0], sleep, monotonic)
                               if census.probe_groups else (["no namespace is admitted, so nothing could be probed"], []))
        diagnostics.append(f"probed with dry-run Pods in: {', '.join(probed) or 'no namespace'}")
    # The database can change during the raise, as the census can: read it again, and add only what is new.
    if judge.removed or judge.held:
        for warning in target_warnings(read_database(runner, judge.kept(), sleep, monotonic), judge, census):
            if warning not in diagnostics and not (warning.startswith(TARGETS_UNKNOWN)
                                                   and any(line.startswith(TARGETS_UNKNOWN) for line in diagnostics)):
                diagnostics.append(warning)
    try:
        report = take_census(runner, judge)
    except Stop as stop:
        return 2, [f"Record raised, but the final census failed at {stop.step}: {stop.message}", *diagnostics]
    command = f"uv run --frozen python infra/scripts/raise_cell_image_floor.py {floor}"
    if unconfirmed:
        return 2, [f"Record raised, enforcement unconfirmed: admission did not confirm the new record within "
                   f"{ADMISSION_DEADLINE_SECONDS} s.", *(f"  {line}" for line in unconfirmed),
                   f"Probe again with: {command} --probe {probe_image}", *listing(report.blockers, judge), *diagnostics]
    if report.blockers:
        return 2, [f"Record raised, but workloads or recoveries still name a removed image (references: {len(report.blockers)}), "
                   "and admission will refuse them.", *listing(report.blockers, judge), *diagnostics]
    if judge.held and not probe_image:
        return 2, ["Record raised, enforcement of the removed set unconfirmed: no workload, recovery or database row names a "
                   "removed image of known release, so admission was not probed.",
                   f"Probe with: {command} --probe IMAGE, where IMAGE is an image below the floor that the record no longer holds.",
                   *diagnostics]
    enforced = "Admission refuses the removed images and admits the kept ones." if probe_image else "The record held no image below it."
    return 0, [f"{headline} {enforced} No workload or recovery names a removed image.", *diagnostics]


def raise_floor(argv: list[str], runner: Runner, *, sleep: Callable[[float], None] = time.sleep,
                monotonic: Callable[[], float] = time.monotonic) -> tuple[int, list[str]]:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("floor", help="the new floor, a stable release without a tag prefix, for example 1.4.0")
    parser.add_argument("--probe", metavar="IMAGE", help="after an unconfirmed raise, poll admission again for this "
                        "removed image and change nothing")
    args = parser.parse_args(argv)
    if not FLOOR_RE.fullmatch(args.floor):
        raise Stop("settings", f"{args.floor}: write the floor as X.Y.Z without a v prefix, for example 1.4.0")
    new_floor = release(args.floor)

    # Step 1: the live record, and the platform's configured minimum for the warning below.
    manifest = run(runner, "review", ["helm", "get", "manifest", RELEASE, "--namespace", PLATFORM_NAMESPACE]).stdout
    minimum = configured_cell_image_floor(manifest)
    if not minimum:
        raise Stop("review", "the live platform sets no CELLCTL_MINIMUM_QUALIFIED_RELEASE, so it does not use the "
                             "qualification record")
    record = read_record(runner)
    old_floor, images = record["spec"]["floor"], dict(record["spec"]["images"])
    # The review takes the record's own floor as its minimum. With the configured minimum it would refuse the repair
    # of a record that an older etcd snapshot restored below that minimum. It still proves the live policies.
    with contextlib.redirect_stdout(io.StringIO()) as review_output:
        review_cell_image_qualification(runner, ROOT, old_floor)
    diagnostics = [line for line in review_output.getvalue().splitlines() if line]
    if new_floor < release(minimum):
        diagnostics.append(f"warning: the floor {args.floor} stays below the configured minimum {minimum}. The next "
                           f"platform upgrade will stop until you raise the floor to {minimum} or higher.")

    # Step 2: the removed set, then the census.
    held = new_floor == release(old_floor)
    if args.probe and (not held or args.probe in images):
        raise Stop("settings", f"--probe needs the floor that the record holds ({old_floor}) and an image that the "
                               "record no longer holds")
    if new_floor < release(old_floor):
        raise Stop("settings", f"the floor is {old_floor}, and the record cannot lower it")
    if held:
        # A rerun after a patch call that failed, or a probe, lands here with the record already raised and no removed
        # image left in it. The image history gives each reference's release: an image that the record does not hold
        # is removed when its release is below the floor or unknown, and any other unrecorded image is a note.
        if not images:
            raise Stop("record", "the record holds no image, so admission refuses every cell start: wait for the release "
                                 "verifier to append one")
        read = read_database(runner, sorted(images), sleep, monotonic)
        judge = Judge(images, frozenset({args.probe} if args.probe else ()),
                      read.history if isinstance(read, DatabaseRead) else {}, new_floor)
        if isinstance(read, str):
            diagnostics.append(f"{unknown_warning(read)} Every image that the record does not hold counts as removed, "
                               "because its release is unknown.")
        census = take_census(runner, judge)
        diagnostics += unrecorded_notes(census)
        return confirm_and_report(runner, args.floor, census, judge,
                                  f"The floor is {'' if args.probe else 'already '}{args.floor}.", diagnostics, sleep, monotonic, read)
    removed = frozenset(image for image, version in images.items() if release(version) < new_floor)
    if set(images) <= removed:
        raise Stop("record", f"every recorded image is below {args.floor}, and the record needs one at or above the floor: "
                             "wait for the release verifier to append one, then run the command again")
    judge = Judge(images, removed)
    census = take_census(runner, judge)
    diagnostics += unrecorded_notes(census)
    if removed:
        diagnostics += target_warnings(read_database(runner, judge.kept(), sleep, monotonic), judge, census)
    if census.blockers:
        raise Refused("census", f"the raise to {args.floor} would remove images that workloads or recoveries still need "
                                f"(references: {len(census.blockers)}).", [
            *listing(census.blockers, judge), *diagnostics,
            "If this list keeps changing, scale cellctl to 0, clear or wait out each item, run the command again, then "
            "scale cellctl back (docs/runbooks/cloud-platform-deploy.md)."])

    # Step 3: raise the floor and delete the removed images. A merge patch keeps every other spec field.
    patch = {"spec": {"floor": args.floor, "images": dict.fromkeys(sorted(removed))}}
    patched = runner(["kubectl", "patch", "cellimagequalification", "current", "-n", RECORD_NAMESPACE,
                      "--type=merge", "--patch-file=/dev/stdin", "--request-timeout=10s"], None, json.dumps(patch))
    headline = f"Raised the cell image floor from {old_floor} to {args.floor} and removed {len(removed)} images."
    if patched.returncode != 0:
        # A client timeout or a dropped connection does not say whether the server applied the patch: the record does.
        failure = patched.stderr.strip() or patched.stdout.strip()
        try:
            held_floor = read_record(runner)["spec"]["floor"]
        except (Stop, ValueError, KeyError) as error:
            return 2, [f"The patch call failed ({failure}), and the record could not be read ({error}), so whether the "
                       "floor was raised is unknown.",
                       "Run the command again with the same floor: it reads the record, then confirms admission and reports.",
                       *([f"If that run reports that no removed image is known, add --probe {sorted(removed)[0]}, "
                          "which this run removes."] if removed else []),
                       *diagnostics]
        if release(held_floor) != new_floor:
            raise Stop("patch", f"the patch call failed ({failure}), and the record still holds floor {held_floor}, so the "
                                "floor was not raised")
        diagnostics.append(f"the patch call reported an error, but the record holds floor {held_floor}: {failure}")
    return confirm_and_report(runner, args.floor, census, judge, headline, diagnostics, sleep, monotonic)


def main() -> int:
    try:
        code, lines = raise_floor(sys.argv[1:], subprocess_runner)
    except Refused as refusal:
        print(f"Refused: {refusal.message} Nothing changed.")
        print("\n".join(refusal.details))
        return 1
    except Stop as stop:
        print(f"Refused at {stop.step}: {stop.message.rstrip('.')}. Nothing changed.")
        return 1
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
