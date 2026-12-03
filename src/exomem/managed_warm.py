"""The serving warm-state rule shared by the supervisor and launcher refresh."""

from __future__ import annotations

from typing import Any


def serving_warm_hold(payload: dict[str, Any]) -> str | None:
    """Explain why the reported warm state makes stopping the worker unsafe."""
    if not payload:
        raise ValueError("the serving worker did not report readiness")
    if (payload.get("matrix_warm") or {}).get("state") == "running":
        return "the serving worker is still warming its embedding matrix"
    repair = ((payload.get("retrieval") or {}).get("repair") or {}).get("phase")
    # These are the idle and targeted phases of the worker readiness protocol.
    if repair and repair not in {"idle", "targeted"}:
        return "the serving worker is running a full lexical repair"
    return None
