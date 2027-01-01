"""Every call that a hook puts in front of an agent is one that the agent can make.

The hook recalls over REST, or over the CLI when no lane answers, and prints the reply for an agent that holds the public
MCP tools. So each call in that text must name a listed tool and fields that the tool takes. A caller that is no hook
follows the reply over the same door, which takes the grouped calls alone.
"""

from __future__ import annotations

import ast
import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import FIXTURE_VAULT
from starlette.testclient import TestClient
from test_activate_context_surface import _run_cli, _surface_server
from test_sidecar_repair import _sidecar
from test_skills_context import KB, skills_vault  # noqa: F401 - the second is a fixture

from evermatter import (
    capabilities,
    commands,
    context_catalogue,
    context_views,
    graph_sync,
    prominence,
    read_engine_recall_units,
    read_next_action,
    recall_summary,
    semantic_authoring,
    server_rest,
    skills_context,
    tag_variants,
)
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.command_surface import resolve_command
from evermatter.public_surface import DOORS, public_surface

HOOKS = Path(hook.__file__).parent
LISTED = frozenset(public_surface().listed_names(commands.product_commands_for("mcp")))
#: The names that a grouped call goes by and that no agent's list holds.
GROUPED_ONLY = frozenset(
    name for command in commands.PRODUCT_COMMANDS for name in command.callable_names) - LISTED
CALL = re.compile(r"\b([a-z]+(?:_[a-z]+)+)(\([^()]*\))")
KEY = hook.episode_key("claude-code", "a-session")
FOLDER = hook.workspace_key("/work/engine", probe=False)
ATTRIBUTION = {"client": "claude-code", "session": KEY, "workspace": FOLDER}
#: What a caller that is no hook can send when it follows the help of `client`, `session` and `workspace`.
NO_HOOK = [
    {}, {"client": "claude-code"}, {"client": "claude-code", "session": "a conversation"},
    {"client": "claude-code", "session": KEY}, {"client": "claude-code", "session": KEY, "workspace": "/work/engine"},
    {"client": "claude-code", "workspace": FOLDER}, {"session": KEY, "workspace": FOLDER},
]
TURN = "how should the zeta engine be tuned"


def _fields(tool: str) -> set[str]:
    """The fields of a listed tool. A few commands keep their own fields under their public name."""
    if tool in public_surface().tools:
        return set(public_surface().schema(tool)["properties"])
    return {param.name for param in resolve_command(tool, commands.PRODUCT_COMMANDS).params}


def _assert_callable(text: str) -> int:
    """Check each call and tool name in `text` against the public list. Returns how many calls it held."""
    words = set(re.findall(r"[a-z]+(?:_[a-z]+)+", text))
    assert not words & GROUPED_ONLY, text
    calls = CALL.findall(text)
    for tool, arguments in calls:
        assert tool in LISTED, text
        keywords = ast.parse(f"{tool}{arguments}", mode="eval").body.keywords
        if tool in DOORS.values():
            # A door takes any operation name, so only resolving the call shows that it exists and takes these fields.
            public_surface().resolve(
                tool, {keyword.arg: ast.literal_eval(keyword.value) for keyword in keywords},
                commands.product_commands_for("mcp"), strict=True, passthrough=frozenset())
            continue
        assert {keyword.arg for keyword in keywords} <= _fields(tool), text
    return len(calls)


def _assert_callable_over(door: str, text: str) -> int:
    """The same check for a reader of a REST or CLI reply, whose door takes the grouped commands alone."""
    served = commands.product_commands_for(door)
    calls = CALL.findall(text)
    for tool, arguments in calls:
        command = resolve_command(tool, served)
        assert command is not None, text
        keywords = ast.parse(f"{tool}{arguments}", mode="eval").body.keywords
        assert {keyword.arg for keyword in keywords} <= {param.name for param in command.params}, text
    names = {name for command in served for name in command.callable_names}
    assert not set(re.findall(r"[a-z]+(?:_[a-z]+)+", text)) & (LISTED - names), text
    return len(calls)


