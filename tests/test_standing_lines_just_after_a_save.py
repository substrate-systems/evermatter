"""A recall right after a save keeps the person's standing lines and their profiles.

The lookup that finds a line replaced by another page reads the graph. In a vault with a store, a save is committed
before its graph rows exist, so until they do no lookup can tell whether a line was replaced.
"""

from __future__ import annotations

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_store_mode_skill_fold import (  # noqa: F401 - the store-mode vault and its steps
    OWNER,
    _command,
    _settle,
    _store_thread,
    _whole_fold,
    served,
    stored,
)
from test_vault_store_migration import vault  # noqa: F401

from evermatter import recall_summary, session_units, unit_corrections, working_set_runtime
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import principal
from evermatter.vault_store import derivation, write
from evermatter.writer_lease import invoke_command

pytestmark = pytest.mark.timeout(300)  # a vault with a store starts slowly on a busy machine

KB = "Knowledge Base"
HABITS, PROFILE, LATER = f"{KB}/Notes/house-habits.md", f"{KB}/Notes/pottery-studio.md", f"{KB}/Notes/studio-review.md"
TURN = "Which celadon glaze suits the pottery studio?"
OLD, KEPT, HABIT = "Celadon glaze stays off the pottery wheel.", "Fire the pottery studio kiln at night.", "Cite every source."


def _page(front: str, body: str) -> bytes:
    return f"---\nstatus: active\nupdated: 2026-08-01\n{front}---\n\n{body}".encode()


@pytest.fixture
def low_floor(vault, monkeypatch):  # noqa: F811
    # Which profile a turn selects is not in question here, and neither is how fast a busy machine looks a line up.
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)
    conventions = vault / KB / "_Schema/activation-conventions.yaml"
    conventions.parent.mkdir(parents=True, exist_ok=True)
    conventions.write_text("schema_version: 1\nbudgets:\n  profile_lexical_floor: 0.01\n", encoding="utf-8")


def _save(root, writer, *pages: tuple[str, bytes]) -> None:
    with _store_thread(root, writer):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "save", puts=tuple(write.PagePut(rel, body) for rel, body in pages),
        ))


def _recall(root) -> dict:
    with principal.request_scope(OWNER):
        packet = invoke_command(_command("activate_context"), root, turn=TURN, max_chars=8000)
    working_set_runtime.join_builds(root)
    return packet


def _lines(packet: dict) -> tuple[list[str], list[str]]:
    """The standing lines and the profile lines of a whole packet."""
    profiles = packet["domain_profiles"]["profiles"]
    return [item["text"] for item in packet["stance"]["items"]], [line["text"] for entry in profiles for line in entry["lines"]]


def test_a_recall_right_after_a_save_serves_the_lines_and_says_that_it_could_not_check_them(
    low_floor, served, monkeypatch,  # noqa: F811
):
    root, writer = served
    _save(root, writer, (HABITS, _page("type: insight\ntitle: House habits\nstance: true\n", f"- [rule] {HABIT} ^cite\n")), (
        PROFILE, _page("type: profile\ntitle: Pottery studio\ntopics: [business]\n", (
            f"## Constraint\n- id: wheel\n\n{OLD}\n\n## Requirement\n- id: night\n\n{KEPT}\n"
        )),
    ))
    _settle(root, writer)
    _whole_fold(root)
    before = _recall(root)
    assert _lines(before) == ([HABIT], [OLD, KEPT]), (before["stance"], before["domain_profiles"])
    assert "unchecked" not in before["stance"] and "unchecked" not in before["domain_profiles"]

    with monkeypatch.context() as behind:
        behind.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        _save(root, writer, (LATER, _page("type: insight\ntitle: Studio review\n", (
            "## Constraint\n- id: brush\n- relations: supersedes: [[Notes/pottery-studio#wheel]]\n\n"
            "Celadon glaze may go on the pottery wheel.\n"
        ))))
        after = _recall(root)

    assert _lines(after) == ([HABIT], [OLD, KEPT]), (after["stance"], after["domain_profiles"])
    for packet in (after, recall_summary.project(after)):
        for name in ("stance", "domain_profiles"):
            assert packet[name]["unchecked"] == session_units.UNCHECKED_LINES, packet[name]
    for name, shown in (("stance", hook._format_stance_block), ("domain_profiles", hook._format_domain_profiles_block)):
        assert session_units.UNCHECKED_LINES in shown(after[name])

    _settle(root, writer)
    settled = _recall(root)
    assert _lines(settled) == ([HABIT], [KEPT]), (settled["stance"], settled["domain_profiles"])
    assert "unchecked" not in settled["stance"] and "unchecked" not in settled["domain_profiles"]
