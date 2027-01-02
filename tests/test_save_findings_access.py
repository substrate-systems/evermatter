"""Who reads what Evermatter keeps of a wrong save: the owner whom nothing limits, in a vault without any rule.

The request, the earlier text, the name of the page and the link leave the process in a few ways only: the reading, the preparing of
the closing, the notice in another reply, the page behind a link and the reply after its form, refusals, and the log. Each test here
walks all of them for one kind of caller. The notes, their subjects and the readers are invented.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from _public_call import public_call
from test_local_ingress_worker import (  # noqa: F401
    PROTOCOL_VERSION,
    _mcp_body,
    _real_doors,
    managed,
    real_worker,
)
from test_local_ingress_worker import real_env as without_lease  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import commit, core_save, room  # noqa: F401
from test_save_audit_asked import KEPT, STAMPED, page, short_named
from test_save_check import checked, switched_on  # noqa: F401
from test_save_findings import _moves, _shut
from test_vault_store_bypass_writers import govern
from test_vault_store_migration import BETA, _lease_environment, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_served import store_thread
from test_write_intake_confirmation import (  # noqa: F401
    CONFIRM_PATH,
    _begin,
    _Form,
    _preview,
    browser,
)
from test_write_intake_notice import _login, signed_logins  # noqa: F401

from evermatter import (
    commands,
    delete_file,
    recover_from_trash,
    save_check,
    save_findings,
    save_findings_place,
    save_route,
    write_intake_notice,
    write_intake_settle,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, ownership
from evermatter.collection_store.preview import bound_writer, preview_store
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import connector_boundary, policy
from evermatter.governance.principal import owner_principal, request_scope

pytestmark = pytest.mark.timeout(600)

#: The owner at an assistant on the machine of the service, by the REST key, and in a chat app that signed in.
ON_THE_MACHINE, BY_KEY, SIGNED = owner_principal(surface="mcp"), owner_principal(surface="rest"), _login("login-a")
#: A note, a line of it that its save replaced, and the line that was asked for.
SUBJECTS = (
    ("Kiln glaze", "Cone six celadon uses ash.", "Ash forty parts."),
    ("Hive log", "Queen seen on frame four.", "Queen replaced in May."),
    ("Chess diary", "Lost to the Caro-Kann.", "Resigned at move thirty."),
)
SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
NO_SAVE = "0" * 32


@pytest.fixture(autouse=True)
def served(monkeypatch):
    """A service that can give a link, and a process that has told nobody of a wrong save yet. Who hears a notice is not replaced."""
    monkeypatch.setattr(save_findings, "_told", {})
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://capture.example")
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", "123456")
    monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", "github:123456")


class _Save:
    """A save of the core that stored another line than asked, and lost the tag of its page too."""

    def __init__(self, root: Path, writer, number: int) -> None:  # noqa: F811
        name, old, asked = SUBJECTS[number]
        self.root, self.path = root, f"Knowledge Base/Notes/{name}.md"
        identity = str(short_named(70 + number))
        commit(writer, "create_note", self.path, page((old,), KEPT.format(identity=identity)))
        stored_page = page(("Another line.",), STAMPED["edit_note"].format(identity=identity)).replace(b"tags: [quay]\n", b"")
        self.token = core_save(root, writer, "edit_note", self.path, stored_page,
                               args={"action": "replace_text", "old_text": old, "new_text": asked})
        assert [each["token"] for each in checked(root)["differences"]] == [self.token]
        self.words = (name, old, asked)


def _closed(folder: str, who) -> Callable:
    """A rule of the vault that closes ``folder`` to every assistant."""
    def limit(save: _Save, _writer, _patch):  # noqa: F811
        _shut(save.root, folder)
        return who
    return limit


def _denied(selector: str, who, *moves: str) -> Callable:
    """A scope of the vault that every connector is denied, as the owner sets one on the machine."""
    def limit(save: _Save, writer, patch):  # noqa: F811
        if moves:
            _moves(writer, save.path, *moves)
        rule = policy.governance_root(save.root) / "scopes" / "invented.yaml"
        rule.parent.mkdir(parents=True, exist_ok=True)
        rule.write_text(f"governance_version: 1\nid: {SCOPE}\nname: Invented\n{selector}\n", encoding="utf-8")
        ceiling = connector_boundary.Snapshot(
            revision="fixture", default_denied_scope_ids=frozenset({SCOPE}), clients=(), capture_paths=())
        patch.setattr(connector_boundary, "snapshot", lambda *_args, **_more: ceiling)
        return who
    return limit


def _to_the_bin_under_a_rule(root: Path, writer) -> str:  # noqa: F811
    """Delete a page while a rule of the policy limits who reads it, take the rule away, and return where the page lies in the bin."""
    govern(root, BETA)
    with preview_store(root, writer.handle):
        gone = delete_file.delete_file(root, path=BETA, confirm=True, force_orphan=True).trash_path
    for kind in ("scopes", "rules"):
        (policy.governance_root(root) / kind / "lifecycle.yaml").unlink()
    assert policy.load(root).empty
    return gone


def _deleted(save: _Save, writer, _patch):  # noqa: F811
    _to_the_bin_under_a_rule(save.root, writer)
    return ON_THE_MACHINE


def _unreadable(name: Callable[[Path], Path]) -> Callable:
    """A file of rules that nobody can read as rules."""
    def limit(save: _Save, _writer, _patch):  # noqa: F811
        file = name(save.root)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("excluded: [\n  : {", encoding="utf-8")
        return ON_THE_MACHINE
    return limit


def _is(who) -> Callable:
    return lambda _save, _writer, _patch: who


#: The rules of a vault that limit its owner, each with one who asks under it.
RULES = {
    "signed in, the folder of the page closed": _closed("Notes", SIGNED),
    "signed in, another folder closed": _closed("Private", SIGNED),
    "signed in, a denied scope": _denied('tags: ["quay"]', SIGNED),
    "on the machine, the folder of the page closed": _closed("Notes", ON_THE_MACHINE),
    "on the machine, another folder closed": _closed("Private", ON_THE_MACHINE),
    "on the machine, another page deleted under a rule that is gone": _deleted,
    "on the machine, a damaged access file": _unreadable(lambda root: root / "Knowledge Base" / "_access.yaml"),
    "on the machine, a damaged rule of the policy": _unreadable(lambda root: policy.governance_root(root) / "scopes" / "invented.yaml"),
    "by the key, another folder closed": _closed("Private", BY_KEY),
    "by the key, a denied tag that the save lost": _denied('tags: ["quay"]', BY_KEY),
    "by the key, a denied scope of another folder": _denied('paths: ["Private/**"]', BY_KEY),
    "by the key, the page left the denied folder": _denied('paths: ["Notes/**"]', BY_KEY, "Knowledge Base/Elsewhere/Tern.md"),
    "by the key, the page went to the denied folder": _denied('paths: ["Closed/**"]', BY_KEY, "Knowledge Base/Closed/Tern.md"),
}
#: Callers with limits of their own, in a vault without a rule.
LIMITED = {
    "a session": _is(ON_THE_MACHINE.with_authorization_session("an-invented-session")),
    "another audience": _is(replace(ON_THE_MACHINE, audience_id="invented-reader")),
    "another audience that signed in": _is(replace(SIGNED, audience_id="invented-reader")),
    "a read view": _is(ON_THE_MACHINE.with_read_view("scene")),
}


def _refused(act: Callable[[], object], who=None) -> str:
    """Every byte of the refusal that ``act`` gets, or a failure that shows what it got instead."""
    try:
        with request_scope(who):
            got = act()
    except OpError as error:
        return json.dumps([error.code, error.message, error.remediation, error.details])
    pytest.fail(f"not refused: {json.dumps(got, default=str)[:600]}")


def _refusals(root: Path, who, token: str) -> list[str]:
    ref = save_findings.ref_for(token)
    return [_refused(act, who) for act in (
        lambda: commands.op_review_memory(root, mode="queued-write", ref=ref),
        lambda: commands.op_triage_memory(root, item_id=ref, action="dismiss", why="It is right."),
        lambda: commands.op_dismiss_saves(root, [ref], "It is right."))]


def _link(save: _Save) -> str:
    """The link that the owner got while nothing limited them."""
    with request_scope(ON_THE_MACHINE):
        prepared = commands.op_triage_memory(save.root, item_id=save_findings.ref_for(save.token), action="dismiss", why="It is right.")
    return parse_qs(urlsplit(prepared["prepared"]["confirm_url"]).query)["link"][0]


def _at_the_page(root: Path, link: str) -> list[Callable[[], object]]:
    """What the browser of the owner does with a link, before and after the sign-in."""
    def shown() -> object:
        with request_scope(owner_principal(surface="review-confirmation")):
            return write_intake_settle.preview(root, link, details=True)

    return [lambda: write_intake_settle.preview(root, link, details=False), shown, lambda: write_intake_settle.confirm(root, link)]


def _notices(root: Path, who) -> list[str]:
    """What other replies tell this caller: a whole notice, and the line of a reply without room."""
    def forget() -> None:
        save_findings._told.clear()
        save_findings._file(root, save_findings.TOLD_STEM).unlink(missing_ok=True)

    forget()
    told = [write_intake_notice.save_notice(root, who)]
    forget()
    said = save_findings.said(root, who, brief=True)
    return [*filter(None, told), *said.lines, *said.without_names]


@pytest.mark.parametrize("limit", [*RULES, *LIMITED])
def test_a_caller_with_any_limit_gets_nothing_that_a_wrong_save_keeps(
    stored, writer, signed_logins, monkeypatch, caplog, limit,  # noqa: F811
):
    """Catches a way out that decides by the page of the save. The save can have lost the tag that closed its page, or the page can
    have left its closed folder, and then a chat reads the text that was kept of it, or gets a link that shows it."""
    save = _Save(stored, writer, [*RULES, *LIMITED].index(limit) % len(SUBJECTS))
    link = _link(save)
    asked_file = save_findings._file(stored, "checks-asked")
    prepared = asked_file.read_bytes()
    who = (RULES | LIMITED)[limit](save, writer, monkeypatch)
    looked: list[str] = []
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    with monkeypatch.context() as patched:
        for module, name in ((save_findings, "_journal"), (save_findings_place, "look")):
            patched.setattr(module, name, lambda *_args, _name=name, **_more: looked.append(_name) or pytest.fail(f"{_name} was read"))
        answers = []
        # Beside the store, and then as on its thread, where a writer is bound. The store of this vault holds a collection.
        for place in (nullcontext(), preview_store(stored, writer.handle)):
            with place:
                told = _refusals(stored, who, save.token)
                assert told == _refusals(stored, who, NO_SAVE) == _refusals(stored, who, "not a save")
                notices, shown = _notices(stored, who), []
                if limit in RULES:
                    shown = [_refused(act) for act in _at_the_page(stored, link)]
                    assert shown == [_refused(act) for act in _at_the_page(stored, f"save-check-{NO_SAVE}.{'0' * 64}")]
                answers.append((told, notices, shown))
        assert answers[0] == answers[1] and not ownership.routes_no_path(stored)

    assert bool(notices) is (limit in RULES or limit == "a read view")  # the owner still hears that there is such a save
    assert all("cannot vouch for 1 of its saves" in line and "`evermatter status`" in line for line in notices)
    for secret in (*save.words, save.path, save.token, save_findings.ref_for(save.token), "revert"):
        assert secret not in "\n".join((*told, *notices, *shown))
    assert not any(word in caplog.text for word in save.words)
    assert looked == [] and asked_file.read_bytes() == prepared
    assert save_check.status(stored)["differences"] and save_findings.held(stored) == [save.token]


def test_a_page_that_went_to_the_bin_under_a_rule_closes_the_kept_text_until_it_is_restored(stored, writer):  # noqa: F811
    """Catches a reading that stays closed after the page is back, and one that opens as soon as the rule is gone."""
    assert save_findings.in_apps(stored)
    gone = _to_the_bin_under_a_rule(stored, writer)
    assert not save_findings.in_apps(stored)
    with preview_store(stored, writer.handle):
        recover_from_trash.recover_from_trash(stored, trash_path=gone)
    assert save_findings.in_apps(stored)


def _dispatched(root: Path, who, name: str, **arguments) -> dict:
    """One command as the service runs it: a write goes to the thread of the store, where a writer is bound."""
    surface = "rest" if who is BY_KEY else "mcp"
    command = next(each for each in commands.product_commands_for(surface) if each.name == name)
    with request_scope(who):
        return writer_lease.invoke_command(command, root, **arguments)


def _saved(root: Path) -> _Save:
    """A wrong save in a store that no thread serves yet: a store has one writer."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        return _Save(root, CollectionWriter(root, handle), 0)


