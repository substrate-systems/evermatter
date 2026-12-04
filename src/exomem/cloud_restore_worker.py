"""The identity facts of a protected restore worker, kept in one place (contain-cloud-controller-compromise D4).

The executor checks a worker credential against these names and mount, so the worker's own Pod template must
render exactly these and not restate them. A name here is a fact the executor and the template share; a value
that varies per restore comes from the journal's fence instead.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from .cloud_restore_executor import Fence, WorkerNames

WORKER_SERVICE_ACCOUNT = "exomem-restore-worker"
WORKER_CONTAINER = "restore"
# The worker writes the restored data through this mount, so the node observer must find it read-write.
WORKER_MOUNT_PATH = "/data"
WORKER_MOUNT_READ_ONLY = False


def worker_pod_name(writer_id: UUID) -> str:
    """One Pod per writer: the journal's writer ID names it, so a replacement writer never reuses a name."""
    return f"exomem-restore-{writer_id}"


def worker_names(fence: Fence, namespace_of: Callable[[str], str]) -> WorkerNames:
    return WorkerNames(namespace_of(fence.cell_id), WORKER_SERVICE_ACCOUNT, worker_pod_name(fence.writer_id))
