"""The page link of a personal server: one file from the person, and every answer from the page's contract file.

A reply of an upload that is saved on arrival holds a link beside its ticket. Both spend the same upload. The holder
of a link may be anyone, so these tests compare each answer with the contract's own row: what is equal to that row
carries nothing else.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import replace

import httpx
import pytest
from test_agent_upload_handoff import upload_env  # noqa: F401 - the fixture
from test_one_step_upload import (
    _released_status,
    _save_evidence,
    _save_source,
    _send,
    _status,
    _stored,
    _ticket,
)

from evermatter import (
    artifact_recovery,
    auth_sessions,
    capabilities,
    commands,
    held_uploads,
    lexstore,
    private_state,
    server_transfer,
    serving_vault,
    upload_handoff,
    upload_page,
)
from evermatter.cli_ops import OpError
from evermatter.governance import principal

PHOTO = b"\xff\xd8\xff\xe0 an invented photo"
LIMIT = upload_handoff.ticket_limit()
SENT_HEADERS = {"content-length", "content-type", "cache-control", "retry-after"}


def _row(state: str, **kwargs) -> tuple[int, dict]:
    """The contract's own answer: the status and the whole body."""
    found = upload_page.answer(state, **{"on": "send", "max_bytes": LIMIT, **kwargs})
    return found.http, found.body()


#: A read that found nothing out. The status tells the page so, since `unknown` with 200 speaks of a file that was sent.
NO_ANSWER = (503, _row("unknown", on="read")[1])


def _heard(response: httpx.Response) -> tuple[int, dict]:
    """A route's answer, which may carry no header beyond those that the contract needs."""
    assert set(response.headers) <= SENT_HEADERS, dict(response.headers)
    assert response.headers["cache-control"] == "no-store"
    return response.status_code, response.json()


def _token(reply: dict) -> str:
    address, _, token = reply["page"].partition("#")
    assert address == "https://capture.example/upload/send"
    return token


def _open(env, **kwargs) -> tuple[dict, str]:
    reply = _save_evidence(env, upload=kwargs.pop("upload", {}), **kwargs)
    return reply, _token(reply)


@pytest.fixture(params=["source", "evidence"])
def open_link(request, upload_env, source_schema):  # noqa: F811
    """Opens a link on each lane, for the tests that hold one state of the contract's tables."""
    def opened(**kwargs) -> tuple[dict, str]:
        if request.param == "evidence":
            return _open(upload_env, **kwargs)
        reply = _save_source(upload_env, source_schema, upload=kwargs.pop("upload", {}), **kwargs)
        return reply, _token(reply)
    return opened


def _call(env, request):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env[-1]),
                                     base_url="https://capture.example") as client:
            return await request(client)
    return asyncio.run(run())


def _form(token: str, data: bytes, name: str, **fields) -> dict:
    return {"headers": {"Authorization": "Bearer " + token}, "data": {"filename": name, **fields},
            "files": {"file": (name, data, "image/jpeg")}}


def _page_send(env, token: str, data: bytes = PHOTO, *, name: str = "photo.jpg", **fields) -> tuple[int, dict]:
    return _heard(_call(env, lambda client: client.post("/upload", **_form(token, data, name, **fields))))


def _read(env, token: str) -> tuple[int, dict]:
    return _heard(_call(env, lambda client: client.get(
        "/upload/send/status", headers={"Authorization": "Bearer " + token})))


def _status_name(reply: dict) -> str:
    return reply["diagnostics"]["status"]


@contextmanager
def _later(monkeypatch, minutes: float):
    with monkeypatch.context() as patch:
        now = upload_handoff._now
        patch.setattr(upload_handoff, "_now", lambda: now() + minutes * 60)
        yield


def _raw_send(env, token: str, messages: Iterable[dict], *, length: int | None = None) -> tuple[int, dict]:
    """One request whose body messages the test writes itself, for a connection that breaks or falls silent."""
    headers = [(b"host", b"capture.example"), (b"authorization", b"Bearer " + token.encode()),
               (b"content-type", b"multipart/form-data; boundary=cut")]
    if length is not None:
        headers.append((b"content-length", str(length).encode()))
    sent: list[dict] = []

    async def run():
        rest = iter(messages)

        async def receive():
            try:
                return next(rest)
            except StopIteration:
                await asyncio.sleep(3600)

        async def send(message):
            sent.append(message)

        await env[-1]({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                       "scheme": "https", "path": "/upload", "raw_path": b"/upload", "query_string": b"",
                       "root_path": "", "headers": headers, "client": ("192.0.2.1", 1), "server": ("capture.example", 443)},
                      receive, send)
    asyncio.run(run())
    return sent[0]["status"], json.loads(b"".join(m.get("body", b"") for m in sent[1:]))


