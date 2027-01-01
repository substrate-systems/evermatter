"""The owner removes a Source through `sources.remove` and the confirmation page (OpenSpec remove-saved-source, D1, D2,
D7 and D8).

The vault is the migration suite's generated vault in store mode, and a service's own store thread serves it. The page
is the real route of the sign-in proxy, with GitHub's answer replaced.
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_backup import configured  # noqa: F401
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_removal import sha
from test_vault_store_served import call, commit, store_thread, worker_writes
from test_vault_store_write_path import revision, store_rows
from test_write_intake_confirmation import (  # noqa: F401
    BASE_URL,
    CONFIRM_PATH,
    _begin,
    _Form,
    _preview,
    browser,
)

from evermatter import (
    artifact_lifecycle,
    artifact_recovery,
    compiled_history,
    extraction_parts,
    original_pool,
    preserve,
    source_removal,
    state_paths,
    upload_tokens,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.vault_store import importer, mode, projector, removal, removal_work, write

SOURCES = "Knowledge Base/Sources"
FILM = f"{SOURCES}/Videos/dawn-film.md"
FILM_ID = "5b1b0f43-8a51-4a39-9b7e-0d7a6f2f1c11"
CORRECTED = f"{SOURCES}/Videos/dawn-film-corrected.md"
COMMENTS = f"{SOURCES}/Threads/dawn-comments.md"
RECORDING = f"{SOURCES}/Recordings/dawn-talk.md"
MEMBER = f"{SOURCES}/Videos/dawn-member.md"
REVIEW = "Knowledge Base/Notes/Dawn review.md"
ORIGINAL = f"{SOURCES}/Videos/dawn-film.vtt"
VTT = b"WEBVTT zqworiginal"
IDS = {path: f"00000000-0000-4000-8000-{number:012d}" for number, path in enumerate(
    (CORRECTED, COMMENTS, RECORDING, MEMBER, REVIEW), start=1)}
#: A further part of a long text lies in a dot folder, so only the disk holds it.
PART = extraction_parts.part_path(Path(FILM), 2).as_posix()
#: What a removal of the film takes besides its page, for each rule that finds it.
WITH_IT = {
    "the correction": CORRECTED,
    "the copy in the Trash": "Knowledge Base/_trash/2026-01-03/dawn-film.md",
    "a further part of its text": PART,
    "a retained earlier text": f"{SOURCES}/Videos/dawn-film.vtt.prior-1.md",
    "an earlier version": f"{compiled_history.history_dir(f'evermatter://memory/{FILM_ID}')}/one.md",
    "a member of it": MEMBER,
    "its comments": COMMENTS,
}


def page(title, *fields, identity=None, kind="source", text=""):
    lines = [f"title: {title}", f"type: {kind}", *([f"exomem_id: {identity}"] if identity else []), *fields]
    return "\n".join(["---", *lines, "---", f"# {title}", "", text, ""]).encode()


def pages():
    return {
        FILM: page("Dawn film", "url: https://example.org/dawn-film", f'discussion: "[[{COMMENTS[:-3]}]]"',
                   f"evidence_file: {ORIGINAL}", f"binary_sha256: {sha(VTT)}", f"binary_size: {len(VTT)}",
                   identity=FILM_ID, text="The zqwumbat wakes."),
        CORRECTED: page("Dawn film corrected", f"supersedes: evermatter://memory/{FILM_ID}", identity=IDS[CORRECTED]),
        WITH_IT["the copy in the Trash"]: page("Dawn film", identity=FILM_ID),
        WITH_IT["a further part of its text"]: page("Part 2", f'part_of: "[[{FILM[:-3]}]]"'),
        WITH_IT["a retained earlier text"]: page("Earlier", f'superseded_by: "[[{FILM[:-3]}]]"'),
        WITH_IT["an earlier version"]: page("Old", kind="note"),
        MEMBER: page("Member", "container_member:", f'  parent_page: "{FILM}"', identity=IDS[MEMBER]),
        COMMENTS: page("Comments", identity=IDS[COMMENTS], text="The zqwcomment is kind."),
        RECORDING: page("Dawn talk", f'transcripts: ["[[{FILM[:-3]}]]"]', f'text_from: "[[{FILM[:-3]}]]"',
                        identity=IDS[RECORDING], text="## Extracted text\n\nThe zqwumbat wakes."),
        REVIEW: page("Dawn review", identity=IDS[REVIEW], kind="note", text="It quotes [[dawn-film]]."),
    }


#: How the first sentence of a reply begins when only places are left that removal leaves alone.
KEPT = "The Source is removed from Evermatter, but these places keep some of it or can still hold a copy:"


def plant(root, planted):
    for path, body in planted.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(body)


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setenv("EVERMATTER_JWT_SIGNING_KEY", "an-invented-signing-root-for-tests-only")


@pytest.fixture
def stored(vault, browser):  # noqa: F811
    """The film and everything that hangs on it, in a vault that then entered store mode."""
    plant(vault, {**pages(), ORIGINAL: VTT})
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    return vault


@pytest.fixture
def service(stored):
    with store_thread(stored):
        yield stored


def ask(root, named=FILM):
    return call(root, "remove_source", source=named)


def held(root):
    return {path for (path,) in store_rows(root, "SELECT path FROM store_pages")}


def opened(browser, plan):  # noqa: F811
    """The confirmation page after the sign-in, as the owner's browser shows it."""
    shown = _preview(browser, _begin(browser, {"prepared": {"confirm_url": plan["confirm"]["url"]}}))
    assert shown.status_code == 200, shown.text
    form = _Form()
    form.feed(shown.text)
    return html.unescape(shown.text), form.fields


