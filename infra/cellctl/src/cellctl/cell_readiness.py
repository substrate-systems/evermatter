"""How cellctl reaches a cell's readiness answer, and its verdicts for the
cell-recall-lagging and cell-originals-damaged alerts.

The listener, its port setting and the answer are the product's protocol, which
cellctl cannot import. This module therefore imports only the standard
library: the product suite loads it by path (tests/cellctl_cell_readiness.py),
starts a cell's health-only listener by these names and judges the answer that
the cell builds, so the two sides cannot drift apart unseen.
"""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, datetime, timedelta

# The cell's health-only listener: `GET /health/ready` and `GET
# /health/traffic-history` and nothing else, on the port that the cell reads
# from CELL_HEALTH_PORT_ENV. cellctl derives every cell bearer, so it reads
# readiness and the hourly counts here and never on the cell port.
CELL_HEALTH_PORT = 8766
CELL_HEALTH_PORT_ENV = "EXOMEM_CLOUD_HEALTH_PORT"
CELL_READINESS_PATH = "/health/ready"
# automate-cloud-releases D4: the cell's hourly request counts and observed seconds.
CELL_TRAFFIC_HISTORY_PATH = "/health/traffic-history"
# `retrieval.state` values of that answer, a closed protocol set; any other value is unread.
RECALL_READY = "ready"
RECALL_LAGGING = "lagging"
# `originals.state` value of that answer when a fixity pass has counted; any other value is unknown.
ORIGINALS_MEASURED = "measured"
# automate-cloud-releases D10: the `retrieval.repair.phase` values, a closed protocol set, that show a catalogue repair
# under way, and the `last_result` values that end one without a catalogue. On a fresh target whose data did not
# change, `error` and `fold_failed` most likely come from a defect in the release, so a retry would fail the same way,
# and `waiting_for_space` cannot succeed until space is freed: the wait ends and the pause hands it to a person.
# `transient_failure` is left out: the worker retries it, and the tolerance ends a wait that stays there.
REPAIR_ACTIVE_PHASES = frozenset({"queued", "targeted", "building", "publishing", "promoting"})
REPAIR_IDLE = "idle"
# The `retrieval.state` values of a not-ready answer whose catalogue is what holds readiness. Repair activity in an
# answer with any other state (a ready catalogue, or a ready answer) is not a rebuild of the target's catalogue.
RETRIEVAL_REBUILDING_STATES = frozenset({"warming", "unavailable"})
REPAIR_FAILED_RESULTS = frozenset({"error", "fold_failed", "waiting_for_space"})
REBUILD_PROGRESS = "progress"
REBUILD_FAILED = "failed"
# hosted-tenant-cell: the answer's `vault_store` block. `mode` is the vault's mode, read from the store itself:
# `file` or `store`, a closed protocol set. `last_outcome` is the code cell-init last recorded for a store
# migration or rollback, null before any attempt, or `unknown` when cell-init's record cannot be read.
VAULT_STORE_BLOCK = "vault_store"
VAULT_MODE_FILE = "file"
VAULT_MODE_STORE = "store"
VAULT_UNKNOWN = "unknown"
VAULT_NO_OUTCOME = "none"
# The shape of an outcome code, a protocol token: cellctl logs it, so free text from the cell never reaches a log.
_OUTCOME_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")


def recall_lag_verdict(body: bytes, *, after: timedelta) -> bool | None:
    """Whether one cell's readiness answer shows its recall serving a
    catalogue unchanged for at least `after`. Only `retrieval.state` and
    `retrieval.catalogue_unchanged_seconds` are read, and the body is never logged.

    False only when recall reads strictly ready, which the cell answers only
    once its catalogue has caught up. A lag younger than `after`, or with no
    age, is unknown (None): the cell measures the age from when its own
    process first saw that catalogue, so a cell restarted during a stall
    reports a young age for an old stall, and a RESOLVED then would end an
    alert while the stall goes on. An answer that cannot be read is unknown too."""

    try:
        payload = json.loads(body)
    # RecursionError: a cell's answer is not trusted, and deep nesting must not take the pass down.
    except (ValueError, RecursionError):
        return None
    retrieval = payload.get("retrieval") if isinstance(payload, dict) else None
    if not isinstance(retrieval, dict):
        return None
    state = retrieval.get("state")
    if state == RECALL_READY:
        return False
    if state != RECALL_LAGGING:
        return None
    age = retrieval.get("catalogue_unchanged_seconds")
    if isinstance(age, bool) or not isinstance(age, int | float):
        return None
    # Only a float can be NaN or infinite. An int compares with a float exactly
    # however large it is, but math.isfinite raises OverflowError on one no float can hold.
    if isinstance(age, float) and not math.isfinite(age):
        return None
    return True if age >= after.total_seconds() else None


