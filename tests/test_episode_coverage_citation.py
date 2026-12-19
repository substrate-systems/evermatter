"""Compile coverage of a recap is citation: a live page names a recap in `sources:`.

The real chain runs here: `record_episode` writes the recap Source, a compiled note
cites it through the governed writer, source closure writes the back-ref, and the
audit family reads that one signal. The family says nothing about whether a note
states a decided item.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_episode_memory_command import _audience, _episodes, _record, _withhold_notes_from
from test_governance_egress import write_rule, write_scope

from evermatter import audit as audit_module
from evermatter import commands, episode_coverage, find
from evermatter import vault as vault_module
from evermatter.governance.principal import owner_principal, request_scope


@pytest.fixture(autouse=True)
def _owner():
    with request_scope(owner_principal(surface="mcp")):
        yield


def _cite(vault: Path, recap_path: str, title: str = "Lamp pick") -> None:
    """Write a live compiled note that cites the recap in its `sources:`."""
    arguments = {
        "content": "## Claim\n\nThe brass lamp was chosen.\n",
        "title": title,
        "note_type": "insight",
        "sources": [recap_path],
    }
    preview = commands.op_remember(vault, validate_only=True, **arguments)
    commands.op_remember(
        vault,
        **arguments,
        draft_id=preview["draft_id"],
        draft_hash=preview["draft_hash"],
        draft_token=preview["draft_token"],
        relation_disposition="reviewed_none",
        relation_review_hash=preview["draft_hash"],
        relation_review_reason="No relation exists in this fixture.",
    )


def _due(vault: Path) -> list:
    find.clear_cache()
    return audit_module.audit(vault, categories=["uncompiled_episode"]).findings


def test_a_note_that_cited_changed_decided_lines_does_not_cover_the_new_ones(vault: Path) -> None:
    """A revision reopens the page's lines: an old citation must not claim Decided lines it never held."""
    path = _record(vault, decided=["Buy the brass lamp", "Ship by rail"])["source"]["path"]
    _cite(vault, path)
    find.shared_resolver(vault)  # the count borrows a warm resolver, as a running service keeps one

    revised = _record(vault, decided=["Buy the brass lamp", "Ship by rail", "Pay by card"])

    assert revised["source"]["path"] == path
    assert (revised["compile"]["decided"], revised["compile"]["open"]) == (3, 3)
    (finding,) = _due(vault)
    assert (finding.meta["decided"], finding.meta["open"]) == (3, 3)
    assert finding.path == _episodes(vault)[-1].relative_to(vault).as_posix()

    # Saving a compiled note that names the page restores its back-reference.
    _cite(vault, path, title="Lamp pick, revised")
    assert _due(vault) == []


def test_a_cited_long_recap_counts_every_decided_line(vault: Path) -> None:
    """A recap saves in full within its body bound, and coverage reads every Decided line of it:
    a parser stricter than the writer would read a saved recap as no recap."""
    decided = [f"Decision {index:02d} " + "d" * 388 for index in range(12)]
    recorded = _record(
        vault,
        summary="s" * 600,
        decided=decided,
        said=[f"Statement {index} " + "w" * 488 for index in range(5)],
    )
    path = recorded["source"]["path"]
    body = vault_module.parse_frontmatter((vault / path).read_text(encoding="utf-8"))[1]
    assert episode_coverage.decided_lines(body) == tuple(decided)
    (finding,) = _due(vault)
    assert (finding.meta["decided"], finding.meta["open"]) == (12, 12)

    _cite(vault, path)

    # The audit, not the reply's compile block: that block borrows a warm resolver and reads "unchecked" under load.
    assert _due(vault) == []


def test_a_note_that_cited_unchanged_decided_lines_still_covers_them(vault: Path) -> None:
    """Only a change to the Decided lines reopens them: a revised summary or open item must not
    send an agent back over items a note already compiled."""
    path = _record(vault, decided=["Buy the brass lamp", "Ship by rail"])["source"]["path"]
    _cite(vault, path)
    find.shared_resolver(vault)

    revised = _record(
        vault, decided=["Buy the brass lamp", "Ship by rail"], open=["Pick the paint"],
        summary="Chose the brass lamp; the paint is still open.",
    )

    assert revised["source"]["path"] == path
    assert (revised["compile"]["decided"], revised["compile"]["open"]) == (2, 0)
    assert _due(vault) == []


def test_a_revision_file_an_earlier_release_left_still_counts_as_cited_text(
    vault: Path, earlier_layout: pytest.MonkeyPatch
) -> None:
    """An unfolded episode keeps older files that notes cite. The count reads them with the
    live page, or it re-opens lines that a note already holds."""
    lines = ["Buy the brass lamp", "Ship by rail"]
    first = _record(vault, decided=lines)["source"]["path"]
    live = _record(vault, decided=lines, open=["Pick the paint"])["source"]["path"]
    assert live != first
    _cite(vault, first)
    find.shared_resolver(vault)
    earlier_layout.undo()

    revised = _record(vault, decided=lines, open=["Pick the paint"], summary="The paint is still open.")

    assert revised["source"]["path"] == live
    assert (revised["compile"]["decided"], revised["compile"]["open"]) == (2, 0)


def test_a_citing_page_the_caller_cannot_see_reads_as_no_citation(vault: Path) -> None:
    """A withheld page must not close an item: the caller's item would then differ from the
    one an uncited recap gives, and the difference would show that a withheld page exists."""
    path = _record(vault, decided=["Buy the brass lamp"])["source"]["path"]
    (uncited,) = _due(vault)
    _cite(vault, path, title="Withheld lamp pick")
    with request_scope(_audience("client-a")):
        assert _due(vault) == [], "the audience sees the citing page until it is withheld"
    _withhold_notes_from(vault, "client-a")

    with request_scope(_audience("client-a")):
        (seen,) = _due(vault)

    assert (seen.detail, seen.proposed_fix, seen.meta) == (uncited.detail, uncited.proposed_fix, uncited.meta)


def test_a_withheld_title_namesake_does_not_reopen_a_cited_recap(vault: Path) -> None:
    recap = _record(vault)["source"]["path"]
    title = "Garden / floor plan"
    original = vault / recap
    original.write_text(
        vault_module.append_frontmatter_list_item(
            original.read_text(encoding="utf-8"), "ingested_into", f"[[{title}]]",
        ),
        encoding="utf-8",
    )
    visible = "Knowledge Base/Notes/visible-plan.md"
    withheld = "Knowledge Base/Notes/withheld-plan.md"
    (vault / visible).write_text(
        f'---\ntitle: {title}\ntype: insight\nstatus: active\nsources: ["[[{recap}]]"]\n---\n\n# Plan\n',
        encoding="utf-8",
    )
    write_scope(vault, paths=withheld, name="Private copy")
    write_rule(vault, ceiling=0, audience="client-a")
    with request_scope(_audience("client-a")):
        assert _due(vault) == []

    (vault / withheld).write_text(f"---\ntitle: {title}\ntype: insight\nstatus: active\n---\n\n# Private plan\n")
    with request_scope(_audience("client-a")):
        admitted = vault_module.writer_link_visibility(vault)
        assert admitted is not None and admitted(visible) and not admitted(withheld)
        assert _due(vault) == []


def test_a_body_that_is_not_a_recap_as_recorded_holds_no_lines() -> None:
    """A hand edit must read as no lines, never as a partial reading that closes a line."""
    assert episode_coverage.decided_lines("# Title\n\n## Capture\n\nSome prose, not a recap.\n") == ()
