"""An uploaded file stays with its login while the login's short-lived access token is renewed.

Every call here runs as a real request would: the session authority issues and renews the tokens, the sign-in proxy
verifies the presented one, and the principal is the one that the MCP boundary resolves from it.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
from fastmcp import Client
from fastmcp.server import dependencies
from test_agent_upload_handoff import (  # noqa: F401 - the fixture is used by name
    _post,
    _replace_leaf,
    upload_env,
)
from test_large_upload_in_parts import _Session
from test_page_link import _page_send, _read, _token
from test_session_oauth import _proxy
from test_upload_sessions import _listening

from evermatter import (
    auth_sessions,
    cloud_cell,
    commands,
    held_uploads,
    memory_settings,
    private_state,
    server,
    upload_handoff,
    upload_sessions,
    write_intake_kept,
    write_intake_pins,
    write_intake_redeem,
)
from evermatter.cli_ops import OpError
from evermatter.governance import principal

_DATA = b"exact original\n"
_SCOPES = ("offline_access", "exomem:read", "exomem:write")
_NOT_FOUND = {"status": "", "state": "not_found"}


class _Login:
    """One client's sign-in: its current access token, and the refresh token that renews it."""

    def __init__(self, env, client_id="agent", user=42):
        self.vault, _, self.authority, *_ = env
        self.proxy = _proxy(authority=self.authority)
        self.client_id = client_id
        self.access, self.record, self.refresh = asyncio.run(self.authority.issue_offline(
            client_id=client_id, scopes=_SCOPES,
            identity=auth_sessions.SessionIdentity(github_user_id=user, github_login="example")))

    def renew(self, times=1):
        for _ in range(times):
            before = self.record
            self.access, self.record, self.refresh = asyncio.run(self.authority.rotate_refresh(
                self.refresh, client_id=self.client_id, scopes=_SCOPES))
            assert self.record.session_id != before.session_id and self.record.family_id == before.family_id

    @contextmanager
    def calling(self):
        """One live MCP request that presents the login's current access token."""
        token = asyncio.run(self.proxy.load_access_token(self.access))
        assert token is not None, "the access token no longer signs in"
        with pytest.MonkeyPatch.context() as request:
            request.setattr(dependencies, "get_access_token", lambda: token)
            who = principal.resolve_mcp_principal()
            with principal.request_scope(who):
                yield who

    def ticket(self, data=_DATA, **options):
        options = {"lane": "evidence", "expected_sha256": hashlib.sha256(data).hexdigest(), **options}
        with self.calling():
            return upload_handoff.prepare_upload(self.vault, **options)

    def status(self, name):
        with self.calling():
            return commands.op_transfer_artifact(self.vault, operation="status", status=name)

    def cancel(self, name):
        """The outcome of `cancel_uploads` for one upload, called over MCP as an app calls it."""
        async def call():
            async with Client(server.build_server(require_auth=False)) as client:
                return (await client.call_tool("cancel_uploads", {"uploads": [name]})).structured_content

        with self.calling():
            reply = asyncio.run(call())
        (outcome,) = reply.get("result", reply)["uploads"]
        return outcome

    def redeem(self, reference, lane="evidence"):
        """The bytes of the hold, which this redemption spends."""
        with self.calling():
            redeemed = held_uploads.redeem(self.vault, reference, lane=lane)
        try:
            return redeemed.path.read_bytes()
        finally:
            redeemed.path.unlink()

    def pending(self):
        with self.calling() as who:
            return held_uploads.pending_count(
                held_uploads._store(self.vault), held_uploads.caller_bindings(who))


@pytest.fixture
def clock(upload_env, monkeypatch):  # noqa: F811
    """The session authority's clock; a test moves it past an access token's end."""
    now = [time.time()]
    monkeypatch.setattr(upload_env[2], "clock", lambda: now[0])
    return now


@pytest.fixture
def login(upload_env, clock):  # noqa: F811
    return _Login(upload_env)


def _held(env, login, data=_DATA, **options):
    """Send `data` on a plain ticket of `login`, and return the held handle's reference."""
    sent = _post(env, login.ticket(data, **options), data, lane="evidence")
    assert sent.status_code == 201, sent.text
    return sent.json()["file"]["download_url"]


_DESTINATION = {"scope": "Case", "category": "Letters", "description": None}


