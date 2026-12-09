"""The label render for admission tooling: `python -m cellctl.cell_labels` covers every kind of cell
write, so a webhook selector is judged against what a cell Pod, Job or namespace really carries."""

from __future__ import annotations

import json
import subprocess
import sys

from cellctl.cell_labels import label_sets
from cellctl.manifests import CELL_JOB_KINDS, JOB_KIND_LABEL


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


def test_the_module_prints_the_label_sets_as_json() -> None:
    """Defect: the entry point the upgrade command shells out to prints nothing it can read."""
    result = subprocess.run([sys.executable, "-m", "cellctl.cell_labels"],
                            capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
    rendered = json.loads(result.stdout)
    assert rendered["objects"] and rendered["namespaces"]