def confirmed(browser, root, named=FILM, *, choice="0"):  # noqa: F811
    _, fields = opened(browser, ask(root, named))
    done = browser.post(CONFIRM_PATH, data={**fields, "choice": choice})
    assert done.status_code == 200, done.text
    return done.text


def finish(root):
    """The worker's passes, with the projector at work in between, as the service runs them."""
    worker = removal_work.Worker(root)
    for _ in range(6):
        left = worker.run_pass(retry_now=True)
        projector.Projector(root).run_pass()
        if not left:
            return
        time.sleep(0.2)


def code(root, tool, **arguments):
    with pytest.raises((OpError, ValueError)) as refused:
        call(root, tool, **arguments)
    return str(refused.value).split(":")[0]


def test_only_the_confirmed_page_removes_the_set_that_the_plan_shows(service, browser):  # noqa: F811
    """Defect: asking, opening the page or closing it removes something, or the commit takes another set than shown."""
    before, at = held(service), revision(service)
    plan = ask(service)
    # The sharing rules keep a member without a stored binding out of a chat reply. The count and the page hold it.
    assert plan["pages_that_go"] == {"total": 8, "first": [FILM, *sorted({*WITH_IT.values()} - {MEMBER})]}
    assert plan["files_that_go"]["first"] == [ORIGINAL]
    assert plan["pages_that_lose_copied_text"]["first"] == [RECORDING]
    assert plan["cited_by"]["first"] == sorted([REVIEW, RECORDING])
    assert plan["user_summary"].startswith("Nothing is removed yet.")

    text, fields = opened(browser, plan)
    opened(browser, plan)  # a second tab, also closed without a decision
    assert all(path in text for path in (FILM, *WITH_IT.values(), ORIGINAL, RECORDING, REVIEW))
    assert source_removal.NOTICE in text and source_removal.NOTICE in plan["user_summary"]
    assert (held(service), revision(service)) == (before, at)
    assert (service / ORIGINAL).read_bytes() == VTT

    done = browser.post(CONFIRM_PATH, data={**fields, "choice": "0"})

    assert done.status_code == 200, done.text
    assert "The Source is removed." not in done.text
    assert before - held(service) == {FILM, *WITH_IT.values()} - {PART}
    assert held(service) <= before
    ((recording,),) = store_rows(service, "SELECT body FROM store_pages WHERE path = ?", RECORDING)
    assert b"zqwumbat" not in recording and b"text_from" not in recording
    # The link and the form are used up.
    at = revision(service)
    assert browser.post(CONFIRM_PATH, data={**fields, "choice": "0"}).status_code >= 400
    assert browser.get(plan["confirm"]["url"], follow_redirects=False).status_code in (302, 410)
    assert revision(service) == at

    finish(service)
    reply = ask(service)
    assert reply["user_summary"] == f"The Source is removed. {source_removal.NOTICE}", reply
    assert reply["state"] == "removed" and reply["left"] == []
    assert not (service / ORIGINAL).exists() and not (service / PART).parent.exists()
    # The old names say when it went, to the owner.
    for named in (FILM, f"evermatter://memory/{FILM_ID}"):
        assert code(service, "read_memory", path=named) == removal.CODE_REMOVED
    assert code(service, "read_memory", path=f"{SOURCES}/Videos/never-there.md") == "NOT_FOUND"