def _held_at_destination(env, login, monkeypatch, *, kept=False):
    """Send a file that should be saved as it arrives while the store is busy; return its status name and its handle or kept row.

    `kept` says whether the busy store could still keep the refused save's input. When it cannot, the file stays held.
    """
    def busy(*args, **kwargs):
        raise OpError("MUTATION_BUSY", "busy")

    ticket = login.ticket(destination=_DESTINATION)
    with monkeypatch.context() as first:
        _replace_leaf(first, "preserve_artifacts", busy)
        if not kept:
            first.setattr(write_intake_kept, "keep_with_files",
                          lambda *args, **kwargs: write_intake_kept.Keeping(None, not_kept="unavailable"))
        sent = _post(env, ticket, lane="evidence")
    assert sent.status_code == 201, sent.text
    status = login.status(ticket["status"])
    assert status["state"] == ("kept" if kept else "held"), status
    return ticket["status"], status["kept_as"] if kept else status["file"]


def _strip_login(vault, *stores):
    """Take the login off every stored record, as an earlier version left it; return how many records had one."""
    stripped = 0
    for name in stores:
        for path in private_state.store(vault, name).glob("*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            stripped += record.pop(held_uploads.LOGIN_FIELD, None) is not None
            path.write_text(json.dumps(record), encoding="utf-8")
    return stripped


@pytest.mark.parametrize("renewals", [0, 1, 2])
def test_a_file_held_by_a_busy_save_is_saved_after_the_login_renewed(upload_env, login, monkeypatch, renewals):  # noqa: F811
    """Defect: the login's next access token could neither read the held file's status nor save it."""
    name, handle = _held_at_destination(upload_env, login, monkeypatch)
    login.renew(renewals)

    status = login.status(name)
    with login.calling():
        saved = commands.op_preserve_artifacts(login.vault, scope="Case", category="Letters", files=[handle])

    assert (status["state"], status["file"]) == ("held", handle), status
    assert saved["files"][0]["hash"] == hashlib.sha256(_DATA).hexdigest(), saved
    assert (login.vault / saved["files"][0]["stored_path"]).read_bytes() == _DATA
    assert login.status(name)["state"] == "saved"
    # The private ownership values never reach a reply.
    assert not {"binding", held_uploads.LOGIN_FIELD} & status.keys()


def test_a_file_kept_by_a_busy_save_is_saved_after_the_login_renewed(upload_env, login, monkeypatch):  # noqa: F811
    """The kept save took the file from its hold, and the status that names its redeem stays readable."""
    name, row = _held_at_destination(upload_env, login, monkeypatch, kept=True)
    login.renew()

    assert login.status(name)["kept_as"] == row
    with login.calling():
        write_intake_redeem.redeem(login.vault, row, None)

    status = login.status(name)
    assert (status["state"], status["receipt"]["hash"]) == ("saved", hashlib.sha256(_DATA).hexdigest()), status


def test_a_renewed_login_counts_and_cancels_its_waiting_file_once(upload_env, login):  # noqa: F811
    reference = _held(upload_env, login)
    assert login.pending() == (1, len(_DATA))
    login.renew(2)
    assert login.pending() == (1, len(_DATA))
    with login.calling():
        sentences, *_ = memory_settings._state(login.vault, None)
        assert any("uploaded file is waiting" in sentence for sentence in sentences), sentences
        assert held_uploads.live(login.vault, reference) is not None
        assert held_uploads.pin_source(login.vault, reference) is not None
        assert held_uploads._cancel(login.vault, reference) == len(_DATA)
    assert login.pending() == (0, 0)


@pytest.mark.parametrize("renewed", [False, True], ids=["first-token", "renewed-token"])
@pytest.mark.parametrize("stranger", [
    {"client_id": "other"}, {}, {"user": 7}], ids=["another-client", "another-login", "another-person"])
def test_no_other_login_reaches_a_held_file(upload_env, login, monkeypatch, stranger, renewed):  # noqa: F811
    """The family of a login is the only thing that renewal shares: everyone else hears the one unavailable answer."""
    name, handle = _held_at_destination(upload_env, login, monkeypatch)
    other = _Login(upload_env, **stranger)
    if renewed:
        login.renew()
        other.renew()

    with pytest.raises(held_uploads.HeldUploadError) as refused:
        other.redeem(handle["download_url"])
    assert (refused.value.code, refused.value.reason) == (
        "HELD_UPLOAD_UNAVAILABLE", held_uploads.UNAVAILABLE_REASON)
    with other.calling():
        assert upload_handoff._status_record(other.vault, name) == _NOT_FOUND
        assert held_uploads.live(other.vault, handle["download_url"]) is None
        assert held_uploads.pin_source(other.vault, handle["download_url"]) is None
        with pytest.raises(held_uploads.HeldUploadError, match=held_uploads.UNAVAILABLE_REASON):
            held_uploads._cancel(other.vault, handle["download_url"])
    assert other.pending() == (0, 0)
    assert login.redeem(handle["download_url"]) == _DATA


def test_a_closed_login_leaves_its_file_to_nobody(upload_env, login, monkeypatch):  # noqa: F811
    name, handle = _held_at_destination(upload_env, login, monkeypatch)
    login.renew()
    with login.calling() as caller:
        pass
    asyncio.run(login.authority.revoke_bearer(login.access, reason="closed"))

    assert asyncio.run(login.proxy.load_access_token(login.access)) is None
    # The closed login's own principal, rebuilt without a request that proves it, holds no login value.
    assert held_uploads.login_binding(caller) is None
    with principal.request_scope(caller), pytest.raises(
            held_uploads.HeldUploadError, match=held_uploads.UNAVAILABLE_REASON):
        held_uploads.redeem(login.vault, handle["download_url"], lane="evidence")
    again = _Login(upload_env)
    with again.calling():
        assert upload_handoff._status_record(again.vault, name) == _NOT_FOUND


def test_a_record_of_an_earlier_version_keeps_its_rule(upload_env, login, monkeypatch):  # noqa: F811
    """A record without the login answers the access token that made it, and no later one."""
    name, handle = _held_at_destination(upload_env, login, monkeypatch)
    # The hold, the upload's status and the record of its link.
    assert _strip_login(login.vault, held_uploads.STORE_DIRNAME, upload_handoff.STATUS_STORE_DIRNAME) == 3
    assert login.status(name)["state"] == "held"
    with login.calling():
        assert held_uploads.live(login.vault, handle["download_url"]) is not None
    login.renew()
    with login.calling():
        assert upload_handoff._status_record(login.vault, name) == _NOT_FOUND
    with pytest.raises(held_uploads.HeldUploadError, match=held_uploads.UNAVAILABLE_REASON):
        login.redeem(handle["download_url"])


_EARLIER = pytest.mark.parametrize("earlier", [False, True], ids=["this-version", "earlier-version"])


def _strip_link(vault):
    """Take the login off a link's ticket, its upload's status and its own record."""
    assert _strip_login(vault, upload_handoff.STORE_DIRNAME, upload_handoff.STATUS_STORE_DIRNAME) == 3


@_EARLIER
def test_a_link_is_ended_by_the_login_that_opened_it(upload_env, login, earlier):  # noqa: F811
    """The three records of a link follow one rule: a later token of the login ends it, and another login cannot."""
    ticket = login.ticket(destination=_DESTINATION)
    link, name = _token(ticket), ticket["status"]
    if earlier:
        _strip_link(login.vault)
    other = _Login(upload_env)
    login.renew()

    def ended_by(caller):
        with caller.calling():
            return commands.op_transfer_artifact(caller.vault, operation="cancel", uploads=[name])["cancelled"]

    assert ended_by(other) == 0
    assert _read(upload_env, link)[1]["state"] == "ready"
    assert ended_by(login) == (0 if earlier else 1)
    assert _read(upload_env, link)[1]["state"] == ("ready" if earlier else "ended")


@_EARLIER
def test_a_link_outlives_the_access_token_only_when_it_names_the_login(upload_env, login, clock, earlier):  # noqa: F811
    link = _token(login.ticket(destination=_DESTINATION))
    if earlier:
        _strip_link(login.vault)
    clock[0] = login.record.expires_at + 1

    assert _read(upload_env, link)[1]["state"] == ("ended" if earlier else "ready")
    assert _page_send(upload_env, link, _DATA, name="original.txt")[1]["state"] == ("ended" if earlier else "saved")


@_EARLIER
def test_a_file_that_arrives_after_a_renewal_belongs_to_its_ticket_s_owner(upload_env, login, earlier):  # noqa: F811
    """The send has no live token, so the hold takes its owner from the ticket and never from the request."""
    ticket, first = login.ticket(), login.access
    if earlier:
        assert _strip_login(login.vault, upload_handoff.STORE_DIRNAME) == 1
    login.renew()
    sent = _post(upload_env, ticket, lane="evidence")
    assert sent.status_code == 201, sent.text
    reference = sent.json()["file"]["download_url"]
    if earlier:
        with pytest.raises(held_uploads.HeldUploadError, match=held_uploads.UNAVAILABLE_REASON):
            login.redeem(reference)
        login.access = first  # the access token that asked for the ticket, which has not ended yet
    assert login.redeem(reference) == _DATA


@_EARLIER
def test_another_login_s_token_on_the_request_does_not_take_the_file(upload_env, login, earlier):  # noqa: F811
    """The ticket says who owns the file, whatever live access token travels with it."""
    other, ticket = _Login(upload_env, client_id="other"), login.ticket()
    if earlier:
        assert _strip_login(login.vault, upload_handoff.STORE_DIRNAME) == 1

    with other.calling():
        sent = _post(upload_env, ticket, lane="evidence")

    assert sent.status_code == 201, sent.text
    reference = sent.json()["file"]["download_url"]
    assert other.pending() == (0, 0)
    with pytest.raises(held_uploads.HeldUploadError):
        other.redeem(reference)
    assert login.redeem(reference) == _DATA


def test_a_job_s_file_is_not_its_caller_s(upload_env, login):  # noqa: F811
    """A service job that runs inside a login's call keeps its own holds: the login neither counts nor reaches them."""
    job = "link-acquire:one"
    with login.calling(), held_uploads.job_binding(job):
        reference = held_uploads.hold(
            login.vault, io.BytesIO(_DATA), lane="evidence", filename="original.txt", content_type=None,
            max_bytes=1024)["file"]["download_url"]

    (record,) = [json.loads(path.read_text(encoding="utf-8"))
                 for path in held_uploads._store(login.vault).glob("*.json")]
    assert record["binding"] == job and held_uploads.LOGIN_FIELD not in record
    assert login.pending() == (0, 0)
    with pytest.raises(held_uploads.HeldUploadError):
        login.redeem(reference)
    with held_uploads.job_binding(job):
        held_uploads.redeem(login.vault, reference, lane="evidence").path.unlink()


@pytest.fixture
def small_requests(monkeypatch):
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "64")
    monkeypatch.setattr(upload_sessions, "PART_BYTES", 48)


