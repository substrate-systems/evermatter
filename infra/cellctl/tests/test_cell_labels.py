"""The label render for admission tooling: `python -m cellctl.cell_labels` covers every kind of cell
write, so a webhook selector is judged against what a cell Pod, Job or namespace really carries."""

from __future__ import annotations

import importlib.util
import itertools
import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from keycustodian.cells import CELL_ID_RE

from cellctl import cell_labels
from cellctl.cell_labels import SAMPLE_CELL_ID, label_sets
from cellctl.manifests import (
    CELL_JOB_KINDS,
    CLOUD_CELL_LABEL,
    IMPORT_REGISTRATION_LABEL,
    JOB_KIND_LABEL,
    MEDIA_EDGE_ACCESS_LABEL,
    PLATFORM_NAMESPACE_LABELS,
)

RESTORE_TOOL = Path(__file__).resolve().parents[2] / "scripts" / "cloud_restore_manifests.py"


def _restore_tool():
    """The operator restore tooling that renders the scratch namespace and the helper Pod, loaded from its file."""
    spec = importlib.util.spec_from_file_location("cloud_restore_manifests", RESTORE_TOOL)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclass resolves annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def test_every_cell_write_kind_cellctl_renders_has_a_label_set() -> None:
    """Defect: a cell write the render forgets lets a webhook rule that selects it pass the check, and
    the first registry outage after the upgrade stops that write."""
    sets = label_sets()
    object_labels = [entry["labels"] for entry in sets["objects"]]

    rendered_job_kinds = {labels[JOB_KIND_LABEL] for labels in object_labels if JOB_KIND_LABEL in labels}
    assert rendered_job_kinds == set(CELL_JOB_KINDS)
    # The serving StatefulSet and its Pod template carry the cell's own labels.
    assert any(labels.get("app.kubernetes.io/name") == "exomem-cell" and "exomem.io/cell" in labels
               and JOB_KIND_LABEL not in labels for labels in object_labels)
    assert {entry["name"] for entry in sets["namespaces"]}
    assert any("exomem.io/cloud-cell" in entry["labels"] for entry in sets["namespaces"])
    scratch = [entry for entry in sets["namespaces"] if "exomem.io/scratch-of" in entry["labels"]]
    assert scratch and all("exomem.io/cloud-cell" not in entry["labels"] for entry in scratch)


def test_pod_templates_carry_the_labels_kubernetes_controllers_add() -> None:
    """Defect: a webhook that selects `job-name Exists` or a pod-name `In` sees no cell write, and the
    outage check misses a hook that blocks every Job Pod."""
    sets = label_sets()
    pod_templates = [entry for entry in sets["objects"] if entry["name"].endswith("pod template")]

    job_template = next(entry for entry in pod_templates if entry["labels"].get(JOB_KIND_LABEL) == "backup")
    assert {"job-name", "batch.kubernetes.io/job-name", "controller-uid",
            "batch.kubernetes.io/controller-uid", "batch.kubernetes.io/job-completion-index"} <= set(
                job_template["labels"])
    serving = next(entry for entry in pod_templates if JOB_KIND_LABEL not in entry["labels"])
    assert {"controller-revision-hash", "statefulset.kubernetes.io/pod-name",
            "apps.kubernetes.io/pod-index"} <= set(serving["labels"])


def test_the_scratch_namespace_and_helper_pod_carry_the_labels_the_restore_tooling_renders() -> None:
    """Defect: a render that differs from the real scratch namespace or helper Pod makes the upgrade's webhook
    check count a selector no restore write can match, or miss one that a restore write does match."""
    tool = _restore_tool()
    cell_id = SAMPLE_CELL_ID
    image = "example.invalid/cell@sha256:" + "0" * 64
    scratch = tool.scratch_documents(
        cell_id=cell_id, scratch=f"exo-scratch-{cell_id}-0123abcd", snapshot="a" * 64, image=image, storage_gib=10,
        credential={"backup-password": "p", "b2-key-id": "i", "b2-key-secret": "s"},
        settings=tool.PlatformSettings("backups", "https://s3.example.invalid", "cell-data-backups",
                                       "https://s3.example.invalid", ()),
        started_at="2026-10-09T10:00:00+00:00", storage_class="exomem-cloud-encrypted",
    )[0]
    statefulset = {"spec": {"template": {"spec": {"containers": [{"name": "exomem", "image": image}]}}}}
    helper = tool.helper_pod(cell_id=cell_id, namespace=f"exo-cell-{cell_id}", statefulset=statefulset,
                             name="cell-restore-helper")

    sets = label_sets()
    assert [entry["labels"] for entry in sets["namespaces"] if "exomem.io/scratch-of" in entry["labels"]] == [
        scratch["metadata"]["labels"]]
    assert helper["metadata"]["labels"] in [entry["labels"] for entry in sets["objects"]]