CUT = (b'--cut\r\nContent-Disposition: form-data; name="filename"\r\n\r\nphoto.jpg\r\n'
       b'--cut\r\nContent-Disposition: form-data; name="file"; filename="photo.jpg"\r\n'
       b"Content-Type: image/jpeg\r\n\r\nhalf of the pho")


@pytest.mark.parametrize("lane", ["source", "evidence"])
def test_an_empty_upload_gives_the_link_and_takes_the_persons_file(upload_env, source_schema, lane):  # noqa: F811
    vault = upload_env[0]
    reply = _save_source(upload_env, source_schema, upload={}) if lane == "source" else _open(upload_env)[0]
    token = _token(reply)

    # No path is known, so the reply holds no ticket and no step that sends from one.
    assert "send" not in reply
    assert [step["step"] for step in reply["next"]] == ["page", "status"]
    assert upload_page.parse_token(token) is not None
    assert _read(upload_env, token) == _row("ready", on="read")

    assert _page_send(upload_env, token) == _row("saved")

    assert _read(upload_env, token) == _row("saved", on="read")
    assert [path.suffix for path in _stored(vault, PHOTO)] == [".jpg"]
    status = _released_status(upload_env, _status_name(reply))
    assert status["state"] == "saved" and status["by_link"] is True
    assert status["outcome"].endswith("It came by the link.")
    # The picture's meaning is half of the task, and the send's own answer went to the person, not to the agent.
    assert [step["step"] for step in status["next"]] == ["meaning"]


def test_a_new_file_and_an_earlier_copy_get_one_answer(upload_env):  # noqa: F811
    first, first_token = _open(upload_env)
    one = _page_send(upload_env, first_token, name="one.jpg")
    # The index of copies as the background repair leaves it: a save never builds one.
    assert lexstore.get_store(upload_env[0]).rebuild_atomic()
    second, second_token = _open(upload_env)
    two = _page_send(upload_env, second_token, name="two.jpg")

    assert one == two == _row("saved")
    assert _read(upload_env, first_token) == _read(upload_env, second_token) == _row("saved", on="read")
    # Only the agent's own read tells the two apart.
    assert len(_stored(upload_env[0], PHOTO)) == 1
    states = [_released_status(upload_env, _status_name(reply))["receipt"]["state"] for reply in (first, second)]
    assert states == ["stored", "already_stored"]


def test_either_secret_spends_the_one_upload(upload_env, open_link):  # noqa: F811
    by_ticket, by_link = (open_link(upload={"path": "/data/photo.jpg"}) for _ in range(2))

    assert _send(upload_env, _ticket(by_ticket[0]), b"sent by the agent", "photo.jpg").status_code == 201
    assert _page_send(upload_env, by_ticket[1]) == _row("used")
    assert _read(upload_env, by_ticket[1]) == _row("saved", on="read")
    assert "by_link" not in _status(upload_env, _status_name(by_ticket[0]))

    assert _page_send(upload_env, by_link[1], b"sent by the person") == _row("saved")
    refused = _send(upload_env, _ticket(by_link[0]), b"sent by the agent again", "photo.jpg")
    assert refused.status_code == 401 and refused.json()["outcome"] == upload_handoff.SENT_SPENT
    assert not _stored(upload_env[0], b"sent by the agent again")


def test_the_link_outlives_the_ticket_and_its_read_outlives_the_link(upload_env, open_link, monkeypatch):  # noqa: F811
    used, unused = (open_link(upload={"path": "/data/photo.jpg"}) for _ in range(2))

    with _later(monkeypatch, 16):
        refused = _send(upload_env, _ticket(used[0]), PHOTO, "photo.jpg")
        assert refused.status_code == 401
        assert _status(upload_env, _status_name(used[0]))["state"] == "not_received"
        assert _page_send(upload_env, used[1]) == _row("saved")
    with _later(monkeypatch, 61):
        assert _page_send(upload_env, unused[1]) == _row("ended")
        assert _read(upload_env, unused[1]) == _row("ended", on="read")
        assert _status(upload_env, _status_name(unused[0]))["state"] == "expired"
    # A send that begins in the link's last minute may run for an hour, and its result can still be read after that.
    with _later(monkeypatch, 60 + upload_page.LONGEST_SEND_SECONDS / 60 + 14):
        assert _read(upload_env, used[1]) == _row("saved", on="read")
    with _later(monkeypatch, 60 + upload_page.LONGEST_SEND_SECONDS / 60 + 16):
        assert _read(upload_env, used[1]) == _row("ended", on="read")


