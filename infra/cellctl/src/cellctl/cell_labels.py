"""The label sets a cell write can carry, for admission tooling that must match a selector against them.

`python -m cellctl.cell_labels` prints `{"objects": [...], "namespaces": [...]}`: the labels of every
object a cell write renders for a cell's StatefulSet and Jobs — serving, backup, restore and clone-restore,
the scratch restore, restic verification, prepare, catalogue build, original offer, import, and every export
step (pause, pack, upload, verify) — and of the cell and scratch namespace shapes. The Job kinds come from
the one registry in `cellctl.manifests`; the restore tooling reuses those renderers for its scratch writes.
"""

from __future__ import annotations

import json
from datetime import datetime

from .export_layout import PACK, PAUSE, UPLOAD, VERIFY
from .exports import ExportRow, ExportSize
from .imports import ImportRow
from .manifests import (
    CellManifestSpec,
    ResourceSettings,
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
)
from .storage_config import GIB

_NOW = datetime(2026, 1, 1)
_UUID = "00000000-0000-4000-8000-000000000001"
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


def _spec() -> CellManifestSpec:
    return CellManifestSpec(
        cell_id="0" * 16,
        image="example.invalid/cell@sha256:" + "0" * 64,
        replicas=1,
        read_only=False,
        storage_gib=20,
        hold_kind="backup",
        hold_started_at=_NOW.isoformat(),
        catalogue_build_resources=ResourceSettings(),
    )


def _documents(spec: CellManifestSpec) -> list[dict]:
    """Every cell write cellctl renders: the serving set and namespace first, then one Job per kind."""
    import_row = ImportRow(_UUID, spec.cell_id, "adopt", 1, 1, "uploaded", _NOW,
                           ciphertext_sha256="a" * 64, ciphertext_bytes=1)
    export_row = ExportRow(_UUID, spec.cell_id, "requested", _NOW,
                           archive_bytes=1, archive_sha256="a" * 64, archive_version_id="v1")
    size = ExportSize(max_bytes=GIB, part_bytes=GIB, parts=1)
    job_store = {"bucket_name": "backups", "endpoint": _ENDPOINT}
    namespace = render_cell_namespace(spec.cell_id, media_edge_access=True)
    scratch_namespace = json.loads(json.dumps(namespace))
    scratch_namespace["metadata"]["name"] = f"exo-scratch-{spec.cell_id}-01234567"
    scratch_namespace["metadata"]["labels"].pop("exomem.io/cloud-cell")
    scratch_namespace["metadata"]["labels"]["exomem.io/scratch-of"] = spec.cell_id
    scratch_restore = json.loads(json.dumps(render_restore_job(spec, **job_store, snapshot_id="a" * 64)))
    scratch_restore["metadata"]["namespace"] = scratch_namespace["metadata"]["name"]
    return render_cell_manifests(spec) + [
        namespace,
        scratch_namespace,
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


def label_sets() -> dict:
    """The rendered label sets: every object's own labels, each pod template's labels plus the
    controller labels its Pods carry, and every namespace's labels."""
    objects, namespaces = [], []
    for document in _documents(_spec()):
        metadata = document["metadata"]
        kind = document["kind"]
        (namespaces if kind == "Namespace" else objects).append(
            {"name": metadata["name"], "labels": metadata.get("labels") or {}})
        template = (document.get("spec") or {}).get("template", {}).get("metadata") or {}
        if template.get("labels"):
            objects.append({"name": f"{metadata['name']} pod template",
                            "labels": {**template["labels"], **_controller_labels(kind, metadata["name"])}})
    return {"objects": objects, "namespaces": namespaces}


def main() -> None:
    print(json.dumps(label_sets()))


if __name__ == "__main__":
    main()