@pytest.mark.parametrize("destination", [None, _DESTINATION], ids=["held", "saved-on-arrival"])
def test_an_upload_in_parts_stays_with_its_login_across_renewals(upload_env, login, small_requests, destination):  # noqa: F811
    data = bytes(range(150))
    ticket = login.ticket(data, size_bytes=len(data), filename="recording.bin", destination=destination)
    with _listening(upload_env[-1]) as listener:
        session = _Session(listener, ticket)
        assert session.open().status_code == 201
        login.renew()
        session.send(data)
        answer = session.until("committed")
        login.renew()
        if destination is None:
            reference = answer["receipt"]["file"]["download_url"]
            assert login.pending() == (1, len(data))
            assert login.redeem(reference) == data
        else:
            status = login.status(ticket["status"])
            assert (status["state"], status["receipt"]["hash"]) == ("saved", hashlib.sha256(data).hexdigest())


def test_a_waiting_save_is_read_and_cancelled_by_the_renewed_login(upload_env, login, monkeypatch):  # noqa: F811
    """The parts session that waits for a busy store carries the login from its ticket."""
    def busy(*args, **kwargs):
        raise OpError("COLLECTION_STORE_BUSY", "busy after staging", details={"committed": False})

    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
    with login.calling():
        issued = commands.op_preserve_artifacts(
            login.vault, scope="Case", category="Letters", upload={"path": "/data/original.txt"})
    name = issued["diagnostics"]["status"]
    with monkeypatch.context() as first:
        _replace_leaf(first, "preserve_artifacts", busy)
        sent = _post(upload_env, {"token": issued["send"]["ticket"]}, lane="evidence")
    assert sent.status_code == 202, sent.text
    for pending in upload_sessions.startup_sweep(login.vault):
        upload_sessions._forget(pending.id)
    other = _Login(upload_env)
    login.renew()

    with other.calling():
        assert upload_handoff._status_record(other.vault, name) == _NOT_FOUND
        with pytest.raises(held_uploads.HeldUploadError, match=held_uploads.UNAVAILABLE_REASON):
            held_uploads.cancel(other.vault, name)
    assert login.status(name)["state"] == "waiting"
    with login.calling():
        assert held_uploads.cancel(login.vault, name) == len(_DATA)
    assert login.status(name)["state"] == "failed"


