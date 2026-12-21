"""Durable media jobs, cache identities and authoritative offload protections.

The ledger is deliberately stdlib-only so the long-lived server and resource-status
paths can inspect media work without importing torch, MLX, CTranslate2, or Evermatter's
model modules. Jobs and cache rows are rebuildable. Pending offload protections
are authoritative until a durable sidecar reference replaces them; keep this database.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import math
import os
import re
import sqlite3
import statistics
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NamedTuple

from . import cloud_cell, held_fs, media_brakes, media_engines, reserved_paths, speech_tracks
from .asr_facts import AsrFacts
from .asr_runtime import COMPUTE_RUNTIME_MARKERS, is_compute_runtime_failure
from .capture_metadata import CaptureFacts
from .ocr_facts import MAX_EXTRACTION_ENGINE_BYTES, OcrFacts, OcrWords
from .vault import parse_frontmatter

PENDING = "pending"
RUNNING = "running"
BLOCKED = "blocked"
FAILED = "failed"
COMPLETED = "completed"
#: The states from which a retained offload demand may return to the queue (`MediaJobStore.rearm_offload`).
REARMABLE_OFFLOAD_STATES = (FAILED, BLOCKED)
# This queue token names offload-only work, not a vocabulary classification.
OFFLOAD_MEDIA_TYPE = "binary"
# The ledger uses one private row kind for a filing's preview demands.
PREVIEW_MEDIA_TYPE = "preview"
MAX_PREVIEW_ATTEMPTS = 3
STATES = (PENDING, RUNNING, BLOCKED, FAILED)
STATUS_JOB_LIMIT = 100
# Bump when _key's composition changes so existing stores re-key on next open.
_JOB_KEY_VERSION = "2"
DISCOVERY_CURSOR_KEY = "discovery_cursor"
OFFLOAD_SCAN_CURSOR_KEY = "offload_scan_cursor"
#: `meta` keys for the facts an operator needs while jobs look merely pending: speech work waits for a
#: busy GPU, the media child runs without the GPU after a failed preflight, the serving worker hides
#: CUDA from its torch models, and media children keep dying by a signal.
GPU_WAIT_KEY = "gpu_wait"
GPU_PREFLIGHT_KEY = "gpu_preflight"
SERVING_CUDA_HIDDEN_KEY = "serving_worker_cuda_hidden"
CHILD_CRASHES_KEY = "child_crashes"
MAX_SHARING_ATTEMPTS = 3
_SHARING_WINERRORS = frozenset({5, 32})
_BATCH_WORKSPACE_RE = re.compile(r"^\.exomem-batch-[0-9a-f]{32}$")
_BATCH_STAGE_RE = re.compile(r"^stage-[0-9]+\.tmp$")
_QUOTED_PATH = r"(?:'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
_STORED_SHARING_ERROR_RE = re.compile(
    rf"^PermissionError: \[WinError (?P<winerror>5|32)\] .*?: "
    rf"(?P<source>{_QUOTED_PATH}) -> (?P<destination>{_QUOTED_PATH})$"
)
_TRANSIENT_OPERATION_CODES = frozenset(
    {
        "MUTATION_BUSY",
        "MUTATION_LOCK_UNAVAILABLE",
        "WRITER_COORDINATOR_UNAVAILABLE",
        # Deliberately transient too. A misconfigured coordinator URL is not
        # fixed by asking again, but it IS fixed by an operator without
        # restarting anything -- so the caller waits rather than crashing. What
        # changes is only how often it asks; see the recheck cadence below.
        "WRITER_COORDINATOR_CONTRACT_ABSENT",
        "WRITER_FENCED",
        "WRITER_LEASE_REQUIRED",
    }
)
_BATCH_WRITE_ERROR_PREFIX = "BatchWriteError: "
_MAX_BATCH_WRITE_ERROR_BYTES = 4096
_MAX_BATCH_TARGET_LENGTH = 1024
_RECONCILIATION_MESSAGE = "BatchWriteError: reconciliation required"
_VALID_ROLLBACK_MESSAGE = "BATCH_ROLLBACK_INCOMPLETE: reconciliation required"
_VALID_BATCH_ROLLBACK_PUBLIC_MESSAGE = "The batch could not be fully rolled back."
_VALID_BATCH_ROLLBACK_PUBLIC_REMEDIATION = (
    "Reconcile retained workspace state, then retry with fresh guards if the intended "
    "write is still needed."
)
_RECONCILIATION_ACTION = (
    "reconcile this media item's sidecar provenance with the current binary, then use targeted media retry"
)
_COMPUTE_RUNTIME_ACTION = (
    "repair the CUDA/cuBLAS/cuDNN runtime or explicitly select bounded CPU, then retry"
)
_RESULT_SCHEMA_VERSION = 1
#: The most extracted text one result carries; the worker keeps the start of a longer text with
#: a truncation line. The parent splits a result into pages (`extraction_parts`). No upload limit
#: bounds this: a compressed document or an adopted original can expand to more text than its
#: size. It is below what one result row can hold without strain.
MAX_EXTRACTED_TEXT_BYTES = 128 * 1024 * 1024
#: JSON escaping can double the text, and the rest of the payload (speakers, ASR facts) is small.
_MAX_RESULT_PAYLOAD_BYTES = 2 * MAX_EXTRACTED_TEXT_BYTES + 256 * 1024
_MAX_RESULT_TEXT_BYTES = MAX_EXTRACTED_TEXT_BYTES
_MAX_RESULT_ERROR_BYTES = 4096
_RESULT_KINDS = frozenset({"extraction", "failure", "pending", "offload", "scene_frames", "links"})
#: The result kinds that ask the serving process to commit what only it can: the media child does
#: not serve the vault's store, so an offload's publication and a video's scene frames wait for the
#: parent in a result of their own kind. The parent completes them one at a time, apart from the
#: batch that publishes sidecar text (`MediaWorker._start_handoff`). Like `_RESULT_KINDS`, a closed set
#: of this ledger's own protocol values, not vocabulary.
HANDOFF_KINDS = frozenset({"offload", "scene_frames", "links"})
#: The result kinds that a claim records after its OCR stage ran or was skipped.
_OCR_RAN_KINDS = frozenset({"extraction", "scene_frames"})
_MAX_SCENE_FRAME_BYTES = 16 * 1024 * 1024
_MAX_CLIP_VECTOR_LENGTH = 4096
# The most detected times one re-detection result carries: far above any scene budget, so only a corrupt result meets it.
_MAX_SCENE_FRAME_TIMES = 100_000
# Typed blocked reasons (the `blocked_reason` column), a closed set this module
# implements. A row's reason counts only while the row is blocked, and every write
# that blocks a row sets it.
#: The engine's software could not load (`extract.ExtractionUnavailable`);
#: `blocked_context` names the top-level module whose import failed, or is empty.
ENGINE_UNAVAILABLE = "engine_unavailable"
#: The media waits for an engine the deployment switched off; `blocked_context`
#: names the engine.
ENGINE_DISABLED = "engine_disabled"
#: The memory verdicts of `cloud-multimodal-processing` D2; `blocked_context` holds
#: the `media_brakes.context` they depended on.
MEMORY_BLOCKED = "memory_blocked"
OVER_BUDGET = "over_budget"
#: The original exceeds the whole hydration capacity of the store policy; only a larger
#: capacity and a retry clear it (`media_store.HYDRATION_TOO_LARGE_CODE`).
HYDRATION_TOO_LARGE = "hydration_too_large"
#: The job crashed the media process the stop limit of times under one release
#: (`MediaJobStore.record_crash_stop`). `blocked_context` names how the process died and the
#: release it ran (`crash_verdict`). A retry, or the first start of another release, returns
#: the job (`MediaJobStore.recover_crash_blocks`); a reprocess row returns on a new request.
CHILD_CRASHED = "child_crashed"
_CHILD_CRASHED_RETURN = "a new Evermatter release retries the file by itself; to try it sooner, "
CHILD_CRASHED_ACTION = _CHILD_CRASHED_RETURN + "retry it"
CHILD_CRASHED_REPROCESS_ACTION = _CHILD_CRASHED_RETURN + "reprocess the file again"
#: Reasons a tenant sees only as waiting: nothing for a person to repair or retry.
_WAITING_REASONS = frozenset({MEMORY_BLOCKED, ENGINE_DISABLED})
#: Reasons whose rows return by themselves, as a SQL list of these constants.
_SELF_RETURNING_SQL = ",".join(f"'{reason}'" for reason in sorted({*_WAITING_REASONS, OVER_BUDGET}))
OVER_BUDGET_ERROR = "ExceedsProcessingBudget: the file exceeds this deployment's processing budget"
OVER_BUDGET_ACTION = "none: the file exceeds this deployment's processing budget"
#: The error codes a service start without a media runtime blocks queued work with
#: (`server_runtime._start_media_worker`). They judge that start, not the file, so the
#: next start with a runtime requeues the work (`MediaJobStore.requeue_runtime_block`).
EXTRACTION_DISABLED_CODE = "MediaExtractionDisabled"
RUNTIME_UNAVAILABLE_CODE = "MediaRuntimeUnavailable"
#: What the status and the blocked sidecars tell a person to do. The text ends at the restart: the
#: next start requeues the work, so a retry or a second reprocess request afterwards does nothing.
EXTRACTION_DISABLED_ACTION = (
    "enable media extraction by clearing EVERMATTER_DISABLE_MEDIA_EXTRACTION, restart the service"
)
RUNTIME_UNAVAILABLE_ACTION = "fix the media runtime configuration, restart the service"
#: The one owner of which errors are such a block: a closed set the service itself writes. The
#: writer builds its block with `runtime_block`; the SQL that selects the rows and the status that
#: describes them both read it.
RUNTIME_BLOCK_ACTIONS = {
    EXTRACTION_DISABLED_CODE: EXTRACTION_DISABLED_ACTION,
    RUNTIME_UNAVAILABLE_CODE: RUNTIME_UNAVAILABLE_ACTION,
}
#: The rows such a start blocked, matched by the part of `last_error` before its first colon.
_RUNTIME_BLOCKED_SQL = (
    "state = 'blocked' AND substr(last_error, 1, instr(last_error, ':') - 1) IN "
    f"({','.join('?' * len(RUNTIME_BLOCK_ACTIONS))}) "
    "AND NOT EXISTS (SELECT 1 FROM media_job_results WHERE media_job_results.job_id = jobs.id)"
)
#: One row from `runtime_blocked_jobs`, while nothing claimed or changed it since.
_SAME_RUNTIME_BLOCK_SQL = f"id = ? AND claim_revision = ? AND {_RUNTIME_BLOCKED_SQL}"

WAIT_ACTION = "wait for media processing"
#: Both ways out of a multilingual request that the configured speech engine cannot run.
MULTILINGUAL_UNSUPPORTED_ACTION = (
    "give one language code or use the faster-whisper engine, then reprocess the file again"
)
#: A reprocess that asked for speaker labels and got none keeps the labelled transcript it would have replaced.
LABELS_KEPT_ACTION = (
    "the labelled transcript was kept; repair speaker labelling and reprocess the file again, "
    "or reprocess it with diarize false to replace it without labels"
)
#: A stop that moved the engine forward leaves the job pending and spends none of its stops.
_UNCOUNTED_STOP = "state = 'pending', blocked_reason = NULL, last_error = NULL, blocked_context = NULL"


def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def crash_verdict(
    *, signal_name: str | None, exit_status: int | None, release: str
) -> tuple[str, str]:
    """The `last_error` and `blocked_context` of a CHILD_CRASHED verdict.

    The context names the signal that ended the media process, as `cuda_containment.signal_name`
    names it ("SIGSEGV", or "signal 40" for a signal with no name), or its exit status when no
    signal did, and the release it ran. The error names no count: a file that a release returned
    blocks after one more death.
    """
    how = {"signal": signal_name} if signal_name is not None else {"exit_status": exit_status}
    last = signal_name if signal_name is not None else f"exit status {exit_status}"
    error = (
        "MediaProcessCrashed: the media process kept dying while it ran this file, "
        f"the last time with {last} (release {release})"
    )
    return error, _canonical_json({**how, "release": release})


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _validated_binary_identity(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict) or set(value) != {"stat", "sha256"}:
        return None
    stat_value = value.get("stat")
    digest = value.get("sha256")
    if (
        not isinstance(stat_value, list)
        or len(stat_value) != 5
        or any(not isinstance(item, int) or isinstance(item, bool) or item < 0 for item in stat_value)
        or (digest is not None and not _is_sha256(digest))
    ):
        return None
    return {"stat": stat_value, "sha256": digest}


def _bounded_text(value: object, limit: int) -> str | None:
    if not isinstance(value, str) or len(value.encode("utf-8")) > limit:
        return None
    return value


def _validated_ms(value: object) -> bool:
    """A frame time in whole milliseconds, or a scene's place; `scene_frames.frame_timestamp_ms` bounds the time."""
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


def _validated_scene_frames(payload: dict[str, object]) -> dict[str, object] | None:
    """A video's scene work: each encoded JPEG (base64) with its time and place, the exact-v4 CLIP
    samples, a re-detection's detected times or a deeper pass's report facts, the request count the
    job read and the video's hash.

    The frames may be empty: a re-detection or a changed video still removes frames. The samples are
    empty outside exact-v4, which alone binds them to the whole set (keep-every-slide-change D5).
    """
    frames, samples = payload.get("frames"), payload.get("clip_samples")
    detected, request, digest = payload.get("detected_ms"), payload.get("request", 0), payload.get("video_sha256")
    if (
        not isinstance(frames, list)
        or not isinstance(samples, list)
        # the sampler bounds the count (`EVERMATTER_MAX_VIDEO_KEYFRAMES`, the scene budget); the byte bounds below hold the rest
        or (samples and len(samples) != len(frames))
        or (detected is not None and (not isinstance(detected, list) or len(detected) > _MAX_SCENE_FRAME_TIMES))
        or not _validated_ms(request)
        or (digest is not None and not _is_sha256(digest))
    ):
        return None
    deeper = _validated_deeper(payload.get("deeper"))
    if deeper is False:
        return None
    clean_frames: list[dict[str, object]] = []
    for position, frame in enumerate(frames):
        if not isinstance(frame, dict):
            return None
        timestamp, jpeg = frame.get("rep_ts"), frame.get("jpeg")
        place = frame.get("place", position)  # a result recorded before places numbered its frames in order
        if jpeg is not None:  # a frame that failed to encode is None; its scene keeps its CLIP vector
            jpeg = _bounded_text(jpeg, _MAX_SCENE_FRAME_BYTES)
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, (int, float))
            or not math.isfinite(timestamp)
            or timestamp < 0
            or jpeg == ""
            or (jpeg is None and frame.get("jpeg") is not None)
            or not _validated_ms(place)
        ):
            return None
        clean_frames.append({"rep_ts": float(timestamp), "jpeg": jpeg, "place": place})
    clean_samples: list[dict[str, object]] = []
    for sample in samples:
        if not isinstance(sample, dict):
            return None
        milliseconds, vector = sample.get("ms"), sample.get("vector")
        if (
            not _validated_ms(milliseconds)
            or not isinstance(vector, list)
            or not 0 < len(vector) <= _MAX_CLIP_VECTOR_LENGTH
            or any(isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) for item in vector)
        ):
            return None
        clean_samples.append({"ms": milliseconds, "vector": [float(item) for item in vector]})
    clean: dict[str, object] = {"frames": clean_frames, "clip_samples": clean_samples, "request": request}
    if digest is not None:
        clean["video_sha256"] = digest
    if detected is not None:
        if not all(_validated_ms(milliseconds) for milliseconds in detected):
            return None
        clean["detected_ms"] = list(detected)
    if deeper is not None:
        clean["deeper"] = deeper
    return clean


def _validated_deeper(value: object) -> dict[str, object] | None | bool:
    """A deeper pass's report facts (D15): None when absent, False when malformed."""
    if value is None:
        return None
    if not isinstance(value, dict):
        return False
    left_out = value.get("left_out")

    def seconds(item: object) -> bool:
        return item is None or (
            not isinstance(item, bool) and isinstance(item, (int, float)) and math.isfinite(item) and item >= 0
        )

    if not _validated_ms(left_out) or not seconds(value.get("started_at")) or not seconds(value.get("video_seconds")):
        return False
    return {"left_out": left_out, "started_at": value.get("started_at"), "video_seconds": value.get("video_seconds")}


_CAPTURE_DETAILS = "capture_details"


