"""The node's mount observer (contain-cloud-controller-compromise D4, "Mounted storage evidence").

The observer runs on the node that hosts the restore worker and reports what the node itself shows: which
runtime container and process the Pod UID names, which mount that process holds at the path, and which
physical volume backs it. It refuses when the node contradicts the request and says unavailable when it
cannot tell, so a missing or ambiguous observation never passes. The executor holds the expectation and
checks the reply (`cloud_restore_evidence`); the worker later compares the same fingerprint to its own
descriptors (`cloud_mount`).

Kernel facts come from `/proc/<pid>` of the container's process, `/sys/dev/block` and `lvs`; the container
runtime answers through `crictl inspect`. This module holds no server: a caller mounts `asgi_app` behind
mutually authenticated TLS.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, NamedTuple, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .cloud_mount import MountFingerprint, mountinfo_identity
from .cloud_node_observation import (
    OBSERVATION_PATH,
    REQUEST_MAX_BYTES,
    HetznerBinding,
    Observation,
    ObservationRequest,
    ProcessIdentity,
    Refusal,
    TopoLvmBinding,
    qualified_device_id,
)

_RESULT = TypeVar("_RESULT")
_PROC = Path("/proc")
_COMMAND_OUTPUT_BYTES = 4 * 1024 * 1024
_MAX_LAYERS = 8
_OBSERVE_SECONDS = 1.5
_COMMAND_SECONDS = 1.0
_CONCURRENT_READS = 4
# `lvs` takes the LV's identity and its origin by name within one volume group: the same fields TopoLVM's own lvmd reads.
_LVS_ARGUMENTS = (
    "--reportformat", "json", "--units", "b", "--nosuffix",
    "-o", "lv_uuid,lv_name,vg_name,origin,lv_kernel_major,lv_kernel_minor",
)


class ObservationRefused(Exception):
    """The node contradicts the request. Asking again will not change the answer."""


class ObservationUnavailable(Exception):
    """The node could not tell, or the answer changed while it looked. The caller may ask again."""


# --- container runtime ---------------------------------------------------------------------------------------


class RuntimeContainer(NamedTuple):
    container_id: str
    sandbox_id: str
    pod_uid: str
    pid: int
    running: bool


class ContainerRuntime(Protocol):
    async def inspect(self, container_id: str) -> RuntimeContainer: ...


class _Tolerant(BaseModel):
    """Runtime and LVM output carry many fields that this observer does not read."""

    model_config = ConfigDict(extra="ignore")


class _ContainerStatus(_Tolerant):
    id: str
    state: str
    labels: dict[str, str]


class _ContainerInfo(_Tolerant):
    sandbox_id: Annotated[str, Field(alias="sandboxID")]
    pid: int


class _Inspected(_Tolerant):
    status: _ContainerStatus
    info: _ContainerInfo


async def _command_output(argv: tuple[str, ...], *, timeout: float) -> bytes:
    try:
        process = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        raise ObservationUnavailable("a node command could not start") from None
    assert process.stdout is not None
    output = bytearray()
    try:
        async with asyncio.timeout(timeout):
            while chunk := await process.stdout.read(65536):
                output += chunk
                if len(output) > _COMMAND_OUTPUT_BYTES:
                    raise ObservationUnavailable("a node command's output exceeded its bound")
            if await process.wait() != 0:
                raise ObservationUnavailable("a node command failed")
    except TimeoutError:
        raise ObservationUnavailable("a node command timed out") from None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return bytes(output)


@dataclass(frozen=True, slots=True)
class CrictlRuntime:
    """The pinned runtime's CRI answers through `crictl`. `argv` is its command, for example `("k3s", "crictl")`."""

    argv: tuple[str, ...]
    timeout: float = _COMMAND_SECONDS

    async def inspect(self, container_id: str) -> RuntimeContainer:
        output = await _command_output((*self.argv, "inspect", "--output", "json", container_id), timeout=self.timeout)
        try:
            inspected = _Inspected.model_validate_json(output)
        except ValidationError:
            raise ObservationUnavailable("the runtime returned an unreadable container") from None
        status = inspected.status
        return RuntimeContainer(
            container_id=status.id,
            sandbox_id=inspected.info.sandbox_id,
            # The kubelet labels every container it creates with its Pod's UID.
            pod_uid=status.labels.get("io.kubernetes.pod.uid", ""),
            pid=inspected.info.pid,
            running=status.state == "CONTAINER_RUNNING",
        )


# --- the process's mount -------------------------------------------------------------------------------------