def test_a_renewal_gives_a_login_no_second_hold_quota(upload_env, login, monkeypatch):  # noqa: F811
    monkeypatch.setattr(held_uploads, "HOLD_MAX_COUNT", 2)

    def sized(data):  # the quota is checked at issue only for a file whose size is known
        return login.ticket(data, size_bytes=len(data), filename="a.txt")

    first = _held(upload_env, login, b"one")
    _held(upload_env, login, b"two")
    login.renew()
    with pytest.raises(ValueError, match="HELD_UPLOAD_QUOTA"):
        sized(b"three")
    # Each hold is charged once, so the room that a redemption frees takes exactly one more file.
    assert login.redeem(first) == b"one"
    _held(upload_env, login, b"three")
    with pytest.raises(ValueError, match="HELD_UPLOAD_QUOTA"):
        sized(b"four")
    # Another login of the same person has its own room.
    _held(upload_env, _Login(upload_env), b"elsewhere")


def test_a_renewal_gives_a_login_no_second_ticket_or_session_quota(
        upload_env, login, small_requests, monkeypatch):  # noqa: F811
    monkeypatch.setattr(upload_sessions, "MAX_LIVE_PER_BINDING", 1)

    def in_parts(data):
        return login.ticket(data, size_bytes=len(data), filename="recording.bin")

    with _listening(upload_env[-1]) as listener:
        assert _Session(listener, in_parts(b"a" * 100)).open().status_code == 201
        login.renew()
        refused = _Session(listener, in_parts(b"b" * 100)).open()
    assert (refused.status_code, refused.json()["code"]) == (429, "UPLOAD_SESSION_QUOTA"), refused.text

    monkeypatch.setattr(held_uploads, "HOLD_MAX_COUNT", 2)
    login.ticket(b"one")
    login.renew()
    login.ticket(b"two")
    login.renew()
    with pytest.raises(ValueError, match="UPLOAD_HANDOFF_QUOTA"):
        login.ticket(b"three")
    _Login(upload_env).ticket(b"three")