def _json_digest(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def extraction_capture_fields(capture: CaptureFacts) -> dict[str, object]:
    """Keep the original capture payload readable by the previous publisher."""
    legacy = capture.as_legacy_payload()
    full = capture.as_payload()
    fields: dict[str, object] = {"capture": legacy}
    if full != legacy:
        fields[_CAPTURE_DETAILS] = {"fields": full, "sha256": _json_digest(full)}
    return fields


def extraction_capture(payload: dict[str, object]) -> CaptureFacts | None:
    """Read capture facts from a validated extraction result."""
    details = payload.get(_CAPTURE_DETAILS)
    capture = details["fields"] if isinstance(details, dict) else payload.get("capture")
    return CaptureFacts.from_payload(capture) if capture is not None else None


#: The words of an image's OCR pass with their boxes (`OcrFacts.words`), beside the closed `ocr` mapping.
_OCR_WORDS = "ocr_words"
#: Keys an older publisher drops before it checks the digest; each extension carries its own digest.
_EXTENSIONS = (_CAPTURE_DETAILS, _OCR_WORDS)


def extraction_ocr_fields(ocr: OcrFacts) -> dict[str, object]:
    """The OCR facts as an extraction result carries them: the mapping every publisher reads, and the words beside it."""
    fields: dict[str, object] = {"ocr": ocr.as_payload()}
    if ocr.words is not None:
        words = ocr.words.as_payload()
        fields[_OCR_WORDS] = {"fields": words, "sha256": _json_digest(words)}
    return fields


def extraction_ocr(payload: dict[str, object]) -> OcrFacts | None:
    """Read the OCR facts, with their words, from a validated extraction result."""
    ocr = payload.get("ocr")
    if ocr is None:
        return None
    details = payload.get(_OCR_WORDS)
    words = OcrWords.from_payload(details["fields"]) if isinstance(details, dict) else None
    return replace(OcrFacts.from_payload(ocr), words=words)


def _result_payload_digest(payload: dict[str, object], *, encoded: str | None = None) -> str:
    if any(key in payload for key in _EXTENSIONS):
        # Older publishers discard unknown keys before checking the digest. Each extension has its own digest.
        return _json_digest({key: value for key, value in payload.items() if key not in _EXTENSIONS})
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest() if encoded is not None else _json_digest(payload)


def _validated_result_payload(kind: str, payload: object) -> dict[str, object] | None:
    if not isinstance(payload, dict):
        return None
    if kind == "extraction":
        text = _bounded_text(payload.get("text"), _MAX_RESULT_TEXT_BYTES)
        engine = _bounded_text(payload.get("engine"), MAX_EXTRACTION_ENGINE_BYTES)
        if text is None or engine is None or not engine:
            return None
        result: dict[str, object] = {"text": text, "engine": engine}
        asr = payload.get("asr")
        if asr is not None:
            try:
                result["asr"] = AsrFacts.from_payload(asr).as_payload()
            except ValueError:
                return None
        ocr = payload.get("ocr")
        if ocr is not None:
            try:
                facts = OcrFacts.from_payload(ocr)
            except ValueError:
                return None
            if _bounded_text(facts.low_confidence_text, _MAX_RESULT_TEXT_BYTES) is None:
                return None
            result["ocr"] = facts.as_payload()
        words = payload.get(_OCR_WORDS)
        if words is not None:
            if ocr is None or not isinstance(words, dict) or set(words) != {"fields", "sha256"}:
                return None
            try:
                checked = OcrWords.from_payload(words["fields"]).as_payload()
            except ValueError:
                return None
            if checked != words["fields"] or words["sha256"] != _json_digest(checked):
                return None
            result[_OCR_WORDS] = words
        capture = payload.get("capture")
        if capture is not None:
            try:
                facts = CaptureFacts.from_payload(capture)
            except ValueError:
                return None
            if facts.as_legacy_payload() != capture:
                return None
            result["capture"] = facts.as_payload()
        details = payload.get(_CAPTURE_DETAILS)
        if details is not None:
            if not isinstance(details, dict):
                return None
            try:
                projections = extraction_capture_fields(CaptureFacts.from_payload(details.get("fields")))
            except ValueError:
                return None
            if projections.get(_CAPTURE_DETAILS) != details or projections["capture"] != result.get("capture"):
                return None
            result[_CAPTURE_DETAILS] = details
        replaces = payload.get("replaces")
        if replaces is not None:
            if not _is_sha256(replaces):
                return None
            result["replaces"] = replaces
        supplied = payload.get("supplied")
        if supplied is not None:
            from . import transcript_links

            checked = transcript_links.supplied_payload(supplied)
            if checked is None:
                return None
            result["supplied"] = checked
        verification = payload.get("speaker_verification")
        if verification is not None:
            verified = _bounded_text(verification, 128)
            if verified is None:
                return None
            result["speaker_verification"] = verified
        speakers = payload.get("speakers")
        if speakers is not None:
            if not isinstance(speakers, list):
                return None
            clean_speakers: list[dict[str, str]] = []
            for speaker in speakers:
                if not isinstance(speaker, dict):
                    return None
                label = _bounded_text(speaker.get("speaker"), 128)
                if label is None:
                    return None
                if label and all(existing["speaker"] != label for existing in clean_speakers):
                    clean_speakers.append({"speaker": label})
                    if len(clean_speakers) > 64:
                        return None
            result["speakers"] = clean_speakers
        return result
    if kind == "offload":
        return {}  # the parent offloads the original itself; the claim's identity says which bytes
    if kind == "links":
        from . import transcript_links

        return transcript_links.links_payload(payload)
    if kind == "scene_frames":
        return _validated_scene_frames(payload)
    if kind in {"failure", "pending"}:
        error = _bounded_text(payload.get("error"), _MAX_RESULT_ERROR_BYTES)
        next_action = _bounded_text(payload.get("next_action"), 512)
        if error is None or next_action is None:
            return None
        validated: dict[str, object] = {"error": error, "next_action": next_action}
        # Optional, so a result recorded before these fields existed still publishes.
        retryable = payload.get("retryable", True)
        if not isinstance(retryable, bool):
            return None
        if not retryable:
            validated["retryable"] = False
        presented = payload.get("presented_state")
        if presented is not None:
            if presented != PENDING:
                return None
            validated["presented_state"] = PENDING
        return validated
    return None


def is_compute_runtime_error(error: object) -> bool:
    """Conservative compatibility recognition for retained CUDA failures."""
    text = str(error or "")
    return text.startswith("ASRRuntimeRefusal:") or is_compute_runtime_failure(text)


def _presents_as_waiting(state: object, blocked_reason: object) -> bool:
    return state == BLOCKED and blocked_reason in _WAITING_REASONS


class SceneWindow(NamedTuple):
    """A deeper pass's range and longest gap without a frame, in milliseconds (D15)."""

    start_ms: int
    end_ms: int
    max_gap_ms: int

    def covers(self, other: SceneWindow) -> bool:
        """Whether a pass over this window already met a request for `other`: its range holds it at a gap no wider."""
        return self.start_ms <= other.start_ms and other.end_ms <= self.end_ms and self.max_gap_ms <= other.max_gap_ms


def _window_of(row: sqlite3.Row | None) -> SceneWindow | None:
    """A request row's deeper-pass window; None for a plain request or a row from before the columns."""
    if row is None or "start_ms" not in row.keys() or row["start_ms"] is None:
        return None
    return SceneWindow(int(row["start_ms"]), int(row["end_ms"]), int(row["max_gap_ms"]))


def _report_of(text: str | None) -> dict[str, Any]:
    try:
        report = json.loads(text) if text else {}
    except ValueError:
        return {}
    return report if isinstance(report, dict) else {}


def _with_running(text: str | None, running: dict[str, Any] | None) -> str | None:
    """A request row's report with a running deeper pass's facts under `running`, or without them (D15).

    The last finished report stays beside them, so `status` keeps its frames named as settled while a pass
    runs; the pass's own report replaces the whole of it when the pass ends.
    """
    report = _report_of(text)
    report.pop("running", None)
    if running is not None:
        report["running"] = running
    return json.dumps(report, ensure_ascii=False, sort_keys=True) if report else None


def redetection_report(
    outcome: str, *, kept: int = 0, added: int = 0, replaced: bool = False, trashed: int = 0,
    linked: list[str] | None = None, reason: str | None = None, stayed: list[str] | None = None,
    unrepaired: list[str] | None = None, left_out: int | None = None, seconds: float | None = None,
) -> dict[str, object]:
    """A re-detection's report, as `status` shows it under `last_redetection`.

    A deeper pass (D15) adds `left_out`, the frames the ceiling left out; a finished run adds `seconds`,
    the time it took, which the next pass's reply reads for its wait.
    """
    report: dict[str, object] = {"outcome": outcome, "kept": kept, "added": added, "trashed": trashed,
                                 "linked": linked or []}
    if left_out is not None:
        report["left_out"] = left_out
    if seconds is not None:
        report["seconds"] = round(seconds, 1)
    if replaced:
        report["replaced"] = True
    if reason is not None:
        report["reason"] = reason
    if stayed:
        report["stayed"] = stayed
    if unrepaired:
        # Frames without a picture whose time the video no longer decodes: no run can give them one.
        report["unrepaired"] = unrepaired
    return report


#: Whether a worker will run a video's waiting re-detection (D6), over its request `r` (`scene_redetection`) and
#: its job row `j`, NULL when none: a result that the parent settles, then checks again, or a row that a worker
#: claims (pending, running, or blocked where `status` shows the job as pending) and that holds the picture stage
#: or whose settlement queues it once (`requeue_waiting_redetection`). An over-budget block shows as blocked, so
#: it does not count. `status` derives the request's state from this when it
#: reads it; nothing writes the queue to make the state true.
_REDETECTION_RUNS_SQL = (
    "coalesce(EXISTS (SELECT 1 FROM media_job_results WHERE media_job_results.job_id = j.id) "
    "OR ((j.state IN ('pending', 'running') OR (j.state = 'blocked' AND j.blocked_reason IN ("
    + ",".join(f"'{reason}'" for reason in sorted(_WAITING_REASONS))
    + "))) AND (j.do_clip = 1 OR r.requeued_seq < r.request_seq)), 0)"
)
#: The step for a waiting re-detection that no job row will run.
_ASK_AGAIN = "ask for re-detection again"
#: The queue kind of the job rows that run scene work: scene state exists for videos only.
_SCENE_MEDIA_TYPE = "video"


def _returns_by_itself(state: object, blocked_reason: object) -> bool:
    """Whether a row leaves its state without a person: waiting or over budget."""
    return state == BLOCKED and (blocked_reason in _WAITING_REASONS or blocked_reason == OVER_BUDGET)


def _blocked_presentation_is_current(content: str, error: object) -> bool:
    """Sidecar presentation is current only when it exactly mirrors ledger authority."""
    try:
        fields, _body, _raw = parse_frontmatter(content, strict=True)
    except Exception:  # noqa: BLE001 - safe YAML scalars raise mixed errors; malformed sidecars stay stale
        return False
    return (
        fields.get("processing_state") == BLOCKED
        and fields.get("processing_retryable") is True
        and fields.get("processing_error") == str(error or "")
        and fields.get("processing_next_action") == _COMPUTE_RUNTIME_ACTION
    )


def _sqlite_connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
    with reserved_paths._subsystem_authority_scope("media_jobs"):
        return _sqlite_connect_owned(database, *args, **kwargs)


def _sqlite_connect_owned(
    database: Any, *args: Any, **kwargs: Any
) -> sqlite3.Connection:
    return sqlite3.connect(database, *args, **kwargs)


@dataclass(frozen=True)
class _BatchWriteFailure:
    failure_code: str | None
    targets: tuple[str, ...]
    affected_count: int | None
    omitted_target_count: int | None
    reconciliation_required: bool
    retryable: bool
    message: str


def _is_safe_batch_target(target: object) -> bool:
    if not isinstance(target, str) or not target:
        return False
    try:
        if len(target.encode("utf-8")) > _MAX_BATCH_TARGET_LENGTH:
            return False
    except UnicodeEncodeError:
        return False
    if "\\" in target or "\x00" in target or target.startswith("/") or ":" in target:
        return False
    return all(part and part not in {".", ".."} for part in target.split("/"))


def _untrusted_batch_write_failure() -> _BatchWriteFailure:
    return _BatchWriteFailure(
        None,
        (),
        None,
        None,
        reconciliation_required=True,
        retryable=False,
        message=_RECONCILIATION_MESSAGE,
    )


def _classify_batch_write_failure(error: str | None) -> _BatchWriteFailure | None:
    """Classify only a bounded, complete retained rollback envelope.

    Stored worker text is untrusted. A trusted type prefix is enough to require
    reconciliation, but target details are authoritative only when every
    envelope field has the exact public ``BatchWriteError`` shape.
    """
    if not isinstance(error, str) or not error.startswith(_BATCH_WRITE_ERROR_PREFIX):
        return None
    payload = error.removeprefix(_BATCH_WRITE_ERROR_PREFIX)
    if not payload or len(payload.encode("utf-8")) > _MAX_BATCH_WRITE_ERROR_BYTES:
        return _untrusted_batch_write_failure()
    try:
        envelope = json.loads(payload)
    except (TypeError, ValueError):
        return _untrusted_batch_write_failure()
    if not isinstance(envelope, dict):
        return _untrusted_batch_write_failure()
    outcome = envelope.get("outcome")
    if (
        set(envelope) != {"code", "message", "remediation", "outcome"}
        or
        envelope.get("code") != "BATCH_ROLLBACK_INCOMPLETE"
        or envelope.get("message") != _VALID_BATCH_ROLLBACK_PUBLIC_MESSAGE
        or envelope.get("remediation") != _VALID_BATCH_ROLLBACK_PUBLIC_REMEDIATION
        or not isinstance(outcome, dict)
        or set(outcome)
        != {
            "kind",
            "committed",
            "incomplete",
            "affected_count",
            "targets",
            "omitted_target_count",
        }
        or outcome.get("kind") != "rollback_incomplete"
        or outcome.get("committed") is not False
        or outcome.get("incomplete") is not True
    ):
        return _untrusted_batch_write_failure()
    affected_count = outcome.get("affected_count")
    omitted_target_count = outcome.get("omitted_target_count")
    targets = outcome.get("targets")
    if (
        isinstance(affected_count, bool)
        or not isinstance(affected_count, int)
        or affected_count < 0
        or isinstance(omitted_target_count, bool)
        or not isinstance(omitted_target_count, int)
        or omitted_target_count < 0
        or not isinstance(targets, list)
        or len(targets) > 16
        or affected_count != len(targets) + omitted_target_count
        or not all(_is_safe_batch_target(target) for target in targets)
    ):
        return _untrusted_batch_write_failure()
    return _BatchWriteFailure(
        "BATCH_ROLLBACK_INCOMPLETE",
        tuple(targets),
        affected_count,
        omitted_target_count,
        reconciliation_required=True,
        retryable=False,
        message=_VALID_ROLLBACK_MESSAGE,
    )


def _is_transient_operation_error(error: str | None) -> bool:
    if not error or not error.startswith("OpError:"):
        return False
    return any(
        f"{code}:" in error or f'"code":"{code}"' in error for code in _TRANSIENT_OPERATION_CODES
    )


def _normalized_path(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _sharing_error_paths(
    error: PermissionError | str,
) -> tuple[int, str, str] | None:
    if isinstance(error, PermissionError):
        winerror = getattr(error, "winerror", None)
        source = error.filename
        destination = error.filename2
        if (
            winerror not in _SHARING_WINERRORS
            or not isinstance(source, str)
            or not isinstance(destination, str)
        ):
            return None
        return int(winerror), source, destination

    match = _STORED_SHARING_ERROR_RE.fullmatch(error)
    if match is None:
        return None
    try:
        source = ast.literal_eval(match.group("source"))
        destination = ast.literal_eval(match.group("destination"))
    except (SyntaxError, ValueError):
        return None
    if not isinstance(source, str) or not isinstance(destination, str):
        return None
    return int(match.group("winerror")), source, destination


def is_guarded_sidecar_sharing_violation(
    error: PermissionError | str,
    sidecar_path: Path,
) -> bool:
    """Match only Evermatter's staged atomic replacement of this existing sidecar."""
    paths = _sharing_error_paths(error)
    if paths is None:
        return False
    _winerror, source_raw, destination_raw = paths
    source = Path(source_raw)
    destination = Path(destination_raw)
    old_workspace_stage = (
        _normalized_path(source.parent.parent) == _normalized_path(destination.parent)
        and _BATCH_WORKSPACE_RE.fullmatch(source.parent.name) is not None
        and _BATCH_STAGE_RE.fullmatch(source.name) is not None
    )
    held_publication = (
        _normalized_path(source.parent) == _normalized_path(destination.parent)
        and held_fs.is_publish_temporary(source.name)
    )
    if (
        not source.is_absolute()
        or not destination.is_absolute()
        or _normalized_path(destination) != _normalized_path(sidecar_path)
        or not (old_workspace_stage or held_publication)
    ):
        return False
    return os.path.lexists(destination)


def job_store_path(vault_root: Path) -> Path:
    from . import state_paths

    return state_paths.vault_state_dir(vault_root) / ".media-jobs.sqlite"


def worker_lock_path(vault_root: Path) -> Path:
    from . import state_paths

    return state_paths.vault_state_dir(vault_root) / ".media-worker.lock"


@dataclass(frozen=True)
class MediaJob:
    binary_path: Path
    sidecar_path: Path
    media_type: str
    do_ocr: bool = True
    do_clip: bool = False
    do_reembed: bool = False
    do_offload: bool = False
    offload_generation: int = 0
    #: The comparison of published text with the transcripts or recordings it may belong to (`transcript_links`).
    do_match: bool = False
    id: int | None = None
    attempts: int = 0
    claim_revision: int = 0
    ocr_generation: int = 0
    state: str = PENDING
    last_error: str | None = None
    blocked_reason: str | None = None
    blocked_context: str | None = None
    # An explicit request to extract again over a completed transcript. `language` is the
    # speech language the requester asked for, or its set of languages as codes separated by commas,
    # and `language_mode` is `single` or `multilingual`; all three belong to the extraction stage.
    reprocess: bool = False
    language: str | None = None
    language_mode: str | None = None
    diarize: bool | None = None
    # The tracks a request declared (`speech_tracks.declaration`); the worker reads them and the sidecar records them.
    tracks: tuple[speech_tracks.Track, ...] | None = None
    preview_sha256: str | None = None
    preview_receipt_id: str | None = None
    # The failure to retain if a receipt-only claim proves there is no matching record.
    preview_finish_error: str | None = None
    # Why the row's declaration of tracks cannot be read; the worker fails this job with it, and the queue goes on.
    tracks_unreadable: str | None = None


def _tracks_text(tracks: tuple[speech_tracks.Track, ...] | None) -> str | None:
    """A declaration of tracks as a job row keeps it: the same data as the sidecar's (`speech_tracks.as_data`)."""
    return None if tracks is None else json.dumps(speech_tracks.as_data(tracks), ensure_ascii=False)


@dataclass(frozen=True)
class MediaJobResult:
    job_id: int
    claim_revision: int
    ocr_generation: int
    kind: str
    sidecar_before_hash: str
    binary_identity: dict[str, Any]
    payload: dict[str, Any]
    payload_hash: str
    job: MediaJob
    #: The evidence version of the page the result was computed from, without its custody keys
    #: (`originals.CUSTODY_FIELDS`); a result recorded by an earlier release holds the whole page's version.
    sidecar_before_evidence_version: str | None = None
    target_evidence_version: str | None = None
    target_hash: str | None = None
    target_size: int | None = None
    receipt_revision: int | None = None


def pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def process_start(pid: int) -> str | None:
    """The kernel's start time for `pid`, which a later process that reuses the ID does not share.

    Linux exposes it as field 22 of `/proc/<pid>/stat`. Elsewhere it is None, and
    liveness falls back to the process ID alone.
    """
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return None
    # The command name, field 2, may hold spaces and parentheses; the fields after it do not.
    fields = stat.rpartition(")")[2].split()
    return fields[19] if len(fields) > 19 else None


def holder_alive(pid: int | None, start: str | None) -> bool:
    """Whether the process that recorded (`pid`, `start`) still runs."""
    if not pid_alive(pid):
        return False
    if start is None:
        return True
    current = process_start(int(pid))
    return current is None or current == start


def _windows_pid_alive(pid: int) -> bool:
    """Query process state without using os.kill, which terminates on Windows."""
    import ctypes
    from ctypes import wintypes

    process_query_limited_information = 0x1000
    still_active = 259
    error_access_denied = 5
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return ctypes.get_last_error() == error_access_denied
    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def _drop_ocr_stage(conn: sqlite3.Connection, match: str, params: tuple) -> int:
    """Drop the OCR stage of the rows `match` selects; later stages stay queued.

    A row with a CLIP or re-embed stage left becomes pending without the blocked
    state that belonged to its OCR stage; a row with nothing left goes.
    """
    deleted = conn.execute(
        "DELETE FROM jobs WHERE " + match + " AND do_clip = 0 AND do_reembed = 0 AND do_offload = 0 AND do_match = 0",
        params
    ).rowcount
    kept = conn.execute(
        "UPDATE jobs SET do_ocr = 0, reprocess = 0, state = 'pending', last_error = NULL, "
        "blocked_reason = NULL, blocked_context = NULL, memory_stops = 0, memory_soft_stops = 0, "
        "updated_at = ? WHERE " + match,
        (time.time(), *params),
    ).rowcount
    return int(deleted + kept)


#: Seconds. A subtitles result younger than this that waits to be published holds back speech claims, so a
#: recording filed with its subtitles is compared with them. An older one, and a blocked or failed subtitles
#: job, holds nothing, so subtitles never stop speech for good (match-standalone-transcripts D3).
SUBTITLES_RESULT_WAIT_SECONDS = 5 * 60

# A returned job waits 1 minute, doubling with each return, up to 15 minutes (D3, M4).
RETRY_FIRST_SECONDS = 60
RETRY_LIMIT_SECONDS = 15 * 60
#: The wait before a returned row's next claim, in SQL: doubles with each return up to the limit.
_RETRY_WAIT_SQL = f"MIN({RETRY_LIMIT_SECONDS}, {RETRY_FIRST_SECONDS} * (1 << MIN(returns, 4)))"
#: How many times a media result that cannot publish as it is sends its job back to the queue: its page or its
#: original changed, or could not be read, before the parent published it, or the transcript that supplied its text
#: changed. Each such return waits out the retry wait and spends the job's attempt, so `attempts` counts these runs
#: and no return of another kind (a hydration return refunds its attempt). Then the job fails, and the page shows why
#: where it can (`stale_returns_spent`).
STALE_RESULT_RETURNS = 3
#: The code that starts the error of every media result that ended stale, in this release and earlier ones
#: (`stale media result: <why>`). Readers match this code, never the words after it (`is_stale_result_error`), so a
#: reworded reason still reads as stale and the rows of earlier releases still match.
STALE_RESULT_CODE = "stale media result"
STALE_SIDECAR_UNREADABLE = f"{STALE_RESULT_CODE}: the sidecar could not be read"
STALE_SIDECAR_CHANGED = f"{STALE_RESULT_CODE}: the sidecar kept changing while it was processed"
STALE_ORIGINAL_UNREADABLE = f"{STALE_RESULT_CODE}: the original could not be read"
STALE_ORIGINAL_CHANGED = f"{STALE_RESULT_CODE}: the original kept changing while it was processed"
STALE_SUPPLY_CHANGED = f"{STALE_RESULT_CODE}: the transcript that supplied this text kept changing"
STALE_RESULT_ACTION = "retry media processing"
#: A failed extraction job that a stale result ended, with no result left to publish; its one parameter is
#: `_STALE_RESULT_PATTERN`. The start scan runs it again while its page still waits for text.
_STALE_RESULT_FAILURE = (
    "state = 'failed' AND do_ocr = 1 AND reprocess = 0 AND last_error LIKE ? "
    "AND NOT EXISTS (SELECT 1 FROM media_job_results WHERE media_job_results.job_id = jobs.id)"
)
_STALE_RESULT_PATTERN = f"{STALE_RESULT_CODE}:%"  # the code holds no LIKE wildcard
_ORDINARY_JOB = f"media_type != '{PREVIEW_MEDIA_TYPE}'"
_PENDING_PREVIEW = f"state = 'pending' AND media_type = '{PREVIEW_MEDIA_TYPE}'"
_PENDING_PREVIEW_RECEIPT = f"{_PENDING_PREVIEW} AND preview_finish_error IS NOT NULL"
_PREVIEW_DUE = "COALESCE(retry_at, 0)"
_PREVIEW_DUE_INDEX = "jobs_preview_due"
_PREVIEW_RECEIPT_DUE_INDEX = "jobs_preview_receipt_due"
_CLAIMABLE = "state = 'pending' AND (retry_at IS NULL OR retry_at <= ?)"
_FRESH = "NOT EXISTS (SELECT 1 FROM speech_progress WHERE speech_progress.job_id = jobs.id)"
# The cache flag only orders the claim; the hydration itself reads the original's real state.
# A pinned job's original stayed on the volume, so it never needs a hydration.
_NEEDS_HYDRATION = (
    "(pinned = 0 AND EXISTS (SELECT 1 FROM media_cache WHERE media_cache.binary_rel = {key} "
    "AND media_cache.evicted = 1))"
)
# Claimed but unfinished jobs whose original the worker hydrated at the claim, and those whose result still holds the
# hydrated original until it is published (`media_store._job_pin`), so waiting results cannot pile up copies. Each
# OR term names `hydrated = 1`, so both seek (the pinned index and the results' rowids) rather than scan every copy.
_HYDRATED_CLAIMS = ("SELECT COUNT(*) FROM jobs WHERE hydrated = 1 AND pinned = 1 "
                    "OR hydrated = 1 AND id IN (SELECT job_id FROM media_job_results)")


def _extraction_stage(media_types: Collection[str]) -> tuple[str, tuple[str, ...]]:
    """SQL and parameters that select the extraction stage of these media types."""
    return f"(do_ocr = 1 AND media_type IN ({','.join('?' * len(media_types))}))", tuple(media_types)


def _speech_waits_for_subtitles(conn: sqlite3.Connection) -> bool:
    """See `MediaJobStore.speech_waits_for_subtitles`; raises `sqlite3.OperationalError` before the result table exists."""
    from . import media_types

    now = time.time()
    return conn.execute(
        f"SELECT 1 FROM jobs WHERE media_type = ? AND do_ocr = 1 AND (state = 'running' OR {_CLAIMABLE}) "
        "AND NOT EXISTS (SELECT 1 FROM media_job_results r WHERE r.job_id = jobs.id) "
        "UNION ALL SELECT 1 FROM media_job_results r JOIN jobs j ON j.id = r.job_id "
        "WHERE j.media_type = ? AND r.kind = 'extraction' AND r.created_at > ? LIMIT 1",
        (media_types.SUBTITLES, now, media_types.SUBTITLES, now - SUBTITLES_RESULT_WAIT_SECONDS),
    ).fetchone() is not None


def _next_pending_row(conn: sqlite3.Connection, *, max_hydrations: int | None, migrated: bool = True,
                      has_preview_receipts: bool = True, skip_media_types: Collection[str] = ()) -> sqlite3.Row | None:
    """The job to claim next, in the order of D3 (M4).

    Offload jobs come first. Then come jobs whose original is on the volume, then jobs
    whose original must be hydrated, the last only while fewer than `max_hydrations`
    claimed jobs hold a hydrated original. Within each group a fresh job comes before
    a resumed speech job, which has a progress row, so a long recording that keeps
    advancing delays a new upload by at most one job timeout. A returned job waits
    for its retry time. Each group is one indexed `LIMIT 1` query.

    `skip_media_types` leaves out the extraction stage of those media types in every group, so the
    caller can pass over work whose engine cannot run now without holding back the jobs queued behind it.
    """
    skip, skipped = "", ()
    if skip_media_types:
        clause, skipped = _extraction_stage(skip_media_types)
        skip = f" AND NOT {clause}"
    # A ledger from before this order's columns keeps the earlier order until the next write adds them.
    hydration_room = True
    if not migrated:
        claimable, needs_hydration, groups, parameters = "state = 'pending'", "0", [_FRESH, "1"], skipped
    else:
        physical = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'media_bindings'").fetchone()
        key = ("COALESCE((SELECT object_key FROM media_bindings WHERE binary_rel = jobs.binary_rel), jobs.binary_rel)"
               if physical else "jobs.binary_rel")
        hydration = _NEEDS_HYDRATION.format(key=key)
        # Placeholders bind in text order: the retry time in `_CLAIMABLE`, then the skipped media types.
        claimable, needs_hydration, parameters = _CLAIMABLE, hydration, (time.time(), *skipped)
        groups = ["do_offload = 1", f"NOT {hydration} AND {_FRESH}", f"NOT {hydration}"]
        hydration_room = max_hydrations is None or conn.execute(_HYDRATED_CLAIMS).fetchone()[0] < max_hydrations
        if hydration_room:
            groups += [_FRESH, "1"]
    for group in groups:
        row = conn.execute(
            f"SELECT *, {needs_hydration} AS needs_hydration FROM jobs "
            f"WHERE {_ORDINARY_JOB} AND {claimable} AND {group}{skip} ORDER BY id LIMIT 1",
            parameters,
        ).fetchone()
        if row is not None:
            return row
    if not migrated or (not hydration_room and not has_preview_receipts):
        return None
    from . import media_engines

    if not media_engines.preview_generation_enabled():
        return None
    receipt = "preview_finish_error IS NOT NULL" if has_preview_receipts else "0"
    pending, index = ((_PENDING_PREVIEW, _PREVIEW_DUE_INDEX) if hydration_room
                      else (_PENDING_PREVIEW_RECEIPT, _PREVIEW_RECEIPT_DUE_INDEX))
    # SQLite may otherwise scan the generic state index for due previews.
    indexed = f" INDEXED BY {index}" if has_preview_receipts else ""
    return conn.execute(
        f"SELECT *, CASE WHEN {receipt} THEN 0 ELSE {needs_hydration} END AS needs_hydration "
        f"FROM jobs{indexed} WHERE {pending} AND {_PREVIEW_DUE} <= ? ORDER BY {_PREVIEW_DUE}, id LIMIT 1",
        (time.time(),),
    ).fetchone()


def _max_hydrations(vault_root: Path) -> int | None:
    """The store policy's hydration slots, or None when no store bounds hydration."""
    from . import media_capacity, originals

    config = originals.configuration(vault_root)
    limits = None if config is None else media_capacity.hydration_limits(config)
    return None if limits is None else limits.hydrations


def _hydration_policy_problem(vault_root: Path) -> str | None:
    """Why the store policy turns hydration capacity off, for operator status, or None."""
    from . import media_capacity, originals

    try:
        config = originals.configuration(vault_root)
    except (OSError, ValueError) as exc:
        # The exception's type only: its text can name a cell's configuration path.
        return f"the media store configuration is unreadable ({type(exc).__name__})"
    return None if config is None else media_capacity.hydration_policy_problem(config)


# The cache table's columns in their stored order. The ledger creates the table with them, an upgrade adds the
# missing ones in this order, and a binding rebuild stages its twin with them, so every copy keeps one shape and a
# rollback package's positional inserts still fit (count-media-allowance-from-bindings D6).
MEDIA_CACHE_COLUMNS = (
    ("binary_rel", "TEXT PRIMARY KEY"), ("reference", "TEXT NOT NULL"), ("sha256", "TEXT NOT NULL"),
    ("identity", "TEXT NOT NULL"), ("last_read", "REAL NOT NULL"), ("size", "INTEGER"), ("owner_read", "REAL"),
    ("evicted", "INTEGER NOT NULL DEFAULT 0"),
)


def media_cache_columns() -> str:
    """The column definitions of a table shaped as `media_cache`."""
    return ", ".join(f"{name} {kind}" for name, kind in MEDIA_CACHE_COLUMNS)


def index_media_cache(conn: sqlite3.Connection, *, table: str = "media_cache",
                      index: str = "media_cache_candidates") -> None:
    """Index a table shaped as `media_cache` for eviction's candidate scan."""
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index} ON {table}(evicted, size)")
    # Draining yields after any owner read, including one between two candidates.
    conn.execute(f"CREATE INDEX IF NOT EXISTS {index}_read ON {table}(owner_read)")


# Each ledger file whose full schema this process already set up: its file identity and SQLite schema cookie
# right after. Request paths build a store per call, and every writable connection repeated the idempotent setup.
# A later connection skips it while both still match: a replaced file has another identity, and any schema change,
# by any process, moves the cookie.
_CURRENT_SCHEMA: dict[str, tuple[int, int, int]] = {}


class MediaJobStore:
    def __init__(self, vault_root: Path, *, create: bool = True) -> None:
        self.vault_root = vault_root.resolve()
        self.path = job_store_path(self.vault_root)
        if create:
            try:
                self._initialize()
            except sqlite3.OperationalError as error:
                code = getattr(error, "sqlite_errorcode", None)
                if code is None or code & 0xFF not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                from .cli_ops import OpError
                from .media_store import STORE_BUSY_CODE

                raise OpError(STORE_BUSY_CODE, "the media ledger is busy",
                              details={"status": "retryable"}) from error

    def _connect(self, *, readonly: bool = False, timeout: float = 5.0) -> sqlite3.Connection:
        with reserved_paths._subsystem_authority_scope("media_jobs"):
            with reserved_paths._identity_coordination_scope(
                self.vault_root,
                descriptor_ids=("media-jobs-store",),
                identity_may_change=not readonly,
            ):
                return self._connect_owned(readonly=readonly, timeout=timeout)

    def _connect_owned(self, *, readonly: bool, timeout: float) -> sqlite3.Connection:
        with reserved_paths._sqlite_owner_target_scope(
            self.vault_root,
            self.path,
            "media-jobs-store",
            create=not readonly,
        ) as retained_path:
            return self._connect_retained(retained_path, readonly=readonly, timeout=timeout)

    def _connect_retained(
        self,
        path: Path,
        *,
        readonly: bool,
        timeout: float,
    ) -> sqlite3.Connection:
        if readonly:
            conn = _sqlite_connect_owned(
                f"{path.as_uri()}?mode=ro", uri=True, timeout=timeout
            )
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            conn = _sqlite_connect_owned(path, timeout=timeout)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                # Make the complete WAL family reachable while the private-owner coordination boundary is held.
                conn.execute("BEGIN IMMEDIATE")
                if not self._schema_current(conn):
                    self._migrate_offload_columns(conn)
                    self._migrate_eviction_columns(conn)
                conn.commit()
            except BaseException:
                conn.rollback()
                conn.close()
                raise
        try:
            reserved_paths._publish_sqlite_owner_family(
                self.vault_root,
                self.path,
                "media-jobs-store",
                conn,
            )
        except BaseException:
            conn.close()
            raise
        return conn

    def _schema_current(self, conn: sqlite3.Connection) -> bool:
        known = _CURRENT_SCHEMA.get(str(self.path))
        if known is None:
            return False
        try:
            stat = os.stat(self.path, follow_symlinks=False)
        except OSError:
            return False
        return known == (stat.st_dev, stat.st_ino, conn.execute("PRAGMA schema_version").fetchone()[0])

    def _initialize(self) -> None:
        conn = self._connect()
        try:
            # The schema cookie tracks no rows, so the job key migration, which a row marks, keeps its own check.
            if self._schema_current(conn) and self._job_keys_current(conn):
                return
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS jobs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        job_key TEXT NOT NULL UNIQUE,
                        binary_rel TEXT NOT NULL,
                        sidecar_rel TEXT NOT NULL,
                        media_type TEXT NOT NULL,
                        do_ocr INTEGER NOT NULL DEFAULT 0,
                        do_clip INTEGER NOT NULL DEFAULT 0,
                        do_reembed INTEGER NOT NULL DEFAULT 0,
                        state TEXT NOT NULL DEFAULT 'pending',
                        attempts INTEGER NOT NULL DEFAULT 0,
                        claim_revision INTEGER NOT NULL DEFAULT 0,
                        ocr_generation INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        last_error TEXT
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS jobs_state_id ON jobs(state, id)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS jobs_binary_rel ON jobs(binary_rel)"
                )
                self._migrate_offload_columns(conn)
                # Protections deliberately have no job foreign key: completing,
                # discarding or rebuilding work must never unprotect an upload.
                conn.execute("CREATE TABLE IF NOT EXISTS media_protections ("
                             "token TEXT PRIMARY KEY, binary_rel TEXT NOT NULL, "
                             "object TEXT NOT NULL, created_at REAL NOT NULL)")
                conn.execute("CREATE INDEX IF NOT EXISTS media_protections_original_object "
                             "ON media_protections(binary_rel, object)")
                self._migrate_protection_names(conn)
                # collect-released-media D5: names whose reference retired, one row per release. Rows are never
                # updated or deleted, and no row carries a time: only reachability decides a condemnation.
                conn.execute("CREATE TABLE IF NOT EXISTS media_releases ("
                             "id INTEGER PRIMARY KEY AUTOINCREMENT, object TEXT NOT NULL)")
                conn.execute(f"CREATE TABLE IF NOT EXISTS media_cache ({media_cache_columns()})")
                conn.execute("CREATE TABLE IF NOT EXISTS media_access ("
                             "token TEXT PRIMARY KEY, binary_rel TEXT NOT NULL, pid INTEGER NOT NULL, "
                             "temporary_bytes INTEGER NOT NULL DEFAULT 0, hydrating INTEGER NOT NULL DEFAULT 0)")
                conn.execute("CREATE INDEX IF NOT EXISTS media_access_binary_rel ON media_access(binary_rel)")
                self._migrate_eviction_columns(conn)
                # Eviction on demand (D3): one lease per import series, served at the largest live demand.
                conn.execute("CREATE TABLE IF NOT EXISTS media_demands ("
                             "series TEXT PRIMARY KEY, demand_bytes INTEGER NOT NULL, "
                             "budget_offset INTEGER NOT NULL, renewed_at REAL NOT NULL)")
                # The latest owner census that offload read, for the window status (D12); one row, rebuildable.
                # NULL used_bytes is a census that could not count: the status must not show an older figure instead.
                # `blockers` (a JSON list of [path, reason]) names the first notes that stopped it, and no count of them.
                conn.execute("CREATE TABLE IF NOT EXISTS media_owner_census ("
                             "singleton INTEGER PRIMARY KEY CHECK (singleton = 1), "
                             "used_bytes INTEGER, observed_at TEXT NOT NULL, "
                             "blockers TEXT)")
                self._migrate_census_blockers(conn)
                # The last complete census of a draining cell's evicted originals, and whether that census found
                # none (D12): one row. The evicted, bytes and captured_at columns are NULL until a census completes.
                # `attempt_failed` marks a latest attempt that could not count, and `blocked_by` (a JSON list of
                # vault-relative paths) the originals whose companion stopped it; `waiting` is what the last drain
                # pass yielded to, or NULL when it did not yield.
                conn.execute("CREATE TABLE IF NOT EXISTS media_drain ("
                             "singleton INTEGER PRIMARY KEY CHECK (singleton = 1), "
                             "evicted INTEGER, bytes INTEGER, captured_at TEXT, "
                             "latched INTEGER NOT NULL DEFAULT 0, attempted_at TEXT NOT NULL, "
                             "attempt_failed INTEGER NOT NULL DEFAULT 0, waiting TEXT, blocked_by TEXT)")
                if "proof_version" not in {row[1] for row in conn.execute("PRAGMA table_info(media_drain)")}:
                    from . import media_drain_record

                    # A legacy reference-only zero cannot release custody of unbacked/shared originals.
                    media_drain_record.remove(self.vault_root)
                    conn.execute("ALTER TABLE media_drain ADD COLUMN proof_version INTEGER NOT NULL DEFAULT 0")
                    conn.execute("DELETE FROM media_drain")
                # No query reads this index (design D3, query plans): a ledger from an older release loses it.
                conn.execute("DROP INDEX IF EXISTS media_access_hydrating")
                # A store refusal that is final for one original's exact bytes; rebuildable.
                self._migrate_refusal_size(conn)
                self._migrate_claim_revision(conn)
                self._migrate_blocked_reasons(conn)
                self._migrate_reprocess(conn)
                self._migrate_extraction_preferences(conn)
                self._migrate_match_stage(conn)
                # A video's scene-frame state that outlives its jobs (keep-every-slide-change D5, D6): the
                # "needs re-detection" verdict for the page hash a rebuild missed on, an owner's request
                # to re-detect with the count of requests made and the count a settled claim queued again,
                # the last re-detection's report, and the page hash a failed one ran on. The scan compares
                # stored values only.
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS scene_redetection ("
                    "binary_rel TEXT PRIMARY KEY, verdict_sha256 TEXT, "
                    "requested INTEGER NOT NULL DEFAULT 0, request_seq INTEGER NOT NULL DEFAULT 0, "
                    "requeued_seq INTEGER NOT NULL DEFAULT 0, "
                    "report TEXT, failed_sha256 TEXT, updated_at REAL NOT NULL)"
                )
                self._migrate_scene_redetection(conn)
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS media_job_results (
                        job_id INTEGER PRIMARY KEY,
                        schema_version INTEGER NOT NULL DEFAULT 1,
                        claim_revision INTEGER NOT NULL,
                        kind TEXT NOT NULL,
                        sidecar_before_hash TEXT NOT NULL,
                        sidecar_before_evidence_version TEXT,
                        binary_identity_json TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        payload_hash TEXT NOT NULL,
                        ocr_generation INTEGER NOT NULL DEFAULT 0,
                        target_hash TEXT,
                        target_evidence_version TEXT,
                        target_size INTEGER,
                        receipt_revision INTEGER,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE
                    )
                    """
                )
                self._migrate_result_schema(conn)
                # How far the engine had transcribed a speech job at its last stop; the row goes with the job.
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS speech_progress (
                        job_id INTEGER PRIMARY KEY,
                        stop_offset INTEGER NOT NULL,
                        FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS runtime (
                        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                        worker_pid INTEGER,
                        idle_seconds REAL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                    """
                )
                self._migrate_job_key(conn)
                from . import media_bindings, media_replicas

                media_bindings.initialize(conn)
                media_replicas.initialize(conn)
                version = conn.execute("PRAGMA schema_version").fetchone()[0]
            stat = os.stat(self.path, follow_symlinks=False)
            _CURRENT_SCHEMA[str(self.path)] = (stat.st_dev, stat.st_ino, version)
        finally:
            conn.close()

    @staticmethod
    def _migrate_refusal_size(conn: sqlite3.Connection) -> None:
        columns = conn.execute("PRAGMA table_info(media_offload_refusals)").fetchall()
        legacy = any(row["name"] == "ciphertext_size" and row["notnull"] for row in columns)
        # NULL records that verification failed before ciphertext existed; preserve earlier measured sizes.
        if legacy:
            conn.execute("ALTER TABLE media_offload_refusals RENAME TO media_offload_refusals_old")
        conn.execute("CREATE TABLE IF NOT EXISTS media_offload_refusals ("
                     "binary_rel TEXT PRIMARY KEY, sha256 TEXT NOT NULL, code TEXT NOT NULL, "
                     "ciphertext_size INTEGER, created_at REAL NOT NULL)")
        if legacy:
            conn.execute("INSERT INTO media_offload_refusals(binary_rel, sha256, code, ciphertext_size, created_at) "
                         "SELECT binary_rel, sha256, code, ciphertext_size, created_at FROM media_offload_refusals_old")
            conn.execute("DROP TABLE media_offload_refusals_old")

    @staticmethod
    def _migrate_protection_names(conn: sqlite3.Connection) -> None:
        """collect-released-media D1: `uploadable` marks a name minted for this record that no sidecar can carry yet.

        Only such a name takes another upload, on a retry. A record from before the column, and a reuse record, read
        0, so a retry for them mints a fresh name instead of adding a version under a name that a sidecar or a
        retained backup may hold.
        """
        columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(media_protections)").fetchall()}
        if "uploadable" not in columns:
            conn.execute("ALTER TABLE media_protections ADD COLUMN uploadable INTEGER NOT NULL DEFAULT 0")
        # add-original-replica-custody: the replica store that a name was minted for. An empty store is the store that
        # serves eviction, so a record from before the column keeps its meaning, and an original keeps one open name
        # for each store.
        if "store" not in columns:
            conn.execute("ALTER TABLE media_protections ADD COLUMN store TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def _migrate_census_blockers(conn: sqlite3.Connection) -> None:
        """Add the column that names the notes behind an unknown census to a ledger that has the older table."""
        census = {str(row["name"]) for row in conn.execute("PRAGMA table_info(media_owner_census)").fetchall()}
        if "blockers" not in census:
            conn.execute("ALTER TABLE media_owner_census ADD COLUMN blockers TEXT")

    @staticmethod
    def _migrate_eviction_columns(conn: sqlite3.Connection) -> None:
        """Columns that let eviction and the claim read originals from the ledger alone (D3, M3 and M4).

        `media_cache.owner_read` is NULL until an owner reads the original. A row from
        before the column keeps its old read time, so an upgrade evicts no original
        earlier than before. `pinned` marks a claimed job, which keeps its original
        until the job completes, fails or is blocked. `returns` counts the times that a
        hydration failure returned the job, which sets its `retry_at`.
        """
        cache = {str(row["name"]) for row in conn.execute("PRAGMA table_info(media_cache)").fetchall()}
        access = {str(row["name"]) for row in conn.execute("PRAGMA table_info(media_access)").fetchall()}
        jobs = {str(row["name"]) for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if not (cache and access and jobs):
            return  # A ledger without these tables gets them from `_initialize`, which then runs this again.
        for name, kind in MEDIA_CACHE_COLUMNS:
            if name not in cache:
                conn.execute(f"ALTER TABLE media_cache ADD COLUMN {name} {kind}")
                if name == "owner_read":  # a row from before the column keeps its old read time (above)
                    conn.execute("UPDATE media_cache SET owner_read = last_read")
        index_media_cache(conn)
        # A reservation names its process by ID and start time, and its temporary file by name (D12, choice 3).
        if "pid_start" not in access:
            conn.execute("ALTER TABLE media_access ADD COLUMN pid_start TEXT")
        if "temporary_name" not in access:
            conn.execute("ALTER TABLE media_access ADD COLUMN temporary_name TEXT")
        if "hydration_key" not in access:
            conn.execute("ALTER TABLE media_access ADD COLUMN hydration_key TEXT")
        if "temporary_identity" not in access:
            conn.execute("ALTER TABLE media_access ADD COLUMN temporary_identity TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS media_access_hydration_key ON media_access(hydration_key) "
                     "WHERE temporary_name IS NOT NULL")
        if "source_custody_json" not in access:
            conn.execute("ALTER TABLE media_access ADD COLUMN source_custody_json TEXT "
                         "CHECK(source_custody_json IS NULL OR json_valid(source_custody_json))")
        if "pinned" not in jobs:
            conn.execute("ALTER TABLE jobs ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        # Whether the worker hydrated the original when it claimed the job.
        if "hydrated" not in jobs:
            conn.execute("ALTER TABLE jobs ADD COLUMN hydrated INTEGER NOT NULL DEFAULT 0")
        if "retry_at" not in jobs:
            conn.execute("ALTER TABLE jobs ADD COLUMN retry_at REAL")
        if "returns" not in jobs:
            conn.execute("ALTER TABLE jobs ADD COLUMN returns INTEGER NOT NULL DEFAULT 0")
        if "preview_sha256" not in jobs:
            conn.execute("ALTER TABLE jobs ADD COLUMN preview_sha256 TEXT")
        if "preview_finish_error" not in jobs:
            conn.execute("ALTER TABLE jobs ADD COLUMN preview_finish_error TEXT")
        if "preview_receipt_id" not in jobs:
            conn.execute("ALTER TABLE jobs ADD COLUMN preview_receipt_id TEXT")
        conn.execute(f"CREATE INDEX IF NOT EXISTS jobs_ordinary_state_id ON jobs(state, id) WHERE {_ORDINARY_JOB}")
        conn.execute(f"CREATE INDEX IF NOT EXISTS {_PREVIEW_DUE_INDEX} ON jobs({_PREVIEW_DUE}, id) "
                     f"WHERE {_PENDING_PREVIEW}")
        conn.execute(f"CREATE INDEX IF NOT EXISTS {_PREVIEW_RECEIPT_DUE_INDEX} ON jobs({_PREVIEW_DUE}, id) "
                     f"WHERE {_PENDING_PREVIEW_RECEIPT}")
        conn.execute("CREATE INDEX IF NOT EXISTS jobs_hydrated_claims ON jobs(pinned) WHERE hydrated = 1")
        # A pin check reads only the claimed jobs, so a backlog of pending jobs never enters an eviction decision.
        conn.execute("CREATE INDEX IF NOT EXISTS jobs_pins ON jobs(pinned) WHERE pinned = 1")
        # One rule for every path that fails or blocks a job, including engine waits and stop limits.
        conn.execute("CREATE TRIGGER IF NOT EXISTS jobs_release_pin AFTER UPDATE OF state ON jobs "
                     "WHEN NEW.state IN ('failed', 'blocked') "
                     "BEGIN UPDATE jobs SET pinned = 0 WHERE id = NEW.id; END")

    @staticmethod
    def _migrate_offload_columns(conn: sqlite3.Connection) -> None:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        if not columns:
            return
        if "do_offload" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN do_offload INTEGER NOT NULL DEFAULT 0")
        if "offload_generation" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN offload_generation INTEGER NOT NULL DEFAULT 0")
        # When offload first waited for the owner total to be counted, and how often since, so a restart keeps it.
        if "offload_wait_since" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN offload_wait_since REAL")
        if "offload_waits" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN offload_waits INTEGER NOT NULL DEFAULT 0")

    @staticmethod
    def _migrate_claim_revision(conn: sqlite3.Connection) -> None:
        columns = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
        }
        if "claim_revision" not in columns:
            conn.execute(
                "ALTER TABLE jobs ADD COLUMN claim_revision INTEGER NOT NULL DEFAULT 0"
            )
        if "ocr_generation" not in columns:
            conn.execute(
                "ALTER TABLE jobs ADD COLUMN ocr_generation INTEGER NOT NULL DEFAULT 0"
            )

    @staticmethod
    def _migrate_blocked_reasons(conn: sqlite3.Connection) -> None:
        """Typed blocked reasons and the memory-stop counters.

        `memory_stops` counts consecutive memory stops and `memory_soft_stops` those
        of them that were pressure stops, not the child's own hard-limit failure.
        `timeout_stops` counts the watchdog's stops apart from both, and `crash_stops` the
        crashes of the media process under the release in `crash_release`. `blocked_reason`
        and `blocked_context` say why a row is blocked and what that verdict depended on.
        """
        columns = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
        }
        if "memory_stops" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN memory_stops INTEGER NOT NULL DEFAULT 0")
        if "memory_soft_stops" not in columns:
            conn.execute(
                "ALTER TABLE jobs ADD COLUMN memory_soft_stops INTEGER NOT NULL DEFAULT 0"
            )
        if "timeout_stops" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN timeout_stops INTEGER NOT NULL DEFAULT 0")
        if "crash_stops" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN crash_stops INTEGER NOT NULL DEFAULT 0")
        if "crash_release" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN crash_release TEXT")
        if "blocked_context" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN blocked_context TEXT")
        if "blocked_reason" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN blocked_reason TEXT")
            # A row blocked before the column existed names its missing engine only as
            # the exception type the worker wrote into last_error.
            conn.execute(
                "UPDATE jobs SET blocked_reason = ? "
                "WHERE state = 'blocked' AND last_error LIKE 'ExtractionUnavailable:%'",
                (ENGINE_UNAVAILABLE,),
            )

    @staticmethod
    def _migrate_reprocess(conn: sqlite3.Connection) -> None:
        columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "reprocess" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN reprocess INTEGER NOT NULL DEFAULT 0")
        if "language" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN language TEXT")

    @staticmethod
    def _migrate_match_stage(conn: sqlite3.Connection) -> None:
        columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "do_match" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN do_match INTEGER NOT NULL DEFAULT 0")

    @staticmethod
    def _migrate_scene_redetection(conn: sqlite3.Connection) -> None:
        # A deeper pass's range and gap in milliseconds, NULL for a plain request, and its progress (D15).
        columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(scene_redetection)").fetchall()}
        for column, kind in (
            ("start_ms", "INTEGER"), ("end_ms", "INTEGER"), ("max_gap_ms", "INTEGER"),
            ("encoded", "INTEGER NOT NULL DEFAULT 0"), ("committed", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if column not in columns:
                conn.execute(f"ALTER TABLE scene_redetection ADD COLUMN {column} {kind}")

    @staticmethod
    def _migrate_extraction_preferences(conn: sqlite3.Connection) -> None:
        columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "language_mode" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN language_mode TEXT")
        if "diarize" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN diarize INTEGER")
        if "tracks" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN tracks TEXT")

    @staticmethod
    def _migrate_result_schema(conn: sqlite3.Connection) -> None:
        columns = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(media_job_results)").fetchall()
        }
        if "schema_version" not in columns:
            conn.execute(
                "ALTER TABLE media_job_results "
                "ADD COLUMN schema_version INTEGER NOT NULL DEFAULT 1"
            )
        if "ocr_generation" not in columns:
            conn.execute(
                "ALTER TABLE media_job_results "
                "ADD COLUMN ocr_generation INTEGER NOT NULL DEFAULT 0"
            )
        if "sidecar_before_evidence_version" not in columns:
            conn.execute("ALTER TABLE media_job_results ADD COLUMN sidecar_before_evidence_version TEXT")
        if "target_evidence_version" not in columns:
            conn.execute("ALTER TABLE media_job_results ADD COLUMN target_evidence_version TEXT")

    @staticmethod
    def _job_keys_current(conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'job_key_version'"
        ).fetchone()
        return row is not None and str(row["value"]) == _JOB_KEY_VERSION

    def _migrate_job_key(self, conn: sqlite3.Connection) -> None:
        """Re-key existing rows onto (binary_rel, media_type), collapsing duplicates.

        `jobs` is created with `CREATE TABLE IF NOT EXISTS`, so a store built by an
        older version keeps its old three-part `job_key` forever and would keep
        minting one row per stray sidecar. Runs once, guarded by a `meta` marker.
        """
        if self._job_keys_current(conn):
            return

        survivors: dict[str, Any] = {}
        for job in conn.execute(
            """
            SELECT id, job_key, binary_rel, sidecar_rel, media_type,
                   do_ocr, do_clip, do_reembed, do_offload, offload_generation, do_match
            FROM jobs ORDER BY id
            """
        ).fetchall():
            key = self._key(job["binary_rel"], job["media_type"])
            keeper = survivors.get(key)
            if keeper is None:
                survivors[key] = job
                continue
            # Fold the loser's stages into the keeper, matching enqueue's
            # ON CONFLICT DO UPDATE semantics, then drop the duplicate row.
            conn.execute(
                """
                UPDATE jobs SET do_ocr = MAX(do_ocr, ?), do_clip = MAX(do_clip, ?),
                    do_reembed = MAX(do_reembed, ?), do_offload = MAX(do_offload, ?),
                    offload_generation = MAX(offload_generation, ?), do_match = MAX(do_match, ?), updated_at = ?
                WHERE id = ?
                """,
                (
                    job["do_ocr"],
                    job["do_clip"],
                    job["do_reembed"],
                    job["do_offload"],
                    job["offload_generation"],
                    job["do_match"],
                    time.time(),
                    keeper["id"],
                ),
            )
            # Prefer the row pointing at the sidecar the binary actually owns, so
            # collapsing never leaves a stray copy as the survivor's target.
            canonical = job["binary_rel"] + ".md"
            if job["sidecar_rel"] == canonical and keeper["sidecar_rel"] != canonical:
                conn.execute(
                    "UPDATE jobs SET sidecar_rel = ? WHERE id = ?",
                    (canonical, keeper["id"]),
                )
            conn.execute("DELETE FROM jobs WHERE id = ?", (job["id"],))

        for key, job in survivors.items():
            if job["job_key"] != key:
                conn.execute(
                    "UPDATE jobs SET job_key = ? WHERE id = ?", (key, job["id"])
                )
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('job_key_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_JOB_KEY_VERSION,),
        )

    def _relative(self, path: Path) -> str:
        return path.resolve().relative_to(self.vault_root).as_posix()

    @staticmethod
    def _key(binary_rel: str, media_type: str) -> str:
        """Queue identity: the BINARY, not the sidecar.

        The sidecar used to be part of this key, which made the `ON CONFLICT`
        dedup per-sidecar: a stray `.md` naming the same `evidence_file` (a
        Syncthing conflict copy, a manual duplicate) minted a second job for one
        binary and two workers then extracted it into two different files. A
        binary owns exactly one sidecar, so it must own exactly one job.
        """
        return "\0".join((binary_rel, media_type))

    def enqueue(self, job: MediaJob) -> int:
        binary_rel = self._relative(job.binary_path)
        sidecar_rel = self._relative(job.sidecar_path)
        key = self._key(binary_rel, job.media_type)
        now = time.time()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                conn.execute(
                    """
                    INSERT INTO jobs (
                        job_key, binary_rel, sidecar_rel, media_type,
                        do_ocr, do_clip, do_reembed, do_offload, offload_generation, do_match, state,
                        attempts, created_at, updated_at, last_error
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, NULL)
                    ON CONFLICT(job_key) DO UPDATE SET
                        do_ocr = MAX(jobs.do_ocr, excluded.do_ocr),
                        ocr_generation = jobs.ocr_generation + excluded.do_ocr,
                        do_clip = MAX(jobs.do_clip, excluded.do_clip),
                        do_reembed = MAX(jobs.do_reembed, excluded.do_reembed),
                        do_match = MAX(jobs.do_match, excluded.do_match),
                        do_offload = MAX(jobs.do_offload, excluded.do_offload),
                        offload_generation = jobs.offload_generation + excluded.do_offload,
                        updated_at = excluded.updated_at
                    """,
                    (
                        key,
                        binary_rel,
                        sidecar_rel,
                        job.media_type,
                        int(job.do_ocr),
                        int(job.do_clip),
                        int(job.do_reembed),
                        int(job.do_offload),
                        int(job.do_offload),
                        int(job.do_match),
                        now,
                        now,
                    ),
                )
                row = conn.execute("SELECT id FROM jobs WHERE job_key = ?", (key,)).fetchone()
                return int(row[0])
        finally:
            conn.close()

    def enqueue_preview(self, binary: Path, sidecar: Path, sha256: str) -> None:
        self.enqueue_previews(((binary, sidecar, sha256),))

    def enqueue_previews(
        self, candidates: Sequence[tuple[Path, Path, str]], *, rebuild: Mapping[Path, tuple[int, int]] | None = None,
    ) -> None:
        """Admit one preview per original. A rebuild must match the observed receipt."""
        observed = rebuild or {}
        now = time.time()
        rows = []
        for binary, sidecar, sha256 in candidates:
            relative = self._relative(binary)
            rows.append((self._key(relative, PREVIEW_MEDIA_TYPE), relative, self._relative(sidecar),
                         PREVIEW_MEDIA_TYPE, sha256, now, now, *observed.get(binary, (None, None))))
        with contextlib.closing(self._connect()) as conn, conn:
            conn.executemany(
                """
                INSERT INTO jobs (
                    job_key, binary_rel, sidecar_rel, media_type, preview_sha256, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_key) DO UPDATE SET
                    sidecar_rel = excluded.sidecar_rel, preview_sha256 = excluded.preview_sha256,
                    state = 'pending', attempts = 0, claim_revision = jobs.claim_revision + 1,
                    pinned = 0, hydrated = 0, object_key = NULL, retry_at = NULL, last_error = NULL,
                    preview_finish_error = NULL, preview_receipt_id = NULL, returns = 0, updated_at = excluded.updated_at
                WHERE jobs.preview_sha256 IS NOT excluded.preview_sha256 OR jobs.sidecar_rel != excluded.sidecar_rel
                    OR (jobs.id = ? AND jobs.claim_revision = ?
                        AND jobs.state = 'completed' AND jobs.last_error IS NULL)
                """,
                rows,
            )

    def recoverable_preview_demands(
        self, candidates: Sequence[tuple[Path, Path, str]], *, missing_record: Callable[[str], bool],
    ) -> tuple[list[tuple[Path, Path, str]], dict[Path, tuple[int, int]]]:
        """Select unqueued demand and fence successful receipts whose records are missing."""
        keys = [self._key(self._relative(binary), PREVIEW_MEDIA_TYPE) for binary, _, _ in candidates]
        if not keys:
            return [], {}
        with contextlib.closing(self._connect(readonly=True)) as conn:
            known = {
                row["job_key"]: row
                for row in conn.execute(
                    f"SELECT * FROM jobs WHERE job_key IN ({','.join('?' * len(keys))})",
                    keys,
                )
            }
        recoverable = []
        observed = {}
        for key, item in zip(keys, candidates, strict=True):
            binary, sidecar, digest = item
            row = known.get(key)
            if row is None or (row["sidecar_rel"], row["preview_sha256"]) != (self._relative(sidecar), digest):
                recoverable.append(item)
            elif row["state"] == COMPLETED and row["last_error"] is None and missing_record(row["binary_rel"]):
                observed[binary] = row["id"], row["claim_revision"]
                recoverable.append(item)
        return recoverable, observed

    @staticmethod
    def _current_preview_claim(conn: sqlite3.Connection, job: MediaJob) -> bool:
        return conn.execute(
            "SELECT 1 FROM jobs WHERE id = ? AND claim_revision = ? AND state = 'running' AND preview_sha256 = ?",
            (job.id, job.claim_revision, job.preview_sha256),
        ).fetchone() is not None

    def preview_claimed(self, job: MediaJob) -> bool:
        with contextlib.closing(self._connect(readonly=True)) as conn:
            return self._current_preview_claim(conn, job)

    def publish_preview(self, job: MediaJob, install: Callable[[], bool]) -> bool:
        """Keep the generation current through its guarded atomic record replacement."""
        with contextlib.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            return self._current_preview_claim(conn, job) and bool(install())

    def finish_preview(self, job: MediaJob, *, error: str | None = None, recover_install: bool = True) -> None:
        """Retain the outcome. Only an uncertain install can be recovered from its record."""
        if error is not None and recover_install:
            from . import media_previews
            from .cli_ops import OpError

            try:
                if media_previews.confirm_install(self.vault_root, job):
                    error = None
            except (OSError, OpError) as refusal:
                if isinstance(refusal, OpError) and refusal.code not in _TRANSIENT_OPERATION_CODES:
                    raise
                self.defer_preview_acknowledgement(job, error)
                return
        with contextlib.closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE jobs SET state = ?, pinned = 0, hydrated = 0, object_key = NULL, retry_at = NULL, "
                "preview_finish_error = NULL, last_error = ?, updated_at = ? "
                "WHERE id = ? AND claim_revision = ? AND state = 'running' AND media_type = ?",
                (COMPLETED, error, time.time(), job.id, job.claim_revision, PREVIEW_MEDIA_TYPE),
            )

    def defer_preview_acknowledgement(self, job: MediaJob, error: str) -> None:
        """Retry an unresolved receipt without spending an attempt or pinning the original."""
        self.return_for_retry(job, "preview acknowledgement pending", preview_finish_error=job.preview_finish_error or error)

    def retry_preview(self, job: MediaJob) -> None:
        """Spend a busy publication attempt and release its pin before the next claim."""
        if job.attempts >= MAX_PREVIEW_ATTEMPTS:
            self.finish_preview(job, error="preview retry limit reached")
            return
        now = time.time()
        with contextlib.closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE jobs SET state = 'pending', pinned = 0, hydrated = 0, object_key = NULL, "
                "retry_at = ?, updated_at = ? WHERE id = ? AND claim_revision = ? AND state = 'running' AND media_type = ?",
                (now + RETRY_FIRST_SECONDS * (2 ** (job.attempts - 1)), now, job.id, job.claim_revision, PREVIEW_MEDIA_TYPE),
            )

    def complete_offload(self, job: MediaJob) -> bool:
        """Acknowledge exactly this claim's offload demand, never a newer one."""
        conn = self._connect()
        try:
            with conn:
                return conn.execute(
                    "UPDATE jobs SET do_offload = 0 WHERE id = ? AND claim_revision = ? "
                    "AND offload_generation = ?",
                    (job.id, job.claim_revision, job.offload_generation),
                ).rowcount == 1
        finally:
            conn.close()

    def rearm_offload(self, job: MediaJob, *, explicit: bool = False) -> bool:
        """Return a failed or blocked attempt's retained offload demand to the queue.

        The row waits before its next claim, from `RETRY_FIRST_SECONDS` doubling to `RETRY_LIMIT_SECONDS`,
        so a scan that arms every failed offload again never lets them crowd out the other stages. The
        row keeps its last error while it waits, so the reason shows. `explicit` (a person's retry) skips
        the wait and clears the error.
        """
        conn = self._connect()
        try:
            now = time.time()
            with conn:
                return conn.execute(
                    "UPDATE jobs SET state = 'pending', blocked_reason = NULL, blocked_context = NULL, "
                    "updated_at = ?, last_error = CASE WHEN ? THEN NULL ELSE last_error END, "
                    "returns = CASE WHEN ? THEN 0 ELSE returns + 1 END, "
                    f"retry_at = ? + CASE WHEN ? THEN 0 ELSE {_RETRY_WAIT_SQL} END "
                    "WHERE id = ? AND claim_revision = ? "
                    f"AND do_offload = 1 AND state IN ({','.join('?' for _state in REARMABLE_OFFLOAD_STATES)}) "
                    "AND NOT EXISTS (SELECT 1 FROM media_job_results WHERE media_job_results.job_id = jobs.id)",
                    (now, int(explicit), int(explicit), now, int(explicit), job.id, job.claim_revision,
                     *REARMABLE_OFFLOAD_STATES),
                ).rowcount == 1
        finally:
            conn.close()

    def discard(self, job: MediaJob) -> int:
        """Discard obsolete processing while preserving independent offload demand."""
        match = "id = ? AND claim_revision = ?" if job.id is not None else "job_key = ?"
        params = ((job.id, job.claim_revision) if job.id is not None
                  else (self._key(self._relative(job.binary_path), job.media_type),))
        conn = self._connect()
        try:
            with conn:
                deleted = conn.execute("DELETE FROM jobs WHERE " + match + " AND do_offload = 0", params).rowcount
                kept = conn.execute(
                    "UPDATE jobs SET do_ocr = 0, do_clip = 0, do_reembed = 0, do_match = 0, "
                    "state = 'pending', last_error = NULL, blocked_reason = NULL, blocked_context = NULL "
                    "WHERE " + match + " AND do_offload = 1", params,
                ).rowcount
                return int(deleted + kept)
        finally:
            conn.close()

    def drop_completed_extraction(self, job: MediaJob) -> int:
        """Drop the extraction stage of a job whose sidecar already holds its transcript.

        A CLIP, re-embed or offload stage the job still owes stays queued, and the job leaves its
        failed state to run it. A job with nothing left goes, and a job claimed since is left alone.
        """
        conn = self._connect()
        try:
            with conn:
                return _drop_ocr_stage(conn, "id = ? AND claim_revision = ?", (job.id, job.claim_revision))
        finally:
            conn.close()

    def retire_ocr(self, binary_path: Path, media_type: str, *, superseded: bool = False) -> int:
        """Retire the OCR stage of an artifact already completed in Markdown.

        A queued CLIP or re-embed stage stays queued. A running claim, or a row
        whose result waits for the parent, is left to that result. A reprocess
        request is no leftover: the transcript is complete because it is the one
        to replace, so only its own run ends it. `superseded` says a speech result
        from elsewhere just replaced that transcript, so a queued reprocess has
        nothing left to replace and goes with the rest of the stage.
        """
        key = self._key(self._relative(binary_path), media_type)
        conn = self._connect()
        try:
            with conn:
                return _drop_ocr_stage(
                    conn,
                    "do_ocr = 1 AND (reprocess = 0 OR ?) AND job_key = ? AND state != 'running' "
                    "AND NOT EXISTS (SELECT 1 FROM media_job_results WHERE job_id = jobs.id)",
                    (int(superseded), key),
                )
        finally:
            conn.close()

    def request_extraction(
        self, job: MediaJob, language: str | None, language_mode: str | None, *, reprocess: bool
    ) -> int | None:
        """Queue an extraction with the request's language and speaker-label preferences.

        Returns the id of the row that now carries the request, or None when the row refuses it.

        With `reprocess`, the transcript is already complete: the row carries the request, so
        the worker may extract over the completed text for this run only. Without it, the
        transcript is not complete yet and the row only gains the declaration. A failed or
        blocked row of the same file starts again from pending. A claimed row, or one whose
        result waits for the parent, is already deciding the transcript, so it refuses and
        the caller asks again later.
        """
        key = self._key(self._relative(job.binary_path), job.media_type)
        now = time.time()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, state, (SELECT 1 FROM media_job_results WHERE job_id = jobs.id) "
                "AS has_result FROM jobs WHERE job_key = ?",
                (key,),
            ).fetchone()
            if row is not None and (row["state"] == RUNNING or row["has_result"]):
                conn.rollback()
                return None
            if row is None:
                row_id = conn.execute(
                    """
                    INSERT INTO jobs (
                        job_key, binary_rel, sidecar_rel, media_type, do_ocr, state, attempts,
                        ocr_generation, reprocess, language, language_mode, diarize, tracks,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 1, 'pending', 0, 1, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        key,
                        self._relative(job.binary_path),
                        self._relative(job.sidecar_path),
                        job.media_type,
                        int(reprocess),
                        language,
                        language_mode,
                        job.diarize,
                        _tracks_text(job.tracks),
                        now,
                        now,
                    ),
                ).lastrowid
            else:
                row_id = row["id"]
                conn.execute(
                    """
                    UPDATE jobs SET do_ocr = 1, reprocess = ?, language = ?, language_mode = ?,
                        diarize = COALESCE(?, diarize), tracks = COALESCE(?, tracks),
                        state = 'pending', ocr_generation = ocr_generation + 1, last_error = NULL,
                        blocked_reason = NULL, blocked_context = NULL, memory_stops = 0,
                        memory_soft_stops = 0, timeout_stops = 0, crash_stops = 0, crash_release = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (int(reprocess), language, language_mode, job.diarize, _tracks_text(job.tracks), now, row_id),
                )
            conn.commit()
            return row_id
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def claim_next(self, admit: Any = None, *, skip_media_types: Collection[str] = ()) -> MediaJob | None:
        """Claim the oldest pending job.

        `admit`, when given, sees that job before the claim and may refuse it, so a
        job the memory brakes do not admit stays pending and unclaimed.
        `skip_media_types` passes over the extraction stage of those media types (see `_next_pending_row`).
        """
        max_hydrations = _max_hydrations(self.vault_root)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = _next_pending_row(conn, max_hydrations=max_hydrations, skip_media_types=skip_media_types)
            if row is None or (admit is not None and not admit(self._row_to_job(row))):
                conn.commit()
                return None
            now = time.time()
            spend_attempt = int(row["preview_finish_error"] is None)
            receipt_id = (uuid.uuid4().hex if row["media_type"] == PREVIEW_MEDIA_TYPE and spend_attempt
                          else row["preview_receipt_id"])
            # A job that stays pinned across a slice keeps the flag from its first claim.
            # Receipt-only preview claims need no original and spend no attempt.
            changed = conn.execute(
                """
                UPDATE jobs
                SET state = 'running', attempts = attempts + ?,
                    claim_revision = claim_revision + 1,
                    preview_receipt_id = ?,
                    hydrated = CASE WHEN pinned = 1 THEN hydrated ELSE ? END, pinned = ?,
                    object_key = CASE WHEN pinned = 1 THEN object_key ELSE NULL END,
                    updated_at = ?, last_error = NULL
                WHERE id = ? AND state = 'pending'
                """,
                (spend_attempt, receipt_id, int(row["needs_hydration"]), spend_attempt, now, row["id"]),
            ).rowcount
            conn.commit()
            if changed != 1:
                return None
            return self._row_to_job(
                {
                    **dict(row),
                    "state": RUNNING,
                    "attempts": row["attempts"] + spend_attempt,
                    "claim_revision": row["claim_revision"] + 1,
                    "preview_receipt_id": receipt_id,
                }
            )
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def bind_original(self, job: MediaJob, object_key: str) -> bool:
        """Bind a current claim to its first acquired bytes, retaining that key across slices."""
        if job.id is None:
            return True  # In-memory jobs have no durable claim to narrow.
        with closing(self._connect()) as conn, conn:
            return self.bind_claim(conn, job, object_key)

    @staticmethod
    def bind_claim(conn: sqlite3.Connection, job: MediaJob, object_key: str, *, claimed_path: str | None = None) -> bool:
        """Keep claim validation and the first custody marker in one ledger transaction."""
        return conn.execute(
            "UPDATE jobs SET object_key = ? WHERE id = ? AND claim_revision = ? "
            "AND state = 'running' AND pinned = 1 AND (object_key IS NULL OR object_key = ?) "
            "AND (? IS NULL OR binary_rel = ?)",
            (object_key, job.id, job.claim_revision, object_key, claimed_path, claimed_path),
        ).rowcount == 1

    def complete(self, job: MediaJob) -> None:
        """Clear stages this claim processed, preserving stages added mid-flight."""
        if job.id is None:
            return
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT do_ocr, do_clip, do_reembed, do_offload, do_match, state, claim_revision "
                "FROM jobs WHERE id = ?",
                (job.id,),
            ).fetchone()
            if (
                row is None
                or row["state"] != RUNNING
                or int(row["claim_revision"]) != job.claim_revision
            ):
                conn.commit()
                return
            remaining = {
                "do_ocr": bool(row["do_ocr"]) and not job.do_ocr,
                "do_clip": bool(row["do_clip"]) and not job.do_clip,
                "do_reembed": bool(row["do_reembed"]) and not job.do_reembed,
                "do_match": bool(row["do_match"]) and not job.do_match,
            }
            if any(remaining.values()) or row["do_offload"]:
                conn.execute(
                    """
                    UPDATE jobs SET do_ocr = ?, do_clip = ?, do_reembed = ?, do_match = ?,
                        reprocess = 0, language = NULL, language_mode = NULL, diarize = NULL, tracks = NULL,
                        state = 'pending', pinned = 0, returns = 0, retry_at = NULL,
                        updated_at = ?, last_error = NULL
                    WHERE id = ? AND state = 'running' AND claim_revision = ?
                    """,
                    (
                        int(remaining["do_ocr"]),
                        int(remaining["do_clip"]),
                        int(remaining["do_reembed"]),
                        int(remaining["do_match"]),
                        time.time(),
                        job.id,
                        job.claim_revision,
                    ),
                )
            else:
                conn.execute(
                    "DELETE FROM jobs WHERE id = ? AND state = 'running' AND claim_revision = ?",
                    (job.id, job.claim_revision),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def mark(
        self,
        job: MediaJob | int,
        state: str,
        error: str | None = None,
        *,
        blocked_reason: str | None = None,
        blocked_context: str | None = None,
    ) -> bool:
        if state not in STATES:
            raise ValueError(f"unknown media job state: {state}")
        job_id = job.id if isinstance(job, MediaJob) else job
        if job_id is None:
            return False
        revision_clause = ""
        state_clause = ""
        params: list[object] = [
            state, (error or "")[:1000] or None, blocked_reason, blocked_context, time.time(), job_id
        ]
        if isinstance(job, MediaJob):
            revision_clause = " AND claim_revision = ?"
            state_clause = " AND state = ?"
            params.extend((job.claim_revision, job.state))
        conn = self._connect()
        try:
            with conn:
                return conn.execute(
                    "UPDATE jobs SET state = ?, last_error = ?, blocked_reason = ?, "
                    "blocked_context = ?, updated_at = ? WHERE id = ?"
                    + revision_clause
                    + state_clause
                    + " AND NOT EXISTS (SELECT 1 FROM media_job_results "
                    "WHERE media_job_results.job_id = jobs.id)",
                    tuple(params),
                ).rowcount == 1
        finally:
            conn.close()

    def defer(self, job: MediaJob | int, *, free_hydration_slot: bool = False) -> bool:
        """Return a claimed job to pending after transient coordination refusal.

        The job keeps its pin, so its original stays on the volume and the retry hydrates nothing (D3, M4).
        `free_hydration_slot` stops the job counting against `max_hydrations`, for a wait with no known end,
        so other jobs can hydrate their originals during it.
        """
        job_id = job.id if isinstance(job, MediaJob) else job
        if job_id is None:
            return False
        revision_clause = ""
        params: list[object] = [time.time(), job_id]
        if isinstance(job, MediaJob):
            revision_clause = " AND claim_revision = ?"
            params.append(job.claim_revision)
        conn = self._connect()
        try:
            with conn:
                changed = conn.execute(
                    """
                    UPDATE jobs
                    SET state = 'pending', attempts = MAX(0, attempts - 1),
                        last_error = NULL, updated_at = ?""" + (", hydrated = 0" if free_hydration_slot else "") + """
                    WHERE id = ? AND state = 'running'""" + revision_clause,
                    tuple(params),
                ).rowcount
                return changed == 1
        finally:
            conn.close()

    def return_for_retry(
        self, job: MediaJob, reason: str | None = None, *, preview_finish_error: str | None = None,
    ) -> bool:
        """Return a claim whose hydration or preview acknowledgement could not finish.

        Hydration refusal refunds its attempt and keeps speech progress. A preview
        acknowledgement preserves the codec attempt count and resumes only the receipt.
        Both release the pin, and the row's error explains the wait until the next claim.
        """
        if job.id is None:
            return False
        conn = self._connect()
        try:
            with conn:
                now = time.time()
                return conn.execute(
                    "UPDATE jobs SET state = 'pending', attempts = MAX(0, attempts - ?), pinned = 0, "
                    f"hydrated = 0, retry_at = ? + {_RETRY_WAIT_SQL}, returns = returns + 1, "
                    "preview_finish_error = ?, last_error = ?, updated_at = ? "
                    "WHERE id = ? AND state = 'running' AND claim_revision = ?",
                    (int(preview_finish_error is None), now,
                     preview_finish_error, (reason or "")[:1000] or None, now, job.id, job.claim_revision),
                ).rowcount == 1
        finally:
            conn.close()

    def record_result(
        self,
        job: MediaJob,
        *,
        kind: str,
        sidecar_before_hash: str,
        sidecar_before_evidence_version: str | None = None,
        binary_identity: dict[str, Any],
        payload: dict[str, Any],
        terminal_state: str | None = None,
        blocked_reason: str | None = None,
        blocked_context: str | None = None,
    ) -> bool:
        """Atomically hand child computation to the parent under one claim fence."""
        if job.id is None or kind not in _RESULT_KINDS:
            return False
        if terminal_state is not None and terminal_state not in {BLOCKED, FAILED}:
            return False
        validated = _validated_result_payload(kind, payload)
        if validated is None or not _is_sha256(sidecar_before_hash):
            return False
        if sidecar_before_evidence_version is not None and not _is_sha256(sidecar_before_evidence_version):
            return False
        identity = _validated_binary_identity(binary_identity)
        if identity is None:
            return False
        payload_json = _canonical_json(validated)
        identity_json = _canonical_json(identity)
        if len(payload_json.encode("utf-8")) > _MAX_RESULT_PAYLOAD_BYTES:
            return False
        digest = _result_payload_digest(validated, encoded=payload_json)
        now = time.time()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT state, claim_revision FROM jobs WHERE id = ?", (job.id,)
            ).fetchone()
            allowed_states = {RUNNING}
            if terminal_state is not None:
                allowed_states.add(terminal_state)
            if (
                row is None
                or row["state"] not in allowed_states
                or int(row["claim_revision"]) != job.claim_revision
            ):
                conn.commit()
                return False
            if terminal_state is None:
                changed = conn.execute(
                    """
                    INSERT INTO media_job_results(
                        job_id, schema_version, claim_revision, kind, sidecar_before_hash,
                        sidecar_before_evidence_version, binary_identity_json, payload_json, payload_hash, ocr_generation,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(job_id) DO NOTHING
                    """,
                    (
                        job.id, _RESULT_SCHEMA_VERSION, job.claim_revision, kind, sidecar_before_hash,
                        sidecar_before_evidence_version, identity_json, payload_json, digest, job.ocr_generation, now, now,
                    ),
                ).rowcount
            else:
                changed = conn.execute(
                    """
                    INSERT INTO media_job_results(
                        job_id, schema_version, claim_revision, kind, sidecar_before_hash,
                        sidecar_before_evidence_version, binary_identity_json, payload_json, payload_hash, ocr_generation,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(job_id) DO NOTHING
                    """,
                    (
                        job.id, _RESULT_SCHEMA_VERSION, job.claim_revision, kind, sidecar_before_hash,
                        sidecar_before_evidence_version, identity_json, payload_json, digest, job.ocr_generation, now, now,
                    ),
                ).rowcount
                if changed:
                    changed = conn.execute(
                        """
                        UPDATE jobs SET state = ?, last_error = ?, blocked_reason = ?,
                            blocked_context = ?, updated_at = ?
                        WHERE id = ? AND state IN ('running', 'blocked', 'failed')
                            AND claim_revision = ?
                        """,
                        (
                            terminal_state,
                            str(validated.get("error") or "")[:1000] or None,
                            blocked_reason,
                            blocked_context,
                            now,
                            job.id,
                            job.claim_revision,
                        ),
                    ).rowcount
                    if changed != 1:
                        conn.rollback()
                        return False
            conn.commit()
            return changed == 1
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def record_memory_stop(
        self,
        job: MediaJob,
        *,
        kind: str,
        stop_limit: int,
        context: str,
        progress: int | None = None,
    ) -> str | None:
        """Return a memory-stopped running job to pending, refunding its attempt.

        After `stop_limit` consecutive stops the job is blocked instead: over budget
        when every stop was a hard-limit failure, memory-blocked when any was a
        pressure stop. A stop of a speech job whose `progress` moved past its last
        stop's does not count. Returns PENDING, MEMORY_BLOCKED, OVER_BUDGET, or None
        when the claim is no longer this job's.
        """
        soft = 0 if kind == media_brakes.HARD_LIMIT else 1
        blocked_error = "MemoryBlocked: waiting for memory after repeated memory stops"
        return self._record_stop(
            job,
            """
            memory_stops = memory_stops + 1,
            memory_soft_stops = memory_soft_stops + ?,
            state = CASE WHEN memory_stops + 1 >= ? THEN 'blocked' ELSE 'pending' END,
            blocked_reason = CASE WHEN memory_stops + 1 >= ? THEN
                CASE WHEN memory_soft_stops + ? = 0 THEN ? ELSE ? END
                ELSE NULL END,
            last_error = CASE WHEN memory_stops + 1 >= ? THEN
                CASE WHEN memory_soft_stops + ? = 0 THEN ? ELSE ? END
                ELSE NULL END,
            blocked_context = CASE WHEN memory_stops + 1 >= ? THEN ? ELSE NULL END
            """,
            (
                soft, stop_limit,
                stop_limit, soft, OVER_BUDGET, MEMORY_BLOCKED,
                stop_limit, soft, OVER_BUDGET_ERROR, blocked_error,
                stop_limit, context,
            ),
            progress,
        )

    def record_timeout_stop(
        self, job: MediaJob, *, stop_limit: int, context: str, progress: int | None = None
    ) -> str | None:
        """Return a job the watchdog stopped to pending, refunding its attempt.

        A watchdog stop spends the time budget, not memory, so it counts apart from
        memory stops and a memory-blocked return does not reset it. After `stop_limit`
        of them the file is over budget, with `context` naming the timeout it exceeded:
        a file costs at most `stop_limit` timeouts before it leaves the queue. A stop of
        a speech job whose `progress` moved past its last stop's does not count: a long
        recording that advances each time finishes. Returns PENDING, OVER_BUDGET, or
        None when the claim is no longer this job's.
        """
        return self._record_stop(
            job,
            """
            timeout_stops = timeout_stops + 1,
            state = CASE WHEN timeout_stops + 1 >= ? THEN 'blocked' ELSE 'pending' END,
            blocked_reason = CASE WHEN timeout_stops + 1 >= ? THEN ? ELSE NULL END,
            last_error = CASE WHEN timeout_stops + 1 >= ? THEN ? ELSE NULL END,
            blocked_context = CASE WHEN timeout_stops + 1 >= ? THEN ? ELSE NULL END
            """,
            (
                stop_limit,
                stop_limit, OVER_BUDGET,
                stop_limit, OVER_BUDGET_ERROR,
                stop_limit, context,
            ),
            progress,
        )

    def record_crash_stop(
        self,
        job: MediaJob,
        *,
        release: str,
        stop_limit: int,
        error: str,
        context: str,
        progress: int | None = None,
    ) -> str | None:
        """Return a job whose media process crashed under it to pending, refunding its attempt.

        A crash counts apart from memory and watchdog stops, over the job's life under one
        `release`: a crash under another release than the recorded one starts the count again.
        When the count reaches `stop_limit` the job is blocked as CHILD_CRASHED with the
        `crash_verdict` pair `error` and `context`, so a file that kills the process costs
        at most `stop_limit` processes and the jobs queued behind it run. A crash of a speech
        job whose `progress` moved past its last stop's does not count. Returns PENDING,
        CHILD_CRASHED, or None when the claim is no longer this job's.
        """
        count = "(CASE WHEN crash_release IS ? THEN crash_stops + 1 ELSE 1 END)"
        blocks = f"{count} >= ?"
        reached = (release, stop_limit)
        return self._record_stop(
            job,
            f"""
            crash_stops = {count}, crash_release = ?,
            state = CASE WHEN {blocks} THEN 'blocked' ELSE 'pending' END,
            blocked_reason = CASE WHEN {blocks} THEN ? ELSE NULL END,
            last_error = CASE WHEN {blocks} THEN ? ELSE NULL END,
            blocked_context = CASE WHEN {blocks} THEN ? ELSE NULL END
            """,
            (
                release, release,
                *reached,
                *reached, CHILD_CRASHED,
                *reached, error,
                *reached, context,
            ),
            progress,
        )

    def recover_crash_blocks(self, release: str, *, stop_limit: int) -> int:
        """Return to pending the CHILD_CRASHED jobs that another release blocked.

        A release can carry the fix for what killed the media process, so its first start
        tries each such file once more: the job returns with `stop_limit - 1` crashes counted
        under `release`, so one more crash under it blocks the job again. Only the crash count
        changes; the memory, watchdog and return counts stay. A job this release blocked stays
        blocked until a retry: `crash_release` names the release that blocked it.
        """
        conn = self._connect()
        try:
            with conn:
                return conn.execute(
                    "UPDATE jobs SET state = 'pending', last_error = NULL, crash_stops = ?, "
                    "crash_release = ?, blocked_reason = NULL, blocked_context = NULL, updated_at = ? "
                    "WHERE state = 'blocked' AND blocked_reason = ? AND crash_release IS NOT ? "
                    "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                    "WHERE media_job_results.job_id = jobs.id)",
                    (max(0, stop_limit - 1), release, time.time(), CHILD_CRASHED, release),
                ).rowcount
        finally:
            conn.close()

    def _record_stop(
        self,
        job: MediaJob,
        assignments: str,
        params: tuple[object, ...],
        progress: int | None,
    ) -> str | None:
        """Apply a stop's counter `assignments` to the still-claimed running job.

        Every stop refunds the job's attempt. A stop whose `progress` offset is past
        the one recorded at the job's last stop (0 when none) counts nothing and
        leaves the job pending. Returns PENDING or the blocked reason the
        stop left, or None when the claim is no longer this job's.
        """
        if job.id is None:
            return None
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute(
                "SELECT stop_offset FROM speech_progress WHERE job_id = ?", (job.id,)
            ).fetchone()
            if progress is not None and progress > (0 if previous is None else int(previous[0])):
                assignments, params = _UNCOUNTED_STOP, ()
            changed = conn.execute(
                "UPDATE jobs SET attempts = MAX(0, attempts - 1), updated_at = ?, "
                + assignments
                + " WHERE id = ? AND state = 'running' AND claim_revision = ? "
                "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                "WHERE media_job_results.job_id = jobs.id)",
                (time.time(), *params, job.id, job.claim_revision),
            ).rowcount
            if changed == 1 and progress is not None:
                conn.execute(
                    "INSERT INTO speech_progress(job_id, stop_offset) VALUES (?, ?) "
                    "ON CONFLICT(job_id) DO UPDATE SET stop_offset = excluded.stop_offset",
                    (job.id, progress),
                )
            row = conn.execute(
                "SELECT state, blocked_reason FROM jobs WHERE id = ?", (job.id,)
            ).fetchone()
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if changed != 1 or row is None:
            return None
        if row["state"] == PENDING:
            return PENDING
        return str(row["blocked_reason"])

    def running_jobs(self) -> list[MediaJob]:
        """Claimed jobs whose result the child has not handed to the parent."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE state = 'running' AND NOT EXISTS "
                "(SELECT 1 FROM media_job_results WHERE media_job_results.job_id = jobs.id) "
                "ORDER BY id"
            ).fetchall()
            return [self._row_to_job(row) for row in rows]
        finally:
            conn.close()

    def recover_memory_verdicts(self, *, lifted: Any, include_memory_blocked: bool) -> int:
        """Return memory-blocked and over-budget jobs to pending when they may now fit.

        Both return when `lifted(job, blocked_context)` reports that what their
        verdict depended on changed: the cell's limit, the budget of the engines the job
        loads, or a longer job timeout. Memory-blocked jobs also return when
        `include_memory_blocked` is set: at supervisor start, and on the periodic retry
        while memory pressure is low.
        An over-budget job returns with fresh stop counts; a memory-blocked one keeps
        its watchdog count, so the watchdog's bound per file holds across its returns.
        """
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM jobs "
                "WHERE state = 'blocked' AND blocked_reason IN (?, ?) "
                "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                "WHERE media_job_results.job_id = jobs.id) ORDER BY id",
                (MEMORY_BLOCKED, OVER_BUDGET),
            ).fetchall()
            due = [
                (int(row["id"]), row["blocked_reason"])
                for row in rows
                if lifted(self._row_to_job(row), row["blocked_context"])
                or (include_memory_blocked and row["blocked_reason"] == MEMORY_BLOCKED)
            ]
            changed = 0
            with conn:
                for job_id, reason in due:
                    changed += conn.execute(
                        "UPDATE jobs SET state = 'pending', last_error = NULL, memory_stops = 0, "
                        "memory_soft_stops = 0, "
                        "timeout_stops = CASE WHEN ? THEN 0 ELSE timeout_stops END, "
                        "blocked_reason = NULL, blocked_context = NULL, "
                        "updated_at = ? WHERE id = ? AND state = 'blocked' AND blocked_reason IS ?",
                        (reason == OVER_BUDGET, time.time(), job_id, reason),
                    ).rowcount
            return changed
        finally:
            conn.close()

    def engine_waits(self) -> list[MediaJob]:
        """Blocked jobs whose engine could not load, or that wait for a disabled one."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE state = 'blocked' AND blocked_reason IN (?, ?) "
                "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                "WHERE media_job_results.job_id = jobs.id) ORDER BY id",
                (ENGINE_UNAVAILABLE, ENGINE_DISABLED),
            ).fetchall()
            return [self._row_to_job(row) for row in rows]
        finally:
            conn.close()

    def requeue_engine_wait(self, job: MediaJob) -> bool:
        """Return a job from `engine_waits` to pending, unless it changed since."""
        conn = self._connect()
        try:
            with conn:
                return conn.execute(
                    "UPDATE jobs SET state = 'pending', last_error = NULL, blocked_reason = NULL, "
                    "blocked_context = NULL, updated_at = ? WHERE id = ? AND state = 'blocked' "
                    "AND blocked_reason IS ? AND claim_revision = ?",
                    (time.time(), job.id, job.blocked_reason, job.claim_revision),
                ).rowcount == 1
        finally:
            conn.close()

    def drop_extraction_stage(self, job: MediaJob) -> bool:
        """Remove the extraction stage of a job from `engine_waits`.

        Its media then waits with a pending sidecar and no job until reconciliation
        queues it for the enabled engine. Later stages of the same job stay queued.
        """
        conn = self._connect()
        try:
            with conn:
                return _drop_ocr_stage(
                    conn,
                    "id = ? AND reprocess = 0 AND state = 'blocked' AND blocked_reason IS ? "
                    "AND claim_revision = ?",
                    (job.id, job.blocked_reason, job.claim_revision),
                ) == 1
        finally:
            conn.close()

    def speech_waits_for_subtitles(self) -> bool:
        """Whether a subtitles job is claimable or running, or its fresh result waits to be published.

        The worker then passes over speech work and claims everything else, so a recording that arrives
        with its subtitles finds their text published when it is compared (`transcript_links`).
        """
        conn = self._connect(readonly=True)
        try:
            return _speech_waits_for_subtitles(conn)
        except sqlite3.OperationalError:
            return False  # a ledger without the result table yet holds no subtitles result
        finally:
            conn.close()

    def next_pending(self, *, skip_media_types: Collection[str] = ()) -> MediaJob | None:
        """The job `claim_next` would claim now with the same `skip_media_types`, without claiming it."""
        max_hydrations = _max_hydrations(self.vault_root)
        conn = self._connect(readonly=True)
        try:
            # A write connection migrates the ledger first; a read-only one can see it before the columns
            # that this module's migrations add. PRAGMA rows are (cid, name, ...), read by position.
            jobs = {str(row[1]) for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            cache = {str(row[1]) for row in conn.execute("PRAGMA table_info(media_cache)").fetchall()}
            migrated = "evicted" in cache and {"do_offload", "pinned", "hydrated", "retry_at"} <= jobs
            row = _next_pending_row(conn, max_hydrations=max_hydrations, migrated=migrated,
                                    has_preview_receipts="preview_finish_error" in jobs,
                                    skip_media_types=skip_media_types)
            return self._row_to_job(row) if row is not None else None
        finally:
            conn.close()

    def pending_results(
        self,
        *,
        limit: int = STATUS_JOB_LIMIT,
        keys: list[tuple[int, int]] | None = None,
        handoff: bool | None = None,
    ) -> list[MediaJobResult]:
        """The recorded results, oldest update first; `keys` (job id, claim revision) names the ones wanted.

        `handoff` narrows them to the kinds the parent completes alone (`HANDOFF_KINDS`) when True, and to
        the sidecar results that publish in a batch when False.
        """
        if isinstance(limit, bool) or limit <= 0:
            raise ValueError("media result limit must be a positive integer")
        if keys is not None and not keys:
            return []
        conditions: list[str] = []
        parameters: list[object] = []
        if keys:
            conditions.append(
                "("
                + " OR ".join(["(media_job_results.job_id = ? AND media_job_results.claim_revision = ?)"] * len(keys))
                + ")"
            )
            parameters.extend(value for key in keys for value in key)
        if handoff is not None:
            kinds = sorted(HANDOFF_KINDS)
            conditions.append(
                f"media_job_results.kind {'IN' if handoff else 'NOT IN'} ({','.join('?' for _kind in kinds)})"
            )
            parameters.extend(kinds)
        wanted = "WHERE " + " AND ".join(conditions) if conditions else ""
        conn = self._connect()
        try:
            rows = conn.execute(
                f"""
                SELECT jobs.*, media_job_results.schema_version,
                       media_job_results.claim_revision AS result_claim_revision,
                       kind, sidecar_before_hash, sidecar_before_evidence_version,
                       binary_identity_json, payload_json,
                       payload_hash, media_job_results.ocr_generation AS result_ocr_generation,
                       target_hash, target_evidence_version, target_size, receipt_revision
                FROM media_job_results JOIN jobs ON jobs.id = media_job_results.job_id
                {wanted}
                ORDER BY media_job_results.updated_at, jobs.id LIMIT ?
                """,
                (*parameters, limit),
            ).fetchall()
            results: list[MediaJobResult] = []
            for row in rows:
                result = self._row_to_result(row)
                if result is None:
                    self._discard_invalid_result(row)
                    continue
                results.append(result)
            return results
        finally:
            conn.close()

    def pending_result_keys(self, *, handoff: bool, limit: int) -> list[tuple[int, int]]:
        """The (job id, claim revision) of the oldest results of the kinds `pending_results` narrows by `handoff`.

        It reads no payload, so a caller that works through the results loads one at a time.
        """
        kinds = sorted(HANDOFF_KINDS)
        conn = self._connect()
        try:
            rows = conn.execute(
                f"""
                SELECT job_id, claim_revision FROM media_job_results
                WHERE kind {'IN' if handoff else 'NOT IN'} ({','.join('?' for _kind in kinds)})
                ORDER BY updated_at, job_id LIMIT ?
                """,
                (*kinds, limit),
            ).fetchall()
            return [(int(row[0]), int(row[1])) for row in rows]
        finally:
            conn.close()

    def pending_result_count(self) -> int:
        conn = self._connect()
        try:
            return int(conn.execute("SELECT count(*) FROM media_job_results").fetchone()[0])
        finally:
            conn.close()

    def pending_result_facts(self) -> tuple[int | None, float | None]:
        """How many finished results wait to publish (None when the read failed), and when the oldest was recorded (epoch seconds)."""
        conn = self._connect()
        try:
            return _read_publication_facts(conn)
        finally:
            conn.close()

    def has_parent_work(self) -> bool:
        """Whether the supervisor owns a result or stale blocked presentation."""
        conn = self._connect()
        try:
            if conn.execute("SELECT 1 FROM media_job_results LIMIT 1").fetchone() is not None:
                return True
            return bool(self._blocked_compute_presentations(conn, limit=1))
        finally:
            conn.close()

    def discard_result(self, result: MediaJobResult) -> bool:
        """Drop a superseded handoff without touching a newer claim."""
        conn = self._connect()
        try:
            with conn:
                return conn.execute(
                    "DELETE FROM media_job_results "
                    "WHERE job_id = ? AND claim_revision = ? AND payload_hash = ?",
                    (result.job_id, result.claim_revision, result.payload_hash),
                ).rowcount == 1
        finally:
            conn.close()

    def terminalize_result(self, result: MediaJobResult, *, state: str, error: str) -> bool:
        """Resolve an unpublishable result without changing canonical sidecar bytes."""
        if state not in {BLOCKED, FAILED}:
            raise ValueError(f"invalid terminal result state: {state}")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            expected_states = (BLOCKED, FAILED) if result.kind == "failure" else (RUNNING,)
            placeholders = ",".join("?" for _ in expected_states)
            changed = conn.execute(
                "UPDATE jobs SET state = ?, last_error = ?, blocked_reason = NULL, "
                "blocked_context = NULL, updated_at = ? "
                f"WHERE id = ? AND state IN ({placeholders}) AND claim_revision = ?",
                (
                    state,
                    error[:1000] or None,
                    time.time(),
                    result.job_id,
                    *expected_states,
                    result.claim_revision,
                ),
            ).rowcount
            if changed != 1:
                conn.rollback()
                return False
            deleted = conn.execute(
                "DELETE FROM media_job_results WHERE job_id = ? AND claim_revision = ? AND payload_hash = ?",
                (result.job_id, result.claim_revision, result.payload_hash),
            ).rowcount
            if deleted != 1:
                conn.rollback()
                return False
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def return_result_for_retry(
        self, result: MediaJobResult, reason: str, *, attempt_limit: int | None = None
    ) -> bool:
        """Drop a handed-off result and return its claim to the queue, refunding the attempt, as `return_for_retry` does.

        With `attempt_limit`, the return spends the attempt instead, and a job that has used more attempts than that
        stays as it is; this then returns False.
        """
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            changed = conn.execute(
                "UPDATE jobs SET state = 'pending', "
                "attempts = CASE WHEN ? IS NULL THEN MAX(0, attempts - 1) ELSE attempts END, pinned = 0, hydrated = 0, "
                f"retry_at = ? + {_RETRY_WAIT_SQL}, returns = returns + 1, last_error = ?, updated_at = ? "
                "WHERE id = ? AND state = 'running' AND claim_revision = ? AND (? IS NULL OR attempts <= ?)",
                (attempt_limit, now, reason[:1000] or None, now, result.job_id, result.claim_revision,
                 attempt_limit, attempt_limit),
            ).rowcount
            deleted = conn.execute(
                "DELETE FROM media_job_results WHERE job_id = ? AND claim_revision = ? AND payload_hash = ?",
                (result.job_id, result.claim_revision, result.payload_hash),
            ).rowcount
            if changed != 1 or deleted != 1:
                conn.rollback()
                return False
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def restage_as_failure(
        self,
        result: MediaJobResult,
        *,
        error: str,
        sidecar_before_hash: str,
        sidecar_before_evidence_version: str | None,
    ) -> bool:
        """Turn a result that can no longer publish into a failure that the parent shows on the page as it is now.

        A failure result keeps its own failure and its job's state. Any other result fails its running job with
        `error`, retryable. Either way the result now rests on the current page, so its publication compares against
        that page, and the page says what the ledger says. It keeps the original it was computed from: a failure of
        older bytes never reaches the page of newer ones (`media_worker.MediaWorker._stage_parent_result`).
        """
        payload = result.payload if result.kind == "failure" else {"error": error, "next_action": STALE_RESULT_ACTION}
        validated = _validated_result_payload("failure", payload)
        if (validated is None or not _is_sha256(sidecar_before_hash)
                or (sidecar_before_evidence_version is not None and not _is_sha256(sidecar_before_evidence_version))):
            return False
        payload_json = _canonical_json(validated)
        now = time.time()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if result.kind == "failure":
                job_holds = conn.execute(
                    "SELECT 1 FROM jobs WHERE id = ? AND state IN ('blocked', 'failed') AND claim_revision = ?",
                    (result.job_id, result.claim_revision),
                ).fetchone() is not None
            else:
                job_holds = conn.execute(
                    "UPDATE jobs SET state = 'failed', last_error = ?, blocked_reason = NULL, blocked_context = NULL, "
                    "updated_at = ? WHERE id = ? AND state = 'running' AND claim_revision = ?",
                    (error[:1000] or None, now, result.job_id, result.claim_revision),
                ).rowcount == 1
            restaged = job_holds and conn.execute(
                """
                UPDATE media_job_results SET kind = 'failure', sidecar_before_hash = ?,
                    sidecar_before_evidence_version = ?, payload_json = ?, payload_hash = ?,
                    target_hash = NULL, target_size = NULL, target_evidence_version = NULL, receipt_revision = NULL,
                    updated_at = ?
                WHERE job_id = ? AND claim_revision = ? AND payload_hash = ?
                """,
                (sidecar_before_hash, sidecar_before_evidence_version, payload_json,
                 _result_payload_digest(validated, encoded=payload_json), now,
                 result.job_id, result.claim_revision, result.payload_hash),
            ).rowcount == 1
            if not restaged:
                conn.rollback()
                return False
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def persist_prepared_result(
        self, result: MediaJobResult, *, target_hash: str, target_size: int, receipt_revision: int,
        target_evidence_version: str | None = None,
    ) -> bool:
        if not _is_sha256(target_hash) or target_size < 0 or receipt_revision <= 0:
            return False
        if target_evidence_version is not None and not _is_sha256(target_evidence_version):
            return False
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                    """
                    UPDATE media_job_results SET target_hash = ?, target_size = ?,
                        target_evidence_version = ?, receipt_revision = ?, updated_at = ?
                    WHERE job_id = ? AND claim_revision = ? AND payload_hash = ?
                      AND EXISTS (
                          SELECT 1 FROM jobs
                          WHERE jobs.id = media_job_results.job_id
                            AND jobs.claim_revision = media_job_results.claim_revision
                            AND (
                                (media_job_results.kind IN ('extraction', 'pending')
                                    AND jobs.state = 'running')
                                OR (media_job_results.kind = 'failure'
                                    AND jobs.state IN ('blocked', 'failed'))
                            )
                      )
                    """,
                    (target_hash, target_size, target_evidence_version, receipt_revision, time.time(), result.job_id,
                     result.claim_revision, result.payload_hash),
                ).rowcount
            if changed != 1:
                conn.rollback()
                return False
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def finalize_result(
        self,
        result: MediaJobResult,
        *,
        requeue_remaining: bool,
        keep_ocr: bool = False,
        ocr_complete: bool = False,
        queue_match: bool = False,
        retry_reason: str | None = None,
    ) -> bool:
        """CAS-remove a published result, retaining only stages the child did not own.

        `ocr_complete` says the sidecar already holds a completed transcript, so
        no OCR stage is kept whatever the result or its generation. A scene-frames result ends the
        claim's CLIP stage, and comes after its OCR stage like an extraction result does.
        `queue_match` queues the comparison of the published text in this same transaction, so a
        published text is never left without it (`transcript_links`); a links result ends that stage.
        `retry_reason` says the kept stages run again because this result could not end them: the job waits out the
        retry wait, as `return_result_for_retry` sets it, and keeps the attempt it spent (`STALE_RESULT_RETURNS`).
        """
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT do_ocr, do_clip, do_reembed, do_offload, do_match, state, claim_revision, ocr_generation "
                "FROM jobs WHERE id = ?",
                (result.job_id,),
            ).fetchone()
            allowed_states = {RUNNING}
            if requeue_remaining and result.kind == "failure":
                allowed_states.update({BLOCKED, FAILED})
            if (
                row is None
                or int(row["claim_revision"]) != result.claim_revision
                or row["state"] not in (allowed_states if requeue_remaining else {BLOCKED, FAILED})
            ):
                conn.rollback()
                return False
            if requeue_remaining:
                remaining_ocr = (
                    0
                    if ocr_complete
                    else int(row["do_ocr"])
                    if keep_ocr
                    or result.kind not in _OCR_RAN_KINDS
                    or int(row["ocr_generation"]) > result.ocr_generation
                    else 0
                )
                state_placeholders = ",".join("?" for _ in allowed_states)
                remaining_clip = 0 if result.kind == "scene_frames" else int(row["do_clip"])
                remaining_match = 1 if queue_match else 0 if result.kind == "links" else int(row["do_match"])
                if remaining_ocr or remaining_clip or remaining_match or row["do_reembed"] or row["do_offload"]:
                    delete_job = False
                    # A published extraction consumes its request. Pending extraction keeps it.
                    keep_request = bool(remaining_ocr) and result.kind != "extraction"
                    changed = conn.execute(
                        """
                        UPDATE jobs SET do_ocr = ?, do_clip = ?, do_match = ?, state = 'pending', pinned = 0,
                            returns = CASE WHEN ? IS NULL THEN 0 ELSE returns + 1 END,
                            retry_at = CASE WHEN ? IS NULL THEN NULL ELSE ? + """ + _RETRY_WAIT_SQL + """ END,
                            last_error = ?,
                            reprocess = CASE WHEN ? THEN reprocess ELSE 0 END,
                            language = CASE WHEN ? THEN language ELSE NULL END,
                            language_mode = CASE WHEN ? THEN language_mode ELSE NULL END,
                            diarize = CASE WHEN ? THEN diarize ELSE NULL END,
                            tracks = CASE WHEN ? THEN tracks ELSE NULL END,
                            updated_at = ? WHERE id = ? AND state IN (""" + state_placeholders + """)
                            AND claim_revision = ?
                        """,
                        (
                            remaining_ocr,
                            remaining_clip,
                            remaining_match,
                            retry_reason,
                            retry_reason,
                            time.time(),
                            retry_reason[:1000] if retry_reason else None,
                            keep_request,
                            keep_request,
                            keep_request,
                            keep_request,
                            keep_request,
                            time.time(),
                            result.job_id,
                            *allowed_states,
                            result.claim_revision,
                        ),
                    ).rowcount
                else:
                    delete_job = True
                    changed = conn.execute(
                        "DELETE FROM jobs WHERE id = ? AND state IN ("
                        + state_placeholders
                        + ") AND claim_revision = ?",
                        (result.job_id, *allowed_states, result.claim_revision),
                    ).rowcount
            else:
                delete_job = False
                changed = conn.execute(
                    "UPDATE jobs SET updated_at = ? WHERE id = ? AND claim_revision = ? "
                    "AND state IN ('blocked', 'failed')",
                    (time.time(), result.job_id, result.claim_revision),
                ).rowcount
            if changed != 1:
                conn.rollback()
                return False
            if not delete_job:
                deleted = conn.execute(
                    "DELETE FROM media_job_results WHERE job_id = ? AND claim_revision = ? AND payload_hash = ?",
                    (result.job_id, result.claim_revision, result.payload_hash),
                ).rowcount
                if deleted != 1:
                    conn.rollback()
                    return False
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def defer_sharing_violation(self, job: MediaJob | int, error: str) -> bool:
        """Requeue a bounded sharing retry without refunding the claimed attempt."""
        job_id = job.id if isinstance(job, MediaJob) else job
        if job_id is None:
            return False
        revision_clause = ""
        params: list[object] = [error[:1000], time.time(), job_id, MAX_SHARING_ATTEMPTS]
        if isinstance(job, MediaJob):
            revision_clause = " AND claim_revision = ?"
            params.append(job.claim_revision)
        conn = self._connect()
        try:
            with conn:
                changed = conn.execute(
                    """
                    UPDATE jobs
                    SET state = 'pending', last_error = ?, updated_at = ?
                    WHERE id = ? AND state = 'running' AND attempts < ?""" + revision_clause,
                    tuple(params),
                ).rowcount
                return changed == 1
        finally:
            conn.close()

    def get(self, job_id: int) -> MediaJob | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_job(row) if row is not None else None
        finally:
            conn.close()

    def get_by_binary(
        self, binary_path: Path, *, media_type: str | None = None, readonly: bool = False,
    ) -> MediaJob | None:
        """Return processing work, or the exact requested queue kind, for a binary."""
        binary_rel = self._relative(binary_path)
        conn = self._connect(readonly=readonly)
        try:
            if media_type is None:
                row = conn.execute(
                    f"SELECT * FROM jobs WHERE binary_rel = ? AND {_ORDINARY_JOB} AND media_type != ? ORDER BY id LIMIT 1",
                    (binary_rel, OFFLOAD_MEDIA_TYPE),
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM jobs WHERE job_key = ?", (self._key(binary_rel, media_type),)).fetchone()
            return self._row_to_job(row) if row is not None else None
        finally:
            conn.close()

    def has_binary(self, binary_path: Path) -> bool:
        """Whether the ledger has processing work for this exact vault-relative binary."""
        return self.get_by_binary(binary_path) is not None

    def has_pending_ocr(self, binary_path: Path) -> bool:
        """Whether the ledger still holds an OCR stage for this exact binary."""
        binary_rel = self._relative(binary_path)
        conn = self._connect()
        try:
            return conn.execute(
                "SELECT 1 FROM jobs WHERE binary_rel = ? AND do_ocr = 1 LIMIT 1",
                (binary_rel,),
            ).fetchone() is not None
        finally:
            conn.close()

    def explicit_speech_requests(self, binary_paths: Collection[Path]) -> set[Path]:
        """Find files in a backfill batch whose extraction choice belongs to the queue."""
        paths = []
        for path in binary_paths:
            try:
                paths.append(self._relative(path))
            except (OSError, ValueError):
                continue
        if not paths:
            return set()
        path_slots = ",".join("?" for _ in paths)
        speech_kinds = tuple(sorted(media_engines.SPEECH_KINDS))
        kind_slots = ",".join("?" for _ in speech_kinds)
        with contextlib.closing(self._connect(readonly=True)) as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
            # These are the only request fields in the ledger schema. An older ledger may omit them.
            flags = {"reprocess": "reprocess = 1", "diarize": "diarize IS NOT NULL", "tracks": "tracks IS NOT NULL",
                     "language": "language IS NOT NULL", "language_mode": "language_mode IS NOT NULL"}
            request = " OR ".join(test for field, test in flags.items() if field in columns)
            if not request:
                return set()
            rows = conn.execute(
                f"SELECT binary_rel FROM jobs WHERE binary_rel IN ({path_slots}) "
                f"AND media_type IN ({kind_slots}) AND do_ocr = 1 AND ({request})",
                [*paths, *speech_kinds],
            )
            return {self.vault_root / row["binary_rel"] for row in rows}

    def discovery_cursor(self) -> str | None:
        """Return the last vault-relative binary examined by bounded discovery."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = ?",
                (DISCOVERY_CURSOR_KEY,),
            ).fetchone()
            return str(row[0]) if row is not None else None
        finally:
            conn.close()

    def set_discovery_cursor(self, binary_path: Path) -> None:
        """Durably advance bounded discovery to an exact vault-relative path."""
        cursor = self._relative(binary_path)
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO meta(key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (DISCOVERY_CURSOR_KEY, cursor),
                )
        finally:
            conn.close()

    def offload_scan_cursor(self) -> str:
        """The last projected binding that the bounded offload scan examined; empty where a pass starts over."""
        if not self.path.exists():
            return ""
        conn = self._connect(readonly=True)
        try:
            return str((_read_meta_json(conn, OFFLOAD_SCAN_CURSOR_KEY) or {}).get("after", ""))
        finally:
            conn.close()

    def set_offload_scan_cursor(self, after: str) -> None:
        """Durably move the bounded offload scan to a vault-relative path; empty starts the next pass over."""
        conn = self._connect()
        try:
            with conn:
                self._set_meta_json(conn, OFFLOAD_SCAN_CURSOR_KEY, {"after": after})
        finally:
            conn.close()

    def note_gpu_wait(self, reason: str) -> None:
        """Record that speech work waits for a busy GPU; `since` keeps the start of an unbroken wait."""
        now = time.time()
        conn = self._connect()
        try:
            with conn:
                row = conn.execute("SELECT value FROM meta WHERE key = ?", (GPU_WAIT_KEY,)).fetchone()
                since = now
                if row is not None:
                    with contextlib.suppress(ValueError, KeyError, TypeError):
                        since = float(json.loads(row[0])["since"])
                self._set_meta_json(conn, GPU_WAIT_KEY, {"reason": reason, "since": since, "checked_at": now})
        finally:
            conn.close()

    def clear_gpu_wait(self) -> None:
        """End the record of a GPU wait; a no-op that writes nothing when none is recorded."""
        self._clear_meta(GPU_WAIT_KEY)

    def gpu_waiting(self) -> bool:
        """Whether speech work waits for a busy GPU now, so that the worker claims no speech job."""
        conn = self._connect(readonly=True)
        try:
            return _read_meta_json(conn, GPU_WAIT_KEY) is not None
        finally:
            conn.close()

    def _scene_row(self, conn: sqlite3.Connection, binary_rel: str, **values: object) -> None:
        columns = ", ".join(values)
        updates = ", ".join(f"{column} = excluded.{column}" for column in values)
        conn.execute(
            f"INSERT INTO scene_redetection (binary_rel, {columns}, updated_at) "
            f"VALUES (?, {', '.join('?' for _ in values)}, ?) "
            f"ON CONFLICT(binary_rel) DO UPDATE SET {updates}, updated_at = excluded.updated_at",
            (binary_rel, *values.values(), time.time()),
        )

    def record_scene_verdict(self, binary_rel: str, page_sha256: str | None) -> None:
        """Record "needs re-detection" for the video bytes its page names: a rebuild missed a stored time."""
        conn = self._connect()
        try:
            with conn:
                self._scene_row(conn, binary_rel, verdict_sha256=page_sha256 or "")
        finally:
            conn.close()

    def clear_scene_verdict(self, binary_rel: str) -> None:
        """Drop the verdict: the video's frames were detected again, or its bytes changed."""
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "UPDATE scene_redetection SET verdict_sha256 = NULL, updated_at = ? "
                    "WHERE binary_rel = ? AND verdict_sha256 IS NOT NULL",
                    (time.time(), binary_rel),
                )
        finally:
            conn.close()

    def request_redetection(
        self, binary_rel: str, window: SceneWindow | None = None, *, bound: int | None = None
    ) -> None:
        """Record an owner's request to re-detect the video's scenes; its next picture job runs it.

        Each request counts up `request`, so a run that read an earlier count leaves this one waiting
        (`finish_redetection`). A new request ends the failed state of an earlier one. `window` makes it
        a deeper pass (D15), and `bound` is the most frames its reply said it can add; a plain request
        clears the range. Either zeroes the progress counts.
        """
        start, end, gap = window if window is not None else (None, None, None)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                row = conn.execute("SELECT report FROM scene_redetection WHERE binary_rel = ?", (binary_rel,)).fetchone()
                report = _with_running(row["report"] if row is not None else None, {"bound": bound} if window else None)
                conn.execute(
                    "INSERT INTO scene_redetection (binary_rel, requested, request_seq, start_ms, end_ms, max_gap_ms, "
                    "report, updated_at) VALUES (?, 1, 1, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(binary_rel) DO UPDATE SET requested = 1, request_seq = request_seq + 1, "
                    "failed_sha256 = NULL, start_ms = excluded.start_ms, end_ms = excluded.end_ms, "
                    "max_gap_ms = excluded.max_gap_ms, encoded = 0, committed = 0, report = excluded.report, "
                    "updated_at = excluded.updated_at",
                    (binary_rel, start, end, gap, report, time.time()),
                )
        finally:
            conn.close()

    def record_pass_progress(
        self, binary_rel: str, request: int, *, encoded: int, committed: int, step: str | None = None,
        started_at: float | None = None,
    ) -> None:
        """Write a running deeper pass's counts after a batch (D15), and its step and start when they change.

        Only the request that the job read takes them, so a request made since keeps its zeroed counts.
        The step and start sit under the report's `running` key until the pass's report replaces it.
        """
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                row = conn.execute(
                    "SELECT report FROM scene_redetection WHERE binary_rel = ? AND request_seq = ?", (binary_rel, request)
                ).fetchone()
                if row is None:
                    return
                report = row["report"]
                if step is not None or started_at is not None:
                    running = dict(_report_of(report).get("running") or {})
                    running.update({key: value for key, value in (("step", step), ("started_at", started_at))
                                    if value is not None})
                    report = _with_running(report, running)
                conn.execute(
                    "UPDATE scene_redetection SET encoded = ?, committed = ?, report = ?, updated_at = ? "
                    "WHERE binary_rel = ? AND request_seq = ?",
                    (encoded, committed, report, time.time(), binary_rel, request),
                )
        finally:
            conn.close()

    def median_redetection_seconds(self) -> float | None:
        """The median time of the install's recorded re-detections and deeper passes; None when it has none."""
        conn = self._connect(readonly=True)
        try:
            rows = conn.execute(
                "SELECT json_extract(report, '$.seconds') AS seconds FROM scene_redetection "
                "WHERE json_valid(report) AND json_extract(report, '$.seconds') IS NOT NULL"
            ).fetchall()
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()
        values = sorted(float(row["seconds"]) for row in rows)
        return statistics.median(values) if values else None

    def jobs_ahead(self, job_id: int) -> int:
        """How many pending or running jobs a worker takes before this one."""
        conn = self._connect(readonly=True)
        try:
            return int(conn.execute(
                "SELECT count(*) FROM jobs WHERE id < ? AND state IN ('pending', 'running')", (job_id,)
            ).fetchone()[0])
        finally:
            conn.close()

    def finish_redetection(self, binary_rel: str, report: dict[str, Any], request: int) -> None:
        """End a re-detection with its report; it clears the verdict, and the request that the run read.

        `request` is the count the run read (`scene_state`). A request made since then stays waiting.
        """
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "UPDATE scene_redetection SET requested = CASE WHEN request_seq = ? THEN 0 ELSE requested END, "
                    "verdict_sha256 = NULL, failed_sha256 = NULL, report = ?, updated_at = ? WHERE binary_rel = ?",
                    (request, json.dumps(report, ensure_ascii=False, sort_keys=True), time.time(), binary_rel),
                )
        finally:
            conn.close()

    def fail_redetection(
        self, binary_rel: str, report: dict[str, Any], page_sha256: str | None, request: int
    ) -> bool:
        """End the waiting re-detection that its job read and could not finish; False when none waited.

        `status` reports it failed, with the report's reason, until a new request or new bytes
        (`settle_scene_state`); the startup scan does not queue it again. A request made since the
        run read `request` stays waiting, and so does the verdict, since the failed run settled nothing.
        """
        conn = self._connect()
        try:
            with conn:
                cursor = conn.execute(
                    "UPDATE scene_redetection SET requested = 0, failed_sha256 = ?, report = ?, updated_at = ? "
                    "WHERE binary_rel = ? AND requested = 1 AND request_seq = ?",
                    (
                        page_sha256 or "",
                        json.dumps(report, ensure_ascii=False, sort_keys=True),
                        time.time(),
                        binary_rel,
                        request,
                    ),
                )
        finally:
            conn.close()
        return cursor.rowcount > 0

    def settle_scene_state(self, binary_rel: str, page_sha256: str | None) -> dict[str, Any] | None:
        """The video's scene state once a verdict or a failed re-detection of other bytes is dropped.

        Each names the hash that the video's page recorded when it was stored; a page that records
        other bytes now has new bytes, which neither describes (D5, D6). Writes only when one is dropped.
        """
        state = self.scene_state(binary_rel)
        current = page_sha256 or ""
        if state is None or all(value in (None, current) for value in (state["verdict_sha256"], state["failed_sha256"])):
            return state
        conn = self._connect()
        try:
            with conn:
                # SQLite reads every right-hand side before it assigns, so `report` sees the old failure hash.
                conn.execute(
                    "UPDATE scene_redetection SET "
                    "verdict_sha256 = CASE WHEN verdict_sha256 = ? THEN verdict_sha256 END, "
                    "report = CASE WHEN failed_sha256 IS NULL OR failed_sha256 = ? THEN report END, "
                    "failed_sha256 = CASE WHEN failed_sha256 = ? THEN failed_sha256 END, "
                    "updated_at = ? WHERE binary_rel = ?",
                    (current, current, current, time.time(), binary_rel),
                )
        finally:
            conn.close()
        return self.scene_state(binary_rel)

    def drop_scene_state(self, binary_rels: Sequence[str]) -> None:
        """Forget the scene state of videos that left these paths: no job can run a request for them."""
        if not binary_rels:
            return
        conn = self._connect()
        try:
            with conn:
                conn.executemany(
                    "DELETE FROM scene_redetection WHERE binary_rel = ?", [(rel,) for rel in binary_rels]
                )
        finally:
            conn.close()

    def scene_state(self, binary_rel: str) -> dict[str, Any] | None:
        """The video's verdict hash, whether a re-detection waits and the count of requests made, its
        last report and the page hash a failed one ran on; None when none."""
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                "SELECT * FROM scene_redetection WHERE binary_rel = ?", (binary_rel,)
            ).fetchone()
        except sqlite3.OperationalError:
            row = None  # a store from before the table, opened read-only, holds no scene state
        finally:
            conn.close()
        if row is None:
            return None
        keys = row.keys()
        window = _window_of(row)
        return {
            "verdict_sha256": row["verdict_sha256"],
            "requested": bool(row["requested"]),
            "request": int(row["request_seq"]),
            "report": json.loads(row["report"]) if row["report"] else None,
            "failed_sha256": row["failed_sha256"],
            "window": window,
            "encoded": int(row["encoded"]) if "encoded" in keys else 0,
            "committed": int(row["committed"]) if "committed" in keys else 0,
        }

    def scene_summary(self) -> dict[str, int] | None:
        """How many videos hold the rebuild's verdict "needs re-detection", how many re-detections a job will
        run, how many wait on a stopped job and how many failed; None when none.

        Counts only: the paths are exact-path facts, which `status` reports per video. It also names a frame
        without its JPEG, which this summary does not count: finding one reads every frame page of a video.
        One query joins each request to its video's job row (`_REDETECTION_RUNS_SQL`).
        """
        conn = self._connect(readonly=True)
        try:
            count, queued, waiting, failed = conn.execute(
                "SELECT count(r.verdict_sha256), "
                f"coalesce(sum(r.requested = 1 AND {_REDETECTION_RUNS_SQL}), 0), "
                f"coalesce(sum(r.requested = 1 AND NOT {_REDETECTION_RUNS_SQL}), 0), "
                "count(r.failed_sha256) FROM scene_redetection AS r "
                "LEFT JOIN jobs AS j ON j.job_key = r.binary_rel || char(0) || ?",
                (_SCENE_MEDIA_TYPE,),
            ).fetchone()
        except sqlite3.OperationalError:
            return None  # a store from before the table holds no scene state
        finally:
            conn.close()
        if not count and not queued and not waiting and not failed:
            return None
        return {
            "needs_redetection_count": int(count),
            "redetection_queued_count": int(queued),
            "redetection_waiting_count": int(waiting),
            "redetection_failed_count": int(failed),
        }

    def redetection(self, binary_rel: str) -> dict[str, Any] | None:
        """The state of the video's waiting re-detection as `status` reports it; None when none waits.

        "queued" while a worker will run it (`_REDETECTION_RUNS_SQL`). Otherwise "waiting", with the job
        row's state, error and next action as `status` names them for the job; with no row, or a row that
        ends without the picture stage, the step is to ask again. The request stays stored either way, so
        the job runs it once the owner clears the row.
        """
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                f"SELECT j.*, j.id AS job_id, {_REDETECTION_RUNS_SQL} AS runs FROM scene_redetection AS r "
                "LEFT JOIN jobs AS j ON j.job_key = ? WHERE r.binary_rel = ? AND r.requested = 1",
                (self._key(binary_rel, _SCENE_MEDIA_TYPE), binary_rel),
            ).fetchone()
            # Read apart, so a store that a read-only open has not migrated yet reads as a plain request.
            request = conn.execute("SELECT * FROM scene_redetection WHERE binary_rel = ?", (binary_rel,)).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        if row["runs"]:
            # The job id and a pass's range let a request made meanwhile name the job it waits for (D15).
            return {"state": "queued", "job_id": row["job_id"], "window": _window_of(request)}
        if row["job_id"] is None:
            return {"state": "waiting", "job_state": None, "error": None, "next_action": _ASK_AGAIN}
        shown = _status_job(row)
        if shown["state"] not in (FAILED, BLOCKED):
            # The row runs without the picture stage, and the request's one requeue is spent.
            return {"state": "waiting", "job_state": shown["state"], "error": None, "next_action": _ASK_AGAIN}
        return {"state": "waiting", "job_state": shown["state"], "error": shown["error"], "next_action": shown["next_action"]}

    def scene_verdicts(self) -> dict[str, str]:
        """Each video with the "needs re-detection" verdict → the page hash the verdict names."""
        conn = self._connect(readonly=True)
        try:
            rows = conn.execute(
                "SELECT binary_rel, verdict_sha256 FROM scene_redetection WHERE verdict_sha256 IS NOT NULL"
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
        finally:
            conn.close()
        return {str(row["binary_rel"]): str(row["verdict_sha256"]) for row in rows}

    def requested_redetections(self) -> list[str]:
        """The videos whose re-detection was asked for and has not finished."""
        conn = self._connect(readonly=True)
        try:
            rows = conn.execute(
                "SELECT binary_rel FROM scene_redetection WHERE requested = 1 ORDER BY binary_rel"
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()
        return [str(row["binary_rel"]) for row in rows]

    def requeue_waiting_redetection(self, binary_path: Path, media_type: str, *, live_jobs: bool = True) -> bool:
        """Whether a settled claim queues the video's picture stage again for its waiting re-detection (D6).

        True at most once for each request, so a job that cannot run it never loops. With `live_jobs`, a
        pending or running picture stage of the video, or a result that the parent has yet to settle,
        runs the request, so this is False. An inline worker passes False: it never claims these rows.
        """
        binary_rel = self._relative(binary_path)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT requested, request_seq, requeued_seq FROM scene_redetection WHERE binary_rel = ?", (binary_rel,)
            ).fetchone()
            if row is None or not row["requested"] or row["requeued_seq"] >= row["request_seq"]:
                return False  # the common case writes nothing
            live = (
                " AND NOT EXISTS (SELECT 1 FROM jobs WHERE jobs.job_key = ? AND ("
                "(jobs.state IN ('pending', 'running') AND jobs.do_clip = 1) "
                "OR EXISTS (SELECT 1 FROM media_job_results WHERE media_job_results.job_id = jobs.id)))"
            )
            with conn:
                return conn.execute(
                    "UPDATE scene_redetection SET requeued_seq = request_seq, updated_at = ? "
                    "WHERE binary_rel = ? AND requested = 1 AND requeued_seq < request_seq" + (live if live_jobs else ""),
                    (time.time(), binary_rel, *((self._key(binary_rel, media_type),) if live_jobs else ())),
                ).rowcount == 1
        finally:
            conn.close()

    def record_gpu_preflight(self, result: str, reason: str | None, *, serving_worker_cuda_hidden: bool) -> None:
        """Record the preflight verdict ("passed", "failed" or "not tested", and why) and how CUDA is split.

        The first launch of a media child records both. A supervisor that never launches one records neither,
        so an idle serving process leaves the media store as it found it.
        """
        conn = self._connect()
        try:
            with conn:
                self._set_meta_json(
                    conn, GPU_PREFLIGHT_KEY, {"result": result, "reason": reason, "checked_at": time.time()}
                )
                self._set_meta_json(conn, SERVING_CUDA_HIDDEN_KEY, {"hidden": serving_worker_cuda_hidden})
        finally:
            conn.close()

    def reset_runtime_status(self, *, serving_worker_cuda_hidden: bool) -> bool:
        """Start of a worker lifetime: drop the last lifetime's verdict, crash count and orphaned wait.

        It changes only what is stale, so an idle supervisor writes nothing. A recorded `hidden` fact that
        no longer matches this process is corrected. Returns whether a GPU wait is still recorded for waiting jobs.
        """
        conn = self._connect()
        try:
            with conn:
                self._set_meta_json(conn, GPU_PREFLIGHT_KEY, None)
                self._set_meta_json(conn, CHILD_CRASHES_KEY, None)
                if not _pending_speech_count(conn):
                    self._set_meta_json(conn, GPU_WAIT_KEY, None)  # no waiting job is left to own the old wait
                if _read_meta_json(conn, SERVING_CUDA_HIDDEN_KEY) is not None:
                    self._set_meta_json(conn, SERVING_CUDA_HIDDEN_KEY, {"hidden": serving_worker_cuda_hidden})
                return _read_meta_json(conn, GPU_WAIT_KEY) is not None
        finally:
            conn.close()

    def record_child_crash(self, count: int, signal_name: str) -> None:
        """Record that `count` media children in a row died by `signal_name`, and which job is next in the queue."""
        conn = self._connect()
        try:
            with conn:
                # The next child starts with no busy GPU recorded, so it claims with no skipped media types.
                head = _next_pending_row(conn, max_hydrations=_max_hydrations(self.vault_root))
                self._set_meta_json(
                    conn,
                    CHILD_CRASHES_KEY,
                    {
                        "count": count,
                        "signal": signal_name,
                        "head_job": None if head is None else str(head["binary_rel"]),
                        "checked_at": time.time(),
                    },
                )
        finally:
            conn.close()

    def clear_child_crashes(self) -> None:
        self._clear_meta(CHILD_CRASHES_KEY)

    def _clear_meta(self, key: str) -> None:
        conn = self._connect()
        try:
            with conn:
                self._set_meta_json(conn, key, None)
        finally:
            conn.close()

    @staticmethod
    def _set_meta_json(conn: sqlite3.Connection, key: str, value: dict[str, Any] | None) -> None:
        """Write one fact, or delete it for `None`. An unchanged fact and an absent one write nothing."""
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        if value is None:
            if row is not None:
                conn.execute("DELETE FROM meta WHERE key = ?", (key,))
            return
        text = json.dumps(value)
        if row is None or row[0] != text:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, text),
            )

    def recover_interrupted(self, *, retry_blocked: bool = False) -> int:
        states = [RUNNING]
        if retry_blocked:
            states.append(BLOCKED)
        placeholders = ",".join("?" for _ in states)
        conn = self._connect()
        try:
            now = time.time()
            with conn:
                # Leave filesystem acknowledgement to a low-priority claim after startup.
                receipts = conn.execute(
                    "UPDATE jobs SET state = 'pending', pinned = 0, hydrated = 0, object_key = NULL, "
                    "retry_at = CASE WHEN preview_finish_error IS NOT NULL THEN ? ELSE NULL END, "
                    "preview_finish_error = COALESCE(preview_finish_error, ?), updated_at = ? "
                    "WHERE state = 'running' AND media_type = ? AND (preview_finish_error IS NOT NULL OR attempts >= ?)",
                    (now + RETRY_FIRST_SECONDS, "preview retry limit reached", now,
                     PREVIEW_MEDIA_TYPE, MAX_PREVIEW_ATTEMPTS),
                ).rowcount
                changed = conn.execute(
                    f"UPDATE jobs SET state = 'pending', updated_at = ?, "
                    f"pinned = CASE WHEN {_ORDINARY_JOB} THEN pinned ELSE 0 END, "
                    f"hydrated = CASE WHEN {_ORDINARY_JOB} THEN hydrated ELSE 0 END "
                    f"WHERE state IN ({placeholders}) AND ({_ORDINARY_JOB} OR attempts < ?) "
                    "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                    "WHERE media_job_results.job_id = jobs.id)",
                    (now, *states, MAX_PREVIEW_ATTEMPTS),
                ).rowcount
                return int(changed + receipts)
        finally:
            conn.close()

    def recover_transient_failures(self) -> int:
        """Repair jobs poisoned by older workers treating coordination as media failure."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, last_error FROM jobs WHERE state = 'failed' "
                "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                "WHERE media_job_results.job_id = jobs.id)"
            ).fetchall()
            job_ids = [
                int(row["id"]) for row in rows if _is_transient_operation_error(row["last_error"])
            ]
            if not job_ids:
                return 0
            placeholders = ",".join("?" for _ in job_ids)
            with conn:
                changed = conn.execute(
                    f"UPDATE jobs SET state = 'pending', "
                    "attempts = MAX(0, attempts - 1), last_error = NULL, updated_at = ? "
                    f"WHERE state = 'failed' AND id IN ({placeholders}) "
                    "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                    "WHERE media_job_results.job_id = jobs.id)",
                    (time.time(), *job_ids),
                ).rowcount
                return int(changed)
        finally:
            conn.close()

    def rearm_stale_result(self, job: MediaJob) -> bool:
        """Queue again, its attempt refunded, a job that a stale result failed while its page still waits for text.

        The caller has read the page. The row must still be that failure, so a second call changes nothing.
        """
        conn = self._connect()
        try:
            with conn:
                return conn.execute(
                    "UPDATE jobs SET state = 'pending', attempts = MAX(0, attempts - 1), last_error = NULL, "
                    "returns = 0, retry_at = NULL, pinned = 0, hydrated = 0, updated_at = ? "
                    f"WHERE id = ? AND claim_revision = ? AND {_STALE_RESULT_FAILURE}",
                    (time.time(), job.id, job.claim_revision, _STALE_RESULT_PATTERN),
                ).rowcount == 1
        finally:
            conn.close()

    def recover_compute_runtime_failures(self, *, limit: int = 100) -> int:
        """Boundedly promote unmistakable historical CUDA failures to blocked."""
        conn = self._connect()
        try:
            clauses = " OR ".join("lower(last_error) LIKE ?" for _ in COMPUTE_RUNTIME_MARKERS)
            rows = conn.execute(
                f"SELECT id, last_error FROM jobs WHERE state = 'failed' AND ({clauses}) "
                "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                "WHERE media_job_results.job_id = jobs.id) "
                "ORDER BY id",
                tuple(f"%{marker}%" for marker in COMPUTE_RUNTIME_MARKERS),
            )
            ids: list[int] = []
            for row in rows:
                if not is_compute_runtime_error(row["last_error"]):
                    continue
                ids.append(int(row["id"]))
                if len(ids) == limit:
                    break
            if not ids:
                return 0
            placeholders = ",".join("?" for _ in ids)
            with conn:
                changed = conn.execute(
                    f"UPDATE jobs SET state = 'blocked', blocked_reason = NULL, blocked_context = NULL, "
                    f"updated_at = ? WHERE id IN ({placeholders}) "
                    "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                    "WHERE media_job_results.job_id = jobs.id)",
                    (time.time(), *ids),
                ).rowcount
                return int(changed)
        finally:
            conn.close()

    def recover_sharing_failures(self) -> int:
        """Requeue only exact historical sidecar sharing failures below the limit."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT id, sidecar_rel, attempts, last_error "
                "FROM jobs WHERE state = 'failed' AND attempts < ? "
                "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                "WHERE media_job_results.job_id = jobs.id)",
                (MAX_SHARING_ATTEMPTS,),
            ).fetchall()
            job_ids = [
                int(row["id"])
                for row in rows
                if row["last_error"]
                and is_guarded_sidecar_sharing_violation(
                    str(row["last_error"]), self.vault_root / str(row["sidecar_rel"])
                )
            ]
            if not job_ids:
                conn.commit()
                return 0
            placeholders = ",".join("?" for _ in job_ids)
            try:
                changed = conn.execute(
                    f"UPDATE jobs SET state = 'pending', last_error = NULL, updated_at = ? "
                    f"WHERE state = 'failed' AND attempts < ? AND id IN ({placeholders}) "
                    "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                    "WHERE media_job_results.job_id = jobs.id)",
                    (time.time(), MAX_SHARING_ATTEMPTS, *job_ids),
                ).rowcount
                conn.commit()
                return int(changed)
            except Exception:
                conn.rollback()
                raise
        finally:
            conn.close()

    def retry(
        self,
        *,
        include_failed: bool = False,
        include_blocked: bool = True,
        binary_path: Path | None = None,
        media_type: str | None = None,
        allow_reconciliation_required: bool = False,
    ) -> int:
        conn = self._connect()
        try:
            admitted = self._retry_candidates(
                conn, include_failed=include_failed, include_blocked=include_blocked, binary_path=binary_path,
                media_type=media_type, allow_reconciliation_required=allow_reconciliation_required,
            )
            if not admitted:
                return 0
            now = time.time()
            changed = 0
            with conn:
                for job_id, state, error in admitted:
                    changed += conn.execute(
                        "UPDATE jobs SET state = 'pending', last_error = NULL, updated_at = ?, "
                        "memory_stops = 0, memory_soft_stops = 0, timeout_stops = 0, crash_stops = 0, "
                        "crash_release = NULL, "
                        "returns = 0, retry_at = NULL, blocked_reason = NULL, "
                        "blocked_context = NULL WHERE id = ? AND state = ? AND last_error IS ? "
                        "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                        "WHERE media_job_results.job_id = jobs.id)",
                        (now, job_id, state, error),
                    ).rowcount
            return int(changed)
        finally:
            conn.close()

    def can_retry(self, binary_path: Path, *, media_type: str, include_failed: bool = False) -> bool:
        """Whether `retry` would reset this binary's row of that queue kind now: the one rule a caller plans by."""
        conn = self._connect(readonly=True)
        try:
            return bool(self._retry_candidates(
                conn, include_failed=include_failed, binary_path=binary_path, media_type=media_type,
                allow_reconciliation_required=False,
            ))
        finally:
            conn.close()

    def _retry_candidates(
        self,
        conn: sqlite3.Connection,
        *,
        include_failed: bool,
        include_blocked: bool = True,
        binary_path: Path | None,
        media_type: str | None,
        allow_reconciliation_required: bool,
    ) -> list[tuple[int, str, str | None]]:
        """The rows `retry` resets: its eligibility rule, kept in one place for the reset and for a plan."""
        states = [BLOCKED] if include_blocked else []
        if include_failed:
            states.append(FAILED)
        placeholders = ",".join("?" for _ in states)
        target_clause = ""
        params: list[object] = [*states]
        if binary_path is not None:
            target_clause = " AND binary_rel = ?"
            params.append(self._relative(binary_path))
        if media_type is not None:
            target_clause += " AND media_type = ?"
            params.append(media_type)
        # Waiting and over-budget rows return by themselves, when memory, the
        # cell's limit, the engine's budget, the job timeout or the engine switch
        # changes; a retry would only repeat their verdict. A reprocess row is
        # left to a new request, as `retryable_jobs` leaves it.
        candidates = conn.execute(
            f"SELECT id, state, last_error FROM jobs WHERE state IN ({placeholders})"
            f"{target_clause} AND reprocess = 0 AND NOT (state = 'blocked' AND coalesce(blocked_reason, '') "
            f"IN ({_SELF_RETURNING_SQL})) AND NOT EXISTS (SELECT 1 FROM media_job_results "
            "WHERE media_job_results.job_id = jobs.id)",
            params,
        ).fetchall()
        return [
            (int(row["id"]), str(row["state"]), row["last_error"])
            for row in candidates
            if allow_reconciliation_required or _classify_batch_write_failure(row["last_error"]) is None
        ]

    def runtime_blocked_jobs(self) -> list[MediaJob]:
        """The rows a start with a media runtime returns to pending, one `requeue_runtime_block` each."""
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM jobs WHERE {_RUNTIME_BLOCKED_SQL} ORDER BY id",
                tuple(RUNTIME_BLOCK_ACTIONS),
            ).fetchall()
            return [self._row_to_job(row) for row in rows]
        finally:
            conn.close()

    def current_runtime_block(self, job: MediaJob) -> MediaJob | None:
        """A job from `runtime_blocked_jobs` as it is now, or None once it changed since."""
        # Read-only: the caller holds the vault's mutation boundary, and a WAL reader does not wait for a
        # ledger writer. The write connection of `runtime_blocked_jobs` already migrated the ledger.
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                f"SELECT * FROM jobs WHERE {_SAME_RUNTIME_BLOCK_SQL}",
                (job.id, job.claim_revision, *RUNTIME_BLOCK_ACTIONS),
            ).fetchone()
            return self._row_to_job(row) if row is not None else None
        finally:
            conn.close()

    def requeue_runtime_block(self, job: MediaJob) -> bool:
        """Return a job from `runtime_blocked_jobs` to pending, unless it changed since.

        That start blocked the row only because nothing could run it, so a start with a runtime
        undoes the block. A reprocess row keeps its request: the block deferred it.
        """
        conn = self._connect()
        try:
            with conn:
                return conn.execute(
                    "UPDATE jobs SET state = 'pending', last_error = NULL, updated_at = ? "
                    f"WHERE {_SAME_RUNTIME_BLOCK_SQL}",
                    (time.time(), job.id, job.claim_revision, *RUNTIME_BLOCK_ACTIONS),
                ).rowcount == 1
        finally:
            conn.close()

    def retryable_jobs(self, *, limit: int = STATUS_JOB_LIMIT) -> list[MediaJob]:
        """Return the first bounded eligible retry set without ambiguous starvation."""
        if isinstance(limit, bool) or limit <= 0:
            raise ValueError("media retry limit must be a positive integer")
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE state IN ('blocked', 'failed') "
                "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                "WHERE media_job_results.job_id = jobs.id) "
                # A reprocess is an explicit request over a completed transcript, which retry
                # leaves alone, so its row would hold a place in every pass and never leave.
                "AND reprocess = 0 "
                "ORDER BY id"
            )
            eligible: list[MediaJob] = []
            for row in rows:
                if _classify_batch_write_failure(row["last_error"]) is not None:
                    continue
                if _returns_by_itself(row["state"], row["blocked_reason"]):
                    continue
                eligible.append(self._row_to_job(row))
                if len(eligible) == limit:
                    break
            return eligible
        finally:
            conn.close()

    def compute_runtime_jobs(self, *, limit: int = STATUS_JOB_LIMIT) -> list[MediaJob]:
        """Bounded compute rows without generic failed-row prefix starvation."""
        if isinstance(limit, bool) or limit <= 0:
            raise ValueError("media retry limit must be a positive integer")
        clauses = " OR ".join("lower(last_error) LIKE ?" for _ in COMPUTE_RUNTIME_MARKERS)
        clauses += " OR last_error LIKE 'ASRRuntimeRefusal:%'"
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM jobs WHERE state IN ('blocked', 'failed') AND ({clauses}) "
                "ORDER BY id",
                tuple(f"%{marker}%" for marker in COMPUTE_RUNTIME_MARKERS),
            )
            selected: list[MediaJob] = []
            for row in rows:
                if not is_compute_runtime_error(row["last_error"]):
                    continue
                selected.append(self._row_to_job(row))
                if len(selected) == limit:
                    break
            return selected
        finally:
            conn.close()

    def blocked_compute_presentations_needing_convergence(
        self, *, limit: int = STATUS_JOB_LIMIT
    ) -> list[MediaJob]:
        """Return only stale/missing compute-blocked presentations, bounded after filtering."""
        conn = self._connect()
        try:
            return self._blocked_compute_presentations(conn, limit=limit)
        finally:
            conn.close()

    def _blocked_compute_presentations(
        self, conn: sqlite3.Connection, *, limit: int
    ) -> list[MediaJob]:
        """Same query on a caller-owned connection, so `needs_worker` reuses one.

        The sidecar reads below happen with the connection open but no boundary
        held: `_connect()` releases the reserved-identity guard as it returns,
        keeping the file reads out of anyone's critical section.
        """
        selected: list[MediaJob] = []
        clauses = " OR ".join("lower(last_error) LIKE ?" for _ in COMPUTE_RUNTIME_MARKERS)
        clauses += " OR last_error LIKE 'ASRRuntimeRefusal:%'"
        rows = conn.execute(
            f"SELECT * FROM jobs WHERE state = 'blocked' AND ({clauses}) "
            "AND NOT EXISTS (SELECT 1 FROM media_job_results "
            "WHERE media_job_results.job_id = jobs.id) ORDER BY id",
            tuple(f"%{marker}%" for marker in COMPUTE_RUNTIME_MARKERS),
        )
        for row in rows:
            if not is_compute_runtime_error(row["last_error"]):
                continue
            job = self._row_to_job(row)
            try:
                content = job.sidecar_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                content = ""
            if _blocked_presentation_is_current(content, job.last_error):
                continue
            selected.append(job)
            if len(selected) == limit:
                break
        return selected

    def pending_jobs(self, *, limit: int | None = None) -> list[MediaJob]:
        """Return a bounded snapshot for runtime-unavailable state convergence."""
        conn = self._connect()
        try:
            sql = f"SELECT * FROM jobs WHERE state = 'pending' AND {_ORDINARY_JOB} ORDER BY id"
            params: tuple[object, ...] = ()
            if limit is not None:
                sql += " LIMIT ?"
                params = (max(0, limit),)
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_job(row) for row in rows]
        finally:
            conn.close()

    def counts(self) -> dict[str, int]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT state, count(*) AS n FROM jobs WHERE state IN (?, ?, ?, ?) GROUP BY state", STATES
            ).fetchall()
        finally:
            conn.close()
        out = {state: 0 for state in STATES}
        out.update({str(row["state"]): int(row["n"]) for row in rows})
        return out

    def worker_pid(self) -> int | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT worker_pid FROM runtime WHERE singleton = 1"
            ).fetchone()
            return int(row[0]) if row and row[0] else None
        finally:
            conn.close()

    def needs_worker(self) -> bool:
        """Whether work exists without another live child already owning the vault.

        One connection answers every arm.  The stale-blocked rescue used to run
        on a second `_connect()` after this one had closed, which made the
        cheapest possible answer -- "nothing to do", the supervisor's steady
        state -- the most expensive one to reach: two store opens, and each open
        takes the reserved-identity boundary twice.
        """
        from . import media_engines

        conn = self._connect()
        try:
            clauses = " OR ".join("lower(last_error) LIKE ?" for _ in COMPUTE_RUNTIME_MARKERS)
            # A returned job is no work before its retry time; the supervisor's forced
            # recheck finds it within a minute after.
            def ordinary_work(skipped: list[str]):
                return conn.execute(
                    f"SELECT 1 FROM jobs WHERE {_ORDINARY_JOB} AND (state = 'running' OR (" + _CLAIMABLE
                    + f" AND media_type NOT IN ({', '.join('?' for _ in skipped)}))) "
                    "AND NOT EXISTS (SELECT 1 FROM media_job_results "
                    "WHERE media_job_results.job_id = jobs.id) "
                    "UNION ALL SELECT 1 FROM jobs WHERE state = 'running' AND media_type = ? LIMIT 1",
                    (time.time(), *skipped, PREVIEW_MEDIA_TYPE),
                ).fetchone()

            work = ordinary_work([])
            # Speech that waits for subtitles is no work, because the child would not claim it
            # (`speech_waits_for_subtitles`). Only found work pays for the second look.
            if work is not None and _speech_waits_for_subtitles(conn):
                work = ordinary_work(sorted(media_engines.SPEECH_KINDS))
            if work is None and media_engines.preview_generation_enabled():
                work = conn.execute(
                    f"SELECT 1 FROM jobs INDEXED BY {_PREVIEW_DUE_INDEX} "
                    f"WHERE {_PENDING_PREVIEW} AND {_PREVIEW_DUE} <= ? "
                    "LIMIT 1",
                    (time.time(),),
                ).fetchone()
            if work is None:
                candidates = conn.execute(
                    f"SELECT last_error FROM jobs WHERE state = 'failed' AND ({clauses}) ORDER BY id",
                    tuple(f"%{marker}%" for marker in COMPUTE_RUNTIME_MARKERS),
                )
                for candidate in candidates:
                    if is_compute_runtime_error(candidate["last_error"]):
                        work = candidate
                        break
            if work is None:
                stale = self._blocked_compute_presentations(conn, limit=1)
                work = stale[0] if stale else None
            row = conn.execute(
                "SELECT worker_pid FROM runtime WHERE singleton = 1"
            ).fetchone()
        finally:
            conn.close()
        active_pid = int(row[0]) if row and row[0] else None
        return work is not None and not pid_alive(active_pid)

    def set_worker(self, pid: int | None, idle_seconds: float | None = None) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO runtime(singleton, worker_pid, idle_seconds, updated_at)
                    VALUES (1, ?, ?, ?)
                    ON CONFLICT(singleton) DO UPDATE SET
                        worker_pid = excluded.worker_pid,
                        idle_seconds = COALESCE(excluded.idle_seconds, runtime.idle_seconds),
                        updated_at = excluded.updated_at
                    """,
                    (pid, idle_seconds, time.time()),
                )
        finally:
            conn.close()

    def clear_worker(self, pid: int) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "UPDATE runtime SET worker_pid = NULL, updated_at = ? "
                    "WHERE singleton = 1 AND worker_pid = ?",
                    (time.time(), pid),
                )
        finally:
            conn.close()

    def _row_to_job(self, row: Any) -> MediaJob:
        diarize = row["diarize"] if "diarize" in row.keys() else None
        stored = row["tracks"] if "tracks" in row.keys() else None
        tracks, unreadable = None, None
        # The door read the declaration before it queued it, so only a corrupt row fails here; that fails its own job.
        try:
            tracks = None if stored is None else speech_tracks.declaration(json.loads(stored))
        except (ValueError, TypeError) as error:  # TrackDeclarationError and JSONDecodeError are ValueErrors
            unreadable = f"the job's declaration of tracks cannot be read ({error})"
        return MediaJob(
            id=int(row["id"]),
            binary_path=self.vault_root / str(row["binary_rel"]),
            sidecar_path=self.vault_root / str(row["sidecar_rel"]),
            media_type=str(row["media_type"]),
            do_ocr=bool(row["do_ocr"]),
            do_clip=bool(row["do_clip"]),
            do_reembed=bool(row["do_reembed"]),
            do_offload=bool(row["do_offload"]) if "do_offload" in row.keys() else False,
            offload_generation=int(row["offload_generation"]) if "offload_generation" in row.keys() else 0,
            do_match=bool(row["do_match"]) if "do_match" in row.keys() else False,
            attempts=int(row["attempts"]),
            claim_revision=int(row["claim_revision"]),
            ocr_generation=int(row["ocr_generation"]),
            state=str(row["state"]),
            last_error=row["last_error"],
            blocked_reason=row["blocked_reason"] if "blocked_reason" in row.keys() else None,
            blocked_context=row["blocked_context"] if "blocked_context" in row.keys() else None,
            reprocess=bool(row["reprocess"]) if "reprocess" in row.keys() else False,
            language=row["language"] if "language" in row.keys() else None,
            language_mode=row["language_mode"] if "language_mode" in row.keys() else None,
            diarize=None if diarize is None else bool(diarize),
            tracks=tracks,
            tracks_unreadable=unreadable,
            preview_sha256=row["preview_sha256"] if "preview_sha256" in row.keys() else None,
            preview_receipt_id=row["preview_receipt_id"] if "preview_receipt_id" in row.keys() else None,
            preview_finish_error=row["preview_finish_error"] if "preview_finish_error" in row.keys() else None,
        )

    def _row_to_result(self, row: Any) -> MediaJobResult | None:
        try:
            if int(row["schema_version"]) != _RESULT_SCHEMA_VERSION:
                return None
            claim_revision = int(row["result_claim_revision"])
            if claim_revision <= 0:
                return None
            ocr_generation = int(row["result_ocr_generation"])
            if ocr_generation < 0:
                return None
            kind = str(row["kind"])
            sidecar_before_hash = str(row["sidecar_before_hash"])
            if kind not in _RESULT_KINDS or not _is_sha256(sidecar_before_hash):
                return None
            payload_raw = str(row["payload_json"])
            payload = _validated_result_payload(kind, json.loads(payload_raw))
            identity = _validated_binary_identity(json.loads(str(row["binary_identity_json"])))
            payload_hash = str(row["payload_hash"])
            if (
                payload is None
                or identity is None
                or not _is_sha256(payload_hash)
                or _result_payload_digest(payload) != payload_hash
            ):
                return None
            sidecar_before_evidence_version = row["sidecar_before_evidence_version"]
            target_evidence_version = row["target_evidence_version"]
            if any(
                version is not None and not _is_sha256(version)
                for version in (sidecar_before_evidence_version, target_evidence_version)
            ):
                return None
            target_hash = row["target_hash"]
            target_size = row["target_size"]
            receipt_revision = row["receipt_revision"]
            prepared = (target_hash, target_size, receipt_revision)
            if any(value is None for value in prepared):
                if any(value is not None for value in prepared) or target_evidence_version is not None:
                    return None
            elif (
                not _is_sha256(target_hash)
                or isinstance(target_size, bool)
                or not isinstance(target_size, int)
                or target_size < 0
                or isinstance(receipt_revision, bool)
                or not isinstance(receipt_revision, int)
                or receipt_revision <= 0
            ):
                return None
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None
        return MediaJobResult(
            job_id=int(row["id"]),
            claim_revision=claim_revision,
            ocr_generation=ocr_generation,
            kind=kind,
            sidecar_before_hash=sidecar_before_hash,
            sidecar_before_evidence_version=sidecar_before_evidence_version,
            target_evidence_version=target_evidence_version,
            binary_identity=identity,
            payload=payload,
            payload_hash=payload_hash,
            job=self._row_to_job(row),
            target_hash=row["target_hash"],
            target_size=row["target_size"],
            receipt_revision=row["receipt_revision"],
        )

    def _discard_invalid_result(self, row: Any) -> None:
        """Bound malformed forward/partial rows so one never starves later work."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            result_revision = row["result_claim_revision"]
            payload_hash = row["payload_hash"]
            if not isinstance(result_revision, int) or not _is_sha256(payload_hash):
                conn.execute("DELETE FROM media_job_results WHERE job_id = ?", (row["id"],))
                conn.commit()
                return
            current = conn.execute(
                "SELECT claim_revision, state FROM jobs WHERE id = ?", (row["id"],)
            ).fetchone()
            if (
                current is not None
                and int(current["claim_revision"]) == result_revision
                and current["state"] == RUNNING
            ):
                conn.execute(
                    "UPDATE jobs SET state = 'failed', last_error = ?, updated_at = ? "
                    "WHERE id = ? AND state = 'running' AND claim_revision = ?",
                    ("media result payload rejected", time.time(), row["id"], result_revision),
                )
            conn.execute(
                "DELETE FROM media_job_results WHERE job_id = ? AND claim_revision = ? AND payload_hash = ?",
                (row["id"], result_revision, payload_hash),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _read_status_rows(
    conn: sqlite3.Connection, *, binary_rel: str | None = None,
) -> tuple[list[Any], Any, list[Any], list[Any], int, int, dict[str, Any]]:
    selector = f" WHERE {_ORDINARY_JOB}" + (" AND binary_rel = ?" if binary_rel is not None else "")
    parameters = (binary_rel,) if binary_rel is not None else ()
    # PRAGMA table_info rows are (cid, name, ...); read by position on any row factory.
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    # A retained store from before the column existed has no typed reasons.
    reason = "blocked_reason" if "blocked_reason" in columns else "NULL AS blocked_reason"
    context = "blocked_context" if "blocked_context" in columns else "NULL AS blocked_context"
    reprocess = "reprocess" if "reprocess" in columns else "0 AS reprocess"
    rows = conn.execute(
        f"SELECT state, count(*) AS n, {reason} FROM jobs{selector} GROUP BY state, blocked_reason",
        parameters
    ).fetchall()
    runtime = conn.execute(
        "SELECT worker_pid, idle_seconds FROM runtime WHERE singleton = 1"
    ).fetchone()
    waiting = ",".join(f"'{value}'" for value in sorted(_WAITING_REASONS))
    # Waiting rows are not errors to the tenant; doctor reports their reasons.
    errors = conn.execute(
        f"SELECT state, last_error FROM (SELECT state, last_error, updated_at, {reason} FROM jobs{selector}) "
        "WHERE state IN ('blocked', 'failed') AND NOT (state = 'blocked' AND "
        f"coalesce(blocked_reason, '') IN ({waiting})) ORDER BY updated_at DESC LIMIT 5",
        parameters
    ).fetchall()
    jobs = conn.execute(
        f"SELECT id, binary_rel, sidecar_rel, media_type, state, attempts, last_error, {reason}, "
        f"{context}, {reprocess} FROM jobs{selector} ORDER BY updated_at DESC, id DESC LIMIT ?",
        (*parameters, STATUS_JOB_LIMIT),
    ).fetchall()
    reconciliation_required_count = sum(
        _classify_batch_write_failure(row["last_error"]) is not None
        for row in conn.execute(
            f"SELECT last_error FROM jobs{selector}"
            + (" AND " if selector else " WHERE ") + "state IN ('blocked', 'failed')",
            parameters,
        )
    )
    compute_runtime_count = sum(
        is_compute_runtime_error(row["last_error"])
        for row in conn.execute(
            f"SELECT last_error FROM jobs{selector}"
            + (" AND " if selector else " WHERE ") + "state IN ('blocked', 'failed')",
            parameters,
        )
    )
    facts = _read_runtime_facts(conn, selector, parameters)
    return rows, runtime, errors, jobs, reconciliation_required_count, compute_runtime_count, facts


def _read_meta_json(conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None  # a store from before the table existed has recorded nothing
    try:
        value = json.loads(row[0]) if row is not None else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _utc(timestamp: object) -> str | None:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(timestamp)))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None