@pytest.mark.parametrize("link", ["swapped", "expired", "another use", "forged"])
def test_a_link_that_the_service_did_not_mint_for_this_removal_opens_nothing(service, browser, link):  # noqa: F811
    """Defect: an agent writes its own link for a Source, or turns another link of the service into a removal."""
    signing, at = artifact_recovery.signing_root(), revision(service)
    good = parse_qs(urlsplit(ask(service)["confirm"]["url"]).query)["link"][0]
    mint = {"audience": FILM_ID, "scope": "source-removal", "ttl": 60}
    token = {
        "swapped": lambda: good.replace(good.split(".")[-1], upload_tokens.mint_bound(
            signing, **{**mint, "audience": IDS[COMMENTS]}).split(".")[-1]),
        "expired": lambda: upload_tokens.mint_bound(signing, **{**mint, "ttl": -1}),
        "another use": lambda: upload_tokens.mint_bound(signing, **{**mint, "scope": "artifact-recovery"}),
        "forged": lambda: upload_tokens.mint_bound("another-signing-root-of-the-same-length", **mint),
    }[link]()

    refused = browser.get(CONFIRM_PATH, params={"link": token}, follow_redirects=False)

    assert refused.status_code == 410
    assert revision(service) == at


def words_left(root, words):
    """Each file of the vault and of its state folder whose bytes hold one of the words."""
    return {path.name for folder in (root, state_paths.vault_state_dir(root)) for path in Path(folder).rglob("*")
            if path.is_file() and any(word in path.read_bytes().lower() for word in words)}


def broken_text_indexes(root):
    """Each full-text index of the state folder that SQLite's own check finds damaged, and how many it checked."""
    broken, checked = [], 0
    for path in Path(state_paths.vault_state_dir(root)).rglob("*.sqlite"):
        with closing(sqlite3.connect(path)) as conn:
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE sql LIKE 'CREATE VIRTUAL TABLE%fts5%'").fetchall():
                checked += 1
                try:
                    conn.execute(f"INSERT INTO {name}({name}, rank) VALUES('integrity-check', 0)")
                except sqlite3.DatabaseError as error:
                    broken.append((path.name, name, str(error)))
                conn.rollback()
    return broken, checked


def test_a_source_that_was_edited_often_leaves_no_word_behind(service, browser):  # noqa: F811
    """Defect: a word of an earlier text stays in a log, an index or a free page, or a full-text index breaks."""
    words = (b"zqwumbat", b"zqwcomment", b"zqworiginal", *(f"zqwedit{number}".encode() for number in range(3)))
    other = "Knowledge Base/Notes/Dusk {}.md"
    for number in range(3):
        text = page("Dawn film", f'discussion: "[[{COMMENTS[:-3]}]]"', f"evidence_file: {ORIGINAL}",
                    f"binary_sha256: {sha(VTT)}", f"binary_size: {len(VTT)}", identity=FILM_ID,
                    text=f"The zqwumbat wakes, zqwedit{number}.")
        commit(service, puts=(write.PagePut(FILM, text),))
        commit(service, puts=(write.PagePut(other.format(number), page(f"Dusk {number}", kind="note", text="A heron.")),))
        projector.Projector(service).run_pass()
    assert {"collections.sqlite", Path(FILM).name, Path(ORIGINAL).name} <= words_left(service, words)

    confirmed(browser, service)
    commit(service, puts=(write.PagePut(other.format(3), page("Dusk 3", kind="note", text="A heron.")),))
    finish(service)

    assert words_left(service, words) == set()
    broken, checked = broken_text_indexes(service)
    assert checked and broken == []
    assert {other.format(number) for number in range(4)} <= held(service)
    assert ask(service, f"evermatter://memory/{FILM_ID}")["state"] == "removed"


def test_an_agent_cannot_confirm_for_the_owner(service, browser):  # noqa: F811
    """Defect: a caller with the service's own credentials posts the form, or a form of one sign-in takes another's."""
    plan, at = ask(service), revision(service)
    for method in ("get", "post"):
        for credential in ("Bearer mcp-session", "Bearer rest-key"):
            answer = getattr(browser, method)(
                plan["confirm"]["url"], headers={"Authorization": credential}, follow_redirects=False)
            assert answer.status_code >= 400
    _, fields = opened(browser, plan)
    with_header = browser.post(CONFIRM_PATH, data={**fields, "choice": "0"}, headers={"Authorization": "Bearer x"})
    assert with_header.status_code >= 400
    _, other = opened(browser, ask(service, RECORDING))
    assert browser.post(CONFIRM_PATH, data={**fields, "csrf_token": other["csrf_token"], "choice": "0"}).status_code >= 400
    for choice in ("1", "-1", "x", None):
        _, fields = opened(browser, plan)
        sent = fields if choice is None else {**fields, "choice": choice}
        assert browser.post(CONFIRM_PATH, data=sent).status_code >= 400
    assert revision(service) == at


