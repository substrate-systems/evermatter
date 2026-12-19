"""The refusal every pack operation raises: a code, what is wrong and exactly what to change."""

from __future__ import annotations

from typing import Any

from .. import request_budget
from ..save_answer import BUSY_CODE


class PackError(ValueError):
    """A pack operation refused. ``fix`` names exactly what the caller changes; ``details`` is diagnostics only."""

    def __init__(self, code: str, reason: str, fix: str, **details: Any) -> None:
        super().__init__(f"{code}: {reason} {fix}")
        self.code = code
        self.reason = reason
        self.fix = fix
        self.details = {key: value for key, value in details.items() if value is not None}

    def as_dict(self) -> dict[str, Any]:
        """The refusal as a tool result: the outcome first, the code and details in a marked diagnostics part."""
        return {
            "outcome": f"{self.reason} {self.fix}",
            "diagnostics": {"code": self.code, **self.details},
        }


def raise_if_busy(refusal: BaseException) -> None:
    """Raise a busy refusal from the collection store as it is: the store is only occupied, and the caller retries.

    A part that could not be read because the store was busy is no fault of the part, so no caller records it as
    unverifiable, moved or held.
    """
    if getattr(refusal, "code", None) == BUSY_CODE:
        raise refusal


#: Said by every refusal of an unfinished install or upgrade: a rerun cannot finish what only the commit refuses.
WAY_OUT = " If a rerun cannot finish it, call pack.disable to settle the unfinished operation."


class Pause(Exception):
    """The confirmed operation has a durable point from which the same call resumes."""

    def result(self, action: str, entry: Any) -> dict[str, Any]:
        args = f"for {entry.id}" if action in ("enable", "disable") else "with the same source and plan_id"
        return {"paused": True, "outcome": f"pack.{action} paused to return before the request deadline. "
                f"Run pack.{action} again {args} to finish. Skill changes may be incomplete.",
                "diagnostics": {"pack": entry.id, "plan_id": entry.plan_id, "state": entry.state}}


def checkpoint() -> None:
    if not request_budget.can_afford(request_budget.DELIVERY_RESERVE_SECONDS):
        raise Pause()
