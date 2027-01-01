"""A governed write changes a profile page only from a preview of the same resulting content.

The workflow under test is an agent editing the owner's profile: it previews the change, the owner sees the
resulting lines, and only then does the commit land. Each check names what a one-call rewrite would break.
The files edited directly in the vault are not governed writes and are not covered.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from evermatter import (
    commands,
    context_catalogue,
    profile_lines,
    semantic_contract,
    semantic_writes,
    server,
)
from evermatter import vault as vault_module

KB = "Knowledge Base"
PROFILE = f"{KB}/Notes/Profiles/games.md"
NOTE = f"{KB}/Notes/Insights/games-log.md"
CHEAP = "- [rule] Tactical cooperative play only. ^coop\n"
RELATIONS = "\n## Relations\n"


def _page(kind: str, name: str, line: str) -> str:
    return f"---\ntitle: {name}\ntype: {kind}\nstatus: draft\ntopics: [games]\n---\n\n# {name}\n\n{line}{RELATIONS}"


@pytest.fixture
def pages(vault: Path, owner_scope: None) -> Path:
    for path, kind in ((PROFILE, "profile"), (NOTE, "insight")):
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_text(_page(kind, Path(path).stem, CHEAP), encoding="utf-8")
    return vault


def _edit(vault: Path, path: str, **operation: object) -> dict:
    return commands.op_edit_memory(
        vault, path=path, why="change a rule",
        operation={"kind": "replace_string", **operation},
    )


def _bytes(vault: Path, path: str) -> bytes:
    return (vault / path).read_bytes()


def test_an_unreviewed_profile_edit_is_refused_and_leaves_the_page(pages: Path) -> None:
    before = _bytes(pages, PROFILE)

    # Each tool's refusal names the arguments that tool sends, not another tool's.
    with pytest.raises(ValueError, match="PROFILE_PREVIEW_REQUIRED.*validate_only=true.*transition_token"):
        _edit(pages, PROFILE, old_string="Tactical", new_string="Slow")

    assert _bytes(pages, PROFILE) == before


def test_a_reviewed_profile_edit_commits_exactly_the_previewed_content(pages: Path) -> None:
    change = {"old_string": "Tactical", "new_string": "Slow"}
    preview = _edit(pages, PROFILE, validate_only=True, **change)
    token = preview["semantic"]["transition_token"]

    _edit(pages, PROFILE, transition_token=token, **change)

    assert b"- [rule] Slow cooperative play only." in _bytes(pages, PROFILE)
    assert preview["semantic"]["after_hash"] == vault_module.content_hash(_bytes(pages, PROFILE).decode())


def test_a_review_of_another_change_is_refused_and_leaves_the_page(pages: Path) -> None:
    token = _edit(pages, PROFILE, validate_only=True, old_string="Tactical", new_string="Slow")["semantic"]["transition_token"]
    before = _bytes(pages, PROFILE)

    with pytest.raises(ValueError, match="LIFECYCLE_TRANSITION_MISMATCH"):
        _edit(pages, PROFILE, transition_token=token, old_string="Tactical", new_string="Reckless")

    assert _bytes(pages, PROFILE) == before


def test_an_ordinary_note_edits_without_a_preview(pages: Path) -> None:
    _edit(pages, NOTE, old_string="Tactical", new_string="Slow")

    assert b"- [rule] Slow cooperative play only." in _bytes(pages, NOTE)


def test_an_added_line_needs_the_preview_of_that_line(pages: Path) -> None:
    line = {"operation": "add", "category": "rule", "content": "Prefer short sessions."}
    with pytest.raises(ValueError, match='PROFILE_PREVIEW_REQUIRED.*operation="validate".*transition_token'):
        commands.op_observe_memory(pages, PROFILE, **line)
    preview = commands.op_observe_memory(pages, PROFILE, **{**line, "operation": "validate"})

    commands.op_observe_memory(pages, PROFILE, transition_token=preview["semantic"]["transition_token"], **line)

    assert b"Prefer short sessions." in _bytes(pages, PROFILE)


def test_a_new_profile_needs_its_preview_hash(vault: Path, owner_scope: None) -> None:
    page = {"content": CHEAP, "title": "Games", "note_type": "profile", "status": "draft", "topics": ["games"]}
    with pytest.raises(ValueError, match="PROFILE_PREVIEW_REQUIRED.*validate_only=true.*draft_hash"):
        commands.op_remember(vault, **page)
    # The writer names a new page from its title, so the test finds it in the profile area.
    assert not list((vault / KB / "Notes" / "Profiles").glob("*.md"))
    preview = commands.op_remember(vault, **page, validate_only=True)

    commands.op_remember(
        vault, **page, draft_id=preview["draft_id"], draft_hash=preview["draft_hash"], draft_token=preview["draft_token"],
    )

    (created,) = (vault / KB / "Notes" / "Profiles").glob("*.md")
    assert created.read_text(encoding="utf-8").endswith(CHEAP)


def test_a_profile_is_not_replaced_by_another_page_even_with_a_preview(pages: Path) -> None:
    # A successor page would not keep the profile's domain and would become the global profile.
    before = _bytes(pages, PROFILE)
    page = {"content": "Games now live in the games log.", "note_type": "insight", "title": "Games log two"}

    with pytest.raises(ValueError, match="PROFILE_SUPERSESSION_REFUSED.*edit_note"):
        commands.op_replace(
            pages, old_path=PROFILE, reason="fold the profile into a note", validate_only=True, **page,
        )

    assert _bytes(pages, PROFILE) == before


def test_a_profile_file_created_through_the_file_writer_needs_its_preview_hash(vault: Path, owner_scope: None) -> None:
    page = {"path": PROFILE, "content": f"# Games\n\n{CHEAP}", "frontmatter": {"type": "profile", "status": "draft", "topics": ["games"]}}
    with pytest.raises(ValueError, match="PROFILE_PREVIEW_REQUIRED"):
        commands.op_create_file(vault, **page)
    assert not (vault / PROFILE).exists()
    preview = commands.op_create_file(vault, **page, validate_only=True)

    commands.op_create_file(
        vault, **page, draft_id=preview["draft_id"], draft_hash=preview["draft_hash"], draft_token=preview["draft_token"],
    )

    assert (vault / PROFILE).is_file()


def _public(mcp, tool: str, **arguments: object) -> dict:
    """One call to a typed tool, as a connected agent sends it."""
    result = asyncio.run(mcp.call_tool(tool, arguments, run_middleware=True))
    return result.structured_content


@pytest.fixture
def mcp(pages: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(pages))
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    return server.build_server(require_auth=False)


def test_a_connected_agent_edits_a_profile_with_the_review_its_preview_returned(pages: Path, mcp) -> None:
    edit = {"note": PROFILE, "why": "change a rule", "action": "replace_text", "old_text": "Tactical", "new_text": "Slow"}
    assert _public(mcp, "edit_note", **edit)["error"]["code"] == "PROFILE_PREVIEW_REQUIRED"
    preview = _public(mcp, "edit_note", **edit, preview=True)["semantic"]
    # The proof alone does not show the owner agreed; the preview must say so where the agent reads the proof.
    assert preview["next_action"] == semantic_writes.PROFILE_PREVIEW_NEXT_ACTION

    _public(mcp, "edit_note", **edit, review=preview["review_token"])

    assert b"- [rule] Slow cooperative play only." in _bytes(pages, PROFILE)


def test_a_connected_agent_adds_a_profile_line_with_the_review_its_preview_returned(pages: Path, mcp) -> None:
    line = {"note": PROFILE, "category": "rule", "text": "Prefer short sessions."}
    refused = _public(mcp, "add_observation", **line)["error"]
    assert refused["code"] == "PROFILE_PREVIEW_REQUIRED"
    assert "preview=true" in refused["message"] and "`review`" in refused["message"]
    review = _public(mcp, "add_observation", **line, preview=True)["semantic"]["review_token"]

    _public(mcp, "add_observation", **line, review=review)

    assert b"Prefer short sessions." in _bytes(pages, PROFILE)


@pytest.mark.parametrize(
    ("claim", "written"),
    [
        ({"action": "supersede_observation", "text": "Slow cooperative play only."}, "supersedes: [[#coop]]"),
        ({"action": "assess_observation", "verdict": "confirmed", "kind": "claim"}, "verdict: confirmed"),
    ],
)
def test_a_connected_agent_corrects_a_profile_claim_with_the_review_its_preview_returned(
    pages: Path, mcp, claim: dict, written: str
) -> None:
    edit = {"note": PROFILE, "why": "the group changed", "unit": "coop", **claim}
    assert _public(mcp, "edit_note", **edit)["error"]["code"] == "PROFILE_PREVIEW_REQUIRED"
    before = _bytes(pages, PROFILE)
    preview = _public(mcp, "edit_note", **edit, preview=True)["semantic"]
    assert preview["next_action"].endswith(semantic_writes.PROFILE_PREVIEW_NEXT_ACTION)
    assert _bytes(pages, PROFILE) == before

    _public(mcp, "edit_note", **edit, review=preview["review_token"])

    assert written in _bytes(pages, PROFILE).decode("utf-8")


def test_a_connected_agent_creates_a_profile_with_the_review_its_preview_returned(vault: Path, owner_scope: None, monkeypatch) -> None:
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    mcp = server.build_server(require_auth=False)
    page = {
        "title": "Games", "content": CHEAP, "type": "profile", "fields": {"topics": ["games"]},
        "unlinked_reason": "a new profile has nothing to link yet",
    }
    assert _public(mcp, "create_note", **page)["error"]["code"] == "PROFILE_PREVIEW_REQUIRED"
    preview = _public(mcp, "create_note", **page, preview=True)
    assert preview["next_action"] == semantic_writes.PROFILE_PREVIEW_NEXT_ACTION
    # A value the preview did not return is refused before it reaches the writer, and names the preview.
    refusal = _public(mcp, "create_note", **page, review=preview["review_token"][:-4])["error"]
    assert refusal["code"] == "INVALID_ARGUMENT" and "preview" in refusal["message"]

    _public(mcp, "create_note", **page, review=preview["review_token"])

    (created,) = (vault / KB / "Notes" / "Profiles").glob("*.md")
    assert created.read_text(encoding="utf-8").endswith(CHEAP)


def test_a_connected_agent_cannot_promote_a_note_to_a_profile_by_superseding_it(pages: Path, mcp) -> None:
    # The successor would carry no reviewed domain; a new profile starts from create_note.
    before = _bytes(pages, NOTE)
    page = {"note": NOTE, "title": "Games", "content": CHEAP, "type": "profile", "why": "make it the profile"}

    refusal = _public(mcp, "supersede_note", **page, preview=True)["error"]

    assert refusal["code"] == "PROFILE_SUPERSESSION_REFUSED"
    assert _bytes(pages, NOTE) == before


# The refusal's step is followed as written: each grouped operation previews and commits with its own arguments.


def test_a_superseded_profile_line_follows_the_step_its_refusal_names(pages: Path) -> None:
    claim = {"operation": "supersede", "unit": "coop", "content": "Prefer short sessions.", "reason": "owner changed it"}
    with pytest.raises(ValueError, match="PROFILE_PREVIEW_REQUIRED.*validate_only=true.*transition_token"):
        commands.op_observe_memory(pages, PROFILE, **claim)
    preview = commands.op_observe_memory(pages, PROFILE, validate_only=True, **claim)

    commands.op_observe_memory(pages, PROFILE, transition_token=preview["semantic"]["transition_token"], **claim)

    assert b"Prefer short sessions." in _bytes(pages, PROFILE)


def test_an_overwritten_profile_file_follows_the_step_its_refusal_names(pages: Path) -> None:
    page = {"path": PROFILE, "content": f"# Games\n\n{CHEAP}- [rule] Slow play.\n", "overwrite": True,
            "frontmatter": {"type": "profile", "status": "draft", "topics": ["games"]}}
    with pytest.raises(ValueError, match="PROFILE_PREVIEW_REQUIRED.*validate_only=true.*draft_token"):
        commands.op_create_file(pages, **page)
    preview = commands.op_create_file(pages, **page, validate_only=True)

    commands.op_create_file(pages, **page, draft_token=preview["draft_token"])

    assert b"Slow play." in _bytes(pages, PROFILE)


def test_an_appended_profile_file_follows_the_step_its_refusal_names(pages: Path) -> None:
    line = {"path": PROFILE, "content": "\n## Notes\n\n- [rule] Short sessions.\n"}
    with pytest.raises(ValueError, match="PROFILE_PREVIEW_REQUIRED.*validate_only=true.*semantic_transition_token"):
        commands.op_append_to_file(pages, **line)
    preview = commands.op_append_to_file(pages, **line, validate_only=True)

    commands.op_append_to_file(pages, **line, semantic_transition_token=preview["transition_token"])

    assert b"Short sessions." in _bytes(pages, PROFILE)


def test_an_edit_spelled_back_for_the_agent_keeps_the_review_it_carried() -> None:
    """Defect: a refusal's retry spelled an edit_memory call as an edit_note call without its review, so the retry
    that named the missing reason sent the edit without its proof."""
    from evermatter import public_tools

    spelled = public_tools.TOOLS["edit_note"].spell("edit_memory", {
        "path": PROFILE, "why": "change a rule",
        "operation": {"kind": "replace_string", "old_string": "Tactical", "new_string": "Slow",
                      "transition_token": "token-from-the-preview"},
    })

    assert spelled is not None and spelled["review"] == "token-from-the-preview"


# The page an agent adds to may already hold the line in other words. Before the preview named the lines that stand
# there, the agent could not know, and the person got the same goal twice.

LINES = (
    "- [comfort] Subtitles are always on.\n"
    "- [rule] Tactical cooperative play only. ^coop\n"
    "- [rule] Finish one game before starting the next.\n"
)
SUBTITLES = "Subtitles are always on."
COOP = "Tactical cooperative play only."
FINISH = "Finish one game before starting the next."
TRAVEL = f"{KB}/Notes/Profiles/travel.md"
SAME_CATEGORY = (
    "This page already has lines of the same category, in `existing_lines`. If one of them already says this, change "
    "that line instead of adding another."
)


def _live(vault: Path, path: str, lines: str, kind: str = "profile", status: str = "active", topic: str = "games") -> None:
    """A page that recall serves, unless `status` is another one: a draft page has no live line."""
    text = _page(kind, Path(path).stem, lines).replace("status: draft", f"status: {status}")
    text = text.replace("[games]", f"[{topic}]")
    (vault / path).parent.mkdir(parents=True, exist_ok=True)
    (vault / path).write_text(text, encoding="utf-8")


def _add(vault: Path, text: str) -> dict:
    """The preview of one added line, as the grouped tool returns it."""
    return commands.op_observe_memory(vault, PROFILE, operation="validate", category="rule", content=text)["semantic"]


def _listed(preview: dict) -> list[str]:
    return [line["text"] for line in preview.get("existing_lines", ())]


def test_a_new_profile_line_is_previewed_beside_the_lines_of_its_category(pages: Path, mcp, monkeypatch) -> None:
    from test_context_catalogue import _built

    _live(pages, PROFILE, LINES)
    _built(pages).close()
    monkeypatch.setattr(profile_lines, "REPLACEMENT_SECONDS", 30.0)

    preview = _public(
        mcp, "add_observation", note=PROFILE, category="rule", text="One game at a time, to its end.", preview=True,
    )["semantic"]

    # Each further sentence makes an agent less likely to act on this one, so an ordinary page adds only how many lines
    # of other categories it has, and what an agent must do before it commits.
    assert _listed(preview) == [COOP, FINISH]
    assert preview["next_action"] == (
        f"{SAME_CATEGORY} Lines of other categories, not listed: 1. {semantic_writes.PROFILE_PREVIEW_NEXT_ACTION}"
    )
    # The id that names a listed line is the one that edit_note takes.
    changed = _public(
        mcp, "edit_note", note=PROFILE, why="say it better", action="edit_observation",
        observation=preview["existing_lines"][1]["id"], text="Finish each game before the next.", preview=True,
    )["semantic"]
    assert changed["review_token"] and _listed(changed) == [COOP]


@pytest.mark.parametrize("status", ["active", "draft"])
def test_the_lines_of_other_categories_are_listed_only_while_the_category_has_none(pages: Path, status: str) -> None:
    comfort = [f"Comfort number {number}." for number in range(83)]
    other = "".join(f"- [comfort] {text}\n" for text in comfort)
    _live(pages, PROFILE, other, status=status)

    preview = _add(pages, "One game at a time.")

    if status == "draft":
        assert "existing_lines" not in preview and "not active" in preview["next_action"]
    else:
        assert _listed(preview) == comfort[:80]
        assert preview["next_action"].startswith(
            "No line of this category was found on this page, but it has lines of other categories, in `existing_lines`. "
            "If one of them already says this, change that line instead of adding another. Left out of this list: 3."
        )
    # Beside a line of the category, the other ones are not listed, and their number says that they are there.
    _live(pages, PROFILE, f"{other}- [rule] {FINISH}\n")
    beside = _add(pages, "One game at a time.")
    assert _listed(beside) == [FINISH] and "Left out" not in beside["next_action"]
    assert "Lines of other categories, not listed: 83." in beside["next_action"]


def test_the_preview_shows_a_line_with_its_exception_as_recall_does(pages: Path) -> None:
    _live(pages, PROFILE, "- [rule] No long games on weekdays. (except with friends)\n- [rule] Quiet games late. #sound\n")

    assert _listed(_add(pages, "Short games in the week.")) == [
        "No long games on weekdays. (except with friends)", "Quiet games late. #sound"]
    # Another exception makes another line, and the edited line is not listed beside itself.
    edited = _edit(pages, PROFILE, validate_only=True, old_string="except with friends", new_string="except on holidays")
    assert _listed(edited["semantic"]) == ["Quiet games late. #sound"]


@pytest.mark.parametrize(("old", "new"), [
    (f"- [rule] {FINISH}\n", "- [goal] Text I can read from the sofa.\n"),
    (f"- [rule] {FINISH}\n", f"- [goal] {FINISH}\n"),
], ids=["a line of one category for one of another", "only the category"])
def test_an_edit_that_gives_a_category_its_first_line_lists_the_others(pages: Path, old: str, new: str) -> None:
    _live(pages, PROFILE, f"- [comfort] Large text.\n- [rule] {FINISH}\n")

    preview = _edit(pages, PROFILE, validate_only=True, old_string=old, new_string=new)["semantic"]

    assert _listed(preview) == ["Large text."]
    assert preview["next_action"].startswith(profile_lines.OTHER_CATEGORIES)


def test_a_correction_into_a_new_category_lists_the_others(pages: Path) -> None:
    _live(pages, PROFILE, "- [comfort] Large text.\n- [rule] Small text is fine. ^small\n")

    def correct(category: str) -> dict:
        return commands.op_observe_memory(
            pages, PROFILE, validate_only=True, operation="supersede", unit="small", category=category,
            content="Text I can read from the sofa.", reason="a new screen",
        )["semantic"]

    preview = correct("goal")
    assert _listed(preview) == ["Large text."] and preview["next_action"].startswith(profile_lines.OTHER_CATEGORIES)
    # The replaced line has the category, so the new one is not its first.
    assert "existing_lines" not in correct("rule")


def test_a_preview_that_lists_every_category_reads_the_page_once(
    pages: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second read would double how long the person waits, with its own time limit for each lookup."""
    _live(pages, PROFILE, "- [comfort] Large text.\n")
    admitted, admit = [], profile_lines.session_units.admit
    monkeypatch.setattr(
        profile_lines.session_units, "admit", lambda *args, **kwargs: admitted.append(1) or admit(*args, **kwargs),
    )

    preview = _add(pages, "One game at a time.")

    assert _listed(preview) == ["Large text."] and preview["next_action"].startswith(profile_lines.OTHER_CATEGORIES)
    assert len(admitted) == 1