def _pending_speech_count(conn: sqlite3.Connection, selector: str = "", parameters: tuple[object, ...] = ()) -> int:
    """The pending jobs that a speech engine processes: the only jobs that can wait for the GPU."""
    from . import media_engines

    clause, kinds = _extraction_stage(media_engines.SPEECH_KINDS)
    return int(
        conn.execute(
            f"SELECT count(*) FROM jobs{selector}" + (" AND " if selector else " WHERE ")
            + f"state = 'pending' AND {clause}",
            (*parameters, *kinds),
        ).fetchone()[0]
    )


def _read_publication_facts(conn: sqlite3.Connection) -> tuple[int | None, float | None]:
    """The count and oldest `created_at` of the results that wait to publish.

    A store from before the table existed holds no result. A read that failed for another reason
    knows nothing, and answers None, never 0.
    """
    try:
        count, oldest = conn.execute("SELECT count(*), min(created_at) FROM media_job_results").fetchone()
    except sqlite3.OperationalError:
        try:
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'media_job_results'"
            ).fetchone()
        except sqlite3.Error:
            return None, None
        return (None, None) if table is not None else (0, None)
    return int(count), None if oldest is None else float(oldest)


def _publication_status(conn: sqlite3.Connection) -> dict[str, Any]:
    """Finished results waiting for a quiet gap in foreground writes: how many, and how long the oldest has."""
    count, oldest = _read_publication_facts(conn)
    return {
        "pending_count": count,
        "oldest_age_seconds": None if oldest is None else round(max(0.0, time.time() - oldest), 1),
    }


