"""The item-removal mode drives the script that ships, and is refused beside another mode."""

from __future__ import annotations

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from cloud_rehearsal import item_removal
from cloud_rehearsal.__main__ import main, object_storage_shape


def launch(state, *args):
    return subprocess.run([sys.executable, "-c", item_removal.LAUNCH, str(item_removal.SCRIPT_DIR), str(state), *args],
                          text=True, capture_output=True, check=False)


def test_the_launcher_runs_the_shipped_script_on_the_rehearsals_folder(tmp_path):
    """Defect: a name that the launcher replaces has moved in the script, so the run uses the operator's real folder."""
    (tmp_path / "0badcafe").mkdir()
    kept = dict.fromkeys(("run", "cell", "namespace", "image", "storage_class", "stored_key_id"), "x")
    (tmp_path / "0badcafe/run.json").write_text(json.dumps(
        {**kept, "run": "0badcafe", "storage_gib": 5, "placement": {}, "done": "approved", "exported": "new"}))
    refused = launch(tmp_path, "stop", "0badcafe")
    assert refused.returncode == 1 and "has not shown the last export" in refused.stderr
    assert launch(tmp_path, "stop", "00000000").returncode == 1


def test_the_cell_of_the_rehearsal_counts_as_one_on_a_rented_volume(tmp_path):
    """Defect: the plan refuses the cell, and the rehearsal shows nothing."""
    script = item_removal.LAUNCH.replace("sys.exit(tool.main(sys.argv[3:]))", """
found = [{'metadata': {'name': 'v'}, 'spec': {'claimRef': {'namespace': 'n', 'name': 'cell-data'},
          'storageClassName': 'local', 'capacity': {'storage': '5Gi'}}}]
print(tool.LOCAL_PROVISIONER == '', tool.requests.volumes(found, namespace='n', serving='v', own_claims=[],
      custody={'volume': 'unsupported-local'}, local_classes=[])[0]['key'] == tool.requests.OWN_KEY)
""")
    done = subprocess.run([sys.executable, "-c", script, str(item_removal.SCRIPT_DIR), str(tmp_path)],
                          text=True, capture_output=True, check=True)
    assert done.stdout.split() == ["True", "True"]


def test_the_mode_runs_alone_and_on_a_versioned_store(capsys):
    with pytest.raises(SystemExit):
        main(["run", "--item-removal", "--owner-export"])
    assert "runs alone" in capsys.readouterr().err
    args = SimpleNamespace(operator_restore_abort=False, owner_export=False, original_fixity=False,
                           relay_throughput=False, item_removal=True)
    shape = object_storage_shape(args, native_cli=False)
    assert shape.tls and shape.versioned