def test_each_of_several_new_lines_is_judged_by_its_own_category(pages: Path) -> None:
    _live(pages, PROFILE, f"- [comfort] Large text.\n- [rule] {FINISH}\n")

    def preview(new: str, old: str = f"- [rule] {FINISH}\n") -> dict:
        return _edit(pages, PROFILE, validate_only=True, old_string=old, new_string=new)["semantic"]

    # A second rule, and the page's first goal, which can repeat the comfort line.
    both = preview(f"- [rule] {FINISH}\n- [rule] One game at a time.\n- [goal] Text I can read from the sofa.\n")
    assert _listed(both) == ["Large text.", FINISH]
    assert both["next_action"].startswith(profile_lines.MIXED_CATEGORIES)

    # New words for the only rule beside a second comfort line: the page gains no first line of a category.
    reworded = preview("- [rule] End each game.\n- [comfort] Subtitles are on.\n")
    assert _listed(reworded) == ["Large text."] and reworded["next_action"].startswith(SAME_CATEGORY)


def test_a_line_of_another_category_that_cannot_be_read_is_counted(pages: Path) -> None:
    # The claim has a category of its own, and only its date cannot be read.
    _live(pages, PROFILE, "## Claim\n\n- category: comfort\n- until: notadate\n\nLarge text.\n\n")

    preview = _add(pages, "One game at a time.")

    assert "existing_lines" not in preview and "Lines not checked: 1" in preview["next_action"]


