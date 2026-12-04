"""Stand-ins for a node's real output, shaped like the real tools', and a real mount namespace.

Device-mapper, LVM and the container runtime are absent from a test host, so their output comes from
fixtures: a sysfs tree with `dev/block/<major>:<minor>` links, `lvs --reportformat json` output and
containerd's `crictl inspect` JSON. A container's mounts are real: `container_mounts` starts a process in its
own user and mount namespace, so mountinfo, statx mount IDs and device numbers come from the kernel.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from exomem.cloud_mount import MountFingerprint

POD_UID = "6f1c3f0e-2d6a-4a8e-9a0e-5b2f9f3c1a11"
CONTAINER_ID = "c" * 64
SANDBOX_ID = "5" * 64
BOOT_ID = "0b4e9a53-1c3d-4f7e-8a21-7d5c9e1f2a34"


def lvm_uuid(letter: str) -> str:
    """An LV UUID in `lvs` form: 32 characters in groups of 6-4-4-4-4-4-6."""
    raw = letter * 32
    return "-".join(raw[start:end] for start, end in ((0, 6), (6, 10), (10, 14), (14, 18), (18, 22), (22, 26), (26, 32)))


def crictl_inspect(*, pid: int, pod_uid: str = POD_UID, state: str = "CONTAINER_RUNNING", sandbox: str = SANDBOX_ID,
                   container_id: str = CONTAINER_ID) -> str:
    """The parts of containerd's `crictl inspect` output that the observer reads, with unread fields around them."""
    return json.dumps({
        "status": {
            "id": container_id, "metadata": {"name": "restore", "attempt": 0}, "state": state,
            "labels": {"io.kubernetes.container.name": "restore", "io.kubernetes.pod.name": "restore-job",
                       "io.kubernetes.pod.namespace": "cell-example", "io.kubernetes.pod.uid": pod_uid},
            "mounts": [{"containerPath": "/data", "hostPath": "/var/lib/kubelet/pods/x", "readonly": False}],
        },
        "info": {"sandboxID": sandbox, "pid": pid, "runtimeType": "io.containerd.runc.v2", "runtimeSpec": {"hostname": "x"}},
    })


def write_script(path: Path, body: str) -> tuple[str, ...]:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o700)
    return (str(path),)


def fake_crictl(directory: Path, *answers: str) -> tuple[str, ...]:
    """A `crictl` that prints the first answer on its first call, the second on its second, and the last again."""
    for number, answer in enumerate(answers, start=1):
        (directory / f"answer-{number}").write_text(answer)
    return write_script(directory / "crictl", f'''d={directory}
n=$(cat "$d/calls" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$d/calls"
[ "$n" -le {len(answers)} ] || n={len(answers)}
cat "$d/answer-$n"
''')


def volume(letter: str, name: str, origin: str = "", *, major: int = 253, minor: int = 3) -> dict[str, str]:
    return {"lv_uuid": lvm_uuid(letter), "lv_name": name, "vg_name": "vg0", "origin": origin,
            "lv_kernel_major": str(major), "lv_kernel_minor": str(minor)}


def fake_lvs(directory: Path, *volumes: dict[str, str]) -> tuple[str, ...]:
    (directory / "lvs.json").write_text(json.dumps({"report": [{"lv": list(volumes)}]}))
    return write_script(directory / "lvs", f'cat "{directory}/lvs.json"\n')


class Sysfs:
    """A sysfs and /dev tree with the links that the kernel and udev create."""

    def __init__(self, root: Path) -> None:
        self.sys, self.dev = root / "sys", root / "dev"
        (self.sys / "dev" / "block").mkdir(parents=True)
        (self.sys / "class" / "block").mkdir(parents=True)
        (self.sys / "devices" / "virtual" / "block").mkdir(parents=True)
        (self.dev / "disk" / "by-id").mkdir(parents=True)

    def device(self, name: str, major: int, minor: int, *, dm_uuid: str | None = None, slaves: tuple[str, ...] = ()) -> None:
        directory = self.sys / "devices" / "virtual" / "block" / name
        directory.mkdir()
        (directory / "dev").write_text(f"{major}:{minor}\n")
        if dm_uuid is not None:
            (directory / "dm").mkdir()
            (directory / "dm" / "uuid").write_text(dm_uuid + "\n")
            (directory / "slaves").mkdir()
            for slave in slaves:
                (directory / "slaves" / slave).symlink_to(f"../../{slave}")
        (self.sys / "dev" / "block" / f"{major}:{minor}").symlink_to(f"../../devices/virtual/block/{name}")
        (self.sys / "class" / "block" / name).symlink_to(f"../../devices/virtual/block/{name}")
        (self.dev / name).touch()

    def lv(self, name: str, major: int, minor: int, letter: str, *, vg: str = "v") -> None:
        self.device(name, major, minor, dm_uuid="LVM-" + vg * 32 + letter * 32)

    def attach(self, volume_id: int, device: str) -> None:
        (self.dev / "disk" / "by-id" / f"scsi-0HC_Volume_{volume_id}").symlink_to(f"../../{device}")


class Container:
    """A process whose mount namespace holds a writable tmpfs at `rw` and a read-only bind mount of it at `ro`."""

    def __init__(self, pid: int, root: Path, mounts: dict[str, MountFingerprint]) -> None:
        self.pid, self.root, self.mounts = pid, root, mounts

    @property
    def rw(self) -> str:
        return f"{self.root}/w"

    @property
    def ro(self) -> str:
        return f"{self.root}/r"


_NAMESPACE_SCRIPT = '''set -e
mount -t tmpfs -o size=1m tmpfs "$1/w"
mount --bind "$1/w" "$1/r"
mount -o remount,bind,ro "$1/r"
"$2" -I -c 'import json, os, sys
from exomem.cloud_mount import MountFingerprint
print(json.dumps({name: MountFingerprint.from_fd(os.open(sys.argv[1] + "/" + name, os.O_RDONLY | os.O_DIRECTORY)).model_dump(mode="json")
                  for name in ("w", "r")}), flush=True)' "$1"
read -r _
'''


@contextmanager
def container_mounts(root: Path) -> Iterator[Container]:
    """Skips where the host denies unprivileged user namespaces. The mounts and fingerprints are the kernel's."""
    if subprocess.run(["unshare", "-rm", "true"], capture_output=True).returncode != 0:
        pytest.skip("the host denies unprivileged user and mount namespaces")
    root.mkdir()
    (root / "w").mkdir()
    (root / "r").mkdir()
    (root / "up").symlink_to(".")
    script = root.parent / f"{root.name}.sh"
    script.write_text(_NAMESPACE_SCRIPT)
    process = subprocess.Popen(
        ["unshare", "-rm", "sh", str(script), str(root), sys.executable],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout is not None
        # The namespace's own view of each mount, measured the way the restore worker measures it.
        fingerprints = json.loads(process.stdout.readline())
        yield Container(process.pid, root, {
            "w": MountFingerprint.model_validate(fingerprints["w"]), "r": MountFingerprint.model_validate(fingerprints["r"]),
        })
    finally:
        assert process.stdin is not None
        process.stdin.close()
        process.wait(timeout=10)
