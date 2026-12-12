"""The refusal every pack operation raises: a code, what is wrong and exactly what to change."""

from __future__ import annotations

from typing import Any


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


#: Said by every refusal of an unfinished install or upgrade: a rerun cannot finish what only the commit refuses.
WAY_OUT = " If a rerun cannot finish it, call pack.disable to settle the unfinished operation."