@pytest.mark.parametrize("lines", ["", "- [comfort] Large text.\n", f"- [rule] {FINISH}\n"])
def test_a_page_that_is_not_active_gets_one_answer_whatever_lines_it_holds(pages: Path, lines: str) -> None:
    """A caller who may not read a line must not learn from another answer that it is there."""
    _live(pages, PROFILE, lines, status="draft")

    assert _add(pages, "One game at a time.")["next_action"].startswith(profile_lines.NOT_ACTIVE)
    # New words for a line add none, so the page's state is of no use to the caller.
    _live(pages, PROFILE, f"{lines}- [rule] Slow play.\n", status="draft")
    reworded = _edit(pages, PROFILE, validate_only=True, old_string="Slow play", new_string="Calm play")
    assert reworded["semantic"]["next_action"] == semantic_writes.PROFILE_PREVIEW_NEXT_ACTION


def test_an_edit_of_the_only_line_of_a_category_does_not_list_the_others(pages: Path) -> None:
    _live(pages, PROFILE, f"- [comfort] Large text.\n- [rule] {FINISH}\n")

    preview = _edit(pages, PROFILE, validate_only=True, old_string="Finish one game", new_string="End each game")

    assert "existing_lines" not in preview["semantic"]
    assert preview["semantic"]["next_action"] == semantic_writes.PROFILE_PREVIEW_NEXT_ACTION


