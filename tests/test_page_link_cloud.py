"""The page link on a Cloud cell: the gateway sends a pass, and proves each request that a page makes.

The gateway here is the stand-in of `test_cloud_upload_bridge`. Each request goes through the cell's whole HTTP app, so
the bearer check, the origin binding and the output filter run on the link and on every answer.
"""

from __future__ import annotations

import hashlib
import json

import pytest
from test_cloud_upload_bridge import (  # noqa: F401 - `cell` is the fixture
    LOGIN_A,
    LOGIN_B,
    TOKEN,
    _mcp_origin,
    _run,
    _sign,
    _tool,
    cell,
)
from test_openai_tool_list import CHATGPT, _ask

from evermatter import file_routes, upload_handoff, upload_page
from evermatter.governance import scrubber

PASS = "invented0pass" * 24
PHOTO = b"\xff\xd8\xff\xe0 an invented photo"
#: What the cell's own middleware may add to an answer, beyond the contract's two headers.
_NOT_THE_UPLOADS = ("upload", "receipt", "outcome", "state")


def _row(state: str, **kwargs) -> tuple[int, dict]:
    found = upload_page.answer(state, **{"on": "send", "max_bytes": upload_handoff.ticket_limit(), **kwargs})
    return found.http, found.body()


def _heard(response) -> tuple[int, dict]:
    assert response.headers["cache-control"] == "no-store"
    assert not [name for name in response.headers if any(word in name.lower() for word in _NOT_THE_UPLOADS)]
    return response.status_code, response.json()


def _with_pass(key, login=LOGIN_A) -> dict:
    return {**_mcp_origin(key, login), upload_page.PASS_HEADER: PASS}


async def _open(client, origin, upload=None, **arguments):
    return await _tool(client, "preserve_artifacts", {
        "scope": "Test", "category": "Photos", "upload": upload or {}, **arguments}, origin)


def _to_cell(reply: dict) -> str:
    """The token as the gateway sends it on: it opens the pass and keeps it."""
    address, _, token = reply["page"].partition("#")
    assert address == "https://cloud.example/upload/send"
    given, _, secret = token.removeprefix(upload_page.TOKEN_PREFIX).partition(".")
    assert given == PASS
    return upload_page.TOKEN_PREFIX + secret


def _relay(key, token: str, *, purpose: str, login=LOGIN_A, digest_of: str | None = None) -> dict:
    """The headers of a page request that the gateway relays, with the proof for its purpose."""
    return {
        "authorization": f"Bearer {TOKEN}", "x-exomem-cloud-upload-ticket": token,
        "x-exomem-cloud-origin": _sign(
            key, {**login, "purpose": purpose,
                  "ticket_sha256": hashlib.sha256((digest_of or token).encode()).hexdigest()},
            "exomem-cloud-origin", 60),
    }


async def _send(client, headers: dict, data: bytes = PHOTO):
    return _heard(await client.post("/upload", headers=headers, data={"filename": "photo.jpg"},
                                    files={"file": ("photo.jpg", data, "image/jpeg")}))


async def _read(client, headers: dict):
    return _heard(await client.get(upload_page.STATUS_PATH, headers=headers))


def test_a_link_takes_one_file_through_the_gateway(cell):  # noqa: F811
    key, app, vault = cell
    send = {"purpose": "upload"}
    read = {"purpose": upload_page.STATUS_PURPOSE}

    async def scenario(client):
        # The output filter of the cell hands the link on as it was written.
        opened = [await _open(client, _with_pass(key)) for _ in range(2)]
        first, second = (_to_cell(reply) for reply in opened)
        assert [step["step"] for step in opened[0]["next"]] == ["page", "status"]
        assert "send" not in opened[0]
        # The link's page cannot take a larger file, so the same step says where the person adds one.
        assert opened[0]["next"][0]["home_url"] == file_routes.home_url()
        guide = await _tool(client, "read_instructions", {"topic": "upload-block"}, _with_pass(key))
        assert guide["home_url"] == file_routes.home_url() and "the reply's `page` link" in guide["guide"]
        assert await _read(client, _relay(key, first, **read)) == _row("ready", on="read")
        # A new file and an earlier copy read alike, and so does a send after either one.
        assert await _send(client, _relay(key, first, **send)) == _row("saved")
        assert await _send(client, _relay(key, second, **send)) == _row("saved")
        assert await _send(client, _relay(key, first, **send)) == _row("used")
        assert await _read(client, _relay(key, second, **read)) == _row("saved", on="read")
        status = opened[0]["next"][1]["arguments"]
        return await _tool(client, "transfer_artifact", {
            "operation": "status", "status": status["arguments"]["status"]}, _mcp_origin(key, LOGIN_A))

    status = _run(app, scenario)
    assert status["state"] == "saved" and status["by_link"] is True
    assert [path.name for path in vault.rglob("*") if path.is_file() and path.read_bytes() == PHOTO]