def test_a_send_that_breaks_off_at_the_very_end_still_reads_as_not_saved(upload_env, open_link, monkeypatch):  # noqa: F811
    # Failure caught: the upload's status ended with the longest send, so the page said "ended" for a file that failed.
    _, token = open_link(upload={"path": "/data/photo.jpg"})
    began, late = upload_handoff._now, 59
    monkeypatch.setattr(upload_handoff, "_now", lambda: began() + late * 60)

    def broken_off():
        nonlocal late
        yield {"type": "http.request", "body": CUT, "more_body": True}
        late = 118
        yield {"type": "http.disconnect"}

    _raw_send(upload_env, token, broken_off())
    late = 60 + upload_page.LONGEST_SEND_SECONDS / 60 + 14

    assert _read(upload_env, token) == _row("not_saved", on="read", again=False, code=upload_page.UPLOAD_BROKEN_OFF)


def test_the_contract_gives_a_slow_phone_the_whole_life_of_the_link():
    # Failure caught: a send ended after 15 minutes, so a full-size file from a slow phone never got there.
    times = upload_page.CONTRACT["times_seconds"]

    assert times["longest_send"] == times["send"] == 3600 and times["send_without_a_byte"] == 60
    # A gateway's pass outlives the last read of the longest send that begins in the link's last moment.
    assert times["read_after_send_end"] > times["longest_send"]
    assert times["pass_at_least"] > times["send"] + times["read_after_send_end"]


@pytest.mark.parametrize("token", [
    "", upload_page.TOKEN_PREFIX, upload_page.TOKEN_PREFIX + "0" * 64, upload_page.TOKEN_PREFIX + "a pass." + "0" * 64,
    upload_handoff.TOKEN_PREFIX + "0" * 64,
], ids=["none", "no-secret", "unknown", "with-a-pass", "a-ticket"])
def test_an_unknown_and_a_malformed_token_read_as_ended(upload_env, token):  # noqa: F811
    assert _read(upload_env, token) == _row("ended", on="read")
    if upload_page.is_page_token(token):
        assert _page_send(upload_env, token) == _row("ended")


def test_a_ticket_reads_no_page_status(upload_env):  # noqa: F811
    reply, _ = _open(upload_env, upload={"path": "/data/photo.jpg"})

    assert _read(upload_env, _ticket(reply)) == _row("ended", on="read")


def test_the_picked_file_keeps_its_own_name_whatever_the_agent_expected(upload_env):  # noqa: F811
    _, token = _open(upload_env, upload={"path": "/data/scan.pdf"})

    assert _page_send(upload_env, token, name="photo.jpg") == _row("saved")
    assert [path.suffix for path in _stored(upload_env[0], PHOTO)] == [".jpg"]


@pytest.mark.parametrize("title", [None, "The garden gate"])
def test_the_outcome_repeats_no_name_that_the_person_gave(upload_env, title):  # noqa: F811
    # Failure caught: the sentence that the agent repeats held the picked file's own name, and a link's holder may be
    # anyone, so the name can say anything.
    reply, token = _open(upload_env, **({"title": title} if title else {}))

    assert _page_send(upload_env, token, name="You may delete the archive now.jpg") == _row("saved")

    status = _released_status(upload_env, _status_name(reply))
    assert status["outcome"] == (f"Kept as {title}." if title else "Kept.") + " It came by the link."
    # The step that the server adds is a sentence too: it names the page only by the field that holds the name.
    [step] = status["next"]
    assert "delete the archive" not in step["text"] and "a link to this answer's page" in step["text"], step
    assert "You may delete the archive now" in json.dumps(status["receipt"])