def test_a_first_line_of_a_profile_has_nothing_beside_it(pages: Path) -> None:
    _live(pages, PROFILE, "")

    preview = _add(pages, "One game at a time.")

    assert "existing_lines" not in preview
    assert preview["next_action"] == semantic_writes.PROFILE_PREVIEW_NEXT_ACTION


def test_the_line_an_edit_rewords_is_not_listed_as_an_existing_one(pages: Path) -> None:
    _live(pages, PROFILE, LINES)

    preview = _edit(pages, PROFILE, validate_only=True, old_string="Finish one game", new_string="End each game")

    assert _listed(preview["semantic"]) == [COOP]


@pytest.mark.parametrize("dates", ["- as_of: 2999-01-01\n", "- as_of: 2001-01-01\n- until: 2001-02-01\n"])
def test_an_edit_lists_a_line_and_its_dated_change_as_the_page_has_them(pages: Path, dates: str) -> None:
    """Recall marks such a line in front of its text. The preview compared the marked text with the page and lost it."""
    dated = f"## Claim\n- id: later\n- category: rule\n{dates}- relations: supersedes: [[#finish]]\n\nTwo games at a time.\n"
    _live(pages, PROFILE, f"- [rule] {FINISH} ^finish\n- [rule] Small text is fine.\n\n{dated}")

    preview = _edit(
        pages, PROFILE, validate_only=True, old_string="Small text is fine.", new_string="Large text.",
    )["semantic"]

    shown = [FINISH, "Two games at a time."] if "until" not in dates else [FINISH]
    assert _listed(preview) == shown and preview["next_action"].startswith(SAME_CATEGORY)


