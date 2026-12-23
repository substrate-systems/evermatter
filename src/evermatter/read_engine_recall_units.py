"""The rules of the recall parts that serve single units of a page, and that open and close the packet.

``native/read-engine/src/recall/units/mod.rs`` lists the parts. Each function takes the vault's root and the
request's arguments, and returns the vocabulary and the constants that Python's own block reads, never a result of
that block. It runs within the caller's surface, so that a text spells its calls as Python's does.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

#: The rules of each part, by the part's name in the engine: the frame's ``state.recall.parts``.
PARTS: dict[str, Callable[[Path, Mapping[str, Any]], Any]] = {}
