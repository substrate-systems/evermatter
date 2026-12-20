"""List a vault's speech terms through `schema_memory`, as a person or an agent does."""

from __future__ import annotations

from pathlib import Path

from evermatter import commands
from evermatter.governance.principal import library_scope


def save_terms(vault: Path, labels: list[str]) -> None:
    """Make `labels`, in this order, the vault's speech terms."""
    with library_scope():
        current = commands.op_schema_memory(vault, subject="speech-terms", operation="inspect")
        commands.op_schema_memory(
            vault,
            subject="speech-terms",
            operation="save",
            # A saved overlay lists its entries by key, so the zero-padded keys carry the order.
            proposal={"upsert": {f"term-{n:02d}": {"label": label} for n, label in enumerate(labels)}},
            expected_hash=current["content_hash"],
            why="List the speech terms that the test decodes with.",
        )
