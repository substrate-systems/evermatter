"""An `upload_files` call with one clear meaning is taken, and any other says in one sentence what to change.

Every call goes through the real tool, with its fields in the order an agent wrote them.
"""

from __future__ import annotations

import hashlib
import re

import pytest
from test_agent_upload_handoff import (  # noqa: F401 - `upload_env` is the fixture
    _HANDLE,
    _capture_seam,
    _files,
    _post,
    _upload_files,
    upload_env,
)

from evermatter import commands, private_state, upload_handoff
from evermatter.capabilities import FULL_LIST, OPENAI_LIST
from evermatter.cli_ops import OpError
from evermatter.governance import principal
from evermatter.public_surface import public_surface

SHARED = "Seed trays of the north greenhouse"
PLACE = {"scope": "greenhouse", "category": "trays"}


def _items(files, **own):
    return [{"size_bytes": len(data), "filename": name, "expected_sha256": hashlib.sha256(data).hexdigest(),
             **({"description": own[name]} if name in own else {})} for name, data in files]


def _no_ticket(vault) -> bool:
    return not any(list(private_state.store(vault, store).glob("*.json"))
                   for store in (upload_handoff.STORE_DIRNAME, upload_handoff._SOURCE_TICKET_STORE))


def _sentence(reply) -> str:
    """What a refusal says to change: one sentence without a code or an id, before the closing text of every refusal."""
    assert reply["is_error"], reply["text"]
    message = reply["error"]["message"]
    what, closing, _ = message.partition(". Nothing was ")
    assert closing and ". " not in what, message
    assert not re.search(r"[A-Z]{3,}_|[0-9a-f]{8}|--help", message), message
    return what


@pytest.mark.parametrize("count", [3, 8])
def test_one_description_is_saved_with_each_of_several_files(upload_env, monkeypatch, tmp_path, count):  # noqa: F811
    files = _files(count)
    reply = _upload_files(upload_env, monkeypatch, tmp_path, {
        "uploads": _items(files), "scope": "greenhouse", "lane": "evidence", "description": SHARED, "category": "trays"})

    assert not reply["is_error"], reply["text"]
    assert [ticket["saves_to"] for ticket in reply["tickets"]] == [{**PLACE, "description": SHARED}] * count
    assert f"The description counts for all {count} files." in reply["outcome"]
    vault = upload_env[0]
    for ticket, (name, data) in zip(reply["tickets"], files, strict=True):
        sent = _post(upload_env, ticket, data, filename=name, lane="evidence")
        assert sent.status_code == 201 and sent.json()["state"] == "stored", sent.text
    pages = [page.read_text(encoding="utf-8") for page in (vault / "Knowledge Base/Evidence/greenhouse").rglob("*.md")]
    assert sum(SHARED in page for page in pages) >= count


@pytest.mark.parametrize(("own", "says"), [
    ({"scan-1.txt": "The south wall"}, "counts for the 2 files without one of their own."),
    ({"scan-0.txt": "The door", "scan-1.txt": "The south wall"}, "counts for the one file without its own."),
    ({"scan-0.txt": "The door", "scan-1.txt": "The south wall", "scan-2.txt": "The roof"}, "was not used"),
    ({"scan-1.txt": "  "}, "counts for all 3 files."),
])
def test_a_file_keeps_its_own_description(upload_env, monkeypatch, tmp_path, own, says):  # noqa: F811
    files = _files(3)
    reply = _upload_files(upload_env, monkeypatch, tmp_path, {
        "uploads": _items(files, **own), "description": SHARED, "lane": "evidence", **PLACE})

    assert not reply["is_error"], reply["text"]
    assert [ticket["saves_to"]["description"] for ticket in reply["tickets"]] == [
        own.get(name, "").strip() or SHARED for name, _ in files]
    assert says in reply["outcome"]


@pytest.mark.parametrize("lane", ["source", "evidence"])
def test_one_description_without_a_place_says_that_the_upload_does_not_store_it(
    upload_env, monkeypatch, tmp_path, lane,  # noqa: F811
):
    reply = _upload_files(upload_env, monkeypatch, tmp_path, {
        "uploads": _items(_files(3)), "lane": lane, "description": SHARED})

    assert not reply["is_error"], reply["text"]
    assert "counts for all 3 files, but the upload does not store it." in reply["outcome"]
    assert all(any("not stored" in warning for warning in ticket["warnings"]) for ticket in reply["tickets"])


@pytest.mark.parametrize("several", [False, True])
def test_a_place_without_a_lane_is_evidence(upload_env, monkeypatch, tmp_path, several):  # noqa: F811
    [(name, data)] = files = _files(1)
    what = {"uploads": _items(files)} if several else _items(files)[0]
    reply = _upload_files(upload_env, monkeypatch, tmp_path, {**what, "scope": "greenhouse", "category": "trays"})

    assert not reply["is_error"], reply["text"]
    assert reply["lane"] == "evidence" and "It goes to Evidence" in reply["outcome"]
    assert any("give it evidence" in warning for warning in reply["warnings"])
    sent = _post(upload_env, reply["tickets"][0] if several else reply, data, filename=name, lane="evidence")
    assert sent.json()["stored_path"].endswith("Evidence/greenhouse/trays/scan-0.txt"), sent.text


