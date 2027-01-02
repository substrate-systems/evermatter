"""An app that has only the connector gets a way to keep a file, in every upload reply and from `read_instructions`.

Such an app has no shell or no Evermatter skill, so it cannot run the upload block that a reply names. The defect
these tests catch: the reply named only the block, the app looked for it on the disk, and the file was not kept.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest
from test_agent_upload_handoff import (  # noqa: F401 - fixture
    _batch_call,
    _files,
    _mcp_client,
    _reply,
    upload_env,
)
from test_cloud_upload_bridge import (  # noqa: F401 - `cell` is the fixture
    LOGIN_A,
    _mcp_origin,
    _run,
    _tool,
    cell,
)
from test_upload_send_line import _command_findings

from evermatter import cloud_cell, cloud_origin, directory_edition, file_routes
from evermatter.cloud_address import HOME_URL

DIGEST = hashlib.sha256(b"exact original\n").hexdigest()
LARGE = 2 * 1024 * 1024
NAMED = {"expected_sha256": DIGEST, "size_bytes": 15, "filename": "contract.pdf"}
SAVE_SOURCE = ("save_source", {"title": "Board pack", "source_kind": "session", "upload": {"path": "/data/pack.pdf"}})
SAVE_EVIDENCE = ("save_evidence", {"scope": "Case", "category": "Scans", "upload": {"path": "/data/scan.png"}})
#: Every call that opens an upload, by the lane and the kind of ticket that it gets.
CALLS = {
    "source-bound": SAVE_SOURCE,
    "evidence-bound": SAVE_EVIDENCE,
    "source": ("upload_files", {"lane": "source", **NAMED}),
    "evidence": ("upload_files", {"lane": "evidence", **NAMED}),
    "evidence-with-a-destination": ("upload_files", {"lane": "evidence", "scope": "Case", "category": "Scans", **NAMED}),
    "source-in-parts": ("upload_files", {"lane": "source", **NAMED, "size_bytes": LARGE}),
    "evidence-in-parts": ("upload_files", {"lane": "evidence", "scope": "Case", "category": "Scans", **NAMED,
                                           "size_bytes": LARGE}),
    "batch": ("upload_files", _batch_call(_files(2))),
    "batch-with-a-destination": ("upload_files", _batch_call(_files(2), lane="evidence", scope="Case",
                                                             category="Scans")),
}


def _way_on(reply: dict) -> dict:
    """The step that stands right after the send step, which is where the send step sends such an app."""
    steps = reply["next"]
    [at] = [index for index, step in enumerate(steps) if step["step"] == "send"]
    assert "the next step instead" in steps[at]["text"], steps[at]
    # Defect: one step told an app without the skill how to send the file, and the next that it cannot send it.
    described = "a web request of its own" in steps[at]["text"]
    assert ("no Evermatter skill here" in steps[at + 1]["text"]) is not described, steps[at + 1]
    assert ("nor its own web request" in steps[at + 1]["text"]) is described, steps[at + 1]
    return steps[at + 1]


def _in_order(text: str, *parts: str) -> bool:
    places = [text.find(part) for part in parts]
    return -1 not in places and places == sorted(places)


def _small_requests(monkeypatch) -> None:
    """A server that takes a file above 1 MiB in parts."""
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(1024 * 1024))


@pytest.mark.parametrize("call", list(CALLS))
def test_every_cloud_upload_reply_gives_the_home_link(cell, monkeypatch, call):  # noqa: F811
    key, app, _ = cell
    _small_requests(monkeypatch)
    monkeypatch.setenv(cloud_origin.UPLOAD_SESSIONS_ENV, "1")
    name, arguments = CALLS[call]

    reply = _run(app, lambda client: _tool(client, name, arguments, _mcp_origin(key, LOGIN_A)))

    assert "error" not in reply, reply
    assert "resumable" in reply or "in-parts" not in call, reply
    step = _way_on(reply)
    assert step["step"] == "no_send" and step["home_url"] == HOME_URL, step
    assert "not kept yet" in step["text"] and "do not look for a sender" in step["text"], step
    assert '"Add files"' in step["text"] and "kept only when the filing reads `done`" in step["text"], step
    # A file that the app already holds needs no person, so it comes before the link that a person must open.
    as_text = "`text` of save_evidence" if "evidence" in call or "destination" in call else "`content` of save_source"
    assert _in_order(step["text"], "pass it in `files`", as_text, "`home_url`"), step
    # Home files a Source, so the person does not hear that proof was kept as proof.
    assert ("not as proof" in step["text"]) is ("evidence" in call or "destination" in call), step
    assert not _command_findings(reply), _command_findings(reply)


def test_the_home_link_follows_the_address_that_the_gateway_names(cell):  # noqa: F811
    key, app, _ = cell
    headers = {**_mcp_origin(key, LOGIN_A), cloud_cell.GATEWAY_APP_ORIGIN_HEADER: "https://app.example.com"}

    async def calls(client):
        return [await _tool(client, *SAVE_SOURCE, headers),
                await _tool(client, "read_instructions", {"topic": "upload-block"}, headers)]

    reply, answer = _run(app, calls)

    assert _way_on(reply)["home_url"] == answer["home_url"] == "https://app.example.com/home"


def test_an_import_archive_on_cloud_is_refused_with_the_home_link(cell):  # noqa: F811
    key, app, _ = cell

    refused = _run(app, lambda client: _tool(
        client, "upload_files", {"lane": "import", **NAMED, "filename": "notes.zip"}, _mcp_origin(key, LOGIN_A)))

    assert "UPLOAD_LANE_UNAVAILABLE" in str(refused) and HOME_URL in str(refused), refused
    assert '"Add files"' in str(refused).replace('\\"', '"') and not _command_findings(refused), refused
    # A phone cannot pick a folder, so the person hears where they can.
    assert "On a computer" in str(refused), refused


def _personal(env, monkeypatch, tmp_path, *calls):
    async def run():
        async with _mcp_client(env, monkeypatch, tmp_path) as client:
            return [await _reply(client, name, arguments) for name, arguments in calls]

    return asyncio.run(run())


@pytest.mark.parametrize("call", list(CALLS))
def test_every_personal_upload_reply_says_what_works_without_the_block(
        upload_env, monkeypatch, tmp_path, call):  # noqa: F811
    _small_requests(monkeypatch)

    [reply] = _personal(upload_env, monkeypatch, tmp_path, CALLS[call])

    assert "error" not in reply, reply["text"]
    step = _way_on(reply)
    assert "home_url" not in step and "Home" not in step["text"], step
    assert not _command_findings(reply), _command_findings(reply)
    pages = [ticket["page"] for ticket in reply.get("tickets", [reply]) if "page" in ticket]
    # A file that is saved as it arrives can come by a link: the person sends it, and the save's arguments are stored.
    assert bool(pages) is (call in ("source-bound", "evidence-bound", "evidence-with-a-destination",
                                    "batch-with-a-destination")), reply
    if pages:
        assert step["step"] == "page" and "not kept yet" in step["text"], step
        assert "in this answer" in step["text"].lower(), step
        kept_as = "a Source" if call == "source-bound" else "Evidence"
        assert f"kept as {kept_as} only when the `status` step reads `saved`" in step["text"], step
        assert reply["next"][-1]["step"] == "status", reply["next"]
        return
    assert step["step"] == "no_send" and "this app cannot send the file" in step["text"], step
    assert "is not kept" in step["text"] and "in `files`" in step["text"], step
    assert ("`text` of save_evidence" if "evidence" in call else "`content` of save_source") in step["text"], step
    # A file that goes in parts is too large for the page, so the reply does not offer one.
    assert ("`page` link" in step["text"]) is ("in-parts" not in call), step
    # The link comes from the save that the app asked for, so a Source is not kept as proof.
    save = "save_evidence" if "evidence" in call else "save_source"
    assert (f"{save} with an empty `upload`" in step["text"]) is ("in-parts" not in call), step


def test_the_call_that_a_personal_reply_names_gives_the_person_a_page(upload_env, monkeypatch, tmp_path):  # noqa: F811
    """The step names `upload_files` with a lane, a scope and a category; those alone must return the link."""
    [reply] = _personal(upload_env, monkeypatch, tmp_path,
                        ("upload_files", {"lane": "evidence", "scope": "Case", "category": "Scans"}))

    assert reply["page"].startswith("https://"), reply
    assert [step["step"] for step in reply["next"]] == ["attachments", "send", "page", "status"], reply["next"]


def test_a_batch_with_one_file_in_parts_says_which_file_has_no_page(upload_env, monkeypatch, tmp_path):  # noqa: F811
    _small_requests(monkeypatch)
    arguments = _batch_call(_files(1), lane="evidence", scope="Case", category="Scans")
    arguments["uploads"].append({**NAMED, "size_bytes": LARGE})

    [reply] = _personal(upload_env, monkeypatch, tmp_path, ("upload_files", arguments))

    small, large = reply["tickets"]
    assert "page" in small and "page" not in large, reply
    assert "A ticket without a `page`" in _way_on(reply)["text"]
    assert [step["step"] for step in reply["next"]][-1] == "status"
    assert _way_on(large)["step"] == "no_send"


def test_a_personal_import_reply_says_that_nothing_is_imported(upload_env, monkeypatch, tmp_path):  # noqa: F811
    [reply] = _personal(upload_env, monkeypatch, tmp_path,
                        ("upload_files", {"lane": "import", **NAMED, "filename": "notes.zip"}))

    assert [step["step"] for step in reply["next"]] == ["send", "no_send", "import"], reply["next"]
    assert "nothing is imported yet" in _way_on(reply)["text"] and not _command_findings(reply), reply


TOPICS = ["upload-block", "upload block", "Send a file"]


def test_read_instructions_answers_for_the_block_on_cloud(cell):  # noqa: F811
    key, app, _ = cell

    async def calls(client):
        return [await _tool(client, "read_instructions", {"topic": topic}, _mcp_origin(key, LOGIN_A))
                for topic in TOPICS]

    for answer in _run(app, calls):
        assert answer["topic"] == "upload-block" and answer["home_url"] == HOME_URL, answer
        assert "in `files` of save_source" in answer["guide"] and "`content` of save_source" in answer["guide"]
        assert '"Add files"' in answer["guide"] and "reads `done`" in answer["guide"], answer
        assert "`page`" not in answer["guide"] and not _command_findings(answer), answer


def test_read_instructions_answers_for_the_block_on_a_personal_server(upload_env, monkeypatch, tmp_path):  # noqa: F811
    *answers, unknown = _personal(upload_env, monkeypatch, tmp_path, *(
        ("read_instructions", {"topic": topic}) for topic in [*TOPICS, "upload-blocks"]))

    for answer in answers:
        assert answer["topic"] == "upload-block" and "home_url" not in answer, answer
        assert "`page` link" in answer["guide"] and "Home" not in answer["guide"], answer
        assert "save_source with an empty `upload`" in answer["guide"] and "for proof" in answer["guide"], answer
        assert not _command_findings(answer), answer
    assert "INVALID_OPERATION" in unknown["text"], unknown


def test_the_plugin_without_a_block_and_the_replies_use_the_same_words():
    routes = " ".join(directory_edition.FILE_ROUTES.split())

    assert file_routes.ON_HOME in routes and file_routes.WHEN_FILED in routes
    for step in (file_routes.no_send_step("source", home=HOME_URL), file_routes.guide(home=HOME_URL)):
        text = step.get("text") or step["guide"]
        assert file_routes.ON_HOME in text and file_routes.WHEN_FILED in text


def test_the_way_on_stays_short():
    """A reply carries this step for every client, also the one that can send, so it stays within a few sentences."""
    steps = [file_routes.no_send_step(lane, home=home, picture=True, described=described)
             for lane in ("source", "evidence", "import") for home in (None, HOME_URL) for described in (False, True)]
    steps += [file_routes.page_step(lane, picture=True, from_path=from_path)
              for lane in ("source", "evidence") for from_path in (True, False)]
    steps += [file_routes.batch_page_step(described=described, home=home)
              for described in (False, True) for home in (None, HOME_URL)]

    assert max(len(step["text"]) for step in steps) <= 640
    # Two steps say one thing more: that no link takes this file, or what takes one that the link does not.
    large = [file_routes.no_send_step(lane, home=home, picture=True, too_large=True)
             for lane in ("source", "evidence") for home in (None, HOME_URL)]
    assert all("too large for a link" in step["text"] for step in large), large
    large += [file_routes.page_step(lane, home=HOME_URL, picture=True) for lane in ("source", "evidence")]
    assert max(len(step["text"]) for step in large) <= 660


@pytest.mark.parametrize("described", [False, True])
@pytest.mark.parametrize("lane", ["source", "evidence"])
def test_an_app_that_cannot_send_hands_the_link_over_in_the_same_answer(lane, described):
    """Defect: an app without a connection offered a link and gave none, so the file stayed unsent."""
    held = file_routes.page_step(lane)["text"]
    named = file_routes.no_send_step(lane, home=None, described=described)["text"]

    # The reply holds the link, or the step names the one call that returns it for this same lane.
    assert "in this answer, give the person the `page` link" in held
    assert _in_order(named, f"call save_{lane} with an empty `upload` now", "in the same answer give them its `page` link")
    assert "In this answer, give the person the `page` link of each ticket" in (
        file_routes.batch_page_step(described=described)["text"])
    guide = file_routes.guide(home=None)["guide"]
    assert _in_order(guide, f"save_{lane} with an empty `upload`", "In the same answer, give the person the reply's `page`")


def test_the_skill_gives_the_link_when_the_block_finds_no_connection():
    """Defect: the block's exit 3 meant only "try again later", although the reply already held the person's link."""
    references = Path(file_routes.__file__).parent / "_scaffold/_Schema/references"
    [row] = [line for line in (references / "upload-block.md").read_text(encoding="utf-8").splitlines()
             if line.startswith("| 3 |") and "`page` link" in line]

    assert "in the same answer" in row and "`home_url`" in row, row
    assert "in the same answer give the person the reply's `page` link" in " ".join(
        (references / "tools.md").read_text(encoding="utf-8").split())


def test_a_file_too_large_for_the_link_goes_to_home_and_no_text_gives_home_a_limit():
    """Failure caught: the page sent the person to the assistant for a larger file, and no text told it what takes one."""
    texts = [file_routes.page_step("source", home=HOME_URL), file_routes.batch_page_step(described=False, home=HOME_URL),
             file_routes.no_send_step("source", home=HOME_URL, too_large=True),
             file_routes.guide(home=HOME_URL, linked=True)]

    for step in texts:
        text = step.get("text") or step["guide"]
        assert step["home_url"] == HOME_URL and "too large for" in text.lower() and "`home_url`" in text, step
        assert not [unit for unit in ("MB", "MiB", "GB", "GiB", "bytes") if unit in text], text