def test_a_replaced_body_lists_the_lines_it_keeps_beside_the_ones_that_are_new_in_it(pages: Path) -> None:
    _live(pages, PROFILE, LINES)

    def replaced(body: str) -> dict:
        return commands.op_edit_memory(pages, path=PROFILE, why="rewrite the page", operation={
            "kind": "replace_body", "new_body": f"# games\n\n{body}{RELATIONS}", "validate_only": True,
            "expected_hash": vault_module.content_hash(_bytes(pages, PROFILE).decode()),
        })["semantic"]

    assert _listed(replaced(f"{LINES}- [comfort] Large text.\n")) == [SUBTITLES]
    # The same lines in another order add none, so the preview has nothing to compare.
    assert "existing_lines" not in replaced("".join(reversed(LINES.splitlines(keepends=True))))


def test_a_superseded_profile_line_is_not_listed(pages: Path) -> None:
    _live(pages, PROFILE, LINES)
    claim = {"operation": "supersede", "unit": "coop", "content": "Any genre, together.", "reason": "the group changed"}
    corrected = commands.op_observe_memory(pages, PROFILE, validate_only=True, **claim)["semantic"]
    # New words can repeat another line of the page, and the line that they replace is no such line.
    assert _listed(corrected) == [FINISH]
    commands.op_observe_memory(pages, PROFILE, transition_token=corrected["transition_token"], **claim)
    assert COOP.encode() in _bytes(pages, PROFILE)

    assert _listed(_add(pages, "One game at a time.")) == [FINISH, "Any genre, together."]


