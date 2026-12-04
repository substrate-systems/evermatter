"""The request and reply of a node's mount observer (contain-cloud-controller-compromise D4, "Mounted storage evidence").

The observer on a node and the executor that asks it share these shapes, so each side validates exactly what
the other produces. The executor names the Pod UID, container and mount it expects and the provider binding
it expects the mount to have. The observer replies with what the node shows, bound to the executor's fresh
challenge. Neither side reads the other's words: every field has a fixed shape.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from .cloud_mount import MountFingerprint
from .cloud_restore_permission import CanonicalId

OBSERVATION_PATH = "/internal/v1/mount-observation"
REQUEST_MAX_BYTES = 8 * 1024
REPLY_MAX_BYTES = 8 * 1024
_BY_ID_DIRECTORY = PurePosixPath("/dev/disk/by-id")


def _absolute_path(value: str) -> str:
    # `PurePosixPath` folds `//` and `.`, so equality with the input proves a normal form, which `..` cannot have.
    path = PurePosixPath(value)
    if not path.is_absolute() or str(path) != value or ".." in path.parts or "\0" in value or len(value) > 1024:
        raise ValueError("the path must be absolute and normalised")
    return value


def _by_id_device(value: str) -> str:
    # Only the udev persistent name follows a volume across reboots; /dev/sdX does not.
    if PurePosixPath(_absolute_path(value)).parent != _BY_ID_DIRECTORY:
        raise ValueError("the provider device path must be a /dev/disk/by-id name")
    return value


class _Shape(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


# `lvs -o lv_uuid` prints 32 characters in groups of 6-4-4-4-4-4-6, the identity TopoLVM reports as `physicalUUID`.
_LvmUuid = Annotated[str, Field(pattern=r"^[0-9A-Za-z]{6}(-[0-9A-Za-z]{4}){5}-[0-9A-Za-z]{6}$")]
# The patterns below check the shape of a field (a container ID, a Kubernetes node name, a challenge), never its meaning.
_RuntimeId = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_NodeName = Annotated[str, Field(pattern=r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")]
MountPath = Annotated[str, AfterValidator(_absolute_path)]


class TopoLvmBinding(_Shape):
    """The mounted LV must be this physical LV, derived from exactly these origins (nearest first)."""

    kind: Literal["topolvm"]
    physical_uuid: _LvmUuid
    origins: Annotated[tuple[_LvmUuid, ...], Field(max_length=8)]

    @property
    def physical_device_id(self) -> str:
        return self.physical_uuid


class HetznerBinding(_Shape):
    """The mounted device must be the one the provider attached for this volume at this device path."""

    kind: Literal["hetzner"]
    volume_id: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
    device_path: Annotated[str, AfterValidator(_by_id_device)]

    @property
    def physical_device_id(self) -> str:
        return self.volume_id


StorageBinding = Annotated[TopoLvmBinding | HetznerBinding, Field(discriminator="kind")]


class ObservationRequest(_Shape):
    challenge: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    pod_uid: CanonicalId
    container_id: _RuntimeId
    mount_path: MountPath
    binding: StorageBinding


class ProcessIdentity(_Shape):
    """The container's process as the runtime named it, with the start time that tells a recycled PID apart."""

    pid: Annotated[int, Field(gt=0)]
    start_ticks: Annotated[int, Field(ge=0)]


class Observation(_Shape):
    challenge: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    node_name: _NodeName
    boot_id: CanonicalId
    pod_uid: CanonicalId
    sandbox_id: _RuntimeId
    container_id: _RuntimeId
    process: ProcessIdentity
    mount_path: MountPath
    fingerprint: MountFingerprint
    binding: StorageBinding


class Refusal(_Shape):
    """HTTP 409 when the node contradicts the request, 503 when the node could not observe."""

    reason: Annotated[str, Field(max_length=256)]