def test_an_attached_file_with_a_place_and_no_lane_is_saved_as_evidence(upload_env, monkeypatch, tmp_path):  # noqa: F811
    fetches = _capture_seam(upload_env[0], tmp_path, monkeypatch)
    reply = _upload_files(upload_env, monkeypatch, tmp_path, {"scope": "case", "files": [_HANDLE], "category": "raw"})

    assert not reply["is_error"], reply["text"]
    assert fetches == ["att-1"] and "/Evidence/" in str(reply["files"][0])


_ONE = _items(_files(1))[0]
_SEVERAL = {"uploads": _items(_files(3))}


@pytest.mark.parametrize("what", [_ONE, _SEVERAL, {key: _ONE[key] for key in ("size_bytes", "filename")}],
                         ids=["one", "several", "no-digest"])
@pytest.mark.parametrize(("given", "words"), [
    ({"scope": "greenhouse", "lane": "evidence"}, ["`category` is missing"]),
    ({"lane": "evidence", "category": "trays"}, ["`scope` is missing"]),
    ({"scope": "greenhouse", "lane": "source", "category": "trays"},
     ["leave `scope` and `category` out to keep lane source", "lane evidence with both"]),
    ({"scope": "greenhouse", "lane": "source"}, ["leave `scope` out to keep lane source", "lane evidence with both"]),
    ({"scope": "greenhouse"}, ["`lane` and `category` are missing"]),
    ({"category": "trays"}, ["`lane` and `scope` are missing"]),
    ({}, ["`lane` is missing"]),
], ids=["no-category", "no-scope", "source-place", "source-scope", "scope-alone", "category-alone", "nothing"])
def test_a_place_that_does_not_fit_names_what_to_change(
    upload_env, monkeypatch, tmp_path, what, given, words,  # noqa: F811
):
    message = _sentence(_upload_files(upload_env, monkeypatch, tmp_path, {**given, **what}))

    assert all(word in message for word in words), message
    assert _no_ticket(upload_env[0])


def test_an_import_archive_takes_no_place(upload_env, monkeypatch, tmp_path):  # noqa: F811
    message = _sentence(_upload_files(upload_env, monkeypatch, tmp_path, {**PLACE, "lane": "import", **_ONE}))

    assert "import takes no scope or category: leave `scope` and `category` out" in message


@pytest.mark.parametrize("field", ["title", "domain"])
def test_one_title_or_domain_beside_several_files_stays_refused(upload_env, monkeypatch, tmp_path, field):  # noqa: F811
    reply = _upload_files(upload_env, monkeypatch, tmp_path, {**_SEVERAL, field: "Trays", "lane": "evidence", **PLACE})

    assert reply["is_error"] and f"`{field}` is not a field of this tool" in reply["error"]["message"]
    assert _no_ticket(upload_env[0])


@pytest.mark.parametrize("call", [
    {"lane": "source", **_ONE},
    {"lane": "evidence", **_ONE},
    {"lane": "evidence", **_ONE, **PLACE, "description": SHARED},
    {"lane": "evidence", **PLACE},
    {"lane": "import", **_ONE},
    {"lane": "source", **_ONE, "description": SHARED},
    {"lane": "source", **_SEVERAL},
    {"lane": "evidence", "uploads": _items(_files(3), **{"scan-1.txt": "The door"}), **PLACE},
], ids=["source", "held", "described", "no-digest", "import", "source-described", "sources", "several"])
def test_a_call_that_was_taken_before_gets_the_same_kind_of_answer(
    upload_env, monkeypatch, tmp_path, call,  # noqa: F811
):
    reply = _upload_files(upload_env, monkeypatch, tmp_path, call)

    assert not reply["is_error"], reply["text"]
    assert reply["lane"] == call["lane"]
    assert "no lane" not in reply["outcome"] and "The description" not in reply["outcome"]


@pytest.mark.parametrize("tool_list", [FULL_LIST, OPENAI_LIST])
def test_both_tool_lists_take_and_refuse_the_same_calls(tool_list):
    surface = public_surface(tool_list)
    served = commands.product_commands_for("mcp")

    def resolve(**call):
        command, leaf = surface.resolve("upload_files", call, served, strict=True, passthrough=frozenset())
        assert command.name == "transfer_artifact"
        return leaf

    assert resolve(**_SEVERAL, **PLACE, description=SHARED)["description"] == SHARED
    assert "lane" not in resolve(**_ONE, **PLACE)
    for given, missing in (({}, {"lane"}), ({"scope": "greenhouse"}, {"lane", "category"})):
        with pytest.raises(OpError) as refused:
            resolve(**_ONE, **given)
        assert set(refused.value.missing_fields) == missing and refused.value.remediation is None


def test_the_grouped_command_shares_a_description_and_names_a_missing_category(upload_env):  # noqa: F811
    """The command line and the REST route call the grouped command, which holds the same rules."""
    vault, who, *_ = upload_env
    with principal.request_scope(who):
        reply = commands.op_transfer_artifact(vault, batch=_items(_files(2)), description=SHARED, **PLACE)
        with pytest.raises(ValueError, match="`category` is missing"):
            commands.op_transfer_artifact(vault, lane="evidence", scope="greenhouse")

    assert "counts for all 2 files." in reply["outcome"] and "It goes to Evidence" in reply["outcome"]
    assert {ticket["saves_to"]["description"] for ticket in reply["tickets"]} == {SHARED}