def _read_runtime_facts(conn: sqlite3.Connection, selector: str, parameters: tuple[object, ...]) -> dict[str, Any]:
    """The facts of `status` that jobs do not show: a busy GPU, the preflight, hidden CUDA, repeated child deaths."""
    wait = _read_meta_json(conn, GPU_WAIT_KEY)
    waiting = 0 if wait is None else _pending_speech_count(conn, selector, parameters)
    preflight = _read_meta_json(conn, GPU_PREFLIGHT_KEY)
    hidden = _read_meta_json(conn, SERVING_CUDA_HIDDEN_KEY)
    crashes = _read_meta_json(conn, CHILD_CRASHES_KEY)
    return {
        "result_publication": _publication_status(conn),
        "waiting_count": waiting,
        "wait": None
        if wait is None or not waiting
        else {
            "reason": str(wait.get("reason", "")),
            "since": _utc(wait.get("since")),
            "checked_at": _utc(wait.get("checked_at")),
        },
        "preflight": None
        if preflight is None
        else {
            "result": str(preflight.get("result", "")),
            "reason": preflight.get("reason"),
            "checked_at": _utc(preflight.get("checked_at")),
        },
        "serving_worker_cuda_hidden": None if hidden is None else bool(hidden.get("hidden")),
        "child_crashes": None
        if crashes is None
        else {
            "count": int(crashes.get("count", 0)),
            "signal": str(crashes.get("signal", "")),
            "head_job": crashes.get("head_job"),
            "checked_at": _utc(crashes.get("checked_at")),
        },
    }