def test_a_login_s_new_upload_replaces_its_abandoned_one_of_the_same_file(
        upload_env, login, small_requests, monkeypatch):  # noqa: F811
    """Defect: uploads in parts that were given up kept every slot of the login for a day, whatever token it used."""
    monkeypatch.setattr(upload_sessions, "MAX_LIVE_PER_BINDING", 1)
    data, other = bytes(range(150)), _Login(upload_env)

    def upload(caller, filename="recording.bin"):
        ticket = caller.ticket(data, size_bytes=len(data), filename=filename, destination=_DESTINATION)
        return ticket, _Session(listener, ticket, filename)

    with _listening(upload_env[-1]) as listener:
        given_up, abandoned = upload(login)
        assert abandoned.open().status_code == 201
        login.renew()
        # Another name is another upload, and another login's upload of the same file ends nothing.
        refused = upload(login, "other.bin")[1].open()
        assert (refused.status_code, refused.json()["code"]) == (429, "UPLOAD_SESSION_QUOTA"), refused.text
        assert upload(other)[1].open().status_code == 201
        assert abandoned.read()["state"] == "receiving"

        again, retried = upload(login)
        assert retried.open().status_code == 201
        status = login.status(given_up["status"])
        assert (status["state"], status["code"]) == ("failed", "UPLOAD_SESSION_SUPERSEDED"), status
        retried.send(data)
        retried.until("committed")
    status = login.status(again["status"])
    assert (status["state"], status["receipt"]["hash"]) == ("saved", hashlib.sha256(data).hexdigest()), status


def test_an_earlier_version_s_ticket_in_parts_asks_only_for_an_open_login(  # noqa: F811
        upload_env, login, clock, small_requests):  # noqa: F811
    data = bytes(range(150))
    ticket = login.ticket(data, size_bytes=len(data), filename="recording.bin", destination=_DESTINATION)
    assert _strip_login(login.vault, upload_handoff._SOURCE_TICKET_STORE) == 1
    clock[0] = login.record.expires_at + 1

    with _listening(upload_env[-1]) as listener:
        session = _Session(listener, ticket)
        assert session.open().status_code == 201
        session.send(data)
        session.until("committed")


@pytest.fixture
def parts(upload_env, login, small_requests, monkeypatch):  # noqa: F811
    """An open upload in parts of `login`, with its data and its status name."""
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    data = bytes(range(150))
    ticket = login.ticket(data, size_bytes=len(data), filename="recording.bin", destination=_DESTINATION)
    with _listening(upload_env[-1]) as listener:
        session = _Session(listener, ticket)
        assert session.open().status_code == 201
        yield session, data, ticket["status"]