def originals_verdict(body: bytes) -> bool | None:
    """Whether one cell's readiness answer counts a missing or damaged stored
    original. Only `originals.state` and `originals.unresolved` are read, and the
    body is never logged.

    False only when the cell's last fixity pass counted none. Before the first
    pass, with fixity off, or for an answer that cannot be read, it is unknown (None)."""

    try:
        payload = json.loads(body)
    # RecursionError: a cell's answer is not trusted, and deep nesting must not take the pass down.
    except (ValueError, RecursionError):
        return None
    originals = payload.get("originals") if isinstance(payload, dict) else None
    if not isinstance(originals, dict) or originals.get("state") != ORIGINALS_MEASURED:
        return None
    unresolved = originals.get("unresolved")
    if isinstance(unresolved, bool) or not isinstance(unresolved, int) or unresolved < 0:
        return None
    return unresolved > 0


def rebuild_evidence(body: bytes) -> str | None:
    """What a waiting target's readiness answer shows of its catalogue rebuild: REBUILD_PROGRESS while a
    repair is under way, REBUILD_FAILED when one ended with a result that retrying does not recover, and
    None for any other or unreadable answer. A ready or published answer is None too: it neither keeps a
    wait alive nor ends it, so a target that published but stays not ready for another reason misses its
    deadline once the last progress read is older than the tolerance. Only `status`, `retrieval.state`,
    `retrieval.repair.phase` and `retrieval.repair.last_result` are read; the body is never logged."""

    payload = _payload(body)
    retrieval = payload.get("retrieval") if payload is not None else None
    repair = retrieval.get("repair") if isinstance(retrieval, dict) else None
    if not isinstance(repair, dict):
        return None
    # The answer is untrusted: a list or an object where a string belongs would make a set lookup raise.
    phase, result, state = (value if isinstance(value, str) else None
                            for value in (repair.get("phase"), repair.get("last_result"), retrieval.get("state")))
    if phase in REPAIR_ACTIVE_PHASES:
        # Progress only while the catalogue itself holds readiness: a targeted repair after the catalogue
        # published, in a target that fails readiness for another reason, must not keep its wait alive.
        rebuilding = payload.get("status") != "ready" and state in RETRIEVAL_REBUILDING_STATES
        return REBUILD_PROGRESS if rebuilding else None
    if phase == REPAIR_IDLE and result in REPAIR_FAILED_RESULTS:
        return REBUILD_FAILED
    return None


def vault_store_state(body: bytes) -> tuple[str, str]:
    """The answer's (vault mode, last outcome). Each is VAULT_UNKNOWN when the answer cannot be read or does not
    carry a protocol value, and the outcome is VAULT_NO_OUTCOME before any attempt. Only `vault_store.mode` and
    `vault_store.last_outcome` are read; the body is never logged."""

    payload = _payload(body)
    block = payload.get(VAULT_STORE_BLOCK) if payload is not None else None
    if not isinstance(block, dict):
        return VAULT_UNKNOWN, VAULT_UNKNOWN
    mode = block.get("mode")
    # The answer is untrusted: compare only strings, so a list or an object where a string belongs cannot raise.
    mode = mode if isinstance(mode, str) and mode in (VAULT_MODE_FILE, VAULT_MODE_STORE) else VAULT_UNKNOWN
    outcome = block.get("last_outcome", VAULT_UNKNOWN)
    if outcome is None:
        outcome = VAULT_NO_OUTCOME
    elif not isinstance(outcome, str) or not _OUTCOME_CODE.fullmatch(outcome):
        outcome = VAULT_UNKNOWN
    return mode, outcome


STORE_SUCCESS = ("CELL_STORE_MIGRATED", "CELL_STORE_ROLLED_BACK", "CELL_STORE_ALREADY_STORE", "CELL_STORE_ALREADY_FILE")


