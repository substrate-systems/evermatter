"""The wire values that a protected export's cell Jobs, the protected executor and cellctl's renderer share.

The executor image cannot import `cloud_export`, and cellctl imports no Evermatter runtime, so the values that
both sides must spell identically live here, and a cellctl test pins the renderer's literals to them. The module
imports nothing: it is closed protocol of our own templates and routes, not vocabulary that a customer defines.
"""

from __future__ import annotations

import uuid

# Each verification block is one ranged read through the executor, and the pack helper frames at most this many
# ciphertext bytes. The Job holds two blocks, far inside its memory limit.
VERIFY_BLOCK_BYTES = 8 * 1024 * 1024

# The one worker audience: the executor's origin plus this path. Each step below is a POST under it.
EXPORT_PATH = "/internal/v1/export"
ADMIT, CAPTURE, PART, SEAL, RANGE, VERIFIED = "admit", "capture", "part", "seal", "range", "verified"
# The three phases of one export, named as cellctl's `--phase` and the Job's name end.
PAUSE_PHASE, UPLOAD_PHASE, PACK_PHASE = "pause", "upload", "pack"
# The step that each phase's Pod may call. A Pod binds to its phase at its first call (P-d).
PHASE_STEPS = {
    PAUSE_PHASE: frozenset({ADMIT, CAPTURE}),
    UPLOAD_PHASE: frozenset({PART}),
    PACK_PHASE: frozenset({SEAL, RANGE, VERIFIED}),
}

# SigV4 caps a presigned URL at seven days. Substrate's attempt table bounds a published link by the same seven
# days, and the chart's export TTL guard reads this value.
PRESIGN_MAX_SECONDS = 7 * 24 * 3600

# The headers that a SigV4 signature adds, including the optional STS token. The signer in `cloud_export_storage`
# and the range check in `cloud_export_readback` keep one set; the relay sends `Range` and `Host` itself.
SIGNATURE_HEADERS = frozenset({"authorization", "x-amz-date", "x-amz-content-sha256", "x-amz-security-token"})

# How long the executor works on one call before it answers. The cell client waits a little longer, so the
# executor's answer, and not a client timeout, ends the call. A seal covers the provider's completion; a range, one
# provider read.
JSON_STEP_SECONDS, SEAL_SECONDS, RANGE_SECONDS = 3, 30, 20


def step_seconds(step: str) -> int:
    return {SEAL: SEAL_SECONDS, RANGE: RANGE_SECONDS}.get(step, JSON_STEP_SECONDS)


# The platform's own account for the three export Jobs, which admission pins by name.
WORKER_SERVICE_ACCOUNT = "exomem-export-worker"
# The one projected volume (a 600 s token for the worker audience, and the executor's CA) and where Jobs mount it.
CREDENTIAL_VOLUME = "export-authority"
CREDENTIAL_DIR = "/run/exomem/export-authority"
TOKEN_FILE, CA_FILE = "token", "ca.pem"
# The Job environment variable that names the executor origin; the audience is built from it.
EXECUTOR_URL_ENV = "EVERMATTER_CLOUD_EXPORT_EXECUTOR_URL"

# The container that cellctl names after each Job kind, and the claim mounts that the executor reads evidence for.
CONTAINERS = {PAUSE_PHASE: "export-pause", UPLOAD_PHASE: "export", PACK_PHASE: "export-pack"}
DATA_MOUNT, STAGING_MOUNT = "/data", "/staging"

# The most parts that a protected export uploads, which cellctl's part sizing also bounds (`export_layout.MAX_PARTS`).
MAX_PARTS = 1000


def pod_name_prefix(export_id: str, phase: str) -> str:
    """The prefix of every Pod that cellctl's Job for this export's phase creates (`export_layout.job_name`)."""
    return f"export-{uuid.UUID(export_id).hex}-{phase}-"
