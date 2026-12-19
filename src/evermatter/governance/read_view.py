"""Read views: a caller's per-call selection of the owner-declared part of the vault it may read.

A call selects a view through MCP request metadata. The owner's policy declares the view's
membership with one scope whose `serves_view` names the kind. The connector ceiling carries the
view (`connector_boundary.ceiling`), so every floor that reads the ceiling narrows to it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .policy import Policy

#: The MCP request metadata key that selects a view, on the channel of the idempotency key.
META_KEY = "io.exomem/read_view"
#: The service feature that each operation accepting a view declares in its `mcp_meta`.
FEATURE = "read_views"
# The service contract fixes these protocol tokens; they are not a content vocabulary. The owner's
# policy decides what each view holds, through the selectors of the scope that serves it.
#: The kinds this release serves. A reserved kind refuses as unknown until a release serves it.
SERVED = ("owner_memory",)


def name_tag(draft_id: str) -> str | None:
    """The tail that a view gives a created note's file name: `-` and the last eight hex digits of its draft id.

    None for a draft id that is not a UUID.
    """
    import uuid

    try:
        return f"-{uuid.UUID(draft_id).hex[-8:]}"
    except (TypeError, ValueError, AttributeError):
        return None


def parse(value: object) -> str:
    """The served kind that `value` names. Raises `READ_VIEW_UNKNOWN` for anything else."""
    from ..cli_ops import OpError

    if isinstance(value, str) and value in SERVED:
        return value
    raise OpError(
        "READ_VIEW_UNKNOWN",
        f"{META_KEY} must name a read view that this server serves: {', '.join(SERVED)}",
        f"Send one of {', '.join(SERVED)}, or send no {META_KEY} to read without a view.",
    )


def serving_scope(compiled: Policy, kind: str) -> str | None:
    """The id of the scope that serves `kind`, or None when no scope declares it.

    The compile refuses a policy in which two scopes serve one kind, so at most one matches.
    """
    return next((scope_id for scope_id, scope in sorted(compiled.scopes.items()) if scope.serves_view == kind), None)


def declares_any(compiled: Policy) -> bool:
    """Whether some scope of `compiled` serves a view: the condition of the state floor."""
    return any(scope.serves_view is not None for scope in compiled.scopes.values())


def undeclared(kind: str) -> Exception:
    from ..cli_ops import OpError

    return OpError(
        "READ_VIEW_UNDECLARED",
        f"no governance scope serves the read view {kind}",
        f"Ask the owner to declare one scope with serves_view: {kind}, or send no {META_KEY}.",
    )


def unsupported(operation: str, *, reason: str | None = None) -> Exception:
    from ..cli_ops import OpError

    return OpError(
        "READ_VIEW_UNSUPPORTED",
        reason or f"{operation} does not accept a read view",
        f"Send {operation} without {META_KEY}, or use an operation that declares the {FEATURE} feature.",
    )


def write_outside() -> Exception:
    from ..cli_ops import OpError

    # No path: a proposed path can carry what the writer found in the vault around it.
    return OpError(
        "READ_VIEW_WRITE_OUTSIDE",
        "the proposed note would not belong to the read view of this call",
        "Write the note where the view's scope selects it, or send the write without a view.",
    )