def test_a_set_that_changed_is_shown_again_before_anything_goes(service, browser):  # noqa: F811
    """Defect: the person confirms one list and the removal takes a page that the list did not hold."""
    _, fields = opened(browser, ask(service))
    late = f"{SOURCES}/Threads/late-correction.md"
    plant(service, {late: page("Late correction", f"supersedes: evermatter://memory/{IDS[CORRECTED]}",
                               identity="00000000-0000-4000-8000-000000000099")})
    importer.Importer(service).sweep()
    assert late in held(service)
    before = held(service)

    again = browser.post(CONFIRM_PATH, data={**fields, "choice": "0"})

    assert again.status_code == 200 and late in again.text
    assert "Nothing was removed" in again.text
    assert held(service) == before
    form = _Form()
    form.feed(again.text)
    assert browser.post(CONFIRM_PATH, data={**form.fields, "choice": "0"}).status_code == 200
    assert before - held(service) == {FILM, late, *WITH_IT.values()} - {PART}


def test_a_discussion_stays_until_its_last_source_goes(service, browser):  # noqa: F811
    """Defect: the comments go with the first Source that links them, or stay when nothing links them any more."""
    second = f"{SOURCES}/Videos/second-film.md"
    plant(service, {second: page("Second film", f'discussion: "[[{COMMENTS[:-3]}]]"',
                                 identity="00000000-0000-4000-8000-000000000098")})
    importer.Importer(service).sweep()

    confirmed(browser, service)
    assert {COMMENTS, second} <= held(service)
    confirmed(browser, service, second)
    assert not {COMMENTS, second} & held(service)


def test_a_returned_file_waits_for_the_owner(service, browser):  # noqa: F811
    """Defect: a removed file that came back is deleted or filed by itself, or the reply calls the Source removed."""
    confirmed(browser, service)
    finish(service)
    plant(service, {FILM: pages()[FILM]})
    importer.Importer(service).sweep()
    assert FILM not in held(service)

    reply = ask(service, f"evermatter://memory/{FILM_ID}")
    assert "The Source is removed." not in reply["user_summary"] and FILM in reply["user_summary"]
    assert mode.status(service)["source_removals"]["with_a_returned_file"] == 1
    text, fields = opened(browser, reply)
    assert f"Delete {FILM}" in text and f"Keep {FILM} as a new Source" in text
    kept = browser.post(CONFIRM_PATH, data={**fields, "choice": "1"})

    assert kept.status_code == 200, kept.text
    ((body,),) = store_rows(service, "SELECT body FROM store_pages WHERE path = ?", FILM)
    assert FILM_ID.encode() not in body
    assert ask(service, f"evermatter://memory/{FILM_ID}")["state"] == "removed"


def test_a_backup_is_named_with_its_end_only_when_one_is_known(
    service, browser, configured, tmp_path, monkeypatch,  # noqa: F811
):
    """Defect: the reply gives a date while the vault is still being cleaned, or while each backup takes a copy along.
    Or it gives the date as a promise, although no run of the keep rules was seen."""
    configured()
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "restic").write_text("#!/bin/sh\n")
    (tmp_path / "bin" / "restic").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    copy = state_paths.vault_state_dir(service) / "collections.sqlite.exported-20260101T000000Z"
    copy.write_bytes(b"the store before a return to file mode")
    confirmed(browser, service)
    assert "the backups of this vault (not checked)" in ask(service)["user_summary"]

    finish(service)
    reply = ask(service)
    assert "an earlier store that was put aside" in {place["place"] for place in reply["left"]}
    backup = next(place for place in reply["left"] if place["place"] == "the backups of this vault")
    assert backup["ends"] == "not checked"
    assert backup["to_delete_it"].startswith("first delete")

    copy.unlink()
    reply = ask(service)
    assert reply["user_summary"].startswith(f"{KEPT} the backups of this vault (not checked; ")
    assert reply["state"] == "copies_remain"
    (backup,) = reply["left"]
    assert re.fullmatch(r"not checked; if backups run, the keep rules drop it by \d{4}-\d\d-\d\d", backup["ends"])


@pytest.mark.parametrize("missing", ["EVERMATTER_OWNER_OAUTH_SUBJECT", "EVERMATTER_BASE_URL", "EVERMATTER_JWT_SIGNING_KEY"])
def test_an_install_without_the_owner_sign_in_offers_no_removal(service, monkeypatch, missing):
    """Defect: the operation gives out a link that no page can check, or a second way to confirm."""
    monkeypatch.delenv(missing)
    assert code(service, "remove_source", source=FILM) == "SOURCE_REMOVAL_UNAVAILABLE"