def test_the_per_cell_label_keys_are_the_ones_that_differ_between_two_cells() -> None:
    """Defect: a selector that pins one cell's ID never matches the sample cell, so a webhook for one tenant's
    cell passes the upgrade check; the keys are derived from two renders, never listed in code."""
    sets = label_sets()
    per_cell = set(sets["per_cell_label_keys"])

    assert {"exomem.io/cell", "exomem.io/cloud-cell", "exomem.io/scratch-of"} <= per_cell
    # A label with the same value on every cell stays out, so its exact value still decides a selector.
    assert not {"app.kubernetes.io/name", "pod-security.kubernetes.io/enforce", "exomem.io/cell-job"} & per_cell
    assert {"job-name", "controller-uid", "controller-revision-hash"} <= set(sets["arbitrary_label_keys"])
    assert sets["cell_id_pattern"] == CELL_ID_RE.pattern
    # The pattern the upgrade check searches values with must match the IDs the render sampled.
    assert CELL_ID_RE.fullmatch(SAMPLE_CELL_ID)


def test_a_key_that_differs_between_cells_without_carrying_the_id_is_arbitrary(monkeypatch) -> None:
    """Defect: a label whose value derives from the ID without containing it (a hash) was counted per-cell, so a
    selector that pins one such value looked like a selector for one cell's write instead of any cell's."""
    render = cell_labels._documents

    def with_hashed_label(spec):
        documents = render(spec)
        digest = sha256(spec.cell_id.encode()).hexdigest()[:10]
        documents[0]["metadata"].setdefault("labels", {})["example.invalid/hashed"] = digest
        return documents

    monkeypatch.setattr(cell_labels, "_documents", with_hashed_label)
    sets = label_sets()

    assert "example.invalid/hashed" in sets["arbitrary_label_keys"]
    assert "example.invalid/hashed" not in sets["per_cell_label_keys"]


def test_a_cell_namespace_is_rendered_with_every_combination_of_the_labels_a_flag_or_the_platform_adds() -> None:
    """Defect: a webhook that selects namespaces carrying the platform's import registration or protected
    exports label, alone or with the media edge label, sees no namespace in the render and passes the check."""
    optional = {MEDIA_EDGE_ACCESS_LABEL, *PLATFORM_NAMESPACE_LABELS}
    combinations = {frozenset(chosen) for size in range(len(optional) + 1)
                    for chosen in itertools.combinations(sorted(optional), size)}

    carried = {frozenset(optional & set(entry["labels"]))
               for entry in label_sets()["namespaces"] if CLOUD_CELL_LABEL in entry["labels"]}

    assert carried == combinations


def test_the_serving_pod_of_a_cell_with_import_registration_is_among_the_object_label_sets() -> None:
    """Defect: the serving Pods of a cell with import registration carry a label that no other cell Pod has, so
    a Pod webhook that selects it sees no cell write in the render and passes the check."""
    serving = [entry["labels"] for entry in label_sets()["objects"]
               if entry["name"] == "cell pod template" and "app.kubernetes.io/name" in entry["labels"]]

    assert any(labels.get(IMPORT_REGISTRATION_LABEL) == "true" for labels in serving)
    assert any(IMPORT_REGISTRATION_LABEL not in labels for labels in serving)


def test_the_module_prints_the_label_sets_as_json() -> None:
    """Defect: the entry point the upgrade command shells out to prints nothing it can read."""
    result = subprocess.run([sys.executable, "-m", "cellctl.cell_labels"],
                            capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
    rendered = json.loads(result.stdout)
    assert rendered["objects"] and rendered["namespaces"]
    assert rendered["per_cell_label_keys"] and rendered["arbitrary_label_keys"] and rendered["cell_id_pattern"]