def _sqlite_file_identity(path: Path) -> tuple[int, int, int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _sqlite_sidecars(path: Path) -> tuple[Path, Path]:
    return path.with_name(f"{path.name}-wal"), path.with_name(f"{path.name}-shm")


def _sqlite_sidecar_exists(sidecars: tuple[Path, Path]) -> bool:
    return any(os.path.lexists(item) for item in sidecars)


def _diagnostic_snapshot_rows(
    path: Path,
    *,
    vault_root: Path,
    binary_rel: str | None = None,
) -> tuple[list[Any], Any, list[Any], list[Any], int, int, dict[str, Any]]:
    target = Path(os.path.abspath(path))
    with reserved_paths._subsystem_authority_scope("media_jobs"):
        with reserved_paths._identity_coordination_scope(
            vault_root,
            descriptor_ids=("media-jobs-store",),
        ):
            with reserved_paths._sqlite_owner_target_scope(
                vault_root,
                target,
                "media-jobs-store",
                create=False,
            ) as retained_path:
                return _diagnostic_snapshot_rows_retained(
                    retained_path, binary_rel=binary_rel,
                )


def _diagnostic_snapshot_rows_retained(
    path: Path, *, binary_rel: str | None = None,
) -> tuple[list[Any], Any, list[Any], list[Any], int, int, dict[str, Any]]:
    sidecars = _sqlite_sidecars(path)
    if _sqlite_sidecar_exists(sidecars):
        raise OSError("media job database has live SQLite companions")
    identity = _sqlite_file_identity(path)
    with path.open("rb") as stream:
        if not stream.read(1):
            raise OSError("media job database is empty")
    if _sqlite_file_identity(path) != identity or _sqlite_sidecar_exists(sidecars):
        raise OSError("media job database is not a stable standalone snapshot")

    uri = f"{path.as_uri()}?mode=ro&immutable=1"
    conn = _sqlite_connect_owned(uri, uri=True, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout=5000")
        result = _read_status_rows(conn, binary_rel=binary_rel)
    finally:
        conn.close()

    if _sqlite_file_identity(path) != identity or _sqlite_sidecar_exists(sidecars):
        raise OSError("media job database changed during diagnostic snapshot")
    return result


def status(
    vault_root: Path | None, *, diagnostic_snapshot: bool = False, path: str | None = None
) -> dict[str, Any]:
    """Read ledger state without creating a DB or importing model modules."""
    empty = {
        "store": "missing",
        "available": False,
        "healthy": True,
        "counts": {state: 0 for state in STATES},
        "worker_active": False,
        "worker_pid": None,
        "idle_seconds": None,
        "reconciliation_required_count": 0,
        "compute_runtime_count": 0,
        "memory_blocked_count": 0,
        "over_budget_count": 0,
        "engine_waiting_count": 0,
        "gpu_waiting_count": 0,
        "gpu_wait": None,
        "gpu_preflight": None,
        "serving_worker_cuda_hidden": None,
        "child_crashes": None,
        "result_publication": {"pending_count": 0, "oldest_age_seconds": None},
        "jobs": [],
        "errors": [],
        "hydration_policy_problem": None,
    }
    if vault_root is None:
        return empty
    # Operator detail: an invalid policy turns the hydration capacity off instead of stopping work.
    empty["hydration_policy_problem"] = _hydration_policy_problem(Path(vault_root))
    store_path = job_store_path(vault_root)
    if not store_path.exists():
        return empty
    try:
        if diagnostic_snapshot:
            rows, runtime, errors, jobs, reconciliation_required_count, compute_runtime_count, facts = _diagnostic_snapshot_rows(
                store_path, vault_root=Path(vault_root), binary_rel=path
            )
        else:
            store = MediaJobStore(vault_root, create=False)
            conn = store._connect(readonly=True)
            try:
                rows, runtime, errors, jobs, reconciliation_required_count, compute_runtime_count, facts = _read_status_rows(conn, binary_rel=path)
            finally:
                conn.close()
        counts = {state: 0 for state in STATES}
        reasons = {MEMORY_BLOCKED: 0, OVER_BUDGET: 0, ENGINE_DISABLED: 0}
        for row in rows:
            state, reason = str(row["state"]), row["blocked_reason"]
            if state == BLOCKED and reason in reasons:
                reasons[reason] += 1
            # Counted as each job's own row presents it, so a waiting row is pending.
            counts[PENDING if _presents_as_waiting(state, reason) else state] += int(row["n"])
        pid = int(runtime["worker_pid"]) if runtime and runtime["worker_pid"] else None
        active = pid_alive(pid)
        return {
            "store": str(store_path),
            "available": True,
            "healthy": reconciliation_required_count == 0,
            "counts": counts,
            "worker_active": active,
            "worker_pid": pid if active else None,
            "idle_seconds": float(runtime["idle_seconds"])
            if runtime and runtime["idle_seconds"] is not None
            else None,
            "reconciliation_required_count": reconciliation_required_count,
            "compute_runtime_count": compute_runtime_count,
            # Operator surfaces read these; a job's own row shows only that it waits.
            "memory_blocked_count": reasons[MEMORY_BLOCKED],
            "over_budget_count": reasons[OVER_BUDGET],
            "engine_waiting_count": reasons[ENGINE_DISABLED],
            # Speech jobs wait as pending while a busy GPU holds the memory; the count and the reason say so.
            "gpu_waiting_count": facts["waiting_count"],
            "gpu_wait": facts["wait"],
            "gpu_preflight": facts["preflight"],
            "serving_worker_cuda_hidden": facts["serving_worker_cuda_hidden"],
            "child_crashes": facts["child_crashes"],
            "result_publication": facts["result_publication"],
            "jobs": [_status_job(row) for row in jobs],
            "errors": [_status_error(row) for row in errors],
            "hydration_policy_problem": empty["hydration_policy_problem"],
        }
    except (OSError, sqlite3.Error) as exc:
        return {**empty, "store": str(store_path), "healthy": False, "errors": [str(exc)]}


#: The `status` fields a tool caller sees. The worker process, the store path and
#: the per-reason counts are operator detail: a memory reason belongs on operator
#: surfaces such as doctor, and a job row already shows waiting work as pending.
TOOL_STATUS_FIELDS = (
    "healthy", "counts", "reconciliation_required_count", "result_publication", "jobs", "errors",
)
#: Facts about the machine's GPU and media processes. On a personal install the caller owns the machine and
#: a pending job gives no other sign of them, so the tool shows them. A Cloud cell's tenant does not own the
#: node, so there they stay in doctor like the memory reasons (see the cloud-media runbook).
MACHINE_STATUS_FIELDS = (
    "gpu_waiting_count", "gpu_wait", "gpu_preflight", "serving_worker_cuda_hidden", "child_crashes",
)


def tool_status(vault_root: Path | None, *, path: str | None = None) -> dict[str, Any]:
    """The `process_media status` view of `status`, without operator detail."""
    full = status(vault_root, path=path)
    fields = TOOL_STATUS_FIELDS if cloud_cell.cloud_mode_enabled() else TOOL_STATUS_FIELDS + MACHINE_STATUS_FIELDS
    result = {field: full[field] for field in fields}
    result["health_scope"] = "reconciliation"
    if vault_root is not None:
        from . import media_store, originals

        if originals.binding_for(vault_root) is not None:
            result["stored_originals"], stored_coverage = media_store.processing_status(vault_root, path=path)
            result["offload_refusals"], refusal_coverage = media_store.offload_refusals(vault_root, path=path)
            result["media_inventory"] = {"stored_originals": stored_coverage, "offload_refusals": refusal_coverage}
            _add_replica_status(vault_root, result, path)
    if vault_root is not None and full["available"]:
        scenes = _scene_status(vault_root, path)
        if scenes is not None:
            result["scene_frames"] = scenes
    if vault_root is not None and path is not None:
        from . import media_store, originals

        if "stored_originals" in result:
            [recorded] = result["stored_originals"]
        else:
            [recorded], _coverage = media_store.processing_status(vault_root, path=path)
        result["path"] = path
        result["sidecar_path"] = recorded.get(
            "sidecar_path", originals.sidecar_path(Path(path)).as_posix(),
        )
        result["processing"] = {
            "state": recorded.get("processing_state", "unknown"),
            "source": "sidecar", "freshness": "unknown",
        }
        result["activity"] = {
            "state": "unknown", "source": "unavailable", "freshness": "unknown",
        }
        for job in result["jobs"]:
            if job["media_type"] != OFFLOAD_MEDIA_TYPE:
                result["processing"] = {"state": job["state"], "source": "job"}
                # A durable claim can outlive its worker and does not prove current inference.
                result["activity"] = {
                    "state": "queued" if job["state"] == PENDING else "unknown",
                    "source": "job", "freshness": "unknown",
                }
                break
        result["job_inventory"] = {
            "source": "jobs", "coverage": "exact-path",
            "state": "available" if full["available"] else "unavailable",
        }
        if not full["available"]:
            result["healthy"] = None
            result["counts"] = None
            result["reconciliation_required_count"] = None
    return result


def _scene_status(vault_root: Path, path: str | None) -> dict[str, Any] | None:
    """What `status` says of scene frames: one video's verdict, frames and re-detection, or the vault's summary.

    A video needs re-detection when rebuilding its lost picture vectors met a stored frame time that
    the video does not show, or when a frame of its current bytes has lost its JPEG; the owner's
    `redetect-scenes` replaces those frames. A waiting re-detection's state is derived when it is read
    (`MediaJobStore.redetection`).
    """
    store = MediaJobStore(vault_root, create=False)
    try:
        if path is None:
            return store.scene_summary()
        state = store.scene_state(path)
        waiting = store.redetection(path) if state is not None and state["requested"] else None
    except sqlite3.Error:
        return {"state": "unknown"}
    lost = _frames_without_picture(vault_root, path)
    if state is None and lost == []:
        return None
    state = state or {"verdict_sha256": None, "requested": False, "failed_sha256": None, "report": None}
    if waiting is not None:
        redetection = waiting["state"]
    elif state["failed_sha256"] is not None:
        redetection = "failed"  # `last_redetection.reason` says why
    else:
        redetection = "finished" if state["report"] else None
    # A finished re-detection keeps a frame without its JPEG when a page links to it or its time no longer
    # decodes. Another run would keep it again, so that frame stays named below but asks for nothing.
    report = state["report"] or {}
    settled = {*(report.get("linked") or ()), *(report.get("unrepaired") or ())} if report.get("outcome") == "done" else set()
    out: dict[str, Any] = {
        "needs_redetection": state["verdict_sha256"] is not None or bool(set(lost or ()) - settled),
        "redetection": redetection,
    }
    if waiting is not None and waiting["state"] == "waiting":
        out["redetection_wait"] = {key: waiting[key] for key in ("job_state", "error", "next_action")}
    if lost is None:
        out["frames_without_picture"] = {"state": "unknown"}
    elif lost:
        out["frames_without_picture"] = {"count": len(lost), "names": lost[:_LOST_FRAME_NAMES]}
    running = report.get("running") if waiting is not None else None
    if waiting is not None and state.get("window") is not None:
        out["deeper_pass"] = _pass_progress(vault_root, state, running if isinstance(running, dict) else {})
    last = {key: value for key, value in report.items() if key != "running"}
    if last:
        out["last_redetection"] = last
    return out


def _pass_progress(vault_root: Path, state: dict[str, Any], running: dict[str, Any]) -> dict[str, Any]:
    """A waiting deeper pass as `status` reports it (D15): its range, step, counts against the reply's bound,
    and the time so far.

    A store-mode vault run by a media child commits the frames only when the job ends, so its committed
    count stays 0 until then and `frames_appear` says so.
    """
    from . import media_engines
    from .vault_store import mode as store_mode

    window: SceneWindow = state["window"]
    started = running.get("started_at")
    at_end = store_mode.store_mode_active(vault_root) and media_engines.worker_mode() == "process"
    progress: dict[str, Any] = {
        "range": {"start_sec": window.start_ms / 1000, "end_sec": window.end_ms / 1000,
                  "max_gap_secs": window.max_gap_ms / 1000},
        "step": running.get("step") or "queued",
        "frames_encoded": state["encoded"],
        "frames_committed": state["committed"],
        "most_frames_added": running.get("bound") if running.get("bound") is not None else "unknown",
        "frames_appear": "at_job_end" if at_end else "per_batch",
    }
    if isinstance(started, (int, float)):
        progress["seconds_so_far"] = round(max(time.time() - started, 0.0), 1)
    return progress


#: How many names of frames without their JPEG one video's `status` lists; `count` gives the whole number.
_LOST_FRAME_NAMES = 10


def _frames_without_picture(vault_root: Path, path: str) -> list[str] | None:
    """The names of the frames of the video's current bytes whose JPEG is missing, none when `path` is no video;
    None when the listing cannot be read. A job or `backfill-media` keeps such a page, which still covers its
    time; only the owner's re-detection replaces it (D5)."""
    from . import media_processing, originals, scene_frames

    video = Path(vault_root) / path
    if media_processing.classify_media(video) != _SCENE_MEDIA_TYPE:
        return []
    try:
        current = scene_frames.recorded_video_sha256(vault_root, originals.sidecar_path(video))
        return [
            frame.jpg.name
            for frame in scene_frames.stored_frames(vault_root, video)
            if not frame.picture and frame.parent_sha256 in (None, current)
        ]
    except Exception:  # noqa: BLE001 - a frame listing that cannot be read is unknown, never "no frame lost"
        return None


def _add_replica_status(vault_root: Path, result: dict[str, Any], path: str | None) -> None:
    """The owner's view of replica protection: the aggregate, or one original's replicas for an exact path.

    Replica stores, failure domains and counts describe the owner's whole vault, so another audience gets no key.
    """
    from . import media_replicas
    from .governance import egress

    if egress.owner_only_aggregate(vault_root) is not None:
        return
    if path is None:
        result["replicas"] = media_replicas.status(vault_root)
        return
    try:
        result["replicas"] = media_replicas.original_view(vault_root, path)
    except (OSError, ValueError, sqlite3.Error) as error:
        result["replicas"] = {"state": "unknown", "reason": f"the binding cannot be read: {type(error).__name__}"}


def tool_job_state(vault_root: Path, state: str, job_id: int | None) -> str:
    """A job's state as a tool caller sees it: waiting work shows as pending."""
    if state != BLOCKED or job_id is None:
        return state
    job = MediaJobStore(vault_root).get(job_id)
    if job is not None and _presents_as_waiting(job.state, job.blocked_reason):
        return PENDING
    return state


def _hydration_too_large_action() -> str:
    """A Cloud tenant cannot change the store policy, so a Cloud cell names the operator."""
    from . import cloud_cell

    if cloud_cell.cloud_mode_enabled():
        return "wait until the operator raises this deployment's hydration capacity, then retry"
    return "raise the hydration capacity (max_temporary_bytes in the media store policy) above the file's size, then retry"


def runtime_block(code: str, detail: str) -> tuple[str, str]:
    """The `last_error` and next action with which a start without a media runtime blocks work.

    A code outside `RUNTIME_BLOCK_ACTIONS` raises KeyError here, at the write: the next start with a
    runtime would never requeue a row blocked with it.
    """
    return f"{code}: {detail}", RUNTIME_BLOCK_ACTIONS[code]


def _runtime_block_action(error: str | None) -> str | None:
    """The action for a `last_error` that a start without a media runtime wrote, else None."""
    code, colon, _message = (error or "").partition(":")
    return RUNTIME_BLOCK_ACTIONS.get(code) if colon else None


def stale_returns_spent(job: MediaJob) -> bool:
    """Whether `job` has used its `STALE_RESULT_RETURNS`, by the limit that `return_result_for_retry` applies."""
    return job.attempts > STALE_RESULT_RETURNS


def is_stale_result_error(error: str | None) -> bool:
    """Whether `error` ended a media result as stale, in this release or an earlier one (`STALE_RESULT_CODE`)."""
    return bool(error) and str(error).startswith(f"{STALE_RESULT_CODE}:")


def _status_job(row: Any) -> dict[str, Any]:
    state = str(row["state"])
    error = str(row["last_error"]) if row["last_error"] is not None else None
    from . import media_engines

    actions = {
        PENDING: WAIT_ACTION,
        RUNNING: "wait for media processing to finish",
        BLOCKED: media_engines.unavailable_next_action(),
        FAILED: "repair or replace the media artifact, then retry",
    }
    if state == BLOCKED and error and error.startswith("TimestampRenderingUnavailable:"):
        actions[BLOCKED] = "check the timestamp renderer, then retry"
    restart_action = _runtime_block_action(error) if state == BLOCKED else None
    if restart_action is not None:
        actions[BLOCKED] = restart_action
    if state == BLOCKED and error and error.startswith("AMBIGUOUS_SIDECAR_BOUNDARY:"):
        actions[BLOCKED] = "review the sidecar's preserved-notes boundary, then retry"
    if state == BLOCKED and (
        is_compute_runtime_error(error) or (error or "").startswith("ASRRuntimeRefusal:")
    ):
        actions[BLOCKED] = (
            "repair the CUDA/cuBLAS/cuDNN runtime or explicitly select bounded CPU, then retry"
        )
    if state == FAILED and is_compute_runtime_error(error):
        actions[FAILED] = (
            "repair the CUDA/cuBLAS/cuDNN runtime or explicitly select bounded CPU, then retry"
        )
    reason = row["blocked_reason"] if state == BLOCKED else None
    if _presents_as_waiting(state, reason):
        # The tenant sees only that the job waits; doctor reports the reason.
        return {
            "id": int(row["id"]),
            "path": str(row["binary_rel"]),
            "sidecar_path": str(row["sidecar_rel"]),
            "media_type": str(row["media_type"]),
            "state": PENDING,
            "attempts": int(row["attempts"]),
            "error": None,
            "retryable": False,
            "next_action": WAIT_ACTION,
        }
    if reason == OVER_BUDGET:
        actions[BLOCKED] = OVER_BUDGET_ACTION
    elif reason == HYDRATION_TOO_LARGE:
        actions[BLOCKED] = _hydration_too_large_action()
    elif reason == CHILD_CRASHED:
        actions[BLOCKED] = CHILD_CRASHED_ACTION
    elif reason == ENGINE_UNAVAILABLE:
        actions[BLOCKED] = media_engines.unavailable_next_action(row["blocked_context"])
    # A stopped reprocess leaves the completed transcript as it was, and a retry would
    # find that transcript complete, so only a new request runs it again.
    reprocess_stopped = (
        state in {BLOCKED, FAILED}
        and "reprocess" in row.keys()
        and bool(row["reprocess"])
        and not _returns_by_itself(state, reason)
    )
    reprocess_failed = reprocess_stopped and state == FAILED
    # The start that requeues a paused reprocess keeps its request, so the restart is the whole remedy.
    if reprocess_stopped and state == BLOCKED and restart_action is None:
        actions[BLOCKED] = (
            CHILD_CRASHED_REPROCESS_ACTION
            if reason == CHILD_CRASHED
            else actions[BLOCKED].removesuffix(", then retry") + ", then reprocess the file again"
        )
    multilingual_unsupported = state == FAILED and (error or "").startswith("MultilingualUnsupported:")
    unsupported_language = multilingual_unsupported or (
        state == FAILED and (error or "").startswith("UnsupportedLanguage:")
    )
    if multilingual_unsupported:
        actions[FAILED] = MULTILINGUAL_UNSUPPORTED_ACTION
    elif unsupported_language:
        actions[FAILED] = (
            "choose a language the speech model supports and "
            + ("reprocess the file again" if reprocess_failed else "process the file again with reprocess")
            + ", or correct EVERMATTER_ASR_LANGUAGE"
        )
    elif state == FAILED and (error or "").startswith("DiarizationUnavailable:"):
        actions[FAILED] = LABELS_KEPT_ACTION
    elif reprocess_failed:
        actions[FAILED] = "the transcript was not replaced; reprocess the file again to replace it"
    elif state == FAILED and is_stale_result_error(error):
        actions[FAILED] = STALE_RESULT_ACTION
    elif state == FAILED and error and "sidecar content changed" in error:
        actions[FAILED] = "review the sidecar changes, then retry media processing"
    elif state == FAILED and error and error.startswith("stale extraction:"):
        actions[FAILED] = "retry media processing"
    result = {
        "id": int(row["id"]),
        "path": str(row["binary_rel"]),
        "sidecar_path": str(row["sidecar_rel"]),
        "media_type": str(row["media_type"]),
        "state": state,
        "attempts": int(row["attempts"]),
        "error": error,
        "retryable": (
            state in {BLOCKED, FAILED}
            and reason != OVER_BUDGET
            and not unsupported_language
            and not reprocess_stopped
        ),
        "next_action": actions[state],
    }
    failure = _classify_batch_write_failure(error)
    if failure is None:
        return result
    result.update(
        {
            "error": failure.message,
            "retryable": failure.retryable,
            "reconciliation_required": failure.reconciliation_required,
            "next_action": _RECONCILIATION_ACTION,
        }
    )
    if failure.failure_code is not None:
        result.update(
            {
                "failure_code": failure.failure_code,
                "targets": list(failure.targets),
                "affected_count": failure.affected_count,
                "omitted_target_count": failure.omitted_target_count,
            }
        )
    return result


def _status_error(row: Any) -> dict[str, Any]:
    error = str(row["last_error"] or "")
    result: dict[str, Any] = {"state": str(row["state"]), "message": error}
    failure = _classify_batch_write_failure(error)
    if failure is None:
        return result
    result.update(
        {
            "message": failure.message,
            "reconciliation_required": failure.reconciliation_required,
        }
    )
    if failure.failure_code is not None:
        result.update(
            {
                "failure_code": failure.failure_code,
                "targets": list(failure.targets),
                "affected_count": failure.affected_count,
                "omitted_target_count": failure.omitted_target_count,
            }
        )
    return result
