"""A note summary is one line: a line break inside it folds into a space instead of a refusal."""

from __future__ import annotations

from pathlib import Path

import pytest

from evermatter import commands
from evermatter import vault as vault_module
from evermatter.governance.principal import owner_principal, request_scope


@pytest.fixture(autouse=True)
def _owner():
    with request_scope(owner_principal(surface="mcp")):
        yield


def test_a_summary_with_a_line_break_saves_as_one_line(vault: Path) -> None:
    """Defect: an agent that wrapped a summary over two lines lost the whole note to INVALID_NOTE."""
    arguments = {
        "content": "## Claim\n\nThe brass lamp was chosen.\n",
        "title": "Lamp pick",
        "note_type": "insight",
        "summary": "first part\nsecond part",
    }
    preview = commands.op_remember(vault, validate_only=True, **arguments)
    saved = commands.op_remember(
        vault,
        **arguments,
        draft_id=preview["draft_id"],
        draft_hash=preview["draft_hash"],
        draft_token=preview["draft_token"],
        relation_disposition="reviewed_none",
        relation_review_hash=preview["draft_hash"],
        relation_review_reason="No relation exists in this fixture.",
    )

    page = vault / saved["path"]
    frontmatter = vault_module.parse_frontmatter(page.read_text(encoding="utf-8"))[0]
    assert frontmatter["summary"] == "first part second part"
