"""The restore worker's check of its data directory, measured by the kernel in a real mount namespace."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

_NAMESPACE_SCRIPT = '''set -e
mount -t tmpfs -o size=1m tmpfs "$1/writable"
mount --bind "$1/writable" "$1/readonly"
mount -o remount,bind,ro "$1/readonly"
exec "$2" -I -c "$3" "$1"
'''
_PROBE = '''import json, sys
from pathlib import Path
from evermatter.cloud_mount import open_mount_root
outcome = {}
for name, read_only in (("writable", False), ("readonly", True), ("writable", True), ("readonly", False), ("plain", False)):
    try:
        with open_mount_root(Path(sys.argv[1]) / name, read_only=read_only):
            outcome[f"{name} read_only={read_only}"] = "opened"
    except OSError as error:
        outcome[f"{name} read_only={read_only}"] = str(error)
print(json.dumps(outcome))
'''


def test_the_worker_opens_only_a_mount_root_of_the_mode_it_needs(tmp_path: Path) -> None:
    """Defect: the worker writes the restored data into its container's own filesystem because the volume is absent,
    or into a read-only mount, and reports success."""
    if subprocess.run(["unshare", "-rm", "true"], capture_output=True).returncode != 0:
        pytest.skip("the host denies unprivileged user and mount namespaces")
    for name in ("writable", "readonly", "plain"):
        (tmp_path / name).mkdir()
    script = tmp_path.parent / f"{tmp_path.name}.sh"
    script.write_text(_NAMESPACE_SCRIPT)

    result = subprocess.run(
        ["unshare", "-rm", "sh", str(script), str(tmp_path), sys.executable, _PROBE],
        capture_output=True, text=True, timeout=30, check=True,
    )

    assert json.loads(result.stdout) == {
        "writable read_only=False": "opened",
        "readonly read_only=True": "opened",
        "writable read_only=True": "the mount does not have the required read-only mode",
        "readonly read_only=False": "the mount does not have the required read-only mode",
        "plain read_only=False": "the directory is not the root of its own mount",
    }
