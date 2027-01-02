"""The personal review form uses a fresh owner OAuth transaction to confirm a kept save."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import asynccontextmanager
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient
from test_session_oauth import _proxy
from test_write_intake import _send
from test_write_intake_files import _OWNER, _after_the_grace
from test_write_intake_redeem import _kept_remember
from test_write_intake_settle import (
    _failed_saves,
    _finding,
    _intake_rows,
    _open_classes,
    _prepare,
    _prepare_dismissals,
    _row,
    _stand,
    _unknown_remember,
    _wrong_save,
)
from test_write_no_loss import _command

from evermatter import (
    save_audit,
    save_check,
    save_findings,
    save_findings_review,
    write_intake,
    write_intake_access,
    write_intake_settle,
    write_intake_sweep,
)
from evermatter.cli_ops import OpError

BASE_URL = "https://memory.example"
CONFIRM_PATH = write_intake_settle.CONFIRM_PATH


class _Form(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}
        self.tags: set[str] = set()

    def handle_starttag(self, tag, attrs) -> None:
        self.tags.add(tag)
        fields = dict(attrs)
        if tag == "input" and fields.get("type") == "hidden":
            self.fields[fields["name"]] = fields["value"]


@pytest.fixture()
def browser(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_BASE_URL", BASE_URL)
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", "123456")
    monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", "github:123456")
    proxy = _proxy(
        cleanup_transport=httpx.MockTransport(lambda request: httpx.Response(204)),
        review_vault_root=vault,
    )

    class IdentityProvider:
        async def fetch_token(self, **params):
            assert params["code"] == "fresh-github-code"
            assert params["code_verifier"]
            return {"access_token": "temporary-github-identity-proof"}

    @asynccontextmanager
    async def upstream():
        yield IdentityProvider()

    monkeypatch.setattr(proxy, "_upstream_oauth_client", upstream)
    return TestClient(Starlette(routes=proxy.get_routes()), base_url=BASE_URL)


def _begin(browser, prepared) -> str:
    response = browser.get(prepared["prepared"]["confirm_url"], follow_redirects=False)
    assert response.status_code == 302
    upstream = urlsplit(response.headers["location"])
    assert upstream.netloc == "github.com"
    assert response.headers["cache-control"] == "no-store"
    return parse_qs(upstream.query)["state"][0]


def _preview(browser, state: str):
    return browser.get("/auth/callback", params={"state": state, "code": "fresh-github-code"},
                       follow_redirects=False)


# `landed` completes in the agent's own call (OpenSpec settle-unknown-save-outcomes), so it prepares no link.
@pytest.mark.parametrize("decision", ["not_landed", "dismiss"])
def test_the_owner_confirms_a_kept_save_once_after_a_fresh_sign_in(vault, browser, decision):
    """The signed-in GET previews the decision and the bound POST alone changes the row."""
    if decision == "dismiss":
        ref = _kept_remember(vault, 81)
        prepared = _prepare(vault, ref, "dismiss")
    else:
        ref = _unknown_remember(vault, 81)
        prepared = _prepare(vault, ref, "settle", outcome=decision)
    before = _row(vault)
    state = _begin(browser, prepared)
    assert _row(vault) == before

    preview = _preview(browser, state)

    assert preview.status_code == 200
    assert "location" not in preview.headers  # the owner sees a form, no connector grant
    assert preview.headers["x-frame-options"] == "DENY"
    assert _row(vault) == before
    form = _Form()
    form.feed(preview.text)
    completed = browser.post(CONFIRM_PATH, data=form.fields)

    assert completed.status_code == 200
    if decision == "dismiss":
        assert _row(vault) is None
    else:
        assert _row(vault) == ("failed", write_intake_settle.NOT_LANDED_CODE, 1, 1)
    after = _row(vault)
    assert browser.post(CONFIRM_PATH, data=form.fields).status_code >= 400
    assert _row(vault) == after


def test_the_confirming_form_requires_the_signed_in_browser_and_its_csrf_token(vault, browser):
    """A copied link, posted form or API credential cannot replace the signed-in browser."""
    prepared = _prepare(vault, _kept_remember(vault, 82), "dismiss")
    before = _row(vault)
    state = _begin(browser, prepared)
    form = _Form()
    form.feed(_preview(browser, state).text)

    with TestClient(browser.app, base_url=BASE_URL) as other:
        for headers in ({}, {"Authorization": "Bearer mcp-session"},
                        {"Authorization": "Bearer rest-key"}):
            refusal = other.post(CONFIRM_PATH, data=form.fields, headers=headers)
            assert refusal.status_code >= 400
            assert _row(vault) == before
    mismatch = browser.post(CONFIRM_PATH, data={**form.fields, "csrf_token": "wrong-form-token"})
    assert mismatch.status_code >= 400
    assert _row(vault) == before
    assert browser.post(CONFIRM_PATH, data=form.fields).status_code == 200


def test_the_oauth_callback_requires_the_browser_that_opened_the_link(vault, browser):
    prepared = _prepare(vault, _kept_remember(vault, 83), "dismiss")
    state = _begin(browser, prepared)
    with TestClient(browser.app, base_url=BASE_URL) as other:
        refused = _preview(other, state)
    assert refused.status_code >= 400
    assert _row(vault)[2] == 1
    assert _preview(browser, state).status_code == 200


def test_an_oauth_login_without_an_active_owner_binding_cannot_preview_the_save(
    vault, browser, monkeypatch,
):
    prepared = _prepare(vault, _kept_remember(vault, 84), "dismiss")
    state = _begin(browser, prepared)
    monkeypatch.delenv("EVERMATTER_OWNER_OAUTH_SUBJECT")

    assert _preview(browser, state).status_code >= 400
    assert _row(vault)[2] == 1


@pytest.mark.parametrize("kept_input", [False, True])
def test_the_confirmation_preview_escapes_values_and_identifies_missing_input(
    vault, browser, kept_input,
):
    ref = _unknown_remember(vault, 85)
    reason = "<script>reason()</script>"
    stored = "<script>stored()</script>"
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET arguments = ?", (json.dumps({"title": stored})
                                                          if kept_input else None,))
    prepared = _prepare(vault, ref, "settle", outcome="not_landed", why=reason)

    preview = _preview(browser, _begin(browser, prepared))

    assert preview.status_code == 200
    assert "&lt;script&gt;reason()&lt;/script&gt;" in preview.text
    form = _Form()
    form.feed(preview.text)
    assert "script" not in form.tags
    if kept_input:
        assert "&lt;script&gt;stored()&lt;/script&gt;" in preview.text
    else:
        assert "input not kept" in preview.text.lower()
        assert "stored()" not in preview.text


def test_a_prepared_decision_that_changes_after_preview_cannot_be_confirmed(vault, browser):
    ref = _kept_remember(vault, 86)
    prepared = _prepare(vault, ref, "dismiss")
    form = _Form()
    form.feed(_preview(browser, _begin(browser, prepared)).text)
    _prepare(vault, ref, "dismiss", why="A different prepared decision")

    refusal = browser.post(CONFIRM_PATH, data=form.fields)

    assert refusal.status_code >= 400
    assert _row(vault)[2] == 1


def test_expiry_invalidates_a_confirmation_for_the_old_file_arguments(vault, browser, monkeypatch):
    """A signed-in form can settle only the input the owner previewed."""
    link = {"file_id": "attachment", "file_name": "reference.txt",
            "download_url": "https://files.invalid/original.txt"}
    with pytest.raises(OpError, match="INVALID_PRESERVE") as refused:
        _send(_command("preserve_artifacts"), vault, {
            "scope": "Field", "category": "Reference", "files": [link], "archive": "tar",
        }, principal=_OWNER)
    ref = refused.value.kept["ref"]
    prepared = _prepare(vault, ref, "dismiss")
    form = _Form()
    preview = _preview(browser, _begin(browser, prepared))
    assert preview.status_code == 200
    assert "https://files.invalid/original.txt" in preview.text
    form.feed(preview.text)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        (digest,) = conn.execute("SELECT argument_digest FROM intake").fetchone()

    _after_the_grace(monkeypatch)
    write_intake_sweep.sweep(vault)

    assert browser.post(CONFIRM_PATH, data=form.fields).status_code >= 400
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        stored, current_digest = conn.execute("SELECT arguments, argument_digest FROM intake").fetchone()
    assert current_digest == digest
    assert "download_url" not in json.loads(stored)["files"][0]
    fresh = _prepare(vault, ref, "dismiss", why="Remove the save after its attachment expired")
    assert _preview(browser, _begin(browser, fresh)).status_code == 200


def test_a_stale_expiry_marker_without_a_file_link_leaves_confirmation_valid(vault, browser):
    """Some older rows could carry a link timer for ordinary input."""
    ref = _kept_remember(vault, 87)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET links_until = 1")
    prepared = _prepare(vault, ref, "dismiss")
    form = _Form()
    form.feed(_preview(browser, _begin(browser, prepared)).text)

    write_intake_sweep.sweep(vault)

    assert browser.post(CONFIRM_PATH, data=form.fields).status_code == 200
    assert _row(vault) is None


def test_shared_form_bounds_and_escapes_contents_and_requires_the_owner(vault, browser):
    first, follow_up, without_input, closed = _failed_saves(vault, 4)
    title = "<script>title()</script>"
    why = "<script>why()</script>"
    argument = "<script>input()</script>" + "é" * (512 * 1024) + "beyond cut"
    with write_intake._write(vault) as conn:
        intake_id = first.removeprefix(write_intake.REF_PREFIX)
        conn.execute("UPDATE intake_titles SET title = ? WHERE seq = (SELECT seq FROM intake WHERE id = ?)",
                     (title, intake_id))
        conn.execute("UPDATE intake SET arguments = ? WHERE id = ?",
                     (json.dumps({"content": argument}, ensure_ascii=False), intake_id))
        conn.execute("UPDATE intake SET error_code = ?, commit_reached = 1, error = ? WHERE id = ?",
                     (write_intake_access.CONFIRMED_CLEANUP, json.dumps({"message": "Follow-up detail."}),
                      follow_up.removeprefix(write_intake.REF_PREFIX)))
        conn.execute("UPDATE intake SET arguments = NULL WHERE id = ?",
                     (without_input.removeprefix(write_intake.REF_PREFIX),))
        conn.execute("UPDATE intake SET arguments = ? WHERE id = ?",
                     (json.dumps({"content": "x" * 8192}), closed.removeprefix(write_intake.REF_PREFIX)))
    single = _prepare(vault, follow_up, "dismiss")
    assert "remove the follow-up warning" in single["for_the_person"]
    assert "which saved" in single["for_the_person"]
    prepared = _prepare_dismissals(vault, [first, follow_up, without_input, closed], why=why)
    with write_intake._write(vault) as conn:
        conn.execute("UPDATE intake SET state = ? WHERE id = ?",
                     (write_intake.APPLIED, closed.removeprefix(write_intake.REF_PREFIX)))

    state = _begin(browser, prepared)
    login = _preview(browser, state)
    form = _Form()
    form.feed(login.text)

    assert "Remove 3 saves" in login.text
    assert "1 of them saved, but a follow-up step failed." in prepared["for_the_person"]
    assert "Failed after saving" in login.text and "Follow-up detail." in login.text
    assert "No longer open" in login.text
    assert login.text.count("Stored arguments (shortened)") == 2
    assert login.text.count("Ask your assistant to prepare this save alone to see all of it.") == 1
    assert "Input not kept" in login.text
    assert "beyond cut" not in login.text
    assert 4000 < login.text.count("é") * 2 <= 4096
    assert "script" not in form.tags
    for value in ("title", "why", "input"):
        assert f"&lt;script&gt;{value}()&lt;/script&gt;" in login.text
    before = _intake_rows(vault)
    with TestClient(browser.app, base_url=BASE_URL) as other:
        for headers in ({}, {"Authorization": "Bearer mcp-session"}, {"Authorization": "Bearer rest-key"}):
            assert other.post(CONFIRM_PATH, data=form.fields, headers=headers).status_code == 403
            assert _intake_rows(vault) == before

    completed = browser.post(CONFIRM_PATH, data=form.fields)

    assert completed.status_code == 200 and "Removed 3 saves." in completed.text
    assert list(_intake_rows(vault)) == [closed]
    assert browser.post(CONFIRM_PATH, data=form.fields).status_code == 403


def test_a_save_that_changes_after_the_shared_preview_is_named_on_the_result_page(vault, browser):
    first, second = _failed_saves(vault, 2)
    prepared = _prepare_dismissals(vault, [first, second])
    form = _Form()
    form.feed(_preview(browser, _begin(browser, prepared)).text)
    with write_intake._write(vault) as conn:
        conn.execute("UPDATE intake SET later_save_at = 1, updated_at = updated_at + 1 WHERE id = ?",
                     (first.removeprefix(write_intake.REF_PREFIX),))

    completed = browser.post(CONFIRM_PATH, data=form.fields)

    assert completed.status_code == 200
    assert "Removed 1 save." in completed.text
    assert "Sample save 1. Changed after this link was made." in completed.text
    assert "Ask your assistant for a new link" in completed.text
    assert list(_intake_rows(vault)) == [first]


#: What both pages say of the text of a save whose own journal stands.
KEPT_TEXT = ("Text kept for this save", "Stays until Evermatter clears its log of this save, usually within about a month")


def _facts(page: str) -> list[tuple[str, str]]:
    """The labels and values of a page, and nothing else of it may be text outside its heading and its button."""
    main = page[page.index("<main"):page.index("</main>")]
    assert "<p>" not in main, "the page explains itself in a paragraph"
    return [(unescape(label), unescape(value)) for label, value in re.findall(r"<dt>(.*?)</dt><dd>(.*?)</dd>", main, re.S)]


def test_the_owner_closes_a_wrong_save_at_the_page_after_seeing_what_was_asked(vault, browser):
    """The signed-in page shows the request as text and what closing does as labelled values; only its form closes the finding."""
    token, ref = _wrong_save(vault, content="<script>flood()</script>", page="Knowledge Base/Notes/Dams & <b>dykes</b>.md")
    prepared = _prepare(vault, ref, "dismiss", why="The page is <i>right</i> now.")
    preview = _preview(browser, _begin(browser, prepared))
    assert preview.status_code == 200 and "flood()" in preview.text and "The meadow is dry in June." in preview.text
    form = _Form()
    form.feed(preview.text)
    assert not form.tags & {"script", "b", "i"} and _open_classes(vault) == ["text:lost"]
    assert _facts(preview.text) == [
        ("Saved", save_findings.made_at(token)),
        ("Found", 'Evermatter stored the page "Knowledge Base/Notes/Dams & <b>dykes</b>.md" other than asked'),
        ("You confirm", "You looked, and nothing more needs to be put right"),
        KEPT_TEXT,
        ("Changes to pages", "None"),
        ("Reason", "The page is <i>right</i> now."),
    ]
    head = unescape(preview.text[:preview.text.index("</head>")])
    assert 'http-equiv="Content-Security-Policy"' in head and "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'" in head
    completed = browser.post(CONFIRM_PATH, data=form.fields)
    assert completed.status_code == 200 and "<h1>Closed</h1>" in completed.text and _open_classes(vault) == []
    # Its own journal still has the text, so neither page says that the text is gone.
    assert _facts(completed.text) == [KEPT_TEXT]
    assert save_findings.request(vault, token)["request"] and save_findings.held(vault) == []
    assert browser.post(CONFIRM_PATH, data=form.fields).status_code >= 400


@pytest.mark.parametrize("command", ["edit_note", "create_note"])
def test_the_page_says_that_this_kind_of_save_stays_in_the_older_way(vault, browser, command):
    """Catches a page that calls everything put right, although the command that made the wrong save stays off."""
    _token, ref = _wrong_save(vault)
    save_check._write(vault, save_check._read(vault) | {"withdrawn": {command: "2026-02-03T10:00:00Z"}})
    preview = _preview(browser, _begin(browser, _prepare(vault, ref, "dismiss", why="The page is right now.")))
    form = _Form()
    form.feed(preview.text)
    completed = browser.post(CONFIRM_PATH, data=form.fields)
    assert completed.status_code == 200 and _open_classes(vault) == []
    assert (("This kind of save", f"Stays {save_findings_review.KIND_STAYS}") in _facts(preview.text)) is (command == "edit_note")
    assert (save_findings_review.KIND_STAYS in completed.text) is (command == "edit_note")


@pytest.mark.parametrize("left", ["a later finding", "no request", "a hold of the checks", "a kept text alone"])
def test_the_page_shows_what_is_different_about_a_save(vault, browser, left):
    """Catches a fact that had a sentence of its own on the page and has no value there any more."""
    token, ref = _wrong_save(vault)
    if left == "a hold of the checks":
        now_ms = save_check._now_ms()
        save_check._write(vault, save_check._read(vault) | {
            "found": [_finding(token, save_check.CHECKS_HOLD, check=None, page=None)], "ran_out": ["1" * 32, "2" * 32, token],
            "stuck": {token: {"times": 5, "failed": 0, "since_ms": now_ms, "last_ms": now_ms}}})
    elif left == "a kept text alone":
        _stand(vault)
    link = _begin(browser, _prepare(vault, ref, "dismiss", why="It is done."))
    if left == "a later finding":
        _stand(vault, _finding(token, "text:lost"), _finding(token, "scope_set.scope_ids:value"))
    elif left == "no request":
        for journal in save_audit.journals_of(vault).rglob(f"{token}*"):
            journal.write_text("{", "utf-8")
    facts = _facts(_preview(browser, link).text)
    expected = {
        "a later finding": [("Found later", "Stays open")],
        "no request": [("Request", "Cannot be read any more")],
        "a hold of the checks": [("Found", "3 saves in a row not checked to their end"), ("You confirm", "This save goes without a check"),
                                 ("Saves after this", "In the usual way again")],
        "a kept text alone": [("Found", "Nothing against this save any more"), ("You confirm", "Nobody needs the kept text any more")],
    }
    assert {*expected[left]} <= {*facts}, facts
    assert not {fact for other in expected if other != left for fact in expected[other]} & {*facts}
    assert {("Changes to pages", "None"), ("Reason", "It is done.")} <= {*facts}
    assert (KEPT_TEXT in facts) is (left != "a later finding")


def test_the_page_says_that_the_text_goes_at_once_where_no_other_copy_stands(vault, browser):
    """Catches a page that promises a date for a text that its closing removes."""
    token, ref = _wrong_save(vault)
    (save_audit.journals_of(vault) / f"{token}.jsonl").unlink()
    preview = _preview(browser, _begin(browser, _prepare(vault, ref, "dismiss", why="It is done.")))
    assert ("Text kept for this save", "Removed for good when you confirm") in _facts(preview.text)
    form = _Form()
    form.feed(preview.text)
    completed = browser.post(CONFIRM_PATH, data=form.fields)
    assert _facts(completed.text) == [("Text kept for this save", "Removed for good")]
    assert save_findings.request(vault, token)["request"] is None


@pytest.mark.parametrize("afterwards", ["a hold of the checks", "a copy that stays"])
def test_the_page_after_the_closing_says_what_is_still_open(vault, browser, monkeypatch, afterwards):
    """Catches a page that calls the text removed while its copy stands, or the saves as before while the checks still hold them."""
    token, ref = _wrong_save(vault)
    form = _Form()
    form.feed(_preview(browser, _begin(browser, _prepare(vault, ref, "dismiss", why="It is done."))).text)
    if afterwards == "a copy that stays":
        monkeypatch.setattr(save_findings.private_state, "remove", lambda *_paths: None)
    else:
        now_ms = save_check._now_ms()
        save_check._write(vault, save_check._read(vault) | {
            "found": [_finding(token, "text:lost"), _finding(token, save_check.CHECKS_HOLD, check=None, page=None)],
            "ran_out": ["1" * 32, "2" * 32, token],
            "stuck": {token: {"times": 5, "failed": 0, "since_ms": now_ms, "last_ms": now_ms}}})
    completed = browser.post(CONFIRM_PATH, data=form.fields)
    facts = _facts(completed.text)
    assert completed.status_code == 200 and "<h1>Closed</h1>" in completed.text
    assert facts == [save_findings_review.NOT_REMOVED if afterwards == "a copy that stays" else save_findings_review.LATER]
