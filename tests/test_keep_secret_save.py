"""A typed secret that the person asks to keep is stored whole, and nothing else about the save shows it.

OpenSpec keep-a-typed-secret-on-request, the save half. The reply filter knows a long labelled key by its shape, a card
number only when a save is cut, and a short password not at all, so each reply is checked with all three. The card
number is the public test number and every other value is invented.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from mcp.types import Implementation
from test_write_intake import (
    _command,
    _Hold,
    _queue_listing,
    _read_past_busy,
    _send,
    _wait_for_state,
)
from test_write_intake import drainer as drainer
from test_write_intake import managers as managers

from evermatter import commands, write_intake, writer_lease
from evermatter import server as server_module
from evermatter import vault as vault_module
from evermatter.governance import authorization_sessions, principal

CARD = "4111 1111 1111 1111"
SHORT = "tern-42"
#: Joined from parts, so that no scanner takes a sample for a real key.
KEY = "".join(("Vq7", "mKp2", "Lw9x", "Rt4z", "Hn6c"))
SECRETS = (CARD, SHORT, KEY)
TEXT = f"Harbour locker. Card {CARD}. Door word {SHORT}. password: {KEY}\n"


def shows(reply: Any) -> list[str]:
    """The secrets that a reply holds, in any field."""
    text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False, default=str)
    return [secret for secret in SECRETS if secret in text]


def page(vault: Path, rel_path: str) -> tuple[dict[str, Any], str]:
    frontmatter, body, _marker = vault_module.parse_frontmatter((vault / rel_path).read_text(encoding="utf-8"))
    return frontmatter, body


def capture(vault: Path, schema: Any, **values: Any) -> dict[str, Any]:
    arguments = {"title": "Harbour locker", "source_kind": "note", "content": TEXT, **values}
    with principal.library_scope():
        return commands.op_capture_source(vault, schema, **arguments)


def path_of(reply: dict[str, Any]) -> str:
    return reply["source"]["path"]


def warnings_of(reply: dict[str, Any]) -> list[str]:
    return [*(reply.get("warnings") or []), *(reply["source"].get("warnings") or [])]


def correction_of(vault: Path, rel_path: str) -> dict[str, Any]:
    with principal.library_scope():
        read = commands.op_get(vault, path=rel_path)
    return {"supersedes": rel_path, "expected_hash": read["content_hash"], "reason": "The label was wrong."}


def test_the_option_keeps_the_typed_text_whole_and_says_so(vault, source_schema):
    reply = capture(vault, source_schema, keep_secret=True)

    frontmatter, body = page(vault, path_of(reply))
    assert frontmatter["kept_on_request"] is True
    assert TEXT.strip() in body
    assert reply["outcome"].startswith("Kept whole on request: one card number and one password or key. Every app ")
    assert not shows(reply)


def test_the_reply_says_which_apps_can_read_the_text(vault, source_schema, monkeypatch):
    # Failure caught: a personal server that answers "every app" while an app from outside sees only the title.
    assert "an app that signs in from outside sees only the title" in capture(vault, source_schema, keep_secret=True)["outcome"]
    monkeypatch.setattr(principal, "remote_owner_binding_state", lambda: "active")
    assert "Every app that is signed in to this memory can read it, except ChatGPT" in capture(
        vault, source_schema, keep_secret=True)["outcome"]


def test_a_secret_beside_the_text_is_cut_also_with_the_option(vault, source_schema):
    reply = capture(
        vault, source_schema, keep_secret=True, title=f"Locker {CARD}", why_captured=f"The password: {KEY} opens it.",
        tags=["locker", CARD],
    )

    frontmatter, body = page(vault, path_of(reply))
    assert TEXT.strip() in body
    head = json.dumps(frontmatter, default=str) + path_of(reply)
    assert not shows(head) and "4111" not in path_of(reply)
    assert KEY not in body.replace(TEXT.strip(), "")
    assert any("title" in warning for warning in warnings_of(reply)), reply
    assert not shows(reply)


def test_without_the_option_the_known_shapes_are_cut_and_the_page_has_no_mark(vault, source_schema):
    reply = capture(vault, source_schema)

    frontmatter, body = page(vault, path_of(reply))
    assert "kept_on_request" not in frontmatter
    assert shows(body) == [SHORT]
    assert any("card number" in warning for warning in warnings_of(reply)), reply


def test_a_digest_bound_text_with_the_option_keeps_its_bytes(vault, source_schema):
    digest = hashlib.sha256(TEXT.encode("utf-8")).hexdigest()

    reply = capture(vault, source_schema, keep_secret=True, expected_sha256=digest)

    stored = (vault / path_of(reply)).read_text(encoding="utf-8")
    assert stored.count(TEXT) == 1


def test_a_sign_in_token_of_evermatter_is_never_kept(vault, source_schema):
    bearer = authorization_sessions._encode_credential(b"l" * 16, b"s" * 32)
    text = f"Token {bearer} and card {CARD}."

    reply = capture(vault, source_schema, keep_secret=True, content=text)

    body = page(vault, path_of(reply))[1]
    assert bearer not in body and CARD in body
    with pytest.raises(ValueError, match="SECRET_IN_SOURCE_TEXT"):
        capture(vault, source_schema, keep_secret=True, content=text,
                expected_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())


def test_a_correction_keeps_the_mark_and_the_new_text_whole(vault, source_schema):
    first = path_of(capture(vault, source_schema, keep_secret=True))
    changed = TEXT.replace("Harbour locker", "Harbour locker, north quay")

    reply = capture(vault, source_schema, title="North quay locker", content=changed, correction=correction_of(vault, first))

    frontmatter, body = page(vault, path_of(reply))
    assert path_of(reply) != first
    assert frontmatter["kept_on_request"] is True and changed.strip() in body
    assert reply["outcome"].startswith("Kept whole on request: one card number")
    assert not shows(reply)


def test_false_drops_the_mark_and_says_what_the_server_does_not_know(vault, source_schema):
    first = path_of(capture(vault, source_schema, keep_secret=True))

    reply = capture(vault, source_schema, keep_secret=False, correction=correction_of(vault, first))

    frontmatter, body = page(vault, path_of(reply))
    assert "kept_on_request" not in frontmatter
    assert shows(body) == [SHORT]
    assert "a short password or a login code is not" in reply["outcome"]
    assert "The earlier page still keeps the whole text" in reply["outcome"]
    assert not shows(reply)


def test_a_text_that_is_stored_already_gets_a_marked_page_of_its_own(vault, source_schema):
    text = f"Door word {SHORT}. It opens the harbour locker on the north quay."
    plain = path_of(capture(vault, source_schema, content=text))
    before = (vault / plain).read_bytes()

    reply = capture(vault, source_schema, content=text, keep_secret=True)

    assert path_of(reply) != plain
    assert page(vault, path_of(reply))[0]["kept_on_request"] is True
    assert (vault / plain).read_bytes() == before


def test_an_ordinary_save_of_a_kept_text_makes_an_ordinary_page(vault, source_schema):
    # Failure caught: the reply names the marked page as the copy, so the text stays out of search and a guess is confirmed.
    text = f"Door word {SHORT}. It opens the harbour locker on the north quay."
    marked = path_of(capture(vault, source_schema, content=text, keep_secret=True))

    reply = capture(vault, source_schema, content=text)

    assert path_of(reply) != marked and marked not in json.dumps(reply, default=str)
    assert "kept_on_request" not in page(vault, path_of(reply))[0]


@pytest.mark.parametrize("beside", [
    {"content": None}, {"passages": [{"key": "1", "text": TEXT}], "content": None}, {"raw_protection": True},
    {"files": [{"file_id": "file-1", "file_name": "locker.txt", "download_url": "https://files.invalid/1"}], "content": None},
])
def test_the_option_covers_typed_content_and_nothing_else(vault, source_schema, beside):
    with pytest.raises(ValueError, match="INVALID_KEEP_SECRET") as refused:
        capture(vault, source_schema, keep_secret=True, **beside)
    assert not shows(str(refused.value))


# --------------------------------------------------------------------------- over MCP, as an app sends it


@pytest.fixture
def mcp(vault, monkeypatch, tmp_path):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    yield server_module.build_server(require_auth=False)
    writer_lease.reset_managers_for_tests()


def call(mcp, tool: str, arguments: dict[str, Any], *, app: str = "claude-ai") -> dict[str, Any]:
    """One call over a connection whose handshake names `app`; a refusal comes back as its error envelope."""

    async def run():
        async with Client(mcp, client_info=Implementation(name=app, version="1.0")) as client:
            result = await client.call_tool(tool, arguments, raise_on_error=False)
            assert not shows([block.model_dump(mode="json") for block in result.content])
            return result.structured_content

    return asyncio.run(run())


SAVE = {"title": "Harbour locker", "source_kind": "note", "content": TEXT, "options": {"keep_secret": True}}


@pytest.mark.parametrize("arguments", [
    {"scope": "harbour", "category": "cards", "name": "card.txt", "text": f"Card {CARD}", "options": {"keep_secret": True}},
    {"scope": "harbour", "category": "cards", "name": "card.txt", "text": f"Card {CARD}"},
])
def test_another_way_to_keep_the_text_names_the_call_that_does(vault, mcp, arguments):
    # Failure caught: assistants tried the option on save_evidence, and then kept the text with its number cut out.
    reply = call(mcp, "save_evidence", arguments)
    in_chatgpt = call(mcp, "save_evidence", arguments, app="ChatGPT")

    assert "save_source with options.keep_secret: true" in json.dumps(reply)
    assert "save_source with" not in json.dumps(in_chatgpt)


CARD_FILE = {"scope": "harbour", "category": "cards", "name": "card.txt", "text": f"Card {CARD}"}


@pytest.mark.parametrize("tool, arguments", [
    ("save_evidence", {**CARD_FILE, "options": {"keep_secret": True}}),
    ("save_evidence", {**CARD_FILE, "keep_secret": True}),
    ("save_source", {**SAVE, "options": None, "keep_secret": True}),
    ("create_note", {"title": "Harbour locker", "content": TEXT, "keep_secret": True}),
    ("create_note", {"title": "Harbour locker", "content": TEXT, "fields": {"keep_secret": True}}),
    ("manage_memory", {"operation": "files.create", "arguments": {
        "path": "Knowledge Base/Notes/locker.md", "content": TEXT, "keep_secret": True}}),
])
def test_the_option_in_another_place_names_its_place_and_leaves_no_copy(vault, mcp, tool, arguments):
    # Failure caught: the refused call was kept to be finished later, so the number stayed in the queue's database.
    call(mcp, "save_evidence", {**CARD_FILE, "no_such_field": True})  # the control: this one is kept
    before = intake_rows(vault)
    assert before

    refused = call(mcp, tool, arguments)
    in_chatgpt = call(mcp, tool, arguments, app="ChatGPT")

    assert "save_source with options.keep_secret: true" in json.dumps(refused)
    assert "save_source with" not in json.dumps(in_chatgpt)
    assert intake_rows(vault) == before


def test_an_app_keeps_the_text_and_the_summary_carries_the_line(vault, mcp):
    reply = call(mcp, "save_source", SAVE)

    assert "Kept whole on request: one card number and one password or key." in reply["user_summary"]
    assert not shows(reply)


def sources(vault: Path) -> set[str]:
    return {path.relative_to(vault).as_posix() for path in (vault / "Knowledge Base/Sources").rglob("*.md")}


def intake_rows(vault: Path) -> list[Any]:
    """Every row of the write queue, also one that is kept to be finished later."""
    with contextlib.closing(sqlite3.connect(write_intake.store_path(vault))) as queue:
        return queue.execute("SELECT id, state FROM intake ORDER BY seq").fetchall()


@pytest.mark.parametrize("app", ["ChatGPT", "openai-mcp"])
def test_chatgpt_is_refused_with_the_reason_and_nothing_waits(vault, mcp, app):
    kept = call(mcp, "save_source", SAVE)
    marked = next(path for path in sources(vault) if page(vault, path)[0].get("kept_on_request"))
    call(mcp, "save_source", {**SAVE, "source_kind": None})  # A refusal that does keep its input, so the check below can fail.
    before = sources(vault), intake_rows(vault)
    assert before[1]

    for arguments in (
        SAVE,
        {**SAVE, "options": {"correction": correction_of(vault, marked)}},
    ):
        refused = call(mcp, "save_source", arguments, app=app)
        text = json.dumps(refused)
        assert "KEEP_SECRET_NOT_ALLOWED" in text
        assert "OpenAI does not allow" in text and "Another app" in text
        assert not shows(refused)
        assert write_intake.REF_PREFIX not in text

    # A call that is refused for its shape says what is missing first. It leaves no copy either.
    assert not shows(call(mcp, "save_source", {**SAVE, "title": None}, app=app))
    # Failure caught: a save that is queued or kept, and stored by a replay that no longer knows the app.
    assert kept and (sources(vault), intake_rows(vault)) == before


def test_chatgpt_still_saves_an_ordinary_source(vault, mcp):
    before = sources(vault)
    call(mcp, "save_source", {**SAVE, "options": None}, app="ChatGPT")
    [saved] = sources(vault) - before
    assert shows((vault / saved).read_text(encoding="utf-8")) == [SHORT]


def test_the_reply_and_the_receipt_of_a_waiting_save_show_no_secret(vault, source_schema, managers, drainer):
    _writer, holder = managers
    arguments = {"title": f"Locker {CARD}", "source_kind": "note", "content": TEXT, "keep_secret": True}

    with _Hold(holder, vault):
        queued = _send(_command("capture_source"), vault, arguments, injected=(source_schema,))
        waiting = _read_past_busy(vault, queued["queued_write"]["ref"])["queued_write"]
        listed = _queue_listing(vault)
    landed = _wait_for_state(vault, queued["queued_write"]["ref"], "applied")

    assert waiting["state"] in ("queued", "applying")
    for reply in (queued, waiting, listed, landed):
        assert not shows(reply)
    assert "Finish the save by its reference" in waiting["arguments"]["content"]
    [marked] = [path for path in sources(vault) if page(vault, path)[0].get("kept_on_request")]
    assert TEXT.strip() in page(vault, marked)[1]


def test_a_refused_save_shows_no_secret_and_is_finished_by_its_reference(vault, mcp):
    # The call names no kind, so the save is refused, and its input is kept to be finished later.
    refused = call(mcp, "save_source", {**SAVE, "title": f"Locker {CARD}", "source_kind": None})["error"]
    ref = refused["kept"]["ref"]

    receipt = write_intake.read(vault, ref=ref)
    listing = write_intake.read(vault)
    again = call(mcp, "manage_memory", {"operation": "review.redeem_save", "arguments": {
        "ref": ref, "overrides": {"content": f"{TEXT}Second line."}}})
    for reply in (refused, receipt, listing, again):
        assert not shows(reply)
    assert "Finish the save by its reference" in json.dumps(receipt) and ref in json.dumps(listing)
    assert again["error"]["kept"]["ref"] == ref and "Send the overrides again" in again["error"]["kept"]["next_step"]

    done = call(mcp, "manage_memory", {"operation": "review.redeem_save", "arguments": {
        "ref": ref, "overrides": {"source_kind": "note"}}})

    assert not shows(done)
    [marked] = [path for path in sources(vault) if page(vault, path)[0].get("kept_on_request")]
    assert TEXT.strip() in page(vault, marked)[1]


@pytest.mark.parametrize("change", [
    {"text": TEXT, "content": None}, {"content": [TEXT]}, {"options": json.dumps({"keep_secret": True})},
    {"options": {"keep_secret": True, "passages": [{"key": "1", "text": TEXT}]}},
])
def test_a_save_that_is_refused_for_its_shape_shows_no_secret(vault, mcp, change):
    # Failure caught: the receipt that shows the stored arguments, with the text in a field where it does not belong.
    refused = call(mcp, "save_source", {**SAVE, **change})["error"]

    receipt = write_intake.read(vault, ref=refused["kept"]["ref"])

    assert not shows(refused) and not shows(receipt)
    assert "Finish the save by its reference" in json.dumps(receipt)


def test_the_call_log_of_a_save_holds_no_secret(vault, mcp, tmp_path):
    call(mcp, "save_source", SAVE)
    assert "error" in call(mcp, "save_source", {**SAVE, "source_kind": None})

    logs = [path for path in (tmp_path / "ledger").rglob("*") if path.is_file()]
    assert logs, "the call log wrote nothing, so this test proves nothing"
    for path in logs:
        assert not shows(path.read_bytes().decode("utf-8", errors="replace")), path.name