def test_the_login_ends_its_abandoned_upload_in_parts(upload_env, login, parts, monkeypatch):  # noqa: F811
    """Defect: the answer was "busy, check shortly" until 24 hours after the last part, and the slot stayed taken."""
    monkeypatch.setattr(upload_sessions, "MAX_LIVE_PER_BINDING", 1)
    session, data, name = parts
    session.send(data[:48])
    other = _Login(upload_env)
    login.renew()

    assert other.cancel(name) == other.cancel("upload-" + "0" * 16)
    assert session.read()["state"] == "receiving"
    assert login.cancel(name) == {"index": 0, "state": "cancelled", "released_bytes": 48, "received": False}

    status = login.status(name)
    assert (status["state"], status["code"]) == ("failed", "UPLOAD_CANCELLED"), status
    assert session.read()["code"] == "UPLOAD_SESSION_NOT_FOUND"
    assert login.cancel(name)["state"] == "unavailable"
    # Its slot is free for another file.
    following = login.ticket(data[::-1], size_bytes=len(data), filename="other.bin", destination=_DESTINATION)
    address = session.client.base_url
    assert _Session((address.host, address.port), following, "other.bin").open().status_code == 201


def test_a_part_that_is_being_written_ends_no_upload(login, parts):
    session, data, name = parts
    session.send(data[:48])
    part = upload_sessions.Patch(upload_sessions.open_session(
        login.vault, session.location.rsplit("/", 1)[1], session.secret[upload_sessions.SECRET_HEADER]), 48, None)
    try:
        busy = login.cancel(name)
        part.write(data[48:])
    finally:
        part.close()

    assert (busy["state"], busy["error"]["code"]) == ("failed", "HELD_UPLOAD_BUSY"), busy
    # Every byte has come now, so the upload is being saved and no cancel takes it back.
    assert login.cancel(name)["error"]["code"] == "HELD_UPLOAD_BUSY"


def test_an_upload_whose_bytes_all_came_is_saved_and_not_ended(login, parts, monkeypatch):
    session, data, name = parts
    hold, saving, go_on = held_uploads.hold_verified_file, threading.Event(), threading.Event()

    def slow(*args, **kwargs):
        saving.set()
        assert go_on.wait(60)
        return hold(*args, **kwargs)

    monkeypatch.setattr(held_uploads, "hold_verified_file", slow)
    session.send(data)
    try:
        assert saving.wait(60)
        busy = login.cancel(name)
    finally:
        go_on.set()
    session.until("committed")

    assert (busy["state"], busy["error"]["code"]) == ("failed", "HELD_UPLOAD_BUSY"), busy
    assert login.status(name)["state"] == "saved"


def test_the_save_that_keeps_an_expired_hold_is_named_to_the_renewed_login(upload_env, login, monkeypatch):  # noqa: F811
    reference = _held(upload_env, login)
    with login.calling():
        held = held_uploads.pin_source(login.vault, reference)
    held_uploads.note_kept(
        login.vault, reference, owner=held_uploads.owner_fields(held.record), pin="pin", ref="queued-write:one")
    monkeypatch.setattr(write_intake_pins, "keeps", lambda *_: True)
    later = time.time() + held_uploads.HOLD_TTL_SECONDS + 1
    monkeypatch.setattr(held_uploads, "_now", lambda: later)
    other = _Login(upload_env)
    login.renew()

    with pytest.raises(held_uploads.HeldUploadError) as kept:
        login.redeem(reference)
    with pytest.raises(held_uploads.HeldUploadError) as refused:
        other.redeem(reference)
    assert kept.value.code == "HELD_UPLOAD_KEPT" and "queued-write:one" in kept.value.reason
    assert refused.value.code == "HELD_UPLOAD_UNAVAILABLE"


def test_a_cloud_login_is_bound_as_before(upload_env):  # noqa: F811
    """The gateway's origin already names the grant and its family, so a cell's records take no second value."""
    who = principal.RequestPrincipal(
        audience_id=principal.OWNER_AUDIENCE, surface="mcp", issuer_family=cloud_cell.issuer_family("cell"),
        client_binding=principal.ClientBinding("https://gateway.example", "agent"),
        origin_session=principal.OriginSessionBinding("grant", "family", "https://gateway.example/mcp"))
    with principal.request_scope(who):
        assert held_uploads.login_binding(who) is None
        assert held_uploads._bindings() == (held_uploads.principal_binding(who),)
        held_uploads.hold(upload_env[0], io.BytesIO(_DATA), lane="evidence", filename="a.txt",
                          content_type=None, max_bytes=1024)
    (record,) = held_uploads._store(upload_env[0]).glob("*.json")
    assert held_uploads.LOGIN_FIELD not in json.loads(record.read_text(encoding="utf-8"))


