"""A note that links to no existing page saves in the first call, as sent, with one warning.

The numbered cases are those of the change's design. They go through the public tools over an initialized vault,
whose page `Anchor` is the existing page that a note can link.
"""

from __future__ import annotations

import multiprocessing
import os
import re
from dataclasses import replace
from pathlib import Path

import pytest
import test_write_intake
from test_generic_relation_barrier import _anchored, _body, _create, _page, _shown, _source
from test_relation_endpoints import _page_path, _served

from evermatter import (
    commands,
    memory_schema,
    relation_review,
    semantic_contract,
    write_intake,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError

drainer = test_write_intake.drainer
managers = test_write_intake.managers

NO_LINK = "No link of this page reaches a page that counts as a connection yet"
NEXT = (
    "Optional. The page is saved and links to no other page yet. When its text names a related page, edit the saved "
    "page: add a link to that page in the text, or a line `- <kind> [[page]]` under `## Relations`. Do not send the "
    "page again. Do not ask the person."
)
#: The fields of a recorded decision that no link applies, as the note writers take them.
DECISION = ("relation_disposition", "relation_review_hash", "relation_review_reason")


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    vault, call, anchor = _anchored(tmp_path, monkeypatch)
    return vault, call, anchor, _source(call, "Common")


def _saved(reply: dict, *, flag: bool, warned: bool = True) -> None:
    """The reply of an ordinary save: the warning, and the flag with its optional step only when `flag`."""
    assert "error" not in reply, reply
    assert reply["user_summary"].startswith(("Saved ->", "Updated ->")), reply
    assert (NO_LINK in reply.get("warnings", [])) is warned, reply
    assert reply.get("not_linked_yet", False) is flag, reply
    assert (reply.get("next_action") == NEXT) is flag, reply


def _edit(call, page: str, old: str, new: str) -> dict:
    return call("edit_memory", {
        "path": page, "why": "correct it", "operation": {"kind": "replace_string", "old_string": old, "new_string": new}})


def _unlinked(call) -> set[str]:
    """The pages of the `unlinked` queue, as the paths that a write reply names."""
    return {row["path"] for row in call("list_review_items", {"queue": "unlinked"})["items"]}


def test_a_note_without_a_link_saves_and_waits_in_the_unlinked_queue(served) -> None:
    """Case 1. Defect: the first call was refused, and an agent that did not send it again lost the text."""
    vault, call, _anchor, source = served

    reply = _create(call, "Crane", source)

    _saved(reply, flag=True)
    page = _page(vault, _page_path(reply))
    assert "- [fact] Crane was settled." in page
    assert "relation" not in page.lower()
    assert _page_path(reply) in _unlinked(call)


def test_a_recorded_decision_leaves_no_warning(served) -> None:
    """Case 2."""
    vault, call, _anchor, source = served

    reply = _create(call, "Crane", source, relation_disposition="reviewed_none", relation_review_reason="stands alone")

    _saved(reply, flag=False, warned=False)
    assert _page_path(reply) in _unlinked(call)


def test_a_link_to_a_page_that_does_not_exist_yet_gives_the_warning_only(served) -> None:
    """Case 5."""
    vault, call, _anchor, source = served

    reply = _create(call, "Crane", source, "supports [[Later]]")

    _saved(reply, flag=False)
    assert "- supports [[Later]]" in _page(vault, _page_path(reply))
    assert _page_path(reply) not in _unlinked(call)


@pytest.mark.parametrize("appears", ["before", "between-preview-and-commit"])
def test_a_hidden_page_gives_the_reply_of_an_absent_one(tmp_path: Path, appears: str) -> None:
    """Case 6: the writer learns nothing about a page that it may not see."""
    shown = []
    for hidden in (False, True):
        with pytest.MonkeyPatch.context() as monkeypatch:
            root = tmp_path / str(hidden)
            root.mkdir()
            vault, call, _anchor = _anchored(root, monkeypatch)
            source, other = _source(call, "Crane"), _source(call, "Later")
            later = "Knowledge Base/Notes/Insights/Later.md"

            def write_later() -> None:
                if hidden:  # noqa: B023 - called inside its own turn of the loop
                    assert "error" not in _create(call, "Later", other)  # noqa: B023
                    assert (vault / later).is_file()  # noqa: B023

            draft: dict = {}
            if appears == "before":
                write_later()
            monkeypatch.setattr(vault_module, "writer_link_visibility", lambda _root: lambda path: path != later)  # noqa: B023
            if appears != "before":
                preview = _create(call, "Crane", source, "supports [[Later]]", validate_only=True)
                draft = {key: preview[key] for key in ("draft_id", "draft_hash", "draft_token")}
                with monkeypatch.context() as owner:
                    owner.setattr(vault_module, "writer_link_visibility", lambda _root: None)
                    write_later()

            reply = _create(call, "Crane", source, "supports [[Later]]", **draft)

            _saved(reply, flag=False)
            page = re.sub(r"\d{4}-\d\d-\d\dT[\d:]+Z", "<time>", _page(vault, _page_path(reply)))
            assert reply.pop("id")  # A random short id.
            shown.append((_shown(reply, vault), _shown({"page": page}, vault)))
    assert shown[0] == shown[1]


def test_a_line_with_an_unknown_kind_gives_the_warning_only(served) -> None:
    """Case 7."""
    _vault, call, anchor, source = served

    reply = _create(call, "Crane", source, f"applies_to [[{anchor}]]")

    _saved(reply, flag=False)
    assert "applies_to" in str(reply), reply


def test_an_edit_that_removes_the_last_link_saves_and_says_so(served) -> None:
    """Case 8. Defect: the edit was refused, so the person's correction was not on the page."""
    vault, call, anchor, source = served
    linked = _create(call, "Crane", source, f"supports [[{anchor}]]")
    _saved(linked, flag=False, warned=False)

    reply = _edit(call, _page_path(linked), "\n## Relations\n\n- supports [[Anchor]]\n", "")

    _saved(reply, flag=True)
    assert "supports" not in _page(vault, _page_path(linked))
    assert _page_path(linked) in _unlinked(call)


def test_a_later_edit_does_not_repeat_the_step_and_an_edit_that_links_ends_the_warning(served) -> None:
    """Cases 9 and 10."""
    vault, call, anchor, source = served
    page = _page_path(_create(call, "Crane", source))

    _saved(_edit(call, page, "was settled", "was agreed"), flag=False)
    assert page in _unlinked(call)
    _saved(_edit(call, page, "was agreed", f"was agreed with [[{anchor}]]"), flag=False, warned=False)
    assert page not in _unlinked(call)


def test_a_draft_says_nothing_until_it_becomes_active(served) -> None:
    """Cases 11 and 12."""
    vault, call, _anchor, source = served
    draft = _create(call, "Crane", source, status="draft")
    _saved(draft, flag=False, warned=False)

    reply = call("edit_note", {
        "note": _page_path(draft), "why": "it is ready", "action": "set_fields", "fields": {"status": "active"}})

    _saved(reply, flag=True)
    assert _page_path(draft) in _unlinked(call)


def test_the_first_page_of_an_empty_vault_says_nothing(tmp_path: Path, monkeypatch) -> None:
    """Case 15."""
    _vault, call = _served(tmp_path, monkeypatch)

    _saved(_create(call, "Crane", _source(call, "Crane")), flag=False, warned=False)


def test_a_file_created_with_the_file_tool_saves_too(served) -> None:
    vault, call, _anchor, _source_ref = served
    path = "Knowledge Base/Notes/Insights/Crane.md"

    reply = call("manage_memory", {"operation": "files.create", "arguments": {
        "path": path,
        "content": f"---\ntype: insight\nstatus: active\nsources: []\n---\n\n# Crane\n\n{_body('Crane')}"}})

    assert "error" not in reply, reply
    assert reply["not_linked_yet"] is True
    assert NO_LINK in reply["warnings"]
    assert "- [fact] Crane was settled." in _page(vault, path)


def test_a_preview_is_committable_and_names_no_missing_review(served) -> None:
    vault, call, anchor, source = served

    preview = _create(call, "Crane", source, validate_only=True)
    linked = _create(call, "Heron", source, f"supports [[{anchor}]]", validate_only=True)

    assert preview["committable_without_review"] is True
    assert preview["reviewed_none_required"] is False
    assert preview["relation_review_hash"] == preview["draft_hash"]
    assert linked["relation_review_hash"] is None
    assert not (vault / "Knowledge Base/Notes/Insights/Crane.md").exists()


def _remember(vault: Path, title: str, source: str, **fields) -> dict:
    return commands.op_remember(vault, content=_body(title), title=title, sources=[source], suggestions=False, **fields)


def _replace(vault: Path, path: str, old: str, new: str, *, validate_only: bool = False, **fields) -> dict:
    operation = {"kind": "replace_string", "old_string": old, "new_string": new, **fields}
    return commands.op_edit_memory(vault, path=path, why="correct it", operation=operation, validate_only=validate_only)


@pytest.mark.parametrize("missing", DECISION)
@pytest.mark.parametrize("route", ["create", "edit"])
def test_an_incomplete_decision_is_dropped_with_one_warning(served, route: str, missing: str) -> None:
    """Case 3, for each field and each route. Defect: the save was refused for the field."""
    vault, call, _anchor, source = served
    if route == "create":
        preview = _remember(vault, "Crane", source, validate_only=True)
        named = {key: preview[key] for key in ("draft_id", "draft_hash", "draft_token")}
        review = preview["relation_review_hash"]
        send = lambda **fields: _remember(vault, "Crane", source, **fields)  # noqa: E731
    else:
        page = _page_path(_create(call, "Crane", source))
        semantic = _replace(vault, page, "was settled", "was agreed", validate_only=True)["semantic"]
        named, review = {"transition_token": semantic["transition_token"]}, semantic["relation_review_hash"]
        send = lambda **fields: _replace(vault, page, "was settled", "was agreed", **fields)  # noqa: E731
    decision = dict(zip(DECISION, ("reviewed_none", review, "stands alone"), strict=True))
    assert decision.pop(missing)

    saved = send(**named, **decision)

    assert [warning for warning in saved["warnings"] if missing in warning], saved["warnings"]
    assert NO_LINK in saved["warnings"]
    assert "stands alone" not in _stored_reviews(vault)


@pytest.mark.parametrize("route", ["create", "edit"])
def test_a_complete_decision_is_recorded_and_a_hash_of_other_content_is_refused(served, route: str) -> None:
    """Case 4, beside the decision that lands."""
    vault, call, _anchor, source = served
    if route == "create":
        preview = _remember(vault, "Crane", source, validate_only=True)
        named = {key: preview[key] for key in ("draft_id", "draft_hash", "draft_token")}
        review = preview["relation_review_hash"]
        send = lambda **fields: _remember(vault, "Crane", source, **fields)  # noqa: E731
    else:
        page = _page_path(_create(call, "Crane", source))
        semantic = _replace(vault, page, "was settled", "was agreed", validate_only=True)["semantic"]
        named, review = {"transition_token": semantic["transition_token"]}, semantic["relation_review_hash"]
        send = lambda **fields: _replace(vault, page, "was settled", "was agreed", **fields)  # noqa: E731
    decision = {**named, "relation_disposition": "reviewed_none", "relation_review_reason": "stands alone"}

    with pytest.raises(ValueError, match="DRAFT_HASH_MISMATCH|LIFECYCLE_TRANSITION_REVIEW_MISMATCH"):
        send(**decision, relation_review_hash="0" * 64)
    assert "stands alone" not in _stored_reviews(vault)
    saved = send(**decision, relation_review_hash=review)

    assert NO_LINK not in saved["warnings"]
    assert "stands alone" in _stored_reviews(vault)


def _stored_reviews(vault: Path) -> str:
    """Every stored review of the vault, as one text."""
    return "".join(path.read_text(encoding="utf-8") for path in vault.rglob("*.json") if "relation-reviews" in str(path))


def test_a_type_whose_schema_requires_a_relation_is_refused_by_its_schema(served) -> None:
    """Case 13: the warning opens no way past another rule."""
    vault, call, anchor, source = served
    memory_schema.save_contract(vault, memory_schema.MemoryContract(
        name="linked-insights", scope=memory_schema.ContractScope(project=None, page_type="insight"), sample_size=1,
        fields={}, blocks={}, relations={"supports": {"required": True}}, validation="strict").as_dict())

    refused = _create(call, "Crane", source)

    assert "CONTRACT_REQUIRED_RELATION" in str(refused["error"]), refused
    assert not (vault / "Knowledge Base/Notes/Insights/Crane.md").exists()
    _saved(_create(call, "Heron", source, f"supports [[{anchor}]]"), flag=False, warned=False)


def test_no_reply_about_a_saved_page_asks_for_the_note_again_or_for_the_person(served) -> None:
    """Defect: the finding told the agent to send the note again, which makes a second note once the first is saved."""
    _vault, call, _anchor, source = served

    text = str(_create(call, "Crane", source))

    assert "Do not send the page again" in text
    # The full record names its own `relation_disposition` state; no text may ask for one.
    for word in ("same call", "unlinked_reason", "relation_disposition=", *DECISION[1:]):
        assert word not in text, word


def test_a_queued_note_without_a_link_lands_and_its_row_closes_as_done(vault: Path, managers, drainer, monkeypatch) -> None:
    """Case 14. Defect: the replay was refused after the caller had gone, so the note was lost to it."""
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0.3")
    _writer, holder = managers
    call = {"title": "Crane", "content": f"# Crane\n\n{_body('Crane')}", "suggestions": False}
    first, paused = test_write_intake._queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        queued = test_write_intake._send(
            test_write_intake._command("remember"), vault, call, scope="principal:session-b")
    finally:
        paused.set()
    test_write_intake._wait_for_state(vault, first, "applied")

    done = test_write_intake._wait_for_state(vault, queued["queued_write"]["ref"], "applied")

    assert done["status"] == write_intake.COMMITTED
    (page,) = (vault / "Knowledge Base/Notes/Insights").glob("[Cc]rane.md")
    assert "- [fact] Crane was settled." in page.read_text(encoding="utf-8")


def _as_an_earlier_release(monkeypatch) -> None:
    """Refuse a page that links to no existing page, as the releases before this rule did."""
    judged = semantic_contract._disposition_finding  # noqa: SLF001

    def refused(*args):
        finding = judged(*args)
        return None if finding is None else replace(finding, severity="error")

    monkeypatch.setattr(semantic_contract, "_disposition_finding", refused)


def test_a_save_that_an_earlier_release_refused_lands_through_a_redeem(vault: Path, managers, drainer, monkeypatch) -> None:
    call = {"title": "Crane", "content": f"# Crane\n\n{_body('Crane')}", "suggestions": False}
    with monkeypatch.context() as earlier:
        _as_an_earlier_release(earlier)
        with pytest.raises((OpError, ValueError)) as refused:
            test_write_intake._send(test_write_intake._command("remember"), vault, call)
    assert "RELATION_DISPOSITION_MISSING" in str(refused.value)

    redeemed = test_write_intake._send(
        test_write_intake._command("triage_memory"), vault,
        {"ref": refused.value.kept["ref"], "action": "redeem-save", "overrides": {}})

    assert redeemed["redeemed"]["state"] == "applied", redeemed
    assert list((vault / "Knowledge Base/Notes/Insights").glob("[Cc]rane.md"))


def test_a_resend_of_a_queued_save_that_an_earlier_release_refused_writes_nothing(
    vault: Path, managers, drainer, monkeypatch
) -> None:
    """The old key answers with the failed save and its reference; the same note under a new key lands."""
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0.3")
    _writer, holder = managers
    remember = test_write_intake._command("remember")
    call = {"title": "Crane", "content": f"# Crane\n\n{_body('Crane')}", "suggestions": False}
    folder = vault / "Knowledge Base/Notes/Insights"
    with monkeypatch.context() as earlier:
        _as_an_earlier_release(earlier)
        first, paused = test_write_intake._queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
        try:
            queued = test_write_intake._send(remember, vault, {**call, "idempotency_key": "crane-1"})
        finally:
            paused.set()
        ref = queued["queued_write"]["ref"]
        test_write_intake._wait_for_state(vault, first, "applied")
        test_write_intake._failed_and_drained(vault, ref)

    resent = test_write_intake._send(remember, vault, {**call, "idempotency_key": "crane-1"})
    assert (resent["state"], resent["queued_write"]["ref"]) == ("failed", ref)
    assert not list(folder.glob("[Cc]rane.md"))

    test_write_intake._send(remember, vault, {**call, "idempotency_key": "crane-2"})
    assert list(folder.glob("[Cc]rane.md"))


def test_a_receipt_of_an_unlinked_page_holds_no_decision(served) -> None:
    """The server records no review that nobody made."""
    vault, call, _anchor, source = served

    _create(call, "Crane", source)

    assert '"reviewed_none"' not in _stored_reviews(vault)
    assert '"qualifying"' in _stored_reviews(vault)


def _saved_until_the_page(root: str, arguments: dict) -> None:
    """Save in this process and stop it hard once the receipt is written and before the page is."""
    vault = Path(root)
    receipt = relation_review.review_artifact_path(vault, arguments["draft_id"])

    def stop(_destination) -> None:
        if receipt.exists() and not (vault / "Knowledge Base/Notes/Insights/Crane.md").exists():
            os._exit(91)

    vault_module._after_batch_destination_published = stop
    commands.op_remember(vault, **arguments)
    os._exit(7)


@pytest.mark.parametrize("stopped", [False, True], ids=["repeat", "after-a-stop"])
@pytest.mark.parametrize("decision", [{}, {"relation_disposition": "reviewed_none", "relation_review_reason": "No page fits"}],
                         ids=["no-decision", "incomplete-decision"])
def test_the_same_save_again_finishes_or_says_that_it_is_saved(served, stopped: bool, decision: dict) -> None:
    """Defect: the receipt of an unlinked page was not recognised, so a repeat was refused as another draft's identity,
    and a save that a stop had interrupted could never be finished."""
    vault, _call, _anchor, source = served
    arguments = {"content": _body("Crane"), "title": "Crane", "sources": [source], "suggestions": False}
    preview = commands.op_remember(vault, **arguments, validate_only=True)
    arguments |= {name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")} | decision
    page = vault / preview["destination"]
    if stopped:
        process = multiprocessing.get_context("spawn").Process(
            target=_saved_until_the_page, args=(str(vault), arguments))
        process.start()
        process.join(300)
        assert process.exitcode == 91 and not page.exists()

    commands.op_remember(vault, **arguments)
    assert page.exists()
    saved = page.read_bytes()
    with pytest.raises(ValueError, match="DRAFT_ALREADY_COMMITTED"):
        commands.op_remember(vault, **arguments)
    assert page.read_bytes() == saved


FOLDED = (
    "---\ntype: insight\ntitle: {title}\nstatus: active\ncreated: 2026-03-06\nupdated: 2026-03-06\n"
    "exomem_id: 5b0c1f0e-6a51-4f0e-9a55-0c5b7f1e7701\nfolded: >\n  two\n  words\n---\n\n# {title}\n\n"
    "Another hand wrote this page.{link}\n\n## Observations\n\n- [finding] The bell hangs still\n"
)


@pytest.mark.parametrize(("linked", "decision"), [
    (False, {}), (False, {"unlinked_reason": "It stands alone."}), (True, {}),
], ids=["no-link", "no-link-with-a-reason", "link"])
def test_an_edit_that_damages_the_pages_own_id_is_never_saved(served, linked: bool, decision: dict) -> None:
    """Defect: the refusal for a missing link also stopped such an edit, so without it the page lost its id.

    The writer of a field leaves the lines of a folded value behind, and they join the line above: the page's id."""
    vault, call, anchor, _source_page = served
    page = vault / "Knowledge Base/Notes/Insights/Ferry bell.md"
    text = FOLDED.format(title="Ferry bell", link=f" It follows [[{anchor}]]." if linked else "")
    page.write_text(text, encoding="utf-8")

    reply = call("edit_note", {
        "note": page.relative_to(vault).as_posix(), "why": "Say it in fewer words.", "action": "set_fields",
        "fields": {"folded": "one"}, **decision})

    assert "error" in reply, reply
    assert page.read_text(encoding="utf-8") == text
    assert reply["error"]["code"] == "RELATION_REVIEW_STABLE_ID_REQUIRED"
    assert "`exomem_id: 5b0c1f0e-6a51-4f0e-9a55-0c5b7f1e7701`" in reply["error"]["message"]
    assert "files.create" in reply["error"]["message"] and "overwrite" in reply["error"]["message"]

    # The way that the refusal names saves the change.
    whole = text.replace("folded: >\n  two\n  words\n", "folded: one\n")
    saved = call("manage_memory", {"operation": "files.create", "arguments": {
        "path": page.relative_to(vault).as_posix(), "content": whole, "overwrite": True}})
    assert "error" not in saved, saved
    assert page.read_text(encoding="utf-8") == whole


@pytest.mark.parametrize("new_id", ["", "evermatter_id: 5b0c1f0e-6a51-4f0e-9a55-0c5b7f1e7702\n"], ids=["no-id", "another-id"])
def test_a_skill_file_is_replaced_as_a_whole_as_before(served, new_id: str) -> None:
    """Defect: the guard of an edit also met the new text of a whole file, which seldom holds the line of the id."""
    vault, call, _anchor, _source_page = served
    head = "---\nname: bell-check\ndescription: Use when a bell is checked.\n"
    page = vault / "Knowledge Base/Skills/bell-check/SKILL.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(f"{head}evermatter_id: 5b0c1f0e-6a51-4f0e-9a55-0c5b7f1e7701\n---\n\nRing it once.\n", encoding="utf-8")

    reply = call("manage_memory", {"operation": "files.create", "arguments": {
        "path": page.relative_to(vault).as_posix(), "content": f"{head}{new_id}---\n\nRing it twice.\n", "overwrite": True}})

    assert "error" not in reply, reply
    assert "Ring it twice." in page.read_text(encoding="utf-8")


def test_an_untyped_page_that_becomes_an_unlinked_note_keeps_its_id(served) -> None:
    """Defect: only the refusal for the missing link stopped a whole new text that dropped the id of such a page."""
    vault, call, _anchor, _source_page = served
    page, own = vault / "Knowledge Base/Notes/Insights/Ferry bell.md", "evermatter_id: 5b0c1f0e-6a51-4f0e-9a55-0c5b7f1e7701\n"
    old = f"---\ntitle: Ferry bell\n{own}---\n\n# Ferry bell\n\nIt rings.\n"
    page.write_text(old, encoding="utf-8")

    def replace(head: str) -> dict:
        return call("manage_memory", {"operation": "files.create", "arguments": {
            "path": page.relative_to(vault).as_posix(), "overwrite": True, "content":
            "---\ntype: insight\ntitle: Ferry bell\nstatus: active\ncreated: 2026-03-06\nupdated: 2026-03-06\n"
            f"{head}---\n\n# Ferry bell\n\n## Observations\n\n- [finding] The bell hangs still\n"}})

    refused = replace("")
    assert refused["error"]["code"] == "RELATION_REVIEW_STABLE_ID_REQUIRED", refused
    assert own.strip() in refused["error"]["message"] and page.read_text(encoding="utf-8") == old
    saved = replace(own)
    assert "error" not in saved, saved
    assert own in page.read_text(encoding="utf-8") and "hangs still" in page.read_text(encoding="utf-8")