def test_chatgpt_gets_the_link_with_a_status_read_that_its_list_holds(cell):  # noqa: F811
    key, app, _ = cell

    async def call(client, name, arguments, headers):
        result = (await _ask(client, "tools/call", {"name": name, "arguments": arguments}, headers))["result"]
        found = result.get("structuredContent") or json.loads(result["content"][0]["text"])
        return found.get("result", found)

    async def scenario(client):
        reply = await call(client, "save_evidence", {
            "scope": "Test", "category": "Photos", "upload": {}}, _with_pass(key, CHATGPT))
        token = _to_cell(reply)
        assert await _send(client, _relay(key, token, purpose="upload", login=CHATGPT)) == _row("saved")
        step = reply["next"][-1]
        return reply, step, await call(client, step["tool"], step["arguments"], _mcp_origin(key, CHATGPT))

    reply, step, progress = _run(app, scenario)
    assert step["step"] == "status" and step["tool"] == "check_progress"
    assert "inspect_memory" not in str(reply["next"]), reply
    assert progress["state"] == "saved" and progress["by_link"] is True, progress


def test_without_a_pass_there_is_no_link_and_an_empty_upload_opens_nothing(cell):  # noqa: F811
    key, app, _ = cell

    async def scenario(client):
        with_path = await _open(client, _mcp_origin(key, LOGIN_A), {"path": "/data/photo.jpg"})
        nothing = await _open(client, _mcp_origin(key, LOGIN_A))
        bad = await _open(client, {**_mcp_origin(key, LOGIN_A), upload_page.PASS_HEADER: "Not A Pass"})
        return with_path, nothing, bad

    with_path, nothing, bad = _run(app, scenario)
    assert "page" not in with_path and with_path["send"]
    assert [step["step"] for step in with_path["next"]] == ["send", "no_send", "status"]
    for reply in (nothing, bad):
        assert "send" not in reply and "page" not in reply and "status" not in reply["diagnostics"]
        (step,) = reply["next"]
        assert step["home_url"] == file_routes.home_url()
        assert reply["outcome"].startswith("The file is not kept.")


@pytest.mark.parametrize("sent", [{}, {upload_page.PASS_HEADER: PASS}], ids=["neither", "a-pass-alone"])
def test_a_cell_without_an_upload_route_names_home_for_an_empty_upload(cell, sent):  # noqa: F811
    # Failure caught: the save was refused as an unavailable handoff, which names no way to keep the file.
    key, app, _ = cell
    proof = {**{name: value for name, value in _mcp_origin(key, LOGIN_A).items() if not name.endswith("-route")}, **sent}

    async def scenario(client):
        source = await _tool(client, "capture_source", {
            "title": "An invented recording", "source_kind": "session", "upload": {}}, proof)
        guide = await _tool(client, "read_instructions", {"topic": "upload-block"}, proof)
        return await _open(client, proof), source, guide

    evidence, source, guide = _run(app, scenario)

    for reply in (evidence, source):
        assert reply["outcome"].startswith("The file is not kept."), reply
        (step,) = reply["next"]
        assert step["home_url"] == file_routes.home_url() and "page" not in reply
        assert reply["diagnostics"]["handoff_status"] == "no_upload"
    # The guide promises a link only where such a save would give one.
    assert guide["home_url"] == file_routes.home_url() and "the reply's `page` link" not in guide["guide"]