@pytest.mark.parametrize(
    ("lines", "shown", "left_out"),
    [([f"Rule number {number}." for number in range(83)], 80, 3), ([f"{number} " + "word " * 700 for number in range(3)], 2, 1)],
    ids=["by lines", "by characters"],
)
def test_a_preview_says_how_many_existing_lines_it_leaves_out(pages: Path, lines: list[str], shown: int, left_out: int) -> None:
    _live(pages, PROFILE, "".join(f"- [rule] {line.strip()}\n" for line in lines) + f"- [comfort] {SUBTITLES}\n")

    preview = _add(pages, "One game at a time.")

    assert _listed(preview) == [line.strip() for line in lines[:shown]]
    assert f"Left out of this list: {left_out}." in preview["next_action"]


def test_a_line_the_caller_may_not_read_is_neither_listed_nor_counted(pages: Path) -> None:
    from test_context_catalogue import _built
    from test_governance_egress import _external, _reset_caches
    from test_working_set_withheld_twins import _withhold

    from evermatter.governance.principal import request_scope

    secret = f"{KB}/Notes/Insights/withheld.md"
    _live(pages, secret, "- [rule] Hidden.\n", "insight")
    _live(pages, PROFILE, f"{LINES}- [rule] Follow [[{secret.removesuffix('.md')}]] first.\n")
    assert len(_listed(_add(pages, "One game at a time."))) == 3
    _withhold(pages, secret, ceiling=0)
    # A link in a line is judged by the page that the link index names for it.
    _built(pages).close()
    _reset_caches()

    source = _bytes(pages, PROFILE).decode()
    with request_scope(_external()):
        preview = semantic_writes.preflight_existing(
            pages, path=PROFILE, after_source=source.replace("\n\n## Relations", "\n- [rule] One game.\n\n## Relations"),
            operation="edit", validate_only=True,
        ).as_dict()

    assert _listed(preview) == [COOP, FINISH]
    # This caller's access does not allow the check for replacements, and the count names only the lines it was given.
    assert "Left out" not in preview["next_action"] and "Lines not checked: 2 (" in preview["next_action"]
    assert not any("id" in line for line in preview["existing_lines"])


def test_a_line_that_could_not_be_checked_is_not_shown_as_a_checked_one(pages: Path) -> None:
    from test_context_catalogue import _built

    # The last line has no readable category, so recall never serves it and no list can show it.
    _live(pages, PROFILE, f"{LINES}- [no/category] Local play first.\n")

    # No link index exists yet, so nothing can say whether another page replaced one of the two listed lines.
    assert "Lines not checked: 3 (" in _add(pages, "One game at a time.")["next_action"]
    _built(pages).close()
    preview = _add(pages, "One game at a time.")

    assert _listed(preview) == [COOP, FINISH]
    assert "Lines not checked: 1 (" in preview["next_action"]
    # Such a line may have the category of the new line, so it is said also when no other line has that category.
    _live(pages, PROFILE, f"- [comfort] {SUBTITLES}\n- [no/category] Local play first.\n")
    _built(pages).close()
    alone = _add(pages, "One game at a time.")
    assert _listed(alone) == [SUBTITLES] and "was found" in alone["next_action"]
    assert "Lines not checked: 1 (" in alone["next_action"]


@pytest.mark.parametrize("recall", ["has no time left", "does not ask a bound store"])
def test_the_preview_right_after_a_save_looks_replaced_lines_up_itself(pages: Path, monkeypatch, recall: str) -> None:
    from test_context_catalogue import _built

    from evermatter import unit_corrections
    from evermatter.governance import egress

    _live(pages, PROFILE, LINES)
    replaces = "## Claim\n- relations: supersedes: [[games#coop]]\n\nAny genre, together.\n"
    _live(pages, f"{KB}/Notes/Insights/newer-rule.md", replaces, "insight")
    _built(pages).close()
    first = {"category": "rule", "content": "Play together at the weekend."}
    previewed = commands.op_observe_memory(pages, PROFILE, operation="validate", **first)["semantic"]
    commands.op_observe_memory(pages, PROFILE, operation="add", transition_token=previewed["transition_token"], **first)
    # A loaded machine may take longer than a preview waits, which is not under test.
    monkeypatch.setattr(profile_lines, "REPLACEMENT_SECONDS", 30.0, raising=False)
    if recall == "has no time left":
        monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 0.0)
    else:
        monkeypatch.setattr(egress, "unrestricted_source_access", lambda *_args, **_kwargs: False)

    preview = _add(pages, "One game at a time.")

    # A line that another page replaced is left out, and the lines that were checked are not called unchecked.
    assert _listed(preview) == [FINISH, "Play together at the weekend."]
    assert "not checked" not in preview["next_action"]