def _prose(packet: dict) -> list[str]:
    """The texts of the packet that say how to read on, each of which the hook prints."""
    skills = packet["skills"]
    texts = [packet["map"]["description"], *(skills.get(key) for key in ("advice", "names_advice", "note"))]
    move = packet.get("next_action") or {}
    texts += [(packet.get("turn_slice") or {}).get("description"), move.get("say"), move.get("tool")]
    texts += [packet["user_summary"], *packet.get("limits", ())]
    return [text for text in texts if text]


def _assert_agents_packet(packet: dict) -> None:
    assert packet["map"]["items"] and packet["skills"]["items"]
    assert sum(_assert_callable(text) for text in _prose(packet)) >= 2
    shown, *_ = hook._format_session_context(packet, 8000, "")
    assert packet["skills"]["advice"] in shown
    for text in _prose(packet):
        if text in shown:
            _assert_callable(text)


@pytest.fixture
def served_vault(skills_vault, monkeypatch) -> Path:  # noqa: F811 - the imported fixture
    """A vault with skills that the service and the CLI open: it holds the schema contract too."""
    shutil.copytree(FIXTURE_VAULT / KB / "_Schema", skills_vault / KB / "_Schema", dirs_exist_ok=True)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(skills_vault))
    return skills_vault


@pytest.fixture
def rest(served_vault, monkeypatch) -> TestClient:
    return TestClient(_surface_server(monkeypatch).http_app())


class _Lane:
    """The hook's own request, answered by the service's own route."""

    name = "test"

    def __init__(self, client: TestClient) -> None:
        self.client, self.urls = client, []

    def post(self, url: str, body: bytes, timeout: float, headers: dict | None = None) -> tuple[int, bytes]:
        self.urls.append(url)
        reply = self.client.post(
            url.removeprefix("http://service"), content=body,
            headers={"Authorization": "Bearer sekret", "Content-Type": "application/json", **(headers or {})})
        return reply.status_code, reply.content


@pytest.mark.parametrize("turn", ["", TURN])
def test_a_hooks_recall_over_rest_names_calls_the_agent_has(rest, tmp_path, turn) -> None:
    lane = _Lane(rest)
    headers = None if turn else hook._SESSION_FETCH_HEADERS

    packet = hook._fetch_packet_via_rest(
        turn, lane, timeout=60, attribution=hook.attribution("a-session", str(tmp_path)), base_url="http://service", max_chars=5000, headers=headers)

    assert lane.urls == ["http://service/api/recall_context"]
    _assert_agents_packet(packet)