# --- A ticket whose access token ends before its file arrives ---------------------------


def _bound_ticket(login):
    with login.calling():
        reply = commands.op_preserve_artifacts(
            login.vault, scope="Case", category="Letters", upload={"path": "/data/original.txt"})
    return {"token": reply["send"]["ticket"], "status": reply["diagnostics"]["status"]}


_TICKETS = {
    "held": lambda login: login.ticket(),
    "saved-on-arrival": lambda login: login.ticket(destination=_DESTINATION),
    "bound-to-a-save": _bound_ticket,
}


@pytest.mark.parametrize("kind", _TICKETS)
def test_a_file_sent_after_the_access_token_ended_is_kept(upload_env, login, clock, kind):  # noqa: F811
    """Defect: a ticket issued late in an access token's life was refused although its login was still open."""
    clock[0] = login.record.expires_at - 1
    ticket = _TICKETS[kind](login)
    clock[0] += 2
    assert asyncio.run(login.proxy.load_access_token(login.access)) is None

    sent = _post(upload_env, ticket, lane="evidence")

    assert sent.status_code == 201, sent.text
    login.renew()
    if kind == "held":
        assert login.redeem(sent.json()["file"]["download_url"]) == _DATA
    else:
        status = login.status(ticket["status"])
        assert (status["state"], status["receipt"]["hash"]) == ("saved", hashlib.sha256(_DATA).hexdigest()), status
        assert _DATA in [path.read_bytes() for path in login.vault.rglob("*original*") if path.is_file()]


@pytest.mark.parametrize("kind", _TICKETS)
def test_a_ticket_that_names_no_login_ends_with_its_access_token(upload_env, login, clock, kind):  # noqa: F811
    """Defect: a ticket of an earlier version took a file after its access token ended, and nobody could reach the file."""
    clock[0] = login.record.expires_at - 1
    ticket = _TICKETS[kind](login)
    assert _strip_login(login.vault, upload_handoff.STORE_DIRNAME) == 1
    clock[0] += 2

    refused = _post(upload_env, ticket, lane="evidence")

    assert (refused.status_code, refused.json()["code"]) == (401, "UPLOAD_HANDOFF_UNAVAILABLE"), refused.text
    assert not list(held_uploads._store(login.vault).glob("*.json"))
    assert not list(login.vault.rglob("original*"))


def _post_around(env, ticket, meanwhile):
    """Send `_DATA` in two pieces, with `meanwhile` between them: the ticket is claimed, and the body still arrives."""
    boundary = "PIECES"
    head = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n'
                   for field, value in (("lane", "evidence"), ("hold", "1")))
    head += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="original.txt"\r\n'
             "Content-Type: text/plain\r\n\r\n")

    async def body():
        yield head.encode() + _DATA[:3]
        assert not list(private_state.store(env[0], upload_handoff.STORE_DIRNAME).glob("*.json"))
        await meanwhile()
        yield _DATA[3:] + f"\r\n--{boundary}--\r\n".encode()

    async def send():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=env[-1]), base_url="https://capture.example") as client:
            return await client.post("/upload", content=body(), headers={
                "Authorization": "Bearer " + ticket["token"],
                "Content-Type": f"multipart/form-data; boundary={boundary}"})
    return asyncio.run(send())


@_EARLIER
def test_a_login_that_ends_while_the_file_arrives_keeps_nothing(upload_env, login, clock, earlier):  # noqa: F811
    """The claim passed. The second check, after the last byte, asks the same question of the same record."""
    ticket = login.ticket()
    if earlier:
        assert _strip_login(login.vault, upload_handoff.STORE_DIRNAME) == 1

    async def end():
        if earlier:
            clock[0] = login.record.expires_at + 1
        else:
            await login.authority.revoke_bearer(login.refresh, reason="closed")

    refused = _post_around(upload_env, ticket, end)

    assert (refused.status_code, refused.json()["code"]) == (401, "UPLOAD_HANDOFF_UNAVAILABLE"), refused.text
    assert not list(held_uploads._store(login.vault).glob("*.json"))


