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

from cellctl.manifests import (  # noqa: E402
    PREVIOUS_IMAGE_ANNOTATION,
    UPGRADE_TARGET_ANNOTATION,
    _container_security_context,
    _pod_security_fields,
)
from keycustodian.cells import namespace_name  # noqa: E402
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
REPORT_LINES = 50
# The record schema's floor format: stable SemVer with no tag prefix and no leading zeros.
FLOOR_RE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")

# Configured targets live in the control database, which only the cellctl pod reaches. The removed images
# arrive as arguments, so the read returns only the cells that run one, never the whole fleet.
TARGETS_BOOTSTRAP = """\
import asyncio, json, os, sys
import asyncpg
async def main():
    connection = await asyncpg.connect(os.environ["CELLCTL_DATABASE_DSN"])
    try:
        value = await connection.fetchval("SELECT value FROM exomem_cloud_settings WHERE key = 'cell_image'")
        desired = await connection.fetch(
            "SELECT DISTINCT desired_image FROM exomem_cloud_cells "
            "WHERE desired_image IS NOT NULL AND desired_state <> 'deleted'")
        observed = await connection.fetch(
            "SELECT cell_id, observed_image FROM exomem_cloud_cells "
            "WHERE observed_image = ANY($1::text[]) AND desired_state <> 'deleted' ORDER BY cell_id", sys.argv[1:])
        last_good = await connection.fetchval("SELECT last_good_image FROM exomem_cloud_rollout WHERE id = 1")
    finally:
        await connection.close()
    decoded = json.loads(value) if isinstance(value, str) else value
    print(json.dumps({"cell_image": decoded if isinstance(decoded, str) else None,
                      "desired_images": sorted(row["desired_image"] for row in desired),
                      "observed_images": {row["cell_id"]: row["observed_image"] for row in observed},
                      "last_good_image": last_good}))
asyncio.run(main())
"""