def test_a_hooks_recall_over_the_cli_names_calls_the_agent_has(served_vault, tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(hook.shutil, "which", lambda name: name)

    def run(argv, **_kwargs):
        code, out = _run_cli(argv[1:], capsys)
        return subprocess.CompletedProcess(argv, code, out, "")

    monkeypatch.setattr(hook.subprocess, "run", run)

    _assert_agents_packet(hook._fetch_packet_via_cli(
        TURN, timeout=60, attribution=hook.attribution("a-session", str(tmp_path)), max_chars=5000))


@pytest.mark.parametrize("door", ["rest", "cli"])
def test_a_caller_that_is_no_hook_gets_calls_of_its_own_door(rest, capsys, door) -> None:
    for who in NO_HOOK:
        if door == "rest":
            reply = rest.post("/api/recall_context", json={"turn": TURN, **who}, headers={"Authorization": "Bearer sekret"})
            assert reply.status_code == 200, reply.text
            packet = reply.json()["data"]
        else:
            flags = [item for name, value in who.items() for item in (f"--{name}", value)]
            code, out = _run_cli(["recall_context", *flags, "--json", "--", TURN], capsys)
            assert code == 0, out
            packet = hook._parse_packet(json.loads(out))
        assert sum(_assert_callable_over(door, text) for text in _prose(packet)) >= 2, who


def test_a_recall_over_mcp_names_calls_of_its_list_whatever_it_sends(served_vault, monkeypatch) -> None:
    app = _surface_server(monkeypatch)
    for who in ({}, {"client": "claude-code"}, ATTRIBUTION):
        reply = asyncio.run(app.call_tool("recall_context", {"turn": TURN, **who}, run_middleware=True)).structured_content
        assert sum(_assert_callable(text) for text in _texts(reply) if CALL.search(text)) >= 2, who


def test_every_sentence_of_the_recall_reply_is_spelled_for_its_reader() -> None:
    """The sentences that only some packets carry. The store's engine writes the same ones, which Python sends it."""
    def spelled(surface) -> dict[str, str]:
        with capabilities.active_surface(surface):
            sent = read_engine_recall_units._user_summary()["say"]
            assert sent == {name: recall_summary.spelled(text) for name, text in authored.items()}
            return sent

    authored = {name: text for name, text in vars(recall_summary).items() if name.startswith(("_SUMMARY_", "_LIMIT_"))
                and isinstance(text, str)}
    assert spelled(capabilities.for_hook(server_rest.surface(), "activate_context", ATTRIBUTION)) == authored
    for text in authored.values():
        _assert_callable(text)
    plain = spelled(server_rest.surface())
    for door in ("rest", "cli"):
        assert sum(_assert_callable_over(door, text) for text in plain.values()) >= 6
    assert plain["_SUMMARY_OPEN_IT"] == " Open it with read_memory before relying on it."
    assert "; record_memory(action='inspect') lists them." in plain["_LIMIT_COLLECTIONS_UNAVAILABLE"]


@pytest.mark.parametrize("leads", [1, 2])
def test_the_summary_of_the_leads_keeps_a_title_as_the_owner_wrote_it(leads) -> None:
    title = "Why read_page and query_records differ"
    packet = {"turn_slice": {"items": [{"title": title, "ref": f"evermatter://memory/{number}"} for number in range(leads)]}}
    for surface, call in ((server_rest.surface(), "read_memory"), (capabilities.for_agent(server_rest.surface()), "read_page")):
        with capabilities.active_surface(surface):
            recall_summary.attach(packet)
        assert title in packet["user_summary"]
        assert f"Open {'it' if leads == 1 else 'one'} with {call} before relying on it." in packet["user_summary"]


def test_each_reader_gets_its_own_spelling_from_the_same_held_map(rest) -> None:
    """A caller that is no hook can only follow a grouped call: the door it uses has no route for a public tool."""
    def recall(route: str, **who) -> dict:
        reply = rest.post(f"/api/{route}", json={"turn": TURN, **who}, headers={"Authorization": "Bearer sekret"})
        assert reply.status_code == 200, reply.text
        return reply.json()["data"]

    for _ in range(2):
        _assert_agents_packet(recall("recall_context", **ATTRIBUTION))
        for route in ("recall_context", "activate_context"):
            plain = recall(route)
            assert "read_memory(path='<ref>')" in plain["map"]["description"]
            assert "read_memory(path='<ref>')" in plain["skills"]["advice"]


def test_every_text_of_the_map_and_the_skills_list_is_spelled_for_the_agent() -> None:
    """The texts that only some packets carry, such as the note on a list that may be behind."""
    with capabilities.active_surface(capabilities.for_hook(server_rest.surface(), "activate_context", ATTRIBUTION)):
        texts = [
            context_views._map_description(), context_views._slice_empty_description(), skills_context._advice(),
            skills_context._behind_note(), skills_context._cut_note(), skills_context._names_advice(),
        ]
        calls = [capabilities.active_call_text(name, {}) for name in ("activate_context", "read_memory", "search_memory")]
    assert all(_assert_callable(text) for text in texts)
    for text in read_next_action.templates(*calls).values():
        _assert_callable(text)


def _written(path: Path) -> list[tuple[int, str]]:
    """Each text of a module, with its line. A string with a space in it is prose; a comment or a docstring is not."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    documentation = {
        id(node.body[0].value) for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and isinstance(node.body[0], ast.Expr)}
    return [(node.lineno, node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and " " in node.value.strip()
            and id(node) not in documentation]


def test_the_hooks_own_texts_name_no_grouped_tool() -> None:
    """The hooks also hold routes and tool names that they match, never print."""
    checked = 0
    for path in sorted(HOOKS.glob("*.py")):
        for line, text in _written(path):
            named = set(re.findall(r"[a-z]+(?:_[a-z]+)+", text)) & GROUPED_ONLY
            assert not named, (path.name, line, named)
            checked += 1
    assert checked


#: A tool named as the next step: after a word that sends the reader to it, or written as a call.
SENT_TO = re.compile(
    r"\b(?:use|using|run|call|calling|follow|open|try|inspect|see|with|through|as|its|to|in) `?([a-z]+(?:_[a-z]+)+)"
    r"|\b([a-z]+(?:_[a-z]+)+)\(", re.IGNORECASE)
#: The commands that no list of the MCP door, on any kind of server, names as they are written here.
NEVER_LISTED = GROUPED_ONLY - set(public_surface().listed_names(commands.PRODUCT_COMMANDS))


def _sends_to_a_grouped_command(text: str) -> set[str]:
    """The grouped commands that `text` sends an agent to, after the two places that spell a kept text on its way out."""
    def named(said: str) -> set[str]:
        return {name for found in SENT_TO.findall(said) for name in found} & NEVER_LISTED

    if not named(text):
        return set()
    with capabilities.active_surface(capabilities.for_agent(server_rest.surface())):
        return named(semantic_authoring._placement_rule(graph_sync.spelled_remedy(text), capabilities.current_tool_shape()))


def test_no_text_of_the_service_sends_its_reader_to_a_grouped_command_by_hand() -> None:
    """`capabilities.active_named_call`, `active_call_text` and `active_tools_text` write the call as the reader's door
    takes it. A name written into the text itself is right for REST and the CLI alone."""
    package = HOOKS.parent
    texts = [(path.relative_to(package).as_posix(), line, text) for path in sorted(package.rglob("*.py"))
             if HOOKS not in path.parents for line, text in _written(path)]
    assert len(texts) > 1000
    assert [(path, line, named) for path, line, text in texts if (named := _sends_to_a_grouped_command(text))] == []


def _texts(value) -> list[str]:
    if isinstance(value, dict):
        return [text for item in value.values() for text in _texts(item)]
    if isinstance(value, list):
        return [text for item in value for text in _texts(item)]
    return [value] if isinstance(value, str) else []


@pytest.mark.parametrize(("tool", "arguments", "marker", "calls"), [
    ("create_note", {"type": "insight", "title": "An isolated note", "detail": "full",
                     "unlinked_reason": "nothing else is about this", "content": "## Finding\n\nA conclusion that links to nothing.\n"}, "review relation debt", 1),
    ("inspect_memory", {"operation": "maintenance.audit", "arguments": {"categories": ["relation_debt"]}},
     "accept only meaningful edges", 2),
    ("create_note", {"type": "insight", "title": "A labelled note", "content": "## Finding\n\nA conclusion.\n",
                     "sensitivity": ["no-such-class"]}, "is not a registered sensitivity class", 2),
    ("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": "query-engine", "name": "graph"}},
     "not available yet", 0),
])
def test_advice_in_an_mcp_reply_names_calls_the_agent_has(served_vault, monkeypatch, tool, arguments, marker, calls) -> None:
    """Prose in a reply reaches the agent as written: only structured routes are spelled again on the way out."""
    isolated = served_vault / KB / "Notes" / "Insights" / "an-older-note.md"
    isolated.parent.mkdir(parents=True, exist_ok=True)
    isolated.write_text(
        "---\ntype: insight\nstatus: active\ncreated: 2026-07-10\nupdated: 2026-07-10\ntags: [engine]\n---\n"
        "## Finding\n\nA conclusion that links to nothing.\n", encoding="utf-8")
    app = _surface_server(monkeypatch)

    reply = asyncio.run(app.call_tool(tool, arguments, run_middleware=True)).structured_content

    advice = [text for text in _texts(reply) if marker in text]
    assert advice, reply
    assert [_assert_callable(text) for text in advice] == [calls] * len(advice), advice


def _reply(monkeypatch, tool: str, arguments: dict) -> dict:
    return asyncio.run(_surface_server(monkeypatch).call_tool(tool, arguments, run_middleware=True)).structured_content


def _assert_advice(reply: dict, marker: str) -> None:
    advice = [text for text in _texts(reply) if marker in text]
    assert advice, reply
    assert all(_assert_callable(text) for text in advice)


NOTE = {"type": "insight", "title": "An isolated note", "detail": "full", "unlinked_reason": "nothing else is about this",
        "content": "## Finding\n\nA conclusion that links to nothing.\n"}


def test_a_vault_scan_names_a_review_the_agent_can_open(served_vault, monkeypatch) -> None:
    monkeypatch.setattr(context_catalogue.ContextCatalogue, "owner_coverage", lambda _self: {"available": False})
    _assert_advice(_reply(monkeypatch, "inspect_memory", {"operation": "imports.scan"}), "Unfiled entries")


def test_a_nested_extraction_names_a_repair_the_agent_can_run(served_vault, monkeypatch) -> None:
    sidecar = served_vault / KB / "Evidence" / "Case" / "report.pdf.md"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(_sidecar("The same extraction.", "The same extraction."), encoding="utf-8")
    call = {"operation": "maintenance.audit", "arguments": {"categories": ["duplicated_sidecar"]}}
    _assert_advice(_reply(monkeypatch, "inspect_memory", call), "keeps the longest extraction")


def test_a_variant_tag_names_a_listing_the_agent_can_open(served_vault, monkeypatch) -> None:
    monkeypatch.setattr(prominence, "resolve", lambda *_args, **_kwargs: "maximal")
    monkeypatch.setattr(
        tag_variants, "_index_for", lambda _root: SimpleNamespace(target=lambda tag: ("failures", 3) if tag == "failure" else None))
    _assert_advice(_reply(monkeypatch, "create_note", {**NOTE, "tags": ["failure"]}), "kept as authored")


@pytest.mark.parametrize("remedy", ["_RETRY_OR_RECONCILE", "_LINEAGE_UNAVAILABLE_REMEDIATION"])
def test_a_failed_graph_rebuild_names_a_repair_the_agent_can_run(served_vault, monkeypatch, remedy) -> None:
    def stopped(*_args, **_kwargs):
        raise graph_sync.GraphRebuildStopped(getattr(graph_sync, remedy))

    monkeypatch.setattr(graph_sync, "registered_checkpoint", lambda *_args, **_kwargs: SimpleNamespace(checkpoint_sha256="0" * 64))
    monkeypatch.setattr(graph_sync, "join_registered_if_settled", stopped)
    _assert_advice(_reply(monkeypatch, "create_note", NOTE), "recover the derived graph")


def test_a_fetched_archive_names_the_upload_the_agent_can_make(served_vault, monkeypatch) -> None:
    attachment = {"download_url": "https://files.example.com/export.zip", "file_id": "a-file"}
    call = {"scope": "Case", "category": "Export", "files": [attachment], "options": {"archive": "members"}}
    _assert_advice(_reply(monkeypatch, "save_evidence", call), "held upload")


def test_the_examples_of_the_full_instructions_name_calls_the_agent_has(served_vault, monkeypatch) -> None:
    examples = _reply(monkeypatch, "read_instructions", {"profile": "full"})["examples"]
    assert len(examples) >= 8
    assert all(_assert_callable(example["call"]) for example in examples)


@pytest.mark.parametrize("field", ["path", "ref"])
def test_read_page_takes_the_name_that_earlier_texts_gave_its_field(field) -> None:
    served = commands.product_commands_for("mcp")

    def leaf(arguments: dict) -> dict:
        return public_surface().resolve("read_page", arguments, served, strict=True, passthrough=frozenset())

    assert leaf({field: "A page", "part": "units"}) == leaf({"page": "A page", "part": "units"})
    assert field not in json.dumps(public_surface().schema("read_page")["properties"]["page"])
    for both in ({"page": "A page", field: "Another"}, {"path": "A page", "ref": "Another"}):
        with pytest.raises(Exception, match="not a field of this tool"):
            leaf(both)


def test_the_check_knows_a_grouped_call() -> None:
    assert resolve_command("read_memory", commands.PRODUCT_COMMANDS) is not None
    for refused in ("Read it with read_memory(path='<ref>').", "read_page(path='<ref>')", "`ask_memory`"):
        with pytest.raises(AssertionError):
            _assert_callable(refused)
    for refused in ("Read the page with read_memory.", "Run `maintain_memory` with mode `reconcile`.", "then ask_memory(query='x')"):
        assert _sends_to_a_grouped_command(refused), refused
    for taken in (graph_sync._RECONCILE_REMEDIATION, "The review_memory mode must be one of these.", "Open it with read_page."):
        assert not _sends_to_a_grouped_command(taken), taken