@pytest.mark.parametrize("failing", [1, 2], ids=["before-the-body", "after-the-body"])
@pytest.mark.parametrize("kind", _TICKETS)
def test_a_session_store_that_fails_once_costs_a_ticket_nothing(
        upload_env, login, monkeypatch, kind, failing):  # noqa: F811
    """Defect: one failed read of the session store ended the ticket, and the answer called it used."""
    ticket = _TICKETS[kind](login)
    recheck, calls = login.authority.revalidate_login, []

    async def unreliable(**binding):
        calls.append(binding)
        if len(calls) == failing:
            raise auth_sessions.SessionStoreUnavailable("temporary read failure")
        return await recheck(**binding)

    monkeypatch.setattr(login.authority, "revalidate_login", unreliable)
    busy = _post(upload_env, ticket, lane="evidence")
    assert (busy.status_code, busy.json()["code"]) == (503, "UPLOAD_BUSY"), busy.text
    assert "still works" in busy.json()["reason"] and "try again" in busy.json()["outcome"], busy.text
    assert "used" not in busy.text
    assert not list(held_uploads._store(login.vault).glob("*.json"))

    sent = _post(upload_env, ticket, lane="evidence")
    assert sent.status_code == 201, sent.text


def _reuse(login, spent):
    """Present a spent refresh token after its retry grace, as somebody who copied it would."""
    parsed = login.authority.refresh_codec.parse(spent)
    asyncio.run(login.authority._storage.delete(
        f"{parsed.family_id}.{parsed.sequence}", collection=login.authority.refresh_grace_collection))
    with pytest.raises(auth_sessions.InvalidRefreshToken):
        asyncio.run(login.authority.rotate_refresh(spent, client_id=login.client_id, scopes=_SCOPES))


@pytest.mark.parametrize("ended", [
    "login-closed", "signed-out-everywhere", "session-ended", "refresh-token-reused", "owner-changed"])
def test_a_ticket_of_an_ended_login_takes_no_file(upload_env, login, clock, monkeypatch, ended):  # noqa: F811
    clock[0] = login.record.expires_at - 1
    with login.calling() as caller:
        pass
    ticket = login.ticket()
    if ended == "login-closed":
        asyncio.run(login.authority.revoke_bearer(login.refresh, reason="closed"))
    elif ended == "signed-out-everywhere":
        async def another():
            return "another-generation"

        monkeypatch.setattr(login.authority, "current_generation", another)
    elif ended == "refresh-token-reused":
        spent = login.refresh
        login.renew()
        _reuse(login, spent)
    elif ended == "owner-changed":
        monkeypatch.setattr(login.authority, "allowed_github_user_id", 7)
    else:
        asyncio.run(login.authority._write_tombstone(login.record, reason="ended"))
    clock[0] += 2

    refused = _post(upload_env, ticket, lane="evidence")

    assert (refused.status_code, refused.json()["code"]) == (401, "UPLOAD_HANDOFF_UNAVAILABLE"), refused.text
    assert not list(held_uploads._store(login.vault).glob("*.json"))
    assert asyncio.run(auth_sessions.origin_session_active(caller)) is False


def test_a_short_task_s_ticket_ends_with_its_session(upload_env, login, clock):  # noqa: F811
    """A session issued for one short task has a login of the same length, so nothing outlives it."""
    login.access, login.record = asyncio.run(login.authority.issue_expiring(
        client_id=login.client_id, scopes=_SCOPES, ttl_seconds=60,
        identity=auth_sessions.SessionIdentity(github_user_id=42, github_login="example")))
    ticket = login.ticket()
    clock[0] += 61

    refused = _post(upload_env, ticket, lane="evidence")

    assert (refused.status_code, refused.json()["code"]) == (401, "UPLOAD_HANDOFF_UNAVAILABLE"), refused.text


def test_an_ended_access_token_still_ends_every_other_delegation(upload_env, login, clock):  # noqa: F811
    """Only an upload rests on the login: a download link keeps the access token's own end."""
    with login.calling() as caller:
        pass
    assert asyncio.run(auth_sessions.origin_session_active(caller)) is True
    clock[0] = login.record.expires_at + 1
    assert asyncio.run(auth_sessions.origin_session_active(caller)) is False
    assert asyncio.run(auth_sessions.origin_login_state(caller)) is auth_sessions.OriginLogin.VALID