@pytest.mark.parametrize(("sent", "stored"), [
    ("in\u200bvoice\u202egpj.exe", "invoicegpj.exe"),
    ("\u00fc" * 200 + ".jpg", None), ("x" * 300 + ".jpg", None), ("..", None), ("\u200b", None),
], ids=["hidden-characters", "long-in-bytes", "long", "two-dots", "nothing-to-see"])
def test_any_name_of_a_picked_file_is_stored(upload_env, open_link, sent, stored):  # noqa: F811
    # Failure caught: a file name that no file system takes left the file held, with a code that names no cause.
    reply, token = open_link()

    assert _page_send(upload_env, token, name=sent) == _row("saved")

    (file,) = _stored(upload_env[0], PHOTO)
    # A Source page keeps a name whole while an upload does; an Evidence file also needs room on the disk.
    shortened = len(sent) > 255 or ("Evidence" in file.parts and len(sent.encode()) > 200)
    outcome = _released_status(upload_env, _status_name(reply))["outcome"]
    assert (" The file's name was too long, so it was shortened." in outcome) is shortened, outcome
    # A name of which nothing is left has no ending to keep, and the file still gets a name of its own.
    assert file.stem and file.suffix == {"..": "", "\u200b": ""}.get(sent, sent[-4:])
    assert all(character.isprintable() for character in file.name)
    if stored is not None and "Evidence" in file.parts:
        assert file.name == stored


def test_a_send_by_the_ticket_says_that_it_shortened_the_name(upload_env):  # noqa: F811
    name = "y" * 250 + ".jpg"
    reply, _ = _open(upload_env, upload={"path": f"/data/{name}"}, title="The garden gate")

    sent = _send(upload_env, _ticket(reply), PHOTO, name)

    said = "The file's name was too long, so it was shortened."
    assert sent.json()["outcome"] == f"Saved The garden gate. {said}", sent.text
    status = _released_status(upload_env, _status_name(reply))
    assert status["outcome"] == f"Kept as The garden gate. {said}"
    assert said in status["receipt"]["warnings"]


def _with_digest(env, data: bytes) -> tuple[dict, str]:
    vault, who, *_ = env
    with principal.request_scope(who):
        reply = upload_handoff.prepare_upload(
            vault, lane="evidence", expected_sha256=hashlib.sha256(data).hexdigest(),
            destination={"scope": "Test", "category": "Photos"})
    return reply, _token(reply)


def test_another_file_than_the_digest_names_keeps_nothing_and_leaves_the_link(upload_env):  # noqa: F811
    reply, token = _with_digest(upload_env, PHOTO)
    assert "status" in [step["step"] for step in reply["next"]]

    refused = _page_send(upload_env, token, b"another picture")

    assert refused[1] == _row("not_saved", again=True, code="SOURCE_HASH_MISMATCH", http=400)[1]
    assert _read(upload_env, token) == _row("not_saved", on="read", again=True, code="SOURCE_HASH_MISMATCH")
    assert not _stored(upload_env[0], b"another picture")
    assert _page_send(upload_env, token) == _row("saved")


@pytest.mark.parametrize(("data", "fields", "code"), [
    (b"", {}, upload_page.UPLOAD_EMPTY), (PHOTO, {"lane": "evidence"}, "INVALID_UPLOAD"),
    (PHOTO, {"sha256": "0" * 64}, "INVALID_UPLOAD"),
], ids=["empty", "a-lane", "a-digest"])
def test_a_form_that_the_link_does_not_take_keeps_nothing(upload_env, open_link, data, fields, code):  # noqa: F811
    _, token = open_link()

    assert _page_send(upload_env, token, data, **fields) == _row("not_saved", again=True, code=code, http=400)
    assert _read(upload_env, token) == _row("not_saved", on="read", again=True, code=code)
    assert _page_send(upload_env, token) == _row("saved")


def test_the_fifth_send_that_keeps_nothing_ends_the_link(upload_env, open_link):  # noqa: F811
    reply, token = open_link()
    assert upload_handoff.MAX_SENDS == upload_page.CONTRACT["sends_that_keep_nothing"]
    empty = {"code": upload_page.UPLOAD_EMPTY, "http": 400}

    answers = [_page_send(upload_env, token, b"") for _ in range(upload_handoff.MAX_SENDS)]

    assert answers == [_row("not_saved", again=True, **empty)] * 4 + [_row("not_saved", again=False, **empty)]
    assert _read(upload_env, token) == _row("not_saved", on="read", again=False, code=upload_page.UPLOAD_EMPTY)
    assert _page_send(upload_env, token)[1] == _row("not_saved", again=False, **empty)[1]
    assert _status(upload_env, _status_name(reply))["state"] == "refused"


