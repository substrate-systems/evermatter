"""The node observer's decisions (contain-cloud-controller-compromise D4, "Mounted storage evidence").

Device-mapper, LVM and the container runtime are fixtures shaped like their real output (tests/_cloud_node.py).
The mounts, mountinfo, process start times and device numbers of the last group are the kernel's own, read
from a process in a real user and mount namespace.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from exomem.cloud_mount import MountFingerprint
from exomem.cloud_node_observation import HetznerBinding, ObservationRequest, TopoLvmBinding
from exomem.cloud_node_observer import (
    CrictlRuntime,
    NodeObserver,
    ObservationRefused,
    ObservationUnavailable,
    parse_mountinfo,
    process_start_ticks,
)
from tests._cloud_node import (
    CONTAINER_ID,
    POD_UID,
    Sysfs,
    container_mounts,
    crictl_inspect,
    fake_crictl,
    fake_lvs,
    lvm_uuid,
    volume,
)

CHALLENGE = "ab" * 16
ANOTHER_POD = "11111111-2222-4333-8444-555555555555"
PID = 4242
MOUNTED = MountFingerprint(mount_id="9000000000", device_major=253, device_minor=4, inode="2", read_only=False)


def _request(binding, path: str = "/data") -> ObservationRequest:
    return ObservationRequest(challenge=CHALLENGE, pod_uid=POD_UID, container_id=CONTAINER_ID, mount_path=path, binding=binding)


def _observer(tmp_path: Path, sysfs: Sysfs, *, answers: tuple[str, ...] | None = None, lvs=(), **changes) -> NodeObserver:
    crictl = fake_crictl(tmp_path, *(answers or (crictl_inspect(pid=PID),)))
    values = {"node_name": "node-a", "runtime": CrictlRuntime(crictl), "lvs_argv": lvs, "sys_root": sysfs.sys,
              "dev_root": sysfs.dev, "process_start": lambda pid: 777, "read_mount": lambda pid, path: MOUNTED} | changes
    return NodeObserver(**values)


def _clone_node(tmp_path: Path, *, mapped: str = "c", chain: tuple[str, ...] = ("snapshot", "source")) -> tuple[Sysfs, tuple[str, ...]]:
    """A clone encrypted with dm-crypt over an LV, which descends from a snapshot of a source volume."""
    sysfs = Sysfs(tmp_path)
    sysfs.lv("dm-3", 253, 3, mapped)
    sysfs.device("dm-4", 253, 4, dm_uuid="CRYPT-LUKS2-0123456789abcdef-clone", slaves=("dm-3",))
    names = {"snapshot": "snap-1", "source": "pvc-source"}
    origins = [names[kind] for kind in chain] + [""]
    rows = [volume(mapped, "pvc-clone", origins[0])]
    rows += [volume(letter, names[kind], origins[index + 1]) for index, (kind, letter) in enumerate(zip(chain, "sv", strict=False))]
    return sysfs, fake_lvs(tmp_path, *rows)


CLONE = TopoLvmBinding(kind="topolvm", physical_uuid=lvm_uuid("c"), origins=(lvm_uuid("s"), lvm_uuid("v")))


def test_a_clone_is_followed_through_encryption_to_its_physical_volume_and_lineage(tmp_path: Path) -> None:
    sysfs, lvs = _clone_node(tmp_path)

    observation = asyncio.run(_observer(tmp_path, sysfs, lvs=lvs).observe(_request(CLONE)))

    assert (observation.challenge, observation.node_name, observation.pod_uid) == (CHALLENGE, "node-a", POD_UID)
    assert (observation.container_id, observation.process.pid, observation.process.start_ticks) == (CONTAINER_ID, PID, 777)
    assert (observation.fingerprint, observation.binding) == (MOUNTED, CLONE)
    assert observation.physical_device_id == f"topolvm:{lvm_uuid('c')}"


def test_a_mapping_that_points_at_another_volume_is_refused(tmp_path: Path) -> None:
    sysfs, lvs = _clone_node(tmp_path, mapped="x")

    with pytest.raises(ObservationRefused, match="not the bound volume"):
        asyncio.run(_observer(tmp_path, sysfs, lvs=lvs).observe(_request(CLONE)))


def test_a_clone_of_another_snapshot_is_refused(tmp_path: Path) -> None:
    sysfs = Sysfs(tmp_path)
    sysfs.lv("dm-4", 253, 4, "c")
    lvs = fake_lvs(tmp_path, volume("c", "pvc-clone", "snap-2", minor=4), volume("z", "snap-2", "pvc-source", minor=5),
                   volume("v", "pvc-source", minor=6))

    with pytest.raises(ObservationRefused, match="snapshot lineage"):
        asyncio.run(_observer(tmp_path, sysfs, lvs=lvs).observe(_request(CLONE)))


def test_a_mapping_that_the_observer_cannot_follow_is_refused(tmp_path: Path) -> None:
    sysfs = Sysfs(tmp_path)
    sysfs.device("dm-4", 253, 4, dm_uuid="mpath-3600508b400105e210000900000490000")

    with pytest.raises(ObservationRefused, match="cannot follow"):
        asyncio.run(_observer(tmp_path, sysfs).observe(_request(CLONE)))


def test_lvm_and_the_kernel_must_name_the_same_device_for_the_volume(tmp_path: Path) -> None:
    sysfs = Sysfs(tmp_path)
    sysfs.lv("dm-4", 253, 4, "c")
    lvs = fake_lvs(tmp_path, volume("c", "pvc-clone", minor=9))

    with pytest.raises(ObservationRefused, match="different devices"):
        asyncio.run(_observer(tmp_path, sysfs, lvs=lvs).observe(_request(TopoLvmBinding(kind="topolvm", physical_uuid=lvm_uuid("c"), origins=()))))


HETZNER = HetznerBinding(kind="hetzner", volume_id="1234", device_path="/dev/disk/by-id/scsi-0HC_Volume_1234")


def _hetzner_node(tmp_path: Path, *, attached: str = "sdb") -> Sysfs:
    """Volume 1234 attached as sdb and encrypted; volume 5678 attached as sdc."""
    sysfs = Sysfs(tmp_path)
    sysfs.device("sdb", 8, 16)
    sysfs.device("sdc", 8, 32)
    sysfs.device("dm-4", 253, 4, dm_uuid="CRYPT-LUKS2-0123456789abcdef-volume", slaves=("sdb",))
    sysfs.attach(1234, attached)
    sysfs.attach(5678, "sdc")
    return sysfs


def test_an_encrypted_hetzner_volume_matches_the_device_the_provider_attached(tmp_path: Path) -> None:
    observation = asyncio.run(_observer(tmp_path, _hetzner_node(tmp_path)).observe(_request(HETZNER)))

    assert observation.physical_device_id == "hetzner:1234"


def test_a_hetzner_binding_must_name_the_device_of_its_own_volume() -> None:
    # The node verifies the device path and reports the volume ID; a path of another volume would make the ID prove nothing.
    with pytest.raises(ValueError, match="name for the volume"):
        HetznerBinding(kind="hetzner", volume_id="1234", device_path="/dev/disk/by-id/scsi-0HC_Volume_5678")


def test_a_mount_of_another_attached_volume_is_refused(tmp_path: Path) -> None:
    # The provider attached volume 1234 as sdc here; the container's mount sits on sdb, which is volume 5678's.
    sysfs = _hetzner_node(tmp_path)
    (sysfs.dev / "disk" / "by-id" / "scsi-0HC_Volume_1234").unlink()
    sysfs.attach(1234, "sdc")

    with pytest.raises(ObservationRefused, match="not the provider's attached volume"):
        asyncio.run(_observer(tmp_path, sysfs).observe(_request(HETZNER)))


def test_a_logical_volume_is_not_a_hetzner_volume(tmp_path: Path) -> None:
    sysfs = Sysfs(tmp_path)
    sysfs.lv("dm-4", 253, 4, "c")
    sysfs.device("sdb", 8, 16)
    sysfs.attach(1234, "sdb")

    with pytest.raises(ObservationRefused, match="not the provider's attached volume"):
        asyncio.run(_observer(tmp_path, sysfs).observe(_request(HETZNER)))


def test_a_container_of_another_pod_is_refused(tmp_path: Path) -> None:
    other_pod = crictl_inspect(pid=PID, pod_uid=ANOTHER_POD)

    with pytest.raises(ObservationRefused, match="not the named Pod's container"):
        asyncio.run(_observer(tmp_path, _hetzner_node(tmp_path), answers=(other_pod,)).observe(_request(HETZNER)))


def test_a_container_that_stopped_after_the_mount_was_read_gives_no_evidence(tmp_path: Path) -> None:
    # `crictl inspect` of the old container ID reports it exited once the runtime has restarted the container.
    answers = (crictl_inspect(pid=PID), crictl_inspect(pid=PID, state="CONTAINER_EXITED"))

    with pytest.raises(ObservationUnavailable, match="not running"):
        asyncio.run(_observer(tmp_path, _hetzner_node(tmp_path), answers=answers).observe(_request(HETZNER)))


def test_a_pid_that_another_process_took_gives_no_evidence(tmp_path: Path) -> None:
    starts = iter([777, 9999])

    with pytest.raises(ObservationUnavailable, match="changed while it was observed"):
        asyncio.run(_observer(tmp_path, _hetzner_node(tmp_path), process_start=lambda pid: next(starts)).observe(_request(HETZNER)))


def test_the_handler_answers_contradiction_unavailability_and_malformed_requests_apart(tmp_path: Path) -> None:
    sysfs = _hetzner_node(tmp_path)
    request = _request(HETZNER).model_dump_json().encode()

    healthy = asyncio.run(_observer(tmp_path, sysfs).handle(request))
    contradicts = asyncio.run(_observer(tmp_path, sysfs, answers=(crictl_inspect(pid=PID, pod_uid=ANOTHER_POD),)).handle(request))
    unavailable = asyncio.run(_observer(tmp_path, sysfs, answers=(crictl_inspect(pid=PID, state="CONTAINER_EXITED"),)).handle(request))
    malformed = asyncio.run(_observer(tmp_path, sysfs).handle(b'{"challenge": "x"}'))

    assert [healthy[0], contradicts[0], unavailable[0], malformed[0]] == [200, 409, 503, 400]
    assert json.loads(malformed[1]) == {"reason": "the request is malformed"}


# --- kernel formats ------------------------------------------------------------------------------------------


def test_the_start_time_of_a_process_whose_name_holds_spaces_and_parentheses_is_still_read() -> None:
    # proc(5) puts the command name inside the `stat` line unescaped, so a name can imitate later fields.
    comm = Path("/proc/self/comm")
    original = comm.read_text()
    before = process_start_ticks(os.getpid())
    try:
        comm.write_text("a) 3 (b")
        assert process_start_ticks(os.getpid()) == before
    finally:
        comm.write_text(original)


def test_a_mount_point_with_a_space_and_optional_fields_parses() -> None:
    table = (
        "36 35 98:0 /mnt1 /mnt/my\\040volume rw,noatime master:1 shared:2 - ext3 /dev/root rw,errors=continue\n"
        "37 35 0:44 / /data ro,relatime - tmpfs tmpfs rw\n"
        "38 35 0:45 / /sys/fs/cgroup rw,nosuid - cgroup2 cgroup2 ro\n"
    )

    entries = parse_mountinfo(table)

    assert [(entry.mount_point, entry.read_only) for entry in entries.values()] == [
        ("/mnt/my volume", False), ("/data", True), ("/sys/fs/cgroup", True),
    ]


# --- a real process in a real mount namespace ------------------------------------------------------------------


def _real_observer(tmp_path: Path, container, device: tuple[int, int]) -> NodeObserver:
    sysfs = Sysfs(tmp_path)
    sysfs.lv("dm-0", device[0], device[1], "c")
    lvs = fake_lvs(tmp_path, volume("c", "pvc-clone", major=device[0], minor=device[1]))
    crictl = fake_crictl(tmp_path, crictl_inspect(pid=container.pid))
    return NodeObserver(node_name="node-a", runtime=CrictlRuntime(crictl), lvs_argv=lvs, sys_root=sysfs.sys, dev_root=sysfs.dev)


def test_the_observer_reads_the_mounts_that_a_container_process_holds(tmp_path_factory: pytest.TempPathFactory) -> None:
    tmp_path = tmp_path_factory.mktemp("node")
    with container_mounts(tmp_path / "container") as container:
        writable, read_only = container.mounts["w"], container.mounts["r"]
        observer = _real_observer(tmp_path, container, (writable.device_major, writable.device_minor))
        binding = TopoLvmBinding(kind="topolvm", physical_uuid=lvm_uuid("c"), origins=())

        seen_writable = asyncio.run(observer.observe(_request(binding, container.rw)))
        seen_read_only = asyncio.run(observer.observe(_request(binding, container.ro)))

    # The same device and root inode are mounted twice: only the mount instance and mode tell the paths apart.
    assert (seen_writable.fingerprint, seen_read_only.fingerprint) == (writable, read_only)
    assert (writable.device_major, writable.device_minor, writable.inode) == (read_only.device_major, read_only.device_minor, read_only.inode)
    assert writable.mount_id != read_only.mount_id and (writable.read_only, read_only.read_only) == (False, True)
    assert seen_writable.process.pid == container.pid


def test_a_path_that_is_not_the_container_mount_is_refused(tmp_path_factory: pytest.TempPathFactory) -> None:
    tmp_path = tmp_path_factory.mktemp("node")
    with container_mounts(tmp_path / "container") as container:
        writable = container.mounts["w"]
        observer = _real_observer(tmp_path, container, (writable.device_major, writable.device_minor))
        binding = TopoLvmBinding(kind="topolvm", physical_uuid=lvm_uuid("c"), origins=())

        # A directory above the mount is no mount root; the path through a symlink reaches the mount under another name.
        with pytest.raises(ObservationRefused, match="not a mount point"):
            asyncio.run(observer.observe(_request(binding, str(container.root))))
        with pytest.raises(ObservationRefused, match="does not hold there"):
            asyncio.run(observer.observe(_request(binding, f"{container.root}/up/w")))
