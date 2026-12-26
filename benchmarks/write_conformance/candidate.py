"""What serves a case's calls in a twin: Python itself, or a core that stands in for it.

`Candidate` is the place where the Rust core comes in. Its adapter answers `call` through the core and hands the
core the step's clock and ids, which `sources` holds still for Python, so that both sides stamp and mint the same.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple, Protocol

from read_conformance.serve import Door, Outcome

from evermatter.stored_rows import Rows

from .cases import Step

AUDIENCE = "external"


class At(NamedTuple):
    """Where a run stands: the case and the number of the step in it."""

    case: str
    step: int


class Candidate(Protocol):
    async def call(self, at: At, step: Step, arguments: Mapping[str, Any]) -> Outcome:
        """Answer one public call."""
        ...

    def settled(self, at: At, before: Rows) -> bool:
        """The step's rows are derived. Return True after changing the store, which only a doctored core does."""
        ...


class Python:
    """The product as it is served."""

    def __init__(self, door: Door, store: Path) -> None:
        self.door = door
        self.store = store

    async def call(self, at: At, step: Step, arguments: Mapping[str, Any]) -> Outcome:
        return await self.door.call(step.tool, arguments, AUDIENCE if step.external else None)

    def settled(self, at: At, before: Rows) -> bool:
        return False