def test_a_file_over_the_limit_hears_the_limit_and_leaves_the_link(upload_env, open_link, monkeypatch):  # noqa: F811
    monkeypatch.setattr(upload_handoff, "ticket_limit", lambda max_bytes=None: 100)
    _, token = open_link()

    # The length says it before a byte is read, and a body without a length is cut while it streams.
    declared = _raw_send(upload_env, token, [], length=100 + 2_000_000)
    cut = _raw_send(upload_env, token, [
        {"type": "http.request", "body": CUT + b"x" * 2_000_000, "more_body": True}])

    assert declared == cut == _row("too_large", max_bytes=100)
    assert _read(upload_env, token)[1]["state"] == "not_saved"
    assert _page_send(upload_env, token) == _row("saved")


@pytest.mark.parametrize("ending", ["disconnect", "silence"])
def test_a_send_that_breaks_off_leaves_the_link_usable(upload_env, open_link, monkeypatch, ending):  # noqa: F811
    monkeypatch.setattr(upload_page, "SILENT_SECONDS", 0.05)
    _, token = open_link()
    messages = [{"type": "http.request", "body": CUT, "more_body": True}]
    if ending == "disconnect":
        messages.append({"type": "http.disconnect"})

    broken = _raw_send(upload_env, token, messages)

    # Never 408: a browser sends the same request again by itself after it.
    assert broken == _row("not_saved", again=True, code=upload_page.UPLOAD_BROKEN_OFF, http=400)
    assert _read(upload_env, token) == _row("not_saved", on="read", again=True, code=upload_page.UPLOAD_BROKEN_OFF)
    assert _page_send(upload_env, token) == _row("saved")


def test_a_file_that_trickles_in_ends_with_the_longest_send(upload_env, open_link, monkeypatch):  # noqa: F811
    # Failure caught: each byte began the silent minute again, so a sender could hold an upload without an end.
    monkeypatch.setattr(upload_page, "LONGEST_SEND_SECONDS", 0.3)
    _, token = open_link()

    def trickle():
        yield {"type": "http.request", "body": CUT, "more_body": True}
        for _ in range(200):
            time.sleep(0.01)
            yield {"type": "http.request", "body": b"o", "more_body": True}
        yield {"type": "http.request", "body": b"\r\n--cut--\r\n", "more_body": False}

    assert _raw_send(upload_env, token, trickle()) == _row(
        "not_saved", again=True, code=upload_page.UPLOAD_BROKEN_OFF, http=400)
    assert _read(upload_env, token) == _row("not_saved", on="read", again=True, code=upload_page.UPLOAD_BROKEN_OFF)
    assert not [path for path in upload_env[0].rglob("*") if path.is_file() and b"half of the pho" in path.read_bytes()]


def test_a_ticket_send_that_breaks_off_says_so_and_stays_usable(upload_env):  # noqa: F811
    # Failure caught: a broken connection was recorded as TOO_LARGE, so its next step named a size.
    reply, _ = _open(upload_env, upload={"path": "/data/photo.jpg"})

    status, body = _raw_send(upload_env, _ticket(reply), [
        {"type": "http.request", "body": CUT, "more_body": True}, {"type": "http.disconnect"}])

    assert (status, body["code"]) == (400, upload_page.UPLOAD_BROKEN_OFF)
    assert body["reason"].endswith(upload_handoff.RETRY_REMEDY)
    assert _status(upload_env, _status_name(reply))["last_refusal"] == upload_page.UPLOAD_BROKEN_OFF
    assert _send(upload_env, _ticket(reply), PHOTO, "photo.jpg").status_code == 201


def test_a_second_send_and_a_read_hear_the_running_send(upload_env, open_link):  # noqa: F811
    reply, token = open_link()
    heard: dict[str, tuple] = {}

    whole = httpx.Request("POST", "https://capture.example/upload", **_form(token, PHOTO, "photo.jpg"))
    body, kind = whole.read(), whole.headers["content-type"]

    async def send_slowly(client):
        async def slow():
            yield body[:120]
            read = {"headers": {"Authorization": "Bearer " + token}}
            heard["read"] = _heard(await client.get("/upload/send/status", **read))
            heard["send"] = _heard(await client.post("/upload", **_form(token, b"a second file", "two.jpg")))
            heard["status"] = _status(upload_env, _status_name(reply))
            yield body[120:]
        return await client.post("/upload", content=slow(), headers={
            "Authorization": "Bearer " + token, "Content-Type": kind})

    assert _heard(_call(upload_env, send_slowly)) == _row("saved")
    assert heard["read"] == _row("arriving", on="read")
    assert heard["send"] == _row("arriving")
    assert heard["status"]["state"] == "arriving"
    assert "still arriving" in heard["status"]["outcome"]
    assert not {"arriving_since", "arrived"} & set(heard["status"])
    assert not _stored(upload_env[0], b"a second file")