class MountEntry(NamedTuple):
    mount_id: int
    major: int
    minor: int
    mount_point: str
    read_only: bool


def _unescape(field_text: str) -> str:
    """Decode proc(5)'s octal escapes (a space is `\\040`) in a mountinfo path."""
    result = []
    index = 0
    while index < len(field_text):
        if field_text[index] == "\\" and len(field_text) >= index + 4:
            result.append(chr(int(field_text[index + 1:index + 4], 8)))
            index += 4
        else:
            result.append(field_text[index])
            index += 1
    return "".join(result)


def parse_mountinfo(text: str) -> dict[int, MountEntry]:
    """Parse proc(5)'s `mountinfo`: six fixed fields, optional fields, a `-`, then type, source and options."""
    entries: dict[int, MountEntry] = {}
    for line in text.splitlines():
        fields = line.split(" ")
        separator = fields.index("-", 6)
        major, _, minor = fields[2].partition(":")
        entry = MountEntry(
            mount_id=int(fields[0]), major=int(major), minor=int(minor), mount_point=_unescape(fields[4]),
            read_only="ro" in fields[5].split(",") or "ro" in fields[separator + 3].split(","),
        )
        entries[entry.mount_id] = entry
    return entries


def read_process_mount(pid: int, mount_path: str) -> MountFingerprint:
    """The mount that process `pid` holds at `mount_path`, checked against its own mount table.

    The directory opens through `/proc/<pid>/root`, so a symlink in the container's tree could lead
    elsewhere. The path counts only if the opened directory is the root of a mount that the process's own
    mountinfo lists at exactly that path, on the same device and with the same mode.
    """
    # O_PATH reads no directory content, so the observer needs no DAC_READ_SEARCH; statx, fstat and fstatvfs
    # accept it (Linux 3.12 or later). The worker's own `open_verified_mount` keeps O_RDONLY: it writes through it.
    descriptor = os.open(f"{_PROC}/{pid}/root{mount_path}", os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fingerprint = MountFingerprint.from_fd(descriptor)
        listed_id, is_root = mountinfo_identity(descriptor)
    finally:
        os.close(descriptor)
    try:
        entries = parse_mountinfo((_PROC / str(pid) / "mountinfo").read_text(encoding="utf-8", errors="surrogateescape"))
    except ValueError:
        raise ObservationUnavailable("the process's mount table is unreadable") from None
    if not is_root:
        raise ObservationRefused("the path is not a mount point in the container")
    if (entry := entries.get(listed_id)) is None:
        raise ObservationUnavailable("the mount changed while it was read")
    if entry.mount_point != mount_path:
        raise ObservationRefused("the path reaches a mount that the container does not hold there")
    if (entry.major, entry.minor) != (fingerprint.device_major, fingerprint.device_minor):
        raise ObservationRefused("the mount table and the directory name different devices")
    if entry.read_only != fingerprint.read_only:
        raise ObservationRefused("the mount table and the directory disagree on the mount mode")
    return fingerprint


def process_start_ticks(pid: int) -> int:
    """The process's start time in clock ticks since boot (proc(5) `stat` field 22); a recycled PID changes it."""
    stat = (_PROC / str(pid) / "stat").read_text(encoding="ascii", errors="replace")
    # The command name is field 2, in parentheses, and can hold spaces and parentheses: count from its last `)`.
    return int(stat.rpartition(")")[2].split()[19])


# --- the backing device --------------------------------------------------------------------------------------


class BackingDevice(NamedTuple):
    """The device under the mounted one once encryption layers are removed."""

    major: int
    minor: int
    lv_uuid: str | None


def _device_numbers(text: str) -> tuple[int, int]:
    major, _, minor = text.strip().partition(":")
    return int(major), int(minor)


def _lvm_lv_uuid(dm_uuid: str) -> str:
    """The visible LV's UUID in `lvs` form. A device-mapper UUID is `LVM-`, the VG UUID, then the LV UUID."""
    if len(dm_uuid) != 4 + 64:
        raise ObservationRefused("the mapped device is an internal layer of a logical volume")
    lv = dm_uuid[4 + 32:]
    return "-".join(lv[start:end] for start, end in ((0, 6), (6, 10), (10, 14), (14, 18), (18, 22), (22, 26), (26, 32)))


def resolve_backing_device(sys_root: Path, major: int, minor: int) -> BackingDevice:
    """Follow the mounted block device down through dm-crypt to a logical volume or a plain device."""
    for _ in range(_MAX_LAYERS):
        directory = sys_root / "dev" / "block" / f"{major}:{minor}"
        if not directory.is_dir():
            raise ObservationRefused("the mounted device is not a block device on this node")
        try:
            dm_uuid = (directory / "dm" / "uuid").read_text(encoding="ascii").strip()
        except FileNotFoundError:
            return BackingDevice(major, minor, None)
        if dm_uuid.startswith("LVM-"):
            return BackingDevice(major, minor, _lvm_lv_uuid(dm_uuid))
        # cryptsetup names a mapping `CRYPT-<type>-<uuid>-<name>`, the only layer that adds no identity of its own.
        slaves = sorted((directory / "slaves").iterdir()) if dm_uuid.startswith("CRYPT-") else []
        if len(slaves) != 1:
            raise ObservationRefused("the mounted device sits on a mapping that the observer cannot follow")
        major, minor = _device_numbers((slaves[0] / "dev").read_text(encoding="ascii"))
    raise ObservationRefused("the mounted device sits under too many mapping layers")


class _LogicalVolume(_Tolerant):
    lv_uuid: str
    lv_name: str
    vg_name: str
    origin: str
    lv_kernel_major: str
    lv_kernel_minor: str


class _LvmReport(_Tolerant):
    lv: list[_LogicalVolume]


class _LvsOutput(_Tolerant):
    report: list[_LvmReport]


async def _origin_chain(lvs_argv: tuple[str, ...], device: BackingDevice, *, timeout: float) -> list[str]:
    """The LV's origin UUIDs, nearest first, from LVM's own metadata; the LV must match the kernel's device."""
    output = await _command_output((*lvs_argv, *_LVS_ARGUMENTS), timeout=timeout)
    try:
        reports = _LvsOutput.model_validate_json(output).report
        if len(reports) != 1:
            raise ValueError
        volumes = {(row.vg_name, row.lv_name): row for row in reports[0].lv}
        by_uuid = {row.lv_uuid: row for row in reports[0].lv}
        row = by_uuid[device.lv_uuid or ""]
        if (int(row.lv_kernel_major), int(row.lv_kernel_minor)) != (device.major, device.minor):
            raise ObservationRefused("LVM and the kernel name different devices for the logical volume")
        chain: list[str] = []
        while row.origin:
            row = volumes[(row.vg_name, row.origin)]
            chain.append(row.lv_uuid)
            if len(chain) > _MAX_LAYERS:
                raise ObservationRefused("the logical volume's origin chain is too long")
    except (ValueError, KeyError):
        raise ObservationUnavailable("LVM did not describe the mounted logical volume") from None
    return chain


async def _verify_topolvm(
    binding: TopoLvmBinding, device: BackingDevice, *, lvs_argv: tuple[str, ...], timeout: float,
) -> str:
    """The mounted logical volume's identity, once it is the bound volume with exactly the bound lineage."""
    if device.lv_uuid is None:
        raise ObservationRefused("the mounted device is not a logical volume")
    if device.lv_uuid != binding.physical_uuid:
        raise ObservationRefused("the mounted logical volume is not the bound volume")
    if await _origin_chain(lvs_argv, device, timeout=timeout) != list(binding.origins):
        raise ObservationRefused("the mounted logical volume does not descend from the bound snapshot lineage")
    return qualified_device_id(binding.kind, device.lv_uuid)


def _verify_hetzner(binding: HetznerBinding, device: BackingDevice, *, dev_root: Path, sys_root: Path) -> str:
    """The attached volume's identity, once the provider's device for that volume is the mounted device.

    Volume statistics say how full the volume is, not which one it is: match the attached device itself."""
    if device.lv_uuid is not None:
        raise ObservationRefused("the mounted device is not the provider's attached volume")
    attached = Path(os.path.realpath(dev_root / Path(binding.device_path).relative_to("/dev")))
    if attached.parent != Path(os.path.realpath(dev_root)):
        raise ObservationRefused("the provider's device path leaves the device directory")
    try:
        numbers = _device_numbers((sys_root / "class" / "block" / attached.name / "dev").read_text(encoding="ascii"))
    except FileNotFoundError:
        raise ObservationRefused("the provider's device path is not a block device on this node") from None
    if numbers != (device.major, device.minor):
        raise ObservationRefused("the mounted device is not the provider's attached volume")
    # The binding's device path is the provider's name for exactly this volume ID, and it is the mounted device.
    return binding.physical_device_id


# --- the observer --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NodeObserver:
    node_name: str
    runtime: ContainerRuntime
    lvs_argv: tuple[str, ...] = ("lvs",)
    sys_root: Path = Path("/sys")
    dev_root: Path = Path("/dev")
    # Injected so a test can recycle a PID or supply a mount without a container; production reads /proc.
    process_start: Callable[[int], int] = process_start_ticks
    read_mount: Callable[[int, str], MountFingerprint] = read_process_mount
    timeout: float = _OBSERVE_SECONDS
    _slots: threading.BoundedSemaphore = field(
        init=False, default_factory=lambda: threading.BoundedSemaphore(_CONCURRENT_READS),
    )

    async def observe(self, request: ObservationRequest) -> Observation:
        try:
            async with asyncio.timeout(self.timeout):
                return await self._observe(request)
        except TimeoutError:
            raise ObservationUnavailable("the node did not answer in time") from None
        except OSError as error:
            raise ObservationUnavailable(f"the node could not be read ({error.strerror or 'I/O error'})") from None

    async def _blocking(self, function: Callable[..., _RESULT], *args: Any) -> _RESULT:
        # A read that hangs in a container's filesystem pins its thread; refuse more reads than slots instead of queuing.
        if not self._slots.acquire(blocking=False):
            raise ObservationUnavailable("the observer is busy")

        def run() -> _RESULT:
            try:
                return function(*args)
            finally:
                self._slots.release()

        return await asyncio.to_thread(run)

    async def _container(self, request: ObservationRequest) -> RuntimeContainer:
        container = await self.runtime.inspect(request.container_id)
        if container.container_id != request.container_id or container.pod_uid != request.pod_uid:
            raise ObservationRefused("the runtime's container is not the named Pod's container")
        if not container.running or container.pid <= 0:
            raise ObservationUnavailable("the container is not running")
        return container

    async def _observe(self, request: ObservationRequest) -> Observation:
        boot_id = (_PROC / "sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        container = await self._container(request)
        started = self.process_start(container.pid)
        fingerprint = await self._blocking(self.read_mount, container.pid, request.mount_path)
        device = await self._blocking(
            resolve_backing_device, self.sys_root, fingerprint.device_major, fingerprint.device_minor,
        )
        binding = request.binding
        if isinstance(binding, TopoLvmBinding):
            physical_device_id = await _verify_topolvm(binding, device, lvs_argv=self.lvs_argv, timeout=_COMMAND_SECONDS)
        else:
            physical_device_id = _verify_hetzner(binding, device, dev_root=self.dev_root, sys_root=self.sys_root)

        # Everything above could have read a container that has since gone and a PID that a new process took.
        if await self._container(request) != container or self.process_start(container.pid) != started:
            raise ObservationUnavailable("the container or its process changed while it was observed")
        return Observation(
            challenge=request.challenge, node_name=self.node_name, boot_id=boot_id, pod_uid=request.pod_uid,
            sandbox_id=container.sandbox_id, container_id=container.container_id,
            process=ProcessIdentity(pid=container.pid, start_ticks=started), mount_path=request.mount_path,
            fingerprint=fingerprint, binding=binding, physical_device_id=physical_device_id,
        )

    async def handle(self, body: bytes) -> tuple[int, bytes]:
        """One request: 200 with the observation, 400 malformed, 409 contradicted, 503 unavailable."""
        try:
            request = ObservationRequest.model_validate_json(body)
        except ValidationError:
            return 400, Refusal(reason="the request is malformed").model_dump_json().encode()
        try:
            return 200, (await self.observe(request)).model_dump_json().encode()
        except ObservationRefused as refusal:
            return 409, Refusal(reason=str(refusal)).model_dump_json().encode()
        except ObservationUnavailable as unavailable:
            return 503, Refusal(reason=str(unavailable)).model_dump_json().encode()


def asgi_app(observer: NodeObserver) -> Callable[[dict, Callable, Callable], Awaitable[None]]:
    """The observer's one route, for a server that requires the executor's client certificate."""

    async def respond(send: Callable, status: int, body: bytes) -> None:
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    async def app(scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] == "lifespan":
            while (message := await receive())["type"] != "lifespan.shutdown":
                await send({"type": "lifespan.startup.complete"})
            await send({"type": "lifespan.shutdown.complete"})
            return
        if scope["type"] != "http" or scope["path"] != OBSERVATION_PATH or scope["method"] != "POST":
            await respond(send, 404, json.dumps({"reason": "no such route"}).encode())
            return
        body = bytearray()
        while True:
            message = await receive()
            body += message.get("body", b"")
            if len(body) > REQUEST_MAX_BYTES:
                await respond(send, 413, Refusal(reason="the request is too large").model_dump_json().encode())
                return
            if not message.get("more_body"):
                break
        await respond(send, *(await observer.handle(bytes(body))))

    return app