@pytest.mark.parametrize("who", [ON_THE_MACHINE, BY_KEY, SIGNED], ids=["on the machine", "by the key", "signed in"])
def test_the_owner_whom_nothing_limits_reads_and_closes_a_wrong_save(
    stored, signed_logins, browser, monkeypatch, who,  # noqa: F811
):
    """Catches a limit that takes the whole way, or only the closing, from an owner in a vault without a rule: the service sends a
    write to the thread of the store, where a writer is bound, and there a collection of the store must not count as a rule. Catches
    a closing whose reply tells the text."""
    save = _saved(stored)
    name, old, asked = save.words
    ref = save_findings.ref_for(save.token)
    asks, may_read = [], save_findings.may_read
    monkeypatch.setattr(save_findings, "may_read", lambda root, caller: (
        asks.append(bound_writer(root) is not None), may_read(root, caller))[1])
    with store_thread(stored):
        assert not ownership.routes_no_path(stored)
        notice = write_intake_notice.save_notice(stored, who)
        read = _dispatched(stored, who, "review_memory", mode="queued-write", ref=ref)
        assert save.path in notice and asked in notice
        assert read["stored_text"]["request"]["new_text"] == asked and old in read["stored_text"]["earlier_text"][save.path]
        assert not any(asks)
        prepared = _dispatched(stored, who, "dismiss_saves", refs=[ref], why="It is right.")
        assert prepared["prepared"]["confirm_url"] in prepared["for_the_person"]
        prepared = _dispatched(stored, who, "triage_memory", item_id=ref, action="dismiss", why="It is right.")
        assert any(asks)  # a writer was bound there, so this is the case of the service
        form = _Form()
        shown = _preview(browser, _begin(browser, prepared))
        form.feed(shown.text)
        assert shown.status_code == 200 and all(word in shown.text for word in (name, old, asked))
        closed = browser.post(CONFIRM_PATH, data=form.fields)
        assert closed.status_code == 200 and not any(word in closed.text for word in save.words)
    assert save_check.status(stored)["differences"] == [] and save_findings.held(stored) == []