# Each reference's source reads as the output names it, and maps to the action that clears it.
NEXT_ACTION = {
    "container image": "move the cell onto a kept image",
    "init container image": "move the cell onto a kept image",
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
    probe_namespaces: list[str] = field(default_factory=list)
    # Admitted namespaces that hold a StatefulSet, at any replica count. A cell outside them restarts from the database.
    statefulset_namespaces: set[str] = field(default_factory=set)


def release(version: str) -> tuple[int, int, int]:
    parsed = parse_release(f"v{version}")
    if parsed is None:
        raise Stop("record", f"{version} is not a stable release version")
    return parsed


def read_json(runner: Runner, step: str, argv: list[str]) -> dict:
    return json.loads(run(runner, step, argv).stdout)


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


def take_census(runner: Runner, images: dict[str, str], removed: frozenset[str]) -> Census:
    """Every image reference in the namespaces that the live bindings admit, one paginated list per kind."""
    step = "census"
    bindings = [item for item in read_json(runner, step, [
        "kubectl", "get", "validatingadmissionpolicybindings", *LIST_ARGS])["items"]
        if item["spec"].get("policyName") == IMAGE_POLICY]
    if not bindings:
        raise Stop(step, f"no live binding uses the {IMAGE_POLICY} policy, so no namespace is admitted")
    namespaces = read_json(runner, step, ["kubectl", "get", "namespaces", *LIST_ARGS])["items"]
    census, admitted = Census(), set()
    for binding in bindings:
        selector = (binding["spec"].get("matchResources") or {}).get("namespaceSelector")
        matched = sorted(item["metadata"]["name"] for item in namespaces
                         if selector_matches(selector, item["metadata"].get("labels") or {}))
        admitted.update(matched)
        if matched and matched[0] not in census.probe_namespaces:
            census.probe_namespaces.append(matched[0])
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
        if reference.image in removed:
            census.blockers.append(reference)
        elif reference.image not in images:
            census.unrecorded.append(reference)
    return census


def describe(reference: Reference, images: dict[str, str]) -> str:
    version = f" (version {images[reference.image]})" if reference.image in images else ""
    return (f"{reference.namespace} {reference.owner}: {reference.source} {reference.image}{version}. "
            f"Next: {NEXT_ACTION[reference.source]}.")


def listing(blockers: list[Reference], images: dict[str, str]) -> list[str]:
    lines = [f"  {describe(reference, images)}" for reference in blockers[:REPORT_LINES]]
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


def confirm_admission(runner: Runner, namespaces: list[str], removed_image: str, kept_image: str,
                      sleep: Callable[[float], None], monotonic: Callable[[], float]) -> list[str]:
    """Poll until admission refuses a removed image and admits a kept one in every probe namespace.

    Returns what is still unconfirmed at the deadline; an empty list means admission enforces the new
    record. A fixed sleep would not bound how long the API server takes to read the raised record.
    """
    deadline = monotonic() + ADMISSION_DEADLINE_SECONDS
    while True:
        unconfirmed = []
        for namespace in namespaces:
            admitted, answer = dry_run_create(runner, namespace, removed_image)
            # The policy name is this repository's own identifier, not wording to interpret: a refusal by any
            # other admission control (quota, Pod Security) proves nothing about the record.
            if admitted:
                unconfirmed.append(f"{namespace}: a removed image is still admitted")
            elif f"ValidatingAdmissionPolicy '{IMAGE_POLICY}'" not in answer:
                unconfirmed.append(f"{namespace}: a removed image was refused, but not by {IMAGE_POLICY}: {answer}")
            admitted, answer = dry_run_create(runner, namespace, kept_image)
            if not admitted:
                unconfirmed.append(f"{namespace}: a kept image is not admitted: {answer}")
        if not unconfirmed or monotonic() >= deadline:
            return unconfirmed
        sleep(POLL_SECONDS)


def target_warnings(runner: Runner, images: dict[str, str], removed: frozenset[str], census: Census) -> list[str]:
    """Warn about each image that the control database would start a cell on and the raise removes.

    The census cannot see the database. A warning stays a warning because the read can fail, and a failed
    read is reported as unknown, never as clean.
    """
    if not removed:
        return []
    result = runner(["kubectl", "--namespace", CLOUD_NAMESPACE, "exec", "deploy/cellctl", "--",
                     "/opt/cellctl/bin/python", "-c", TARGETS_BOOTSTRAP, *sorted(removed)], None, None)
    try:
        if result.returncode != 0:
            raise ValueError(result.stderr.strip() or result.stdout.strip())
        read = json.loads(result.stdout)
        targets = {"the fleet cell image": [read["cell_image"]], "a cell's desired image": read["desired_images"],
                   "the rollout's last good image": [read["last_good_image"]]}
        observed = read["observed_images"]
    except (ValueError, KeyError) as error:
        return [f"warning: the configured targets are unknown, so none was checked against the new floor: {error}"]
    never_served = ("A cell that has never served starts on its target, and admission would refuse it. "
                    "Move the target to a kept image first.")
    explain = {
        "the fleet cell image": never_served,
        "a cell's desired image": never_served,
        "the rollout's last good image": "A cell that has never served starts on it while the rollout is paused, and "
                                         "admission would refuse it. Move the fleet cell image to a kept image, and let "
                                         "one cell become ready on it, first.",
    }
    warnings = [f"warning: {label} {image} (version {images[image]}) is below the new floor. {explain[label]}"
                for label, found in targets.items() for image in found if image in removed]
    # A cell whose StatefulSet is gone restarts on the image it last ran, so a removed image there strands it.
    stranded = [(cell_id, image) for cell_id, image in sorted(observed.items())
                if image in removed and namespace_name(cell_id) not in census.statefulset_namespaces]
    warnings += [f"warning: cell {cell_id} last ran {image} (version {images[image]}), which is below the new floor, and "
                 "no StatefulSet of it is in the census. cellctl restarts it on that image, and admission would refuse "
                 "it. Let cellctl recreate the StatefulSet and move the cell onto a kept image first."
                 for cell_id, image in stranded[:REPORT_LINES]]
    if len(stranded) > REPORT_LINES:
        warnings.append(f"warning: {len(stranded) - REPORT_LINES} more cells without a StatefulSet last ran a removed image.")
    return warnings


def unrecorded_notes(census: Census) -> list[str]:
    lines = [f"note: {reference.namespace} {reference.owner} names {reference.image}, which the record does not hold. "
             "Admission already refuses it." for reference in census.unrecorded[:REPORT_LINES]]
    if len(census.unrecorded) > REPORT_LINES:
        lines.append(f"note: {len(census.unrecorded) - REPORT_LINES} more references name an image that the record does not hold.")
    return lines


def confirm_and_report(runner: Runner, floor: str, census: Census, images: dict[str, str], removed: frozenset[str],
                       headline: str, diagnostics: list[str], sleep: Callable[[float], None],
                       monotonic: Callable[[], float]) -> tuple[int, list[str]]:
    """Steps 4 and 5. The record has changed or was raised earlier, so no failure here claims that nothing changed."""
    kept = sorted(set(images) - removed)
    unconfirmed: list[str] = []
    if removed:
        unconfirmed = (confirm_admission(runner, census.probe_namespaces, sorted(removed)[0], kept[0], sleep, monotonic)
                       if census.probe_namespaces else ["no namespace is admitted, so nothing could be probed"])
        diagnostics.append(f"probed with dry-run Pods in: {', '.join(census.probe_namespaces) or 'no namespace'}")
    try:
        report = take_census(runner, images, removed)
    except Stop as stop:
        return 2, [f"Record raised, but the final census failed at {stop.step}: {stop.message}", *diagnostics]
    if unconfirmed:
        retry = f"uv run --frozen python infra/scripts/raise_cell_image_floor.py {floor} --probe {sorted(removed)[0]}"
        return 2, [f"Record raised, enforcement unconfirmed: admission did not confirm the new record within "
                   f"{ADMISSION_DEADLINE_SECONDS} s.", *(f"  {line}" for line in unconfirmed), f"Probe again with: {retry}",
                   *listing(report.blockers, images), *diagnostics]
    if report.blockers:
        return 2, [f"Record raised, but workloads or recoveries still name a removed image (references: {len(report.blockers)}), "
                   "and admission will refuse them.", *listing(report.blockers, images), *diagnostics]
    enforced = "Admission refuses the removed images and admits the kept ones." if removed else "The record held no image below it."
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
    record = read_json(runner, "record", [
        "kubectl", "get", "cellimagequalification/current", "-n", RECORD_NAMESPACE, "-o", "json", "--request-timeout=5s"])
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
    if args.probe:
        if new_floor != release(old_floor) or args.probe in images:
            raise Stop("settings", f"--probe needs the floor that the record holds ({old_floor}) and an image that the "
                                   "record no longer holds")
        probed = frozenset({args.probe})
        return confirm_and_report(runner, args.floor, take_census(runner, images, probed), images, probed,
                                  f"The floor is {args.floor}.", diagnostics, sleep, monotonic)
    if new_floor < release(old_floor):
        raise Stop("settings", f"the floor is {old_floor}, and the record cannot lower it")
    if new_floor == release(old_floor):
        return 0, [f"The floor is already {args.floor}. Nothing changed.", *diagnostics]
    removed = frozenset(image for image, version in images.items() if release(version) < new_floor)
    if set(images) <= removed:
        raise Stop("record", f"every recorded image is below {args.floor}, and the record needs one at or above the floor: "
                             "wait for the release verifier to append one, then run the command again")
    census = take_census(runner, images, removed)
    diagnostics += unrecorded_notes(census) + target_warnings(runner, images, removed, census)
    if census.blockers:
        raise Refused("census", f"the raise to {args.floor} would remove images that workloads or recoveries still need "
                                f"(references: {len(census.blockers)}).", [
            *listing(census.blockers, images), *diagnostics,
            "If this list keeps changing, scale cellctl to 0, clear or wait out each item, run the command again, then "
            "scale cellctl back (docs/runbooks/cloud-platform-deploy.md)."])

    # Step 3: raise the floor and delete the removed images. A merge patch keeps every other spec field.
    patch = {"spec": {"floor": args.floor, "images": dict.fromkeys(sorted(removed))}}
    run(runner, "patch", ["kubectl", "patch", "cellimagequalification", "current", "-n", RECORD_NAMESPACE,
                          "--type=merge", "--patch-file=/dev/stdin", "--request-timeout=10s"], stdin=json.dumps(patch))
    headline = f"Raised the cell image floor from {old_floor} to {args.floor} and removed {len(removed)} images."
    return confirm_and_report(runner, args.floor, census, images, removed, headline, diagnostics, sleep, monotonic)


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