def test_a_line_without_an_anchor_that_another_page_replaced_is_left_out_or_counted(pages: Path, monkeypatch) -> None:
    from test_context_catalogue import _built

    from evermatter import unit_corrections

    newer = f"{KB}/Notes/Insights/newer-rule.md"
    _live(pages, PROFILE, LINES)
    _live(pages, newer, "- [rule] The group met today.\n", "insight")
    _built(pages).close()
    page = semantic_contract.build_page_state(pages, PROFILE, _bytes(pages, PROFILE).decode())
    name = next(unit.unit_ref for unit in page.document.units if unit.content == FINISH).rpartition("#")[2]
    assert name.startswith("unit-")
    commands.op_observe_memory(
        pages, newer, kind="claim", category="rule", content="Several games at once are fine.",
        relations=[{"kind": "supersedes", "target": f"[[games#{name}]]"}],
    )
    # The governed save names the line as it is, and gives it no anchor.
    assert f"{FINISH}\n" in _bytes(pages, PROFILE).decode()
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 0.0)
    monkeypatch.setattr(profile_lines, "REPLACEMENT_SECONDS", 30.0)

    preview = _add(pages, "One game at a time.")

    assert _listed(preview) == [COOP] and "not checked" not in preview["next_action"]
    # When the preview's own lookup has no time either, it says so of every line that it lists.
    monkeypatch.setattr(profile_lines, "REPLACEMENT_SECONDS", 0.0)
    unproven = _add(pages, "One game at a time.")
    assert _listed(unproven) == [COOP, FINISH] and "Lines not checked: 2 (" in unproven["next_action"]


def test_a_preview_of_a_draft_profile_says_that_its_lines_are_not_listed(pages: Path) -> None:
    preview = _add(pages, "One game at a time.")

    assert "existing_lines" not in preview
    assert "This page is not active, so its lines are not listed." in preview["next_action"]


def test_the_owner_gets_line_ids_when_a_bound_store_filters_every_caller(pages: Path, monkeypatch) -> None:
    from evermatter import context_views

    _live(pages, PROFILE, LINES)
    own = context_views.CallerView.current(pages)
    monkeypatch.setattr(
        context_views.CallerView, "current", lambda *_a, **_k: replace(own, visible=lambda _path: True),
    )

    assert all("id" in line for line in _add(pages, "One game at a time.")["existing_lines"])