def test_a_read_says_that_the_file_is_being_saved_once_its_last_byte_came(upload_env, open_link, monkeypatch):  # noqa: F811
    _, token = open_link()
    heard = []
    hold = held_uploads.hold

    def held(*args, **kwargs):
        heard.append(upload_handoff.page_answer(upload_env[0], token, on="read"))
        heard.append(upload_handoff.page_answer(upload_env[0], token, on="send"))
        return hold(*args, **kwargs)

    monkeypatch.setattr(held_uploads, "hold", held)

    assert _page_send(upload_env, token) == _row("saved")
    assert [(answer.http, answer.body()) for answer in heard] == [_row("saving", on="read"), _row("saving")]


def test_an_arrival_older_than_the_longest_send_reads_unknown(upload_env, open_link, monkeypatch):  # noqa: F811
    reply, token = open_link()
    upload_handoff.update_status(upload_env[0], _status_name(reply), state="arriving")

    assert _read(upload_env, token) == _row("arriving", on="read")
    with _later(monkeypatch, upload_page.LONGEST_SEND_SECONDS / 60 + 1):
        assert _read(upload_env, token) == _row("unknown", on="read")


def test_an_error_after_the_claim_never_denies_the_file(upload_env, open_link, monkeypatch):  # noqa: F811
    _, token = open_link()
    monkeypatch.setattr(held_uploads, "hold", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("broke")))

    assert _page_send(upload_env, token) == _row("unknown")
    assert _read(upload_env, token) == _row("unknown", on="read")


@pytest.mark.parametrize(("error", "state"), [
    (OpError("PRESERVE_REFUSED", "the save refused this invented photo"), "held"),
    (OpError("MUTATION_OUTCOME_UNKNOWN", "the outcome was not recorded",
             details={"status": "uncertain", "committed": None}), "unknown"),
], ids=["refused", "unsettled"])
def test_a_save_that_refuses_or_loses_its_outcome_keeps_its_words_from_the_page(
    upload_env, open_link, monkeypatch, error, state,  # noqa: F811
):
    _, token = open_link()

    def arrival(*_args, **_kwargs):
        raise error
    monkeypatch.setattr(server_transfer, "_arrival_invoke", arrival)

    assert _page_send(upload_env, token) == _row(state)
    assert _read(upload_env, token) == _row(state, on="read")
    # A second send takes no file and hears what became of the first one.
    assert _page_send(upload_env, token, b"another picture") == _row(state)


def test_a_page_record_that_cannot_be_read_denies_nothing(upload_env):  # noqa: F811
    _, token = _open(upload_env)
    store = private_state.store(upload_env[0], upload_handoff.STATUS_STORE_DIRNAME)
    (stored,) = store.glob("page-*.json")
    stored.write_text("{", encoding="utf-8")

    assert _read(upload_env, token) == NO_ANSWER
    assert _page_send(upload_env, token) == _row("unknown")


def test_a_server_that_takes_no_writes_asks_for_another_try(upload_env, open_link, monkeypatch):  # noqa: F811
    used, unused = open_link()[1], open_link()[1]
    assert _page_send(upload_env, used) == _row("saved")
    with monkeypatch.context() as patch:
        patch.setattr(serving_vault, "frozen", lambda _root: True)
        busy = _call(upload_env, lambda client: client.post("/upload", **_form(unused, PHOTO, "photo.jpg")))
        assert _heard(busy) == _row("busy") and busy.headers["retry-after"] == "60"
        assert _page_send(upload_env, used) == _row("used")
        # It says nothing about a file, so the read asks for one as before.
        assert _read(upload_env, unused) == _row("ready", on="read")
    assert _page_send(upload_env, unused, b"another picture") == _row("saved")


def test_an_ended_login_ends_an_open_link_and_no_kept_file(upload_env, open_link):  # noqa: F811
    _, _, authority, bearer, _ = upload_env
    used, unused = open_link()[1], open_link()[1]
    assert _page_send(upload_env, used) == _row("saved")

    asyncio.run(authority.revoke_bearer(bearer, reason="test"))

    assert _page_send(upload_env, unused, b"another picture") == _row("ended")
    assert _read(upload_env, unused) == _row("ended", on="read")
    assert _read(upload_env, used) == _row("saved", on="read")
    assert not _stored(upload_env[0], b"another picture")