def test_each_proof_takes_its_own_request_alone(cell, caplog):  # noqa: F811
    key, app, vault = cell
    tokens = []

    async def scenario(client):
        token = _to_cell(await _open(client, _with_pass(key)))
        tokens.append(token)
        read_proof = _relay(key, token, purpose=upload_page.STATUS_PURPOSE)
        send_proof = _relay(key, token, purpose="upload")
        other = _relay(key, token, purpose="upload", digest_of="another token")
        bare = {name: value for name, value in send_proof.items() if name != "x-exomem-cloud-origin"}
        # Nothing was taken and nothing was looked up, so each answer is the same for every link.
        for headers in (read_proof, other, bare):
            assert await _send(client, headers) == _row("busy")
        for headers in (send_proof, bare):
            assert await _read(client, headers) == (503, _row("unknown", on="read")[1])
        # A gateway that proves nothing shows in the log alone, one line for each request and no token in it. Failure
        # caught: a hosted cell blanks each line that is no catalogued event, so the line said nothing.
        lines = [record for record in caplog.records if getattr(record, "event", None) == "cloud_page_without_proof"]
        assert [line.fields for line in lines] == [{"request": "send"}] * 3 + [{"request": "read"}] * 2
        assert {line.getMessage() for line in lines} == {"cloud_page_without_proof"}
        # The token of a page beyond ASCII is one more that nobody gave.
        odd = {**bare, "x-exomem-cloud-upload-ticket": (upload_page.TOKEN_PREFIX + "\xe9").encode("latin-1")}
        assert (await _send(client, odd))[0] == 503
        assert await _read(client, read_proof) == _row("ready", on="read")
        assert await _send(client, send_proof) == _row("saved")

    _run(app, scenario)
    assert [path for path in vault.rglob("*") if path.is_file() and path.read_bytes() == PHOTO]
    assert upload_page.parse_token(tokens[0]) not in caplog.text


def test_the_link_of_one_login_is_ended_for_another(cell):  # noqa: F811
    key, app, _ = cell

    async def scenario(client):
        token = _to_cell(await _open(client, _with_pass(key)))
        for login, state in ((LOGIN_B, "ended"), (LOGIN_A, "saved")):
            assert await _send(client, _relay(key, token, purpose="upload", login=login)) == _row(state)
            assert await _read(client, _relay(
                key, token, purpose=upload_page.STATUS_PURPOSE, login=login)) == _row(state, on="read")

    _run(app, scenario)


def test_a_refused_send_keeps_the_link_on_cloud(cell):  # noqa: F811
    key, app, _ = cell

    async def scenario(client):
        token = _to_cell(await _open(client, _with_pass(key)))
        send = _relay(key, token, purpose="upload")
        assert await _send(client, send, b"") == _row(
            "not_saved", again=True, code=upload_page.UPLOAD_EMPTY, http=400)
        assert await _read(client, _relay(key, token, purpose=upload_page.STATUS_PURPOSE)) == _row(
            "not_saved", on="read", again=True, code=upload_page.UPLOAD_EMPTY)
        assert await _send(client, send) == _row("saved")

    _run(app, scenario)


@pytest.mark.parametrize("length", [0, 1, 64, 320])
def test_the_output_filters_hand_every_link_on_unchanged(length):
    page_pass = ("0a1b2c3d4e5f" * 30)[:length] or None
    for start in range(16):
        secret = hashlib.sha256(bytes([start])).hexdigest()
        link = f"https://cloud.example/upload/send#{upload_page.page_token(secret, page_pass)}"
        sentence = f"Open this link on your phone: {link} It takes one file."
        assert scrubber.scrub_text(link)[0] == link
        assert scrubber.scrub_text(sentence)[0] == sentence
        assert scrubber.scrub_value({"page": link, "next": [{"text": sentence}]})[0] == {
            "page": link, "next": [{"text": sentence}]}