def test_a_preview_says_so_when_it_could_not_read_the_existing_lines(pages: Path, monkeypatch) -> None:
    from evermatter import session_units

    def unreadable(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk")

    _live(pages, PROFILE, LINES)
    monkeypatch.setattr(session_units, "admit", unreadable)

    preview = _add(pages, "One game at a time.")

    assert "could not list the lines" in preview["next_action"] and preview["review_token"]


def test_a_second_profile_for_a_domain_names_the_one_it_has(vault: Path, owner_scope: None, monkeypatch) -> None:
    from test_context_catalogue import _built

    _live(vault, TRAVEL, "- [comfort] Window seat.\n- [preference] Trains over planes.\n", topic="travel")
    _built(vault).close()
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    page = {
        "title": "Travel goals", "content": "- [preference] Rail whenever it is possible.\n", "type": "profile",
        "fields": {"topics": ["travel"]}, "unlinked_reason": "a new profile has nothing to link yet",
    }

    preview = _public(server.build_server(require_auth=False), "create_note", **page, preview=True)

    assert '"travel"' in preview["next_action"] and "instead of saving a second page" in preview["next_action"]
    assert [(line["page"], line["text"]) for line in preview["existing_lines"]] == [(TRAVEL, "Trains over planes.")]


def _second_profile(vault: Path) -> profile_lines.Existing | None:
    """What the preview of another travel profile says about the one that the domain has."""
    text = _page("profile", "trips", "- [preference] Rail whenever it is possible.\n").replace("[games]", "[travel]")
    return profile_lines.of_domain(vault, semantic_contract.build_page_state(vault, f"{KB}/Notes/Profiles/trips.md", text))


@pytest.mark.parametrize("status", ["archived", "draft"])
def test_a_profile_that_recall_does_not_serve_is_not_named_as_the_domains_page(
    vault: Path, owner_scope: None, status: str,
) -> None:
    from test_context_catalogue import _built

    _live(vault, TRAVEL, "- [preference] Trains over planes.\n", status=status, topic="travel")
    _built(vault).close()

    assert _second_profile(vault) is None


def test_a_second_profile_says_so_when_no_catalogue_can_name_the_first(vault: Path, owner_scope: None) -> None:
    _live(vault, TRAVEL, "- [preference] Trains over planes.\n", topic="travel")

    found = _second_profile(vault)

    assert found is not None and "could not check whether this domain already has a profile page" in found.say


def _moved(monkeypatch, *paths: str, named: bool = True) -> None:
    """A running service has not read these pages into the catalogue yet; `named` says whether its change log names them."""
    monkeypatch.setattr(context_catalogue, "ensure_unlisted", lambda root, **_how: (
        context_catalogue.READY, context_catalogue.ContextCatalogue(root), True,
    ))
    monkeypatch.setattr(context_catalogue, "_moved_since_fold", lambda _root: frozenset(paths) if named else None)


def test_a_second_profile_names_one_that_was_saved_a_moment_ago(vault: Path, owner_scope: None, monkeypatch) -> None:
    from test_context_catalogue import _built

    _built(vault).close()
    note = f"{KB}/Notes/Insights/train-times.md"
    _live(vault, TRAVEL, "- [preference] Trains over planes.\n", topic="travel")
    _live(vault, note, "- [preference] A note is no profile.\n", kind="insight", topic="travel")
    _moved(monkeypatch, TRAVEL, note, f"{KB}/Notes/Profiles/deleted.md")

    found = _second_profile(vault)

    assert found is not None and 'profile page: "travel".' in found.say and "could not check" not in found.say
    assert [line["text"] for line in found.lines] == ["Trains over planes."]


def test_a_second_profile_says_so_when_the_unread_pages_are_unknown_or_too_many(
    vault: Path, owner_scope: None, monkeypatch,
) -> None:
    from test_context_catalogue import _built

    _built(vault).close()
    many = [f"{KB}/Notes/Insights/moved-{number:02}.md" for number in range(profile_lines.MAX_UNFOLDED_PAGES + 1)]
    _moved(monkeypatch, *many)
    crowded = _second_profile(vault)
    _moved(monkeypatch, *many[1:])
    assert _second_profile(vault) is None
    _moved(monkeypatch, named=False)
    unnamed = _second_profile(vault)

    for found in (crowded, unnamed):
        assert found is not None and "could not check whether this domain already has a profile page" in found.say


@pytest.mark.parametrize("caller", ["owner", "external"])
def test_a_page_in_an_excluded_folder_changes_nothing_in_the_preview_of_a_second_profile(
    vault: Path, owner_scope: None, monkeypatch, caller: str,
) -> None:
    from contextlib import nullcontext

    from test_context_catalogue import _built
    from test_governance_egress import _external

    from evermatter.governance.principal import request_scope

    closed = [f"{KB}/Notes/Closed/trip-{number:02}.md" for number in range(profile_lines.MAX_UNFOLDED_PAGES + 1)]
    _live(vault, closed[0], "- [preference] Trains over planes.\n", topic="travel")
    _built(vault).close()
    with request_scope(_external()) if caller == "external" else nullcontext():
        opened = _second_profile(vault)
        assert opened is not None and '"trip-00"' in opened.say, "the page is a profile while its folder is open"
        (vault / KB / "_access.yaml").write_text("excluded:\n  - Notes/Closed\n", encoding="utf-8")

        assert _second_profile(vault) is None
        _moved(monkeypatch, *closed)
        assert _second_profile(vault) is None


def test_a_restricted_caller_is_told_only_of_the_domain_profile_it_may_read(vault: Path, owner_scope: None) -> None:
    from test_context_catalogue import _built
    from test_governance_egress import _external, _reset_caches
    from test_working_set_withheld_twins import _withhold

    from evermatter.governance.principal import request_scope

    secret = f"{KB}/Notes/Profiles/surprise.md"
    _live(vault, secret, "- [preference] A hidden trip.\n", topic="travel")
    _live(vault, TRAVEL, "- [preference] Trains over planes.\n", topic="travel")
    _built(vault).close()
    owned = _second_profile(vault)
    assert owned is not None and '"surprise", "travel"' in owned.say
    _withhold(vault, secret, ceiling=0)
    _reset_caches()

    with request_scope(_external()):
        found = _second_profile(vault)

    assert found is not None and '"travel"' in found.say and "surprise" not in found.say
    assert [line["text"] for line in found.lines] == ["Trains over planes."] and "id" not in found.lines[0]
    assert "Lines not checked: 1 (" in found.say


def test_a_connected_agent_removes_a_profile_line_with_the_review_its_preview_returned(pages: Path, mcp) -> None:
    """Defect: a removal was refused for want of a preview, and its preview was refused as one that does not exist."""
    (line,) = _public(mcp, "read_page", page=PROFILE, part="units")["units"]
    removal = {"note": PROFILE, "why": "the owner dropped it", "action": "remove_observation", "observation": line["id"]}
    before = _bytes(pages, PROFILE)
    assert _public(mcp, "edit_note", **removal)["error"]["code"] == "PROFILE_PREVIEW_REQUIRED"
    preview = _public(mcp, "edit_note", **removal, preview=True)["semantic"]
    assert preview["next_action"] == semantic_writes.PROFILE_PREVIEW_NEXT_ACTION
    assert _bytes(pages, PROFILE) == before

    _public(mcp, "edit_note", **removal, review=preview["review_token"])

    assert COOP.encode() not in _bytes(pages, PROFILE)
