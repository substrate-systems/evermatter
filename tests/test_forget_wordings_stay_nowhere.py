"""A wording of `forget.find` stands in no file after the call, a refused one or one that fails in the middle.

Defect: the search for the words becomes a new place that holds them.
"""

from __future__ import annotations

import asyncio
import gzip
import logging

import pytest
from _public_call import public_call
from forget_world import NOTES, every_byte, page, state, write
from test_forget_find import find, home  # noqa: F401 - home is a fixture

from evermatter import __main__ as cli
from evermatter import logging_config, server
from evermatter.cli_ops import OpError
from evermatter.forget import find as find_module
from evermatter.governance.principal import RequestPrincipal, request_scope

#: Words that no planted file holds, so each file with them got them from a call.
WORDING = "Quillon juggles"
FORMS = ("quillon", "juggles", "cXVpbGxvbi", "UXVpbGxvbi")


@pytest.fixture
def quiet(home, tmp_path):  # noqa: F811
    """The memory of a program that logs everything it can."""
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims. [[week]]"))
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    logging_config.configure_logging(tmp_path / "logs elsewhere", logging.DEBUG)
    yield home
    for handler in [handler for handler in root.handlers if handler not in before]:
        root.removeHandler(handler)
        handler.close()
    root.setLevel(level)


def kept(tmp_path, root):
    holding = []
    for path, data in every_byte(tmp_path, state(root).parent).items():
        text = (gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data).decode("latin-1")
        if any(form.lower() in text.lower() for form in FORMS[:2]) or any(form in text for form in FORMS[2:]):
            holding.append(path)
    return holding


def call(root, **arguments):
    from fastmcp import Client

    async def run():
        async with Client(server.build_server(require_auth=False)) as client:
            return await client.call_tool(
                "inspect_memory", {"operation": "forget.find", "arguments": arguments}, raise_on_error=False)

    return asyncio.run(run())


def test_a_call_over_the_door_of_an_assistant_leaves_no_wording(quiet, tmp_path):
    reply = call(quiet, wordings=[WORDING, "Mira swims"], known=["Notes/Insights/pool.md"])

    assert not reply.is_error, reply
    assert "Nothing was removed" in str(reply.content)
    assert kept(tmp_path, quiet) == []
    assert (tmp_path / "logs elsewhere" / "ledger.jsonl").is_file()


@pytest.mark.parametrize("arguments", [
    {"wordings": WORDING},
    {"wordings": [WORDING] * 11},
    {"wordings": [WORDING, ""]},
    {"wordings": [WORDING, {"text": WORDING}]},
    {"wordings": [WORDING], "next": WORDING},
    {"wordings": [WORDING], "wrong": WORDING},
], ids=["no list", "too many", "an empty one", "not a text", "a wrong mark", "an unknown argument"])
def test_a_refused_call_leaves_no_wording(quiet, tmp_path, arguments):
    reply = call(quiet, **arguments)

    assert reply.is_error or "error" in str(reply.content).lower()
    assert kept(tmp_path, quiet) == []


def test_a_call_of_somebody_without_full_access_leaves_no_wording(quiet, tmp_path):
    from test_forget_find import COMMAND

    from evermatter.writer_lease import invoke_command

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")), pytest.raises(OpError):
        invoke_command(COMMAND, quiet, wordings=[WORDING])

    assert kept(tmp_path, quiet) == []


@pytest.mark.parametrize("failure", [ValueError, RuntimeError, OSError, MemoryError, UnicodeError])
def test_a_call_that_fails_in_the_middle_leaves_no_wording(quiet, tmp_path, monkeypatch, failure):
    def fail(_scan, _file):
        raise failure(f"could not read {WORDING}")

    monkeypatch.setattr(find_module.Scan, "file", fail)
    with pytest.raises(OpError) as refusal:
        find(quiet, WORDING)
    reply = call(quiet, wordings=[WORDING])

    assert refusal.value.code == "FORGET_FIND_FAILED"
    assert refusal.value.__cause__ is None and refusal.value.__suppress_context__
    assert WORDING not in str(refusal.value) + str(reply.content)
    assert kept(tmp_path, quiet) == []


def test_the_command_line_finds_and_leaves_no_wording(quiet, tmp_path, capsys):
    status = cli.main(["find_statement", "--json", "--wordings", WORDING, "--wordings", "Mira swims"])

    said = capsys.readouterr()
    assert status == 0, said.err
    assert "I found the words in 1 place." in said.out
    assert kept(tmp_path, quiet) == []


def test_the_public_call_of_the_command_is_forget_find():
    assert public_call("find_statement", {"wordings": ["x"]})[1]["operation"] == "forget.find"
