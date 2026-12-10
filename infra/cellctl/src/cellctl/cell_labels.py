"""The label sets a cell write can carry, for admission tooling that must match a selector against them.

`python -m cellctl.cell_labels` prints `{"objects": [...], "namespaces": [...], "per_cell_label_keys": [...],
"arbitrary_label_keys": [...], "cell_id_pattern": "..."}`: the labels of every object a cell write renders for
a cell's StatefulSet and Jobs — serving (also with import registration), backup, restore and clone-restore, the
scratch restore, restic verification, prepare, catalogue build, original offer, import, and every export step
(pause, pack, upload, verify) — of the restore helper Pod, and of the namespace shapes: a cell's namespace with
each combination of the labels a served media store and the platform add, and the scratch namespace. The Job
kinds come from the one registry in `cellctl.manifests`; the restore tooling reuses those renderers for its
scratch writes, so the scratch namespace is the one `render_scratch_namespace` turns the rendered cell namespace
into.

A selector that pins a value of a label such a cell carries differently still matches some other cell's write.
`per_cell_label_keys` names the keys whose value differs between two cells' renders and, in each render, contains
that render's own cell ID, as `cell_id_pattern` matches it. `arbitrary_label_keys` names the labels whose value
no cell ID explains: those that Kubernetes controllers add, and any key that differs between the renders without
carrying the ID.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from itertools import product

from keycustodian.cells import CELL_ID_RE

from .export_layout import PACK, PAUSE, UPLOAD, VERIFY
from .exports import ExportRow, ExportSize
from .imports import ImportRow
from .manifests import (
    IMPORT_EXECUTOR_NAME,
    IMPORT_EXECUTOR_PORT,
    PLATFORM_NAMESPACE_LABELS,
    RESTORE_HELPER_LABELS,
    CellManifestSpec,
    ResourceSettings,
    namespace_of,
    render_backup_job,
    render_catalogue_build_job,
    render_cell_manifests,
    render_cell_namespace,
    render_clone_restore_job,
    render_export_job,
    render_import_job,
    render_original_offer_job,
    render_prepare_job,
    render_restic_verify_job,
    render_restore_job,
    render_scratch_namespace,
)
from .storage_config import GIB

_NOW = datetime(2026, 1, 1)
_UUID = "00000000-0000-4000-8000-000000000001"
# Two cells' renders differ exactly in the labels that carry a cell's identity; see `label_sets`. The sample IDs
# have the real format, because the pattern that `label_sets` prints is that format.
SAMPLE_CELL_ID = "p" * 16
_OTHER_CELL_ID = "q" * 16
_ENDPOINT = "https://s3.example.invalid"

# The labels Kubernetes' own controllers add to the Pods they create — a closed set each controller
# documents. The values are arbitrary strings, so a plausible value stands in: `Exists` and `In`
# selectors evaluate the label as present, which is what a cell write's Pod actually carries.
def _controller_labels(kind: str, name: str) -> dict[str, str]:
    if kind == "Job":
        return {"job-name": name, "batch.kubernetes.io/job-name": name,
                "controller-uid": _UUID, "batch.kubernetes.io/controller-uid": _UUID,
                "batch.kubernetes.io/job-completion-index": "0"}
    if kind == "StatefulSet":
        return {"controller-revision-hash": f"{name}-0", "statefulset.kubernetes.io/pod-name": f"{name}-0",
                "apps.kubernetes.io/pod-index": "0"}
    return {}


def _spec(cell_id: str) -> CellManifestSpec:
    return CellManifestSpec(
        cell_id=cell_id,
        image="example.invalid/cell@sha256:" + "0" * 64,
        replicas=1,
        read_only=False,
        storage_gib=20,
        hold_kind="backup",
        hold_started_at=_NOW.isoformat(),
        catalogue_build_resources=ResourceSettings(),
    )


def _cell_namespaces(cell_id: str) -> list[dict]:
    """Every shape of a cell's namespace: with and without the label a served media store adds, and with each
    combination of the labels that only the platform sets, because one selector can name any of them."""
    namespaces = []
    for media_edge_access, *platform in product((False, True), repeat=1 + len(PLATFORM_NAMESPACE_LABELS)):
        namespace = render_cell_namespace(cell_id, namespace=namespace_of(cell_id, None), media_edge_access=media_edge_access)
        namespace["metadata"]["labels"].update(
            {label: "true" for label, present in zip(PLATFORM_NAMESPACE_LABELS, platform, strict=True) if present})
        namespaces.append(namespace)
    return namespaces


def _documents(spec: CellManifestSpec) -> list[dict]:
    """Every cell write cellctl renders: the serving set and namespace first, then one Job per kind."""
    import_row = ImportRow(_UUID, spec.cell_id, "adopt", 1, 1, "uploaded", _NOW,
                           ciphertext_sha256="a" * 64, ciphertext_bytes=1)
    export_row = ExportRow(_UUID, spec.cell_id, "requested", _NOW,
                           archive_bytes=1, archive_sha256="a" * 64, archive_version_id="v1")
    size = ExportSize(max_bytes=GIB, part_bytes=GIB, parts=1)
    job_store = {"bucket_name": "backups", "endpoint": _ENDPOINT}
    cell_documents = render_cell_manifests(spec)
    # A cell the platform selected for import registration renders serving Pods that carry the registration
    # label; the Jobs carry the same labels either way.
    registration_documents = render_cell_manifests(replace(
        spec, enforce_pod_templates=True, protected_executor_namespace="executor",
        import_registration_url=f"https://{IMPORT_EXECUTOR_NAME}.example.invalid:{IMPORT_EXECUTOR_PORT}/registration"))
    # The restore tooling renders the scratch namespace from the same render, so labels it never carries
    # (such as the media edge access one) stay out of this set.
    scratch_namespace = render_scratch_namespace(
        next(document for document in cell_documents if document["kind"] == "Namespace"),
        f"exo-scratch-{spec.cell_id}-01234567", spec.cell_id)
    scratch_restore = json.loads(json.dumps(render_restore_job(spec, **job_store, snapshot_id="a" * 64)))
    scratch_restore["metadata"]["namespace"] = scratch_namespace["metadata"]["name"]
    return cell_documents + registration_documents + [
        *_cell_namespaces(spec.cell_id),
        scratch_namespace,
        # The restore tooling's helper Pod (infra/scripts/cloud_restore_manifests.py `helper_pod`) is a plain
        # Pod in a cell or scratch namespace; it shares its labels through this one constant.
        {"kind": "Pod", "metadata": {"name": "cloud-restore-helper", "labels": dict(RESTORE_HELPER_LABELS)}},
        render_backup_job(spec, **job_store),
        render_restore_job(spec, **job_store, snapshot_id="a" * 64),
        render_clone_restore_job(spec, snapshot_claim="snapshot-claim"),
        scratch_restore,
        render_restic_verify_job(spec, **job_store, attempt_id="a" * 32, part=1, total=1,
                                 download_kib_per_second=1, deadline_seconds=60, start_before=0,
                                 statefulset_uid=_UUID),
        render_prepare_job(spec, node="node", image=spec.image),
        render_catalogue_build_job(spec, deadline_seconds=300, node="node"),
        render_original_offer_job(spec, **job_store),
        render_import_job(spec, import_row, "import", deadline_seconds=300,
                          url=f"{_ENDPOINT}/ciphertext"),
        *[render_export_job(spec, export_row, step, size=size, part_urls=[f"{_ENDPOINT}/part"],
                            deadline_seconds=300)
          for step in (PAUSE, PACK, UPLOAD, VERIFY)],
    ]


def _entries(cell_id: str) -> tuple[list[dict], list[dict], set[str]]:
    """The objects' and namespaces' label entries for one cell, and the label keys Kubernetes controllers add."""
    objects, namespaces, controller_keys = [], [], set()
    for document in _documents(_spec(cell_id)):
        metadata = document["metadata"]
        kind = document["kind"]
        (namespaces if kind == "Namespace" else objects).append(
            {"name": metadata["name"], "labels": metadata.get("labels") or {}})
        template = (document.get("spec") or {}).get("template", {}).get("metadata") or {}
        if template.get("labels"):
            controller_labels = _controller_labels(kind, metadata["name"])
            controller_keys |= controller_labels.keys()
            objects.append({"name": f"{metadata['name']} pod template",
                            "labels": {**template["labels"], **controller_labels}})
    return objects, namespaces, controller_keys


def label_sets() -> dict:
    """The rendered label sets: every object's own labels, each pod template's labels plus the
    controller labels its Pods carry, and every namespace's labels, with the key sets and cell ID pattern
    that the module docstring describes.

    A key is per-cell when its value differs between the renders for two cell IDs and each render's value
    contains that render's own ID (derived, so a label that cellctl later makes cell-specific joins without an
    edit here). A key that differs without carrying the ID is arbitrary: a selector cannot pin it to a cell."""
    objects, namespaces, controller_keys = _entries(SAMPLE_CELL_ID)
    other_objects, other_namespaces, _ = _entries(_OTHER_CELL_ID)
    per_cell_keys, arbitrary_keys = set(), set(controller_keys)
    for entry, other in zip([*objects, *namespaces], [*other_objects, *other_namespaces], strict=True):
        # A label that only one render carries differs too, and its absent value carries no ID.
        for key in entry["labels"].keys() | other["labels"].keys():
            value, other_value = entry["labels"].get(key), other["labels"].get(key)
            if value == other_value:
                continue
            carries_own_id = (value is not None and SAMPLE_CELL_ID in value
                              and other_value is not None and _OTHER_CELL_ID in other_value)
            (per_cell_keys if carries_own_id else arbitrary_keys).add(key)
    return {"objects": objects, "namespaces": namespaces, "per_cell_label_keys": sorted(per_cell_keys),
            "arbitrary_label_keys": sorted(arbitrary_keys), "cell_id_pattern": CELL_ID_RE.pattern}


def main() -> None:
    print(json.dumps(label_sets()))


if __name__ == "__main__":
    main()