def test_file_mode_offers_no_removal(vault, browser):  # noqa: F811
    """Defect: a removal starts in a vault whose files no commit can take together."""
    plant(vault, {FILM: pages()[FILM]})
    with request_scope(owner_principal(surface="mcp")), pytest.raises(OpError) as refused:
        source_removal.prepare(vault, FILM)
    assert refused.value.code == "SOURCE_REMOVAL_UNAVAILABLE"


def test_another_caller_learns_nothing_of_a_removal(service, browser):  # noqa: F811
    """Defect: a caller who may not read a Source learns that it was there and when it went."""
    confirmed(browser, service)
    guest = RequestPrincipal(audience_id="guest", surface="mcp")
    with request_scope(guest):
        assert source_removal.gone(service, FILM) is None
        answers = set()
        for named in (FILM, RECORDING, f"{SOURCES}/Videos/never-there.md"):
            with pytest.raises(OpError) as refused:
                source_removal.prepare(service, named)
            answers.add((refused.value.code, refused.value.message))
    assert len(answers) == 1


def test_two_filings_of_one_pooled_original_go_one_after_the_other(vault, browser, monkeypatch):  # noqa: F811
    """Defect: the store records no file row for a pooled filing, so the first removal deletes the shared bytes."""
    content = b"zqwpooled bytes"
    digest = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    assert migrate_apply(vault) == 0
    original_pool.enable(vault)
    worker_writes(monkeypatch, False)
    with store_thread(vault):
        filed = []
        for name in ("first.txt", "second.txt"):
            projector.store_thread_runner(vault)(lambda _writer, name=name: filed.append(preserve.preserve_stream(
                vault, scope="Archive", category="documents", filename=name, stream=io.BytesIO(content)).path))
        physical = original_pool.object_path(vault, digest)
        assert physical.is_file()

        plan = ask(vault, f"{filed[0]}.md")
        assert f"the file {filed[0]}, which {filed[1]}.md also keeps" in plan["what_stays"]["first"][0], plan
        _, while_shared = opened(browser, ask(vault, f"{filed[1]}.md"))
        confirmed(browser, vault, f"{filed[0]}.md")
        finish(vault)
        assert physical.is_file()
        # That page said that the bytes stay, and now they would go.
        again = browser.post(CONFIRM_PATH, data={**while_shared, "choice": "0"})
        assert "Nothing was removed" in again.text and f"{filed[1]}.md" in held(vault)
        confirmed(browser, vault, f"{filed[1]}.md")
        finish(vault)
        assert not physical.exists()


def test_a_closed_folder_is_absent_from_the_reply_and_shown_to_the_person(service, browser):  # noqa: F811
    """Defect: a reply names or counts a page of a closed folder, or the removal leaves such a page behind unseen."""
    link, of_comments = ask(service), ask(service, COMMENTS)
    never = code(service, "remove_source", source=f"{SOURCES}/Videos/never-there.md")
    (service / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Sources/Threads\n  - Notes\n", encoding="utf-8")

    plan = ask(service)
    told = json.dumps(plan)
    assert COMMENTS not in told and REVIEW not in told
    assert plan["pages_that_go"]["total"] == link["pages_that_go"]["total"] - 1
    assert plan["cited_by"] == {"total": 1, "first": [RECORDING]}
    assert "left out of this answer" in plan["user_summary"] and "left out" not in link["user_summary"]
    assert COMMENTS in opened(browser, plan)[0]

    # A Source in the closed folder is not there, also for a link from before.
    for named in (COMMENTS, f"evermatter://memory/{IDS[COMMENTS]}"):
        assert code(service, "remove_source", source=named) == never == "NOT_FOUND"
    token = parse_qs(urlsplit(of_comments["confirm"]["url"]).query)["link"][0]
    with pytest.raises(OpError, match="this Source is not there"):
        source_removal.preview(service, token, details=True)

    confirmed(browser, service)
    finish(service)
    assert COMMENTS not in held(service) and REVIEW in held(service)
    reply = ask(service, f"evermatter://memory/{FILM_ID}")
    assert reply["state"] == "removed_outside_closed_folders" and "left out of this answer" in reply["user_summary"]
    assert "The Source is removed." not in reply["user_summary"]
    assert REVIEW not in json.dumps(reply) and reply["name_stays"]["cited_by"]["without_a_reference"] is None

    # A removed file that comes back in a folder that was closed since is not told.
    plant(service, {COMMENTS: pages()[COMMENTS]})
    importer.Importer(service).sweep()
    assert COMMENTS not in json.dumps(ask(service, f"evermatter://memory/{FILM_ID}"))
