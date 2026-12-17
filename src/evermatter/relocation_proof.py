"""Server-issued proof for the exact plan returned by a move or embed preview."""

from __future__ import annotations

import hmac
import json
import sqlite3
from pathlib import Path

from . import relation_review, request_budget, state_paths
from .cli_ops import OpError
from .governance import principal, receipts
from .vault_store import derivation

_MAC_HEX_LENGTH = 64


def _digest(root: Path, operation: str, transition: str, *, issue: bool) -> str | None:
    caller = principal.effective_principal()
    client = caller.client_binding
    # These authenticated fields survive queued writes. Legacy shared credentials keep their shared identity.
    binding = json.dumps([
        "relocation-preview-v1", str(state_paths.resolved_vault_path(root)), operation,
        caller.audience_id, caller.issuer_family, None if client is None else [client.issuer, client.client_id],
        transition,
    ], separators=(",", ":")).encode("utf-8")
    try:
        with request_budget.bound_to(derivation.READ_WAIT_SECONDS) as budget:
            check = request_budget.ReadCheckpoint(budget, bound_disclosure=True, parent=request_budget.current_checkpoint())
            with request_budget.checking(check):
                return receipts.relocation_preview_digest(root, binding, issue=issue)
    except (OSError, RuntimeError, sqlite3.Error, request_budget.ReadBudgetExhausted) as error:
        raise OpError(
            "RELOCATION_PREVIEW_UNAVAILABLE", "The preview receipt store is unavailable.",
            "Retry when the receipt store is available.",
        ) from error


def issue(root: Path, operation: str, transition: str) -> str:
    digest = _digest(root, operation, transition, issue=True)
    assert digest is not None
    return f"{transition}.{digest}"


def open_token(root: Path, operation: str, token: str | None) -> str | None:
    if token is None:
        return None
    if isinstance(token, str) and len(token) <= relation_review.MAX_DRAFT_TOKEN_ENCODED_BYTES + 1 + _MAC_HEX_LENGTH:
        transition, separator, supplied = token.partition(".")
        if transition and separator and len(supplied) == _MAC_HEX_LENGTH and token.isascii():
            expected = _digest(root, operation, transition, issue=False)
            if expected is not None and hmac.compare_digest(expected, supplied):
                return transition
    raise OpError(
        "LIFECYCLE_TRANSITION_INVALID_TOKEN", "The relocation proof is invalid for this call.",
        "Preview the same operation again and use the token it returns.",
    )