@pytest.fixture
def wrong_save(stored) -> _Save:  # noqa: F811
    return _saved(stored)


@pytest.fixture
def real_env(wrong_save, without_lease, tmp_path, coordinator_url):  # noqa: F811
    """What `real_worker` is built with: the environment of a worker, and the lease of the stored vault, which that one leaves out."""
    for name, value in _lease_environment(tmp_path, coordinator_url).items():
        without_lease.setenv(name, value)
    without_lease.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", f"github:{os.environ['EVERMATTER_GITHUB_USER_ID']}")
    return without_lease


@pytest.mark.anyio
@pytest.mark.parametrize("by", ["REST", "MCP"])
async def test_a_signed_login_reads_and_prepares_over_the_wire_while_the_store_holds_a_collection(
    stored, wrong_save, real_worker, by,  # noqa: F811
):
    """Catches a last check of the login, just before the reply leaves, that refuses what the command allowed on the thread of the
    store, and a notice that loses the page there."""
    save, ref = wrong_save, save_findings.ref_for(wrong_save.token)
    bearer = {"authorization": f"Bearer {real_worker.local_token}"}

    async def asked(doors, name: str, **arguments) -> str:
        if by == "REST":
            return (await doors.local.post(f"/api/{name}", headers=bearer, json=arguments)).text
        name, arguments = public_call(name, arguments)
        request = _mcp_body(1)
        request["params"].update(name=name, arguments=arguments)
        return (await doors.local.post("/mcp", headers=bearer | {
            "accept": "application/json, text/event-stream", "mcp-protocol-version": PROTOCOL_VERSION,
            "mcp-method": "tools/call", "mcp-name": name}, json=request)).text

    with store_thread(stored):
        async with real_worker.app.router.lifespan_context(real_worker.app), _real_doors(real_worker) as doors:
            assert not ownership.routes_no_path(stored)
            read = await asked(doors, "review_memory", mode="queued-write", ref=ref)
            prepared = await asked(doors, "dismiss_saves", refs=[ref], why="It is right.")
    assert all(word in read for word in save.words)
    assert "/review/" in prepared and "QUEUED_WRITE_NOT_FOUND" not in prepared
    assert save.path in read and save.path in prepared


def test_a_refusal_says_how_the_owner_reaches_the_save_on_the_machine(stored, writer, monkeypatch, capsys):  # noqa: F811
    """Catches an owner who is told only that there is no such save, while the command line on the machine shows it and closes it."""
    save = _Save(stored, writer, 1)
    _shut(stored, "Private")
    for told in _refusals(stored, ON_THE_MACHINE, save.token):
        assert all(f"`evermatter {command}`" in told for command in ("status", "save-core request", "save-core seen"))
        assert "QUEUED_WRITE_NOT_FOUND" in told and "without an access rule" in told
    monkeypatch.setattr(vault_module, "resolve_local_vault", lambda: Path(stored))
    summary = save_check.status(stored)["summary"]
    assert save.token in summary and save.path in summary
    capsys.readouterr()
    assert save_route.main(["request", save.token]) == 0
    assert save.words[2] in capsys.readouterr().out
    assert save_route.main(["seen", save.token]) == 0
    assert save_check.status(stored)["differences"] == []