def store_retry_after(body: bytes) -> str | None:
    """The reference that the cell asks for before another attempt; None when it asks for none it can name."""
    block = (_payload(body) or {}).get(VAULT_STORE_BLOCK)
    reference = block.get("retry_after") if isinstance(block, dict) else None
    return reference if isinstance(reference, str) and re.fullmatch(r"[0-9a-f]{64}", reference) else None


def store_attempt_allowed(body: bytes, outcome: str, retry: str | None, recorded: str | None = None) -> bool:
    """Only the failure the operator named may buy a fresh restore point.

    `recorded` is the reference of an attempt that the row still holds as open. It outlives the cell's own record,
    which a new volume does not have. The success codes are the closed cell-init protocol. Every other code
    requires a reference from the cell, including a refusal that this controller predates.
    """
    if outcome == VAULT_UNKNOWN:
        return False
    own = store_retry_after(body)
    if own is None and outcome not in (VAULT_NO_OUTCOME, *STORE_SUCCESS):
        return False
    needed = recorded or own
    # After a success nothing is left to retry, so an entry that the operator left behind asks for nothing.
    return retry == needed or (needed is None and outcome in STORE_SUCCESS)


def _payload(body: bytes) -> dict | None:
    try:
        payload = json.loads(body)
    # RecursionError: a cell's answer is not trusted, and deep nesting must not take the pass down.
    except (ValueError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def traffic_idle(body: bytes) -> tuple[int, float | None] | None:
    """The readiness `traffic` block's `inflight` and `last_request_age_seconds`, or
    None when either cannot be read. The age is None when the cell has handled no MCP
    request since it started. The body is never logged."""

    payload = _payload(body)
    traffic = payload.get("traffic") if payload is not None else None
    if not isinstance(traffic, dict) or not _count(traffic.get("inflight")) or "last_request_age_seconds" not in traffic:
        return None
    age = traffic["last_request_age_seconds"]
    if age is None:
        return traffic["inflight"], None
    if isinstance(age, bool) or not isinstance(age, int | float) or (isinstance(age, float) and not math.isfinite(age)):
        return None
    return traffic["inflight"], float(age)


def traffic_history(body: bytes) -> tuple[int, datetime, tuple[int, ...], tuple[int, ...]] | None:
    """The `/health/traffic-history` answer as (retention_hours, first bucket's UTC hour,
    request counts, observed seconds), or None when it cannot be read."""

    payload = _payload(body)
    if payload is None:
        return None
    retention = payload.get("retention_hours")
    requests = payload.get("requests")
    seconds = payload.get("observed_seconds")
    first_raw = payload.get("first_hour")
    if not (_count(retention) and retention > 0 and isinstance(requests, list) and isinstance(seconds, list)
            and len(requests) == len(seconds) and isinstance(first_raw, str)):
        return None
    if not all(_count(value) for value in requests) or not all(_count(value) for value in seconds):
        return None
    try:
        first = datetime.fromisoformat(first_raw.replace("Z", "+00:00"))
        if first.tzinfo is None:
            return None
        first = first.astimezone(UTC)
    # OverflowError: an offset that moves the last calendar hour past year 9999.
    except (ValueError, OverflowError):
        return None
    return retention, first, tuple(requests), tuple(seconds)


READ_COMPARISON_FIELD = "read_comparison"


def read_comparison_totals(body: bytes) -> list[dict] | None:
    """Read the fixed daily counters without retaining any other part of the response."""
    # The closed health protocol mirrors cell_read_comparison. No customer fields can be labels.
    commands = ("read_memory", "record_memory")
    verdicts = ("same", "differs", "not_compared", "handed_back")
    classes = ("none", "other", "truth", "governance", "store_moved", "memory",
               "too_large", "incomplete", "timeout", "unavailable", "expired", "error")
    found = _payload(body) if len(body) <= 16384 else None
    comparison = None if found is None else found.get(READ_COMPARISON_FIELD)
    rows = comparison.get("totals") if isinstance(comparison, dict) else None
    if not isinstance(rows, list) or len(rows) > len(commands) * len(verdicts) * len(classes):
        return None
    result = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        command, verdict, kind, count = (row.get(key) for key in ("command", "verdict", "class", "count"))
        if command not in commands or verdict not in verdicts or kind not in classes or type(count) is not int or count < 0:
            return None
        result.append({"command": command, "verdict": verdict, "class": kind, "count": count})
    return result
