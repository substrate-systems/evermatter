"""Compare the conversation carry on a turn that says only a referential cue."""

import pytest

from test_equal_recall_turns import (  # noqa: F401
    SETUP,
    built_engine,
    coordinator_url,
    engine,
    packets,
    release,
    runtime_dir,
    said,
    same_parts,
    vault_root,
)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_referential_cue_can_carry_the_latest_user_subject(vault_root, engine, tmp_path, packets):  # noqa: F811
    pages = {"Knowledge Base/Systems/Ruvellan sluice.md": (
        "---\ntype: note\nstatus: active\n---\n\n# Ruvellan sluice\n\nThe sluice keeps the basin clear.\n"
    )}
    args = said("Continue.", "u Ruvellan sluice")
    [packet] = same_parts(vault_root, engine, tmp_path, packets, pages, [args], files=True, steps=(SETUP,))
    [lead] = packet["turn_slice"]["items"]
    assert (lead["title"], lead["match"], lead["origin"], lead["evidence"]) == (
        "Ruvellan sluice", "partial", "conversation", ["conversation"],
    )