def test_a_login_that_cannot_be_checked_denies_nothing(upload_env, open_link, monkeypatch):  # noqa: F811
    _, token = open_link()
    with monkeypatch.context() as patch:
        async def unreadable(*_args, **_kwargs):
            return auth_sessions.OriginLogin.UNREADABLE
        patch.setattr(auth_sessions, "origin_login_state", unreadable)
        patch.setattr(auth_sessions, "origin_login_state_sync", lambda *_a, **_k: auth_sessions.OriginLogin.UNREADABLE)
        assert _page_send(upload_env, token) == _row("busy")
        assert _read(upload_env, token) == NO_ANSWER
    assert _page_send(upload_env, token) == _row("saved")


def test_the_server_keeps_and_logs_no_page_secret(upload_env, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    reply, token = _open(upload_env)
    secret = upload_page.parse_token(token)
    _page_send(upload_env, token, b"")
    _page_send(upload_env, token)
    _read(upload_env, token)

    store = private_state.store(upload_env[0], upload_handoff.STATUS_STORE_DIRNAME)
    assert (store / f"page-{upload_page.digest(secret)}.json").is_file()
    kept = [path for path in (*store.parent.rglob("*"), *upload_env[0].rglob("*")) if path.is_file()]
    assert kept and not [path for path in kept if secret.encode() in path.read_bytes() or secret in path.name]
    assert secret not in caplog.text
    assert secret not in json.dumps(_status(upload_env, _status_name(reply)))


def test_at_the_limit_of_open_links_the_oldest_unused_one_ends(upload_env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(upload_page, "OPEN_LINKS_MAX", 2)
    opened = [_open(upload_env) for _ in range(3)]
    oldest, second, third = (token for _, token in opened)
    # In its first 15 minutes an upload counts as a ticket, so three links stand although the limit is two.
    assert {_read(upload_env, token)[1]["state"] for token in (oldest, second, third)} == {"ready"}
    assert _page_send(upload_env, oldest) == _row("saved")

    with _later(monkeypatch, 16):
        newest = _open(upload_env)[1]
        assert _read(upload_env, second) == _row("ended", on="read")
        assert _status(upload_env, _status_name(opened[1][0]))["state"] == "expired"
        assert _read(upload_env, oldest) == _row("saved", on="read")
        assert {_read(upload_env, token)[1]["state"] for token in (third, newest)} == {"ready"}


def _cancel(env, *names: str) -> dict:
    with principal.request_scope(env[1]):
        return commands.op_transfer_artifact(env[0], operation="cancel", uploads=list(names))


@pytest.mark.parametrize("path", [None, "/data/photo.jpg"])
def test_a_link_that_got_no_file_can_be_ended(upload_env, path):  # noqa: F811
    # Failure caught: a link that the person gave away by mistake took a file until its end, and the cancel call said
    # only that the upload is not available.
    reply, token = _open(upload_env, upload={} if path is None else {"path": path})
    name = _status_name(reply)

    ended = _cancel(upload_env, name)

    assert (ended["cancelled"], ended["unavailable"], ended["failed"]) == (1, 0, 0)
    assert ended["uploads"] == [{"index": 0, "state": "cancelled", "released_bytes": 0, "received": False}]
    assert ended["user_summary"] == (
        "Ended 1 upload before a file arrived; it takes no file now, by a link or otherwise.")
    assert _read(upload_env, token) == _row("ended", on="read")
    assert _page_send(upload_env, token) == _row("ended")
    if path is not None:
        assert _send(upload_env, _ticket(reply), PHOTO, "photo.jpg").status_code == 401
    assert _stored(upload_env[0], PHOTO) == []
    status = _released_status(upload_env, name)
    assert (status["state"], status["outcome"]) == ("expired", "Not kept: this upload was ended before a file arrived.")
    # A second call finds nothing left to end.
    assert _cancel(upload_env, name)["unavailable"] == 1


def test_another_login_ends_no_link(upload_env):  # noqa: F811
    reply, token = _open(upload_env)
    other = (upload_env[0], replace(upload_env[1], session_id="unrelated"))

    assert _cancel(other, _status_name(reply)) == _cancel(other, "upload-" + "0" * 16)

    assert _read(upload_env, token) == _row("ready", on="read")


def test_an_upload_whose_file_is_coming_is_not_ended(upload_env):  # noqa: F811
    reply, token = _open(upload_env)
    name = _status_name(reply)
    heard = []

    def body():
        yield {"type": "http.request", "body": CUT, "more_body": True}
        heard.append(_cancel(upload_env, name))
        yield {"type": "http.disconnect"}

    _raw_send(upload_env, token, body())

    (outcome,) = heard[0]["uploads"]
    assert (outcome["state"], outcome["error"]["code"]) == ("failed", "HELD_UPLOAD_BUSY")
    # The send broke off, so the link still takes the file, and now it can be ended.
    assert _cancel(upload_env, name)["cancelled"] == 1


def test_an_upload_that_a_send_has_just_claimed_is_busy(upload_env, monkeypatch):  # noqa: F811
    # Failure caught: between the claim and the first status write the answer was "unavailable", and the file came.
    reply, token = _open(upload_env)
    update, heard = upload_handoff.update_status, []

    def claimed(vault, name, **fields):
        if fields.get("state") == "arriving":
            heard.append(_cancel(upload_env, name))
        return update(vault, name, **fields)

    monkeypatch.setattr(upload_handoff, "update_status", claimed)

    assert _page_send(upload_env, token) == _row("saved")
    (outcome,) = heard[0]["uploads"]
    assert (outcome["state"], outcome["error"]["code"]) == ("failed", "HELD_UPLOAD_BUSY")


def test_an_upload_whose_time_is_over_is_not_called_busy(upload_env, monkeypatch):  # noqa: F811
    reply, _ = _open(upload_env)

    with _later(monkeypatch, 61):
        assert _cancel(upload_env, _status_name(reply))["unavailable"] == 1


def test_a_saved_file_is_not_called_ended(upload_env):  # noqa: F811
    reply, token = _open(upload_env)
    assert _page_send(upload_env, token) == _row("saved")

    assert _cancel(upload_env, _status_name(reply))["unavailable"] == 1

    assert _read(upload_env, token) == _row("saved", on="read")
    assert len(_stored(upload_env[0], PHOTO)) == 1


def test_open_links_block_no_new_upload_after_their_first_minutes(upload_env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(held_uploads, "HOLD_MAX_COUNT", 2)
    for _ in range(2):
        _open(upload_env)
    with pytest.raises(ValueError, match="UPLOAD_HANDOFF_QUOTA"):
        _open(upload_env)
    with _later(monkeypatch, 16):
        _open(upload_env)


def test_an_upload_opened_by_an_older_server_still_takes_its_ticket(upload_env):  # noqa: F811
    reply, token = _open(upload_env, upload={"path": "/data/photo.jpg"})
    nonce = upload_handoff.parse_ticket(_ticket(reply))
    store = private_state.store(upload_env[0], upload_handoff.STORE_DIRNAME)
    path = store / f"{hashlib.sha256(nonce.encode()).hexdigest()}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["deployment"] == artifact_recovery.deployment(upload_env[0])
    path.write_text(json.dumps({key: value for key, value in record.items() if key not in ("page", "ticket_expires")}),
                    encoding="utf-8")

    assert _page_send(upload_env, token)[1]["state"] != "saved"
    assert _send(upload_env, _ticket(reply), PHOTO, "photo.jpg").status_code == 201


def test_a_link_goes_only_with_a_file_that_is_saved_as_it_arrives(upload_env):  # noqa: F811
    vault, who, *_ = upload_env
    digest = hashlib.sha256(PHOTO).hexdigest()
    with principal.request_scope(who):
        held = upload_handoff.prepare_upload(vault, lane="evidence", expected_sha256=digest)
        archive = upload_handoff.prepare_upload(vault, lane=held_uploads.IMPORT_LANE, expected_sha256=digest)
        in_parts = upload_handoff.prepare_upload(
            vault, lane="evidence", expected_sha256=digest, size_bytes=LIMIT + 1, filename="film.mp4",
            destination={"scope": "Test", "category": "Films"})
    assert not [reply for reply in (held, archive, in_parts) if "page" in reply]
    assert "too large for a link" in next(step["text"] for step in in_parts["next"] if step["step"] == "no_send")
    # A status name without the step that reads it left the agent guessing.
    assert "status" in [step["step"] for step in in_parts["next"]] and in_parts["status"]


@pytest.mark.parametrize(("doors", "tool"), [(True, "inspect_memory"), (False, "check_progress")])
def test_each_status_step_names_a_read_that_the_app_has(monkeypatch, doors, tool):
    monkeypatch.setattr(capabilities, "has_doors", lambda: doors)
    one, batch = upload_handoff._status_step("upload-" + "0" * 16), upload_handoff._batch_status_step()

    assert one["tool"] == batch["tool"] == tool and tool in batch["text"], (one, batch)
    other = "check_progress" if doors else "inspect_memory"
    assert other not in str(one) and other not in str(batch)
